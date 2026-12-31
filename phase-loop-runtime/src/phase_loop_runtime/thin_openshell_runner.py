"""Opt-in stock OpenShell transport for autonomous writable Pi lanes."""
from __future__ import annotations

import filecmp
import hashlib
import io
import math
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

import yaml

from .discovery import (
    _owned_pattern_matches, find_plan_artifact, manifest_plan_artifact, plan_artifact_diagnostic,
    select_roadmap,
)
from .governed_review import active_run_mode
from .observability import stop_requested
from .pi_plan_publication import MAX_PLAN_BYTES as _MAX_PLAN_BYTES, Publication, intent_path
from .review_stage import host_git, host_git_env, trusted_host_executable
from .run_scratch import active_run_tmp_dir, apply_run_tmp_env
from .sandbox_policy import CHILD_SCRATCH_RELOCATE, candidate_roots, child_scratch_env
from . import sandbox_policy, thin_pi_oauth

if TYPE_CHECKING:
    from .launcher import AuthPreflightResult, LaunchResult, LaunchSpec


CONFIG_ENV = "PHASE_LOOP_THIN_OPENSHELL_CONFIG"
PLACEMENT_CONFLICT = "placement_conflict"
PLACEMENT_INVALID = "placement_config_invalid"
_CONFLICT_TEXT = (
    f"PI_SANDBOX_PLACEMENT and {CONFIG_ENV} are both set. Unset PI_SANDBOX_PLACEMENT to run Pi lanes "
    f"in OpenShell, or unset {CONFIG_ENV} to run them on this host"
)
NO_CAPACITY = "OpenShell OAuth route unavailable"
NO_PLAN = "no_current_plan"
# Why a phase that belongs in OpenShell stops, by the reason that the lane wave gives.
STOPS = {
    PLACEMENT_CONFLICT: _CONFLICT_TEXT,
    NO_CAPACITY: f"{NO_CAPACITY}: no usable gateway is configured. Check the file in {CONFIG_ENV} and the openshell:// "
                 "sandbox roots",
    "worktree_unavailable": "The worktrees for the Pi lanes could not be made. Check the free space and WORKTREE_ROOT",
    "no_verified_lanes": "The plan has no lanes that can be used, or a mistake in them. Correct its lanes",
    NO_PLAN: "The phase has no plan for the present roadmap, so it has no lanes, and one launch for the whole phase would "
             "start Pi on this host",
    "ownership_ambiguous": "The plan does not say clearly which lane owns which file. Correct its owned files",
    "executor_pin_conflict": "The plan gives a lane to another executor than Pi. Correct the plan or choose that executor",
    "openshell_repair": "This phase ran in OpenShell, and a repair of the whole phase would start Pi on this host. "
                        "Correct the problem by hand and commit it together with what the lanes left; the lanes then run "
                        "again on top of it",
    "other_executor_repair": "Another executor ran this phase on this host, and a repair by Pi would start Pi here. Choose "
                             "that executor again, or correct the problem by hand; the lanes then run in OpenShell",
    "nothing_to_repair": "The lanes of this phase have not run since it was last opened, so there is nothing to repair, and "
                         "a repair would start Pi on this host",
}
# Why Pi does not repair a phase here, by where its newest execution ran.
REPAIR_STOPS = {"openshell": "openshell_repair", "other": "other_executor_repair", "nowhere": "nothing_to_repair"}
# Lanes that stopped without a failed one: the next run keeps the finished ones and starts the others.
PAUSES = {
    "operator_halt": "The run was halted before all lanes had run. Run the phase again before you commit anything: "
                     "finished lanes are kept, and the others start",
    "worktree_unavailable": "The worktrees for the next lanes could not be made. Check the free space and WORKTREE_ROOT, "
                            "then run the phase again before you commit anything: finished lanes are kept, and the others "
                            "start",
}
_PROBE_TIMEOUT = 10
_SLOT_RETRY_SECONDS = 1
_PROVISION_TIMEOUT = 60
_CREATE_RETRY_TIMEOUT = 10
_CREATE_TIMEOUT = _PROVISION_TIMEOUT + _CREATE_RETRY_TIMEOUT + 10
_TRANSFER_TIMEOUT = 60
_EXEC_GRACE = 10
_TTL_SLACK = 60
_DEFAULT_EXEC_TIMEOUT = 1800
_MAX_PATCH_BYTES = 8 * 1024 * 1024
_MAX_RESULT_BYTES = 4 * 1024 * 1024
_WORKSPACE = "default"
_OWNER_LABEL = "phase-loop-runner"
_PLAN_LABEL = "phase-loop-plan-run"
_PLAN_CLEANUP_SECONDS = 8
_PLAN_UPLOAD_BYTES = 16 * 1024 * 1024
_PLAN_UPLOAD_BYTES_PER_SECOND = 512 * 1024
_PLAN_PATH = re.compile(r"plans/phase-plan-v[\w.-]+-[A-Z0-9-]+\.md", re.ASCII)
_PI_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?")
_PI_PACKAGE = "@earendil-works/pi-coding-agent"
# OpenShell v0.1.12 caps sandbox names at 19 characters: "pl-pi-" plus 13 hex digits (52 random bits).
_SANDBOX_NAME_HEX = 13
_SANDBOX_NAME = re.compile(r"pl-pi-[0-9a-f]{%d}" % _SANDBOX_NAME_HEX)

# The first exec prepares Git, runs Pi and packages the outputs. The main
# sandbox process is only a timer, including when a create finishes late.
_RUN_PI = """\
umask 077
workdir=$1
shift
export HOME=/tmp/phase-loop-pi
mkdir -p "$HOME"
tar -xf "$workdir/phase-loop-input.tar" -C "$workdir"
cd "$workdir/repo"
git init -q
git add -f -A
git -c user.name=PhaseLoop -c user.email=phase-loop@localhost commit -qm baseline --allow-empty
baseline=$(git rev-parse HEAD)
if "$@" > "$workdir/phase-loop-result.txt"; then
    :
else
    status=$?
    cat "$workdir/phase-loop-result.txt"
    exit "$status"
fi
git add -A
git diff --cached --binary --no-ext-diff --no-textconv --no-renames "$baseline" -- > "$workdir/phase-loop.patch"
"""


# The guest result is a single file, plus version and closeout metadata.
# Compare against the pre-run Git baseline before packaging that file.
_RUN_PLAN = """\
umask 077
workdir=$1
plan=$2
expected_version=$3
shift 3
export HOME=/tmp/phase-loop-pi
mkdir -p "$HOME"
pi --version > "$workdir/phase-loop-pi-version.txt"
test "$(cat "$workdir/phase-loop-pi-version.txt")" = "$expected_version" || exit 0
tar -xf "$workdir/phase-loop-input.tar" -C "$workdir"
cd "$workdir/repo"
git init -q --template=
git add -f -A
git -c user.name=PhaseLoop -c user.email=phase-loop@localhost commit -qm baseline --allow-empty
"$@" > "$workdir/phase-loop-result.txt"
git add -f -A
test "$(git diff --cached --name-status --no-renames)" = "$(printf 'A\t%s' "$plan")"
node -e 'const s = require("node:fs").lstatSync(process.argv[1]);
if (!s.isFile() || s.nlink !== 1 || s.size > Number(process.argv[2])) process.exit(1);' "$plan" "__MAX_PLAN_BYTES__"
tar -cf "$workdir/phase-loop-plan.tar" -- "$plan"
""".replace("__MAX_PLAN_BYTES__", str(_MAX_PLAN_BYTES))


class _Cancelled(Exception):
    pass


class _Refused(ValueError):
    pass


@dataclass(frozen=True)
class _Gateway:
    profile: str
    max_sandboxes: int
    image: str
    policy: Path
    oauth_route: str
    pi_argv: tuple[str, ...]
    toolkit_sandbox: Path
    pi_package_root: Path
    pi_agent_dir: Path
    guest_workdir: str
    pi_model: str | None = None


@dataclass(frozen=True)
class OfflinePiPlanTarget:
    """Explicit fixture inputs and scripted peers. No production bindings."""

    gateway: _Gateway
    policy_sha256: str
    base_sha: str
    approved_inputs: tuple[str, ...]
    timeout_seconds: int
    preflight: Callable[..., AuthPreflightResult]
    cli: Callable[..., subprocess.CompletedProcess[bytes]]
    stage_relay: Callable[[Path, Path], Path]
    relay: Callable[..., None]
    relay_stopped: Callable[[], bool]


@dataclass
class _ProfileSlots:
    lock: threading.Lock = field(default_factory=threading.Lock)
    creating: int = 0


_PROFILE_LOCK = threading.Lock()
_PROFILE_SLOTS: dict[str, _ProfileSlots] = {}


def _profile_slots(profile: str) -> _ProfileSlots:
    with _PROFILE_LOCK:
        return _PROFILE_SLOTS.setdefault(profile, _ProfileSlots())


def enabled_for(executor: str, *, dry_run: bool) -> bool:
    return (os.name == "posix" and not dry_run and executor == "pi" and active_run_mode() == "autonomous"
            and bool(os.environ.get(CONFIG_ENV)))


def inherited_placement() -> bool:
    """Whether the runner's own environment already places Pi. Empty means unset, as in Pi."""
    return bool(os.environ.get("PI_SANDBOX_PLACEMENT"))


def _placement_fault() -> str:
    """Which placement file cannot be used, and why. The error itself does not say it."""
    for name in ("host.json", "agent-harness.json"):
        path, shown = sandbox_policy.placement_config_root() / name, f"~/.config/agent-harness/placement/{name}"
        try:
            raw = sandbox_policy._read_operator_file(path)
        except sandbox_policy.PlacementConfigError:
            try:
                info = path.lstat()
            except OSError:
                return f"{shown} cannot be read, because its folder cannot be used"
            if not stat.S_ISREG(info.st_mode):
                return f"{shown} is not a regular file"
            if info.st_mode & 0o022:
                return f"other users may change {shown}. Take that right away with `chmod go-w`"
            return f"{shown} cannot be read, is too large or belongs to another user"
        if raw is None:
            continue
        try:
            settings = sandbox_policy._strict_config_object(raw)
        except sandbox_policy.PlacementConfigError:
            return f"{shown} is not a valid JSON object"
        try:
            if name == "host.json":
                sandbox_policy._effective_headroom(settings)
        except sandbox_policy.PlacementConfigError:
            return f"{shown} has a name or value that this version does not know"
    return f"{shown}, or a file that it names, has a name or value that this version does not know"


def stop_text(reason: str, way_on: str) -> str:
    if reason == PLACEMENT_INVALID:  # where unsetting the variable would only move Pi to this host
        return f"The placement settings cannot be used, so no Pi starts: {_placement_fault()}. {way_on}"
    if reason == PLACEMENT_CONFLICT:  # which names both ways itself
        return f"{STOPS[reason]}. {way_on}"
    return f"{STOPS[reason]}. {way_on} If you unset {CONFIG_ENV} first, the phase runs on this host instead."


def _gateways(config_path: Path) -> Iterator[_Gateway]:
    settings = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise _Refused("expected gateway settings keyed by profile")
    seen = set()
    for root in candidate_roots():
        profile = root.name or root.host
        if root.scheme != "openshell" or not profile or profile in seen:
            continue
        seen.add(profile)
        if profile not in settings:
            continue
        entry = settings[profile]
        try:
            limit = entry["max_sandboxes"]
            image = entry["image"]
            policy = entry["policy"]
            route = entry["oauth_route"]
            toolkit = entry["toolkit_sandbox"]
            pi_package_root = entry["pi_package_root"]
            pi_agent_dir = entry["pi_agent_dir"]
            guest_workdir = entry.get("guest_workdir", "/work")
            pi_model = entry.get("pi_model")
            pi = entry.get("pi_argv", ["pi"])
            valid = (
                type(limit) is int and limit > 0
                and isinstance(image, str) and re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", image)
                and isinstance(policy, str) and policy
                and isinstance(route, str) and route in thin_pi_oauth.CREDENTIAL_ROUTES
                and entry.get("supervised") is True and "provider" not in entry
                and all(isinstance(value, str) and value for value in (toolkit, pi_package_root, pi_agent_dir))
                and isinstance(pi, list) and pi and all(isinstance(arg, str) and arg for arg in pi)
                and (pi_model is None or (isinstance(pi_model, str)
                                          and re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", pi_model) is not None))
            )
        except (AttributeError, KeyError, TypeError):
            valid = False
        if not valid:
            raise _Refused("invalid OpenShell gateway settings")
        if (
            not isinstance(guest_workdir, str)
            or not re.fullmatch(r"/[A-Za-z0-9._/-]+", guest_workdir)
            or any(part in {"", ".", ".."} for part in guest_workdir[1:].split("/"))
        ):
            raise _Refused("guest_workdir must be a normalized absolute POSIX path")
        policy_error = f"OpenShell policy must grant write access to {guest_workdir} and /tmp"
        policy_path = (config_path.parent / policy).resolve()
        try:
            policy_document = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
            writable = policy_document["filesystem_policy"]["read_write"]
        except (KeyError, TypeError, yaml.YAMLError) as exc:
            raise _Refused(policy_error) from exc
        if not isinstance(writable, list) or not all(path in writable for path in (guest_workdir, "/tmp")):
            raise _Refused(policy_error)
        if policy_document.get("network_policies") != {}:
            raise _Refused("OpenShell Pi OAuth requires an empty network policy")
        yield _Gateway(profile, limit, image, policy_path, route, tuple(pi),
                       *((config_path.parent / value).resolve() for value in (toolkit, pi_package_root, pi_agent_dir)),
                       guest_workdir=guest_workdir, pi_model=pi_model)


def _configured_gateways() -> list[_Gateway]:
    return list(_gateways(Path(os.environ[CONFIG_ENV]).expanduser()))


def configured_capacity() -> int:
    try:
        return sum(gateway.max_sandboxes for gateway in _configured_gateways())
    except (KeyError, OSError, ValueError):
        return 0


class _Admission(Enum):
    READY = auto()
    BUSY = auto()
    UNAVAILABLE = auto()


def _command(gateway: _Gateway, *args: str) -> list[str]:
    return ["openshell", "--gateway", gateway.profile, "--workspace", _WORKSPACE, *args]


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    # A named profile supplies mTLS. Inherited overrides must not redirect it
    # or bypass gateway TLS or sandbox SSH host-key verification.
    for name in ("OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_GATEWAY_INSECURE",
                 "OPENSHELL_SSH_REQUIRE_HOST_KEY", "OPENAI_API_KEY", "XAI_API_KEY"):
        env.pop(name, None)
    apply_run_tmp_env(env, active_run_tmp_dir())
    return child_scratch_env(env, CHILD_SCRATCH_RELOCATE)


def _cli(gateway: _Gateway, *args: str, timeout: float,
         cancelled: Callable[[], bool] | None = None) -> subprocess.CompletedProcess[bytes]:
    argv = ["openshell", "--version"] if args == ("version",) else _command(gateway, "sandbox", *args)
    return _run_child(argv, timeout=timeout, cancelled=cancelled, env=_cli_env())


def _run_child(argv, *, timeout, cancelled, env, cwd=None) -> subprocess.CompletedProcess[bytes]:
    if cancelled is not None and cancelled():
        raise _Cancelled
    deadline = time.monotonic() + timeout
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True,
                          env=env, cwd=cwd) as process:
        try:
            while True:
                if cancelled is not None and cancelled():
                    raise _Cancelled
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(remaining, 0.1))
                except subprocess.TimeoutExpired:
                    continue
                return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise


def _delete(gateway: _Gateway, name: str) -> bool:
    try:
        return _cli(gateway, "delete", name, timeout=_PROBE_TIMEOUT).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        # A later sweep can retry cleanup. The main process has its own TTL.
        return False


def _available(gateway: _Gateway, owner: str, cancelled: Callable[[], bool], deadline: float,
               *, cli=None, planning: bool = False) -> _Admission:
    """Reserve a slot until create settles, without holding the lock through create."""
    slots = _profile_slots(gateway.profile)
    if not slots.lock.acquire(blocking=False):
        return _Admission.BUSY
    try:
        remaining_slots = gateway.max_sandboxes - slots.creating
        if remaining_slots <= 0:
            return _Admission.BUSY
        try:
            status = _has_room(gateway, owner, cancelled, remaining_slots, deadline, cli=cli or _cli, planning=planning)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return _Admission.UNAVAILABLE
        if status is _Admission.READY:
            slots.creating += 1
        return status
    finally:
        slots.lock.release()


def _inventory(gateway: _Gateway, deadline: float, cancelled, cli) -> Iterator[dict]:
    token = ""
    seen = set()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("OpenShell inventory", _PROBE_TIMEOUT)
        args = ["list", "--all-workspaces", "-o", "json"]
        if token:
            args += ["--page-token", token]
        response = cli(gateway, *args, timeout=remaining, cancelled=cancelled)
        if response.returncode:
            raise _Refused("OpenShell inventory unavailable")
        page = json.loads(response.stdout)
        if not isinstance(page, dict) or not isinstance(page.get("sandboxes"), list):
            raise _Refused("OpenShell inventory invalid")
        for item in page["sandboxes"]:
            if not isinstance(item, dict) or not isinstance(item.get("phase"), str):
                raise _Refused("OpenShell inventory invalid")
            yield item
        token = page.get("next_page_token", "")
        if token == "":
            return
        if not isinstance(token, str) or token in seen:
            raise _Refused("OpenShell inventory pagination invalid")
        seen.add(token)


def _has_room(gateway: _Gateway, owner: str, cancelled: Callable[[], bool], limit: int,
              deadline: float, *, cli, planning: bool = False) -> _Admission:
    live = 0
    for item in _inventory(gateway, min(deadline, time.monotonic() + _PROBE_TIMEOUT), cancelled, cli):
        labels = item.get("labels")
        name = item.get("name")
        if (not planning and isinstance(labels, dict) and _PLAN_LABEL not in labels
                and labels.get(_OWNER_LABEL) == owner and item.get("workspace") == _WORKSPACE
                and isinstance(name, str) and _SANDBOX_NAME.fullmatch(name)
                and str(labels.get("expires", "")).isdigit()
                and len(str(labels["expires"])) <= 12
                and int(labels["expires"]) <= time.time()):
            if _delete(gateway, name):
                continue
        if planning or item["phase"].lower() not in {"completed", "stopped", "error"}:
            live += 1
    return _Admission.READY if live < limit else _Admission.BUSY


def _git(repo: Path, *args: str) -> bytes:
    result = host_git(repo, *args, offline=True, capture_output=True, timeout=15)
    if result.returncode:
        raise _Refused(f"git {args[0]} failed")
    return result.stdout


def _safe_relative(path: str, *, patch: bool = False) -> bool:
    reserved = {".git", ".gitmodules"} if patch else {".git"}
    return "\\" not in path and all(
        part and part not in {".", ".."} and part.casefold() not in reserved
        for part in path.split("/")
    )


def _snapshot(repo: Path, stage: Path, prompt: str) -> str:
    base = _git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    if Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))) != repo:
        raise _Refused("the lane is not at its worktree root")
    tracked = _git(repo, "ls-files", "--cached", "--deduplicate", "-z")
    snapshot = stage / "repo"
    snapshot.mkdir(parents=True)
    for raw in tracked.split(b"\0"):
        if not raw:
            continue
        relative = os.fsdecode(raw)
        source = repo / relative
        if not _safe_relative(relative) or source.resolve() != source:
            raise _Refused("snapshot contains an unsupported tracked path")
        try:
            mode = source.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise _Refused("snapshot requires ordinary tracked files")
        target = snapshot / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(source, "rb", opener=_no_follow_open) as data, target.open("wb") as output:
            shutil.copyfileobj(data, output)
        target.chmod(0o755 if mode & stat.S_IXUSR else 0o644)
    (stage / "prompt.txt").write_text(prompt, encoding="utf-8")
    return base


def _no_follow_open(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _read_return(path: Path, max_bytes: int, *, single_link: bool = False) -> bytes:
    with open(path, "rb", opener=_no_follow_open) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or (single_link and info.st_nlink != 1):
            raise _Refused("sandbox returned a non-regular or linked file")
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise _Refused("sandbox return exceeds its size limit")
    return data


def _apply_patch(repo: Path, snapshot: Path, base: str, owned: tuple[str, ...],
                 patch: bytes, cancelled: Callable[[], bool]) -> None:
    if len(patch) > _MAX_PATCH_BYTES:
        raise _Refused("patch exceeds its size limit")
    if _git(repo, "rev-parse", "HEAD").decode("ascii").strip() != base:
        raise _Refused("lane worktree base changed")
    if not patch:
        return
    binary_bytes = 0
    for line in patch.split(b"\n"):
        if line.startswith((b"literal ", b"delta ")):
            size = line.split(b" ", 1)[1]
            if not size.isdigit() or len(size) > 8:
                raise _Refused("patch contains an invalid binary size")
            binary_bytes += int(size)
            if binary_bytes > 2 * _MAX_PATCH_BYTES:
                raise _Refused("patch binary expansion exceeds its size limit")
        if line.startswith((b"old mode ", b"new mode ", b"rename ", b"copy ")):
            raise _Refused("patch contains an unsupported mode or path change")
        if line.startswith((b"new file mode ", b"deleted file mode ", b"index ")):
            value = line.rsplit(b" ", 1)[-1]
            if value not in {b"100644", b"100755"} and not re.fullmatch(
                rb"index [0-9a-f]+\.\.[0-9a-f]+", line,
            ):
                raise _Refused("patch contains an unsupported file type")
    # A scratch Git directory excludes host hooks, filters and index writes.
    # Working-tree apply also avoids --attr-source, which needs a real index.
    git = trusted_host_executable("git")
    scratch_git = snapshot.parent / "apply.git"
    env = host_git_env(offline=True)
    subprocess.run([git, "init", "--bare", "--template=", str(scratch_git)],
                   env=env, check=True, capture_output=True, timeout=15)

    def apply(*args: str) -> bytes:
        result = subprocess.run(
            [git, "-C", str(repo), f"--git-dir={scratch_git}", f"--work-tree={repo}", "apply", *args, "-"],
            env=env, capture_output=True, input=patch, timeout=15,
        )
        if result.returncode:
            raise _Refused("git apply refused the patch")
        return result.stdout

    numstat = apply("--numstat", "-z")
    if not numstat:
        raise _Refused("invalid patch")
    for entry in numstat[:-1].split(b"\0"):
        fields = entry.split(b"\t", 2)
        path = os.fsdecode(fields[2]) if len(fields) == 3 else ""
        if not _safe_relative(path, patch=True) or not any(
            path == pattern or _owned_pattern_matches(path, pattern) for pattern in owned
        ):
            raise _Refused("patch path is outside lane ownership or protected")
        current = repo / path
        staged = snapshot / path
        if current.resolve() != current or staged.is_file() != current.is_file() or (
            staged.is_file() and not filecmp.cmp(staged, current, shallow=False)
        ):
            raise _Refused("lane worktree changed after snapshot")
    apply("--check", "--whitespace=nowarn")
    if cancelled():
        raise _Cancelled
    apply("--whitespace=nowarn")


_NO_MODEL = "OpenShell Pi OAuth lane needs a model: select one or set pi_model"


def _lane_model(spec: LaunchSpec) -> str | None:
    model = spec.selected_model
    return None if model in (None, "", "auto") else model


def _owner() -> str:
    return hashlib.sha256(f"{socket.gethostname()}:{os.getuid()}".encode()).hexdigest()[:16]


@dataclass
class _SandboxJob:
    gateway: _Gateway
    ttl: int
    labels: dict[str, str]
    name: str = field(default_factory=lambda: "pl-pi-" + uuid.uuid4().hex[:_SANDBOX_NAME_HEX])
    creating: bool = False
    created: bool = False
    planning: bool = False


def _transport(job: _SandboxJob, *, prepare, argv, receive, teardown, budget, cancelled,
               cli, stage_relay, relay, env, policy: Path | None = None, before_create=None, after_create=None):
    """Run a reserved job. The handler stages a plan or applies a lane patch."""
    gateway = job.gateway
    try:
        try:
            bundle = prepare()
            relay_dir = bundle.parent / job.name
            relay_dir.mkdir(mode=0o700)
            relay_archive = stage_relay(gateway.toolkit_sandbox, relay_dir)
            create_budget = budget(_CREATE_TIMEOUT)
            if before_create is not None:
                before_create()
            labels = [arg for key, value in job.labels.items() for arg in ("--label", f"{key}={value}")]
            job.creating = True
            provision = min(_PROVISION_TIMEOUT, max(1, int(create_budget))) if job.planning else _PROVISION_TIMEOUT
            retries = 0 if job.planning else _CREATE_RETRY_TIMEOUT
            create = cli(
                gateway, "create", "--detach", "--name", job.name, "--from", gateway.image,
                "--policy", str(policy or gateway.policy), "--no-auto-providers", "--approval-mode", "manual",
                *labels, "--timeout", str(provision),
                "--create-retry-timeout", str(retries),
                "--", "sleep", str(job.ttl), timeout=create_budget, cancelled=cancelled,
            )
        finally:
            slots = _profile_slots(gateway.profile)
            with slots.lock:
                slots.creating -= 1
        if create.returncode:
            raise _Refused("OpenShell sandbox create failed")
        job.created = True
        if after_create is not None:
            after_create()
        workdir = gateway.guest_workdir
        for source, destination in (
            (bundle, f"{workdir}/phase-loop-input.tar"), (relay_archive, f"{workdir}/phase-loop-relay.tar"),
        ):
            uploaded = cli(gateway, "upload", job.name, str(source), destination, "--no-git-ignore",
                           timeout=budget(_TRANSFER_TIMEOUT), cancelled=cancelled)
            if uploaded.returncode:
                raise _Refused("OpenShell sandbox upload failed")

        def check_cancel():
            if cancelled():
                raise _Cancelled

        check_cancel()
        command, ceiling = argv()
        relay(gateway, job.name, command, relay_dir, seconds=budget(ceiling),
              env=env(), command=_command, check_cancel=check_cancel)

        def download(file: str, max_bytes: int) -> bytes:
            if cancelled():
                raise _Cancelled
            try:
                downloaded = cli(gateway, "download", job.name, f"{workdir}/{file}", str(bundle.parent / file),
                                 timeout=budget(_TRANSFER_TIMEOUT), cancelled=cancelled)
            except subprocess.TimeoutExpired as error:
                raise _Refused("OpenShell download timed out") from error
            if downloaded.returncode:
                raise _Refused("OpenShell download failed")
            return _read_return(bundle.parent / file, max_bytes, single_link=job.planning)

        return receive(download, bundle.parent)
    finally:
        teardown()


def _attempt(gateway: _Gateway, spec: LaunchSpec, repo: Path, prepare: Callable[[], tuple[Path, str]],
             owner: str, seconds: int, deadline: float, cancelled: Callable[[], bool]) -> LaunchResult | _Admission:
    from .launcher import LaunchResult

    ttl = seconds + _EXEC_GRACE + 4 * _TRANSFER_TIMEOUT + _TTL_SLACK
    job = _SandboxJob(gateway, ttl, {_OWNER_LABEL: owner})
    base = ""

    def budget(ceiling):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("OpenShell Pi lane", seconds)
        return min(ceiling, remaining)

    def lane_input():
        nonlocal base
        bundle, base = prepare()
        assignment = spec.harness_lane_assignment.worktree_assignment
        if assignment is not None and assignment.base_sha is not None and assignment.base_sha != base:
            raise _Refused("OpenShell lane worktree base changed")
        return bundle

    def lane_before_create():
        job.labels["expires"] = str(int(time.time() + _CREATE_TIMEOUT + ttl))

    def lane_argv():
        model = _lane_model(spec) or gateway.pi_model
        if not model:  # run_lane only offers eligible profiles.
            raise _Refused(_NO_MODEL)
        workdir = gateway.guest_workdir
        return (["sh", "-eu", "-c", _RUN_PI, "phase-loop-pi", workdir, *gateway.pi_argv,
                 "--print", "--no-session", "--no-extensions", "--model", model,
                 "--thinking", spec.selected_effort or "off", f"@{workdir}/prompt.txt"], seconds)

    def lane_return(download, bundle_root):
        output = download("phase-loop-result.txt", _MAX_RESULT_BYTES)
        patch = download("phase-loop.patch", _MAX_PATCH_BYTES)
        _apply_patch(repo, bundle_root / "input" / "repo", base,
                     spec.harness_lane_assignment.owned_files, patch, cancelled)
        return LaunchResult(spec.command, 0, output.decode("utf-8", errors="replace"))

    def lane_teardown():
        if job.created:
            _delete(gateway, job.name)
        elif job.creating:
            try:
                found = _cli(gateway, "get", job.name, "-o", "json", timeout=_PROBE_TIMEOUT)
                if found.returncode == 0:
                    _delete(gateway, job.name)
            except (OSError, subprocess.TimeoutExpired):
                pass

    try:
        capacity = _available(gateway, owner, cancelled, deadline)
        if capacity is not _Admission.READY:
            return capacity
        return _transport(
            job, prepare=lane_input, argv=lane_argv, receive=lane_return, teardown=lane_teardown, budget=budget,
            cancelled=cancelled, cli=_cli, stage_relay=thin_pi_oauth.stage_relay, relay=thin_pi_oauth.run, env=_cli_env,
            before_create=lane_before_create,
        )
    except (_Cancelled, KeyboardInterrupt):
        return LaunchResult(spec.command, 130, "OpenShell lane cancelled", interrupted=True)
    except subprocess.TimeoutExpired:
        if job.creating and not job.created and time.monotonic() < deadline:
            return LaunchResult(spec.command, 1, "OpenShell sandbox create timed out")
        return LaunchResult(spec.command, 124, "OpenShell lane timed out", timed_out=True)
    except thin_pi_oauth.RelayFailure as error:
        return LaunchResult(spec.command, 1, str(error), failure_category=error.category,
                            retry_after_seconds=error.retry_after_seconds)
    except (_Refused, thin_pi_oauth.ToolkitRefused) as error:
        return LaunchResult(spec.command, 1, str(error))
    except (OSError, ValueError, subprocess.SubprocessError):
        return LaunchResult(spec.command, 1, "OpenShell Pi OAuth relay or patch refused")


def _lane_cancelled(spec: LaunchSpec, cancel_event) -> bool:
    repo = Path(spec.wrapped_cwd)
    return ((cancel_event is not None and cancel_event.is_set())
            or (spec.lane_parent_repo is not None and stop_requested(spec.lane_parent_repo))
            or stop_requested(repo))


def run_lane(spec: LaunchSpec, *, cancel_event, run_tmp_dir: Path | None) -> LaunchResult:
    """Run the opted-in OAuth route or return a refusal."""
    from .launcher import LaunchResult

    if not enabled_for(spec.executor, dry_run=False):
        return LaunchResult(spec.command, 1, "OpenShell Pi OAuth requires autonomous opt-in")
    if inherited_placement():
        return LaunchResult(spec.command, 1, _CONFLICT_TEXT)
    repo = Path(spec.wrapped_cwd).resolve()

    def cancelled() -> bool:
        return _lane_cancelled(spec, cancel_event)

    try:
        gateways = _configured_gateways()
    except (OSError, ValueError) as exc:
        return LaunchResult(spec.command, 1, f"OpenShell configuration refused: {exc}")
    # Pi refuses --provider without --model, and the relay always selects the OAuth provider.
    # Decide model eligibility before any sandbox is provisioned: without a lane model, only
    # profiles that configure pi_model can take the lane.
    if _lane_model(spec) is None:
        eligible = [gateway for gateway in gateways if gateway.pi_model]
        if not eligible:
            return LaunchResult(spec.command, 1, _NO_MODEL)
        gateways = eligible
    seconds = spec.launch_timeout_seconds or _DEFAULT_EXEC_TIMEOUT
    deadline = time.monotonic() + seconds
    owner = _owner()
    try:
        with tempfile.TemporaryDirectory(prefix="pl-os-", dir=run_tmp_dir, ignore_cleanup_errors=True) as temporary:
            scratch = Path(temporary)
            bundle = scratch / "input.tar"
            @cache
            def prepare() -> tuple[Path, str]:
                stage = scratch / "input"
                base = _snapshot(repo, stage, spec.prompt_bundle.render_context())
                with tarfile.open(bundle, "w") as archive:
                    archive.add(stage / "repo", arcname="repo")
                    archive.add(stage / "prompt.txt", arcname="prompt.txt")
                return bundle, base

            if gateways:
                version = _cli(gateways[0], "version", timeout=min(_PROBE_TIMEOUT, seconds), cancelled=cancelled)
                if version.returncode or version.stdout.strip() != b"openshell 0.1.12":
                    return LaunchResult(spec.command, 1, "OpenShell Pi OAuth requires CLI v0.1.12")
            waiting = False
            while gateways:
                busy = False
                for gateway in gateways:
                    if cancelled():
                        raise _Cancelled
                    result = _attempt(gateway, spec, repo, prepare, owner, seconds, deadline, cancelled)
                    if result is _Admission.BUSY:
                        busy = True
                    elif result is not _Admission.UNAVAILABLE:
                        return result
                remaining = deadline - time.monotonic()
                if remaining <= 0 and (busy or waiting):
                    return LaunchResult(spec.command, 1, "OpenShell OAuth route unavailable: timed out waiting for a slot")
                if not busy:
                    break
                waiting = True
                pause = min(_SLOT_RETRY_SECONDS, remaining)
                if cancel_event is None:
                    time.sleep(pause)
                else:
                    cancel_event.wait(pause)
    except (_Cancelled, KeyboardInterrupt):
        return LaunchResult(spec.command, 130, "OpenShell lane cancelled", interrupted=True)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # Snapshot failures occur before any sandbox is created.
        pass
    if cancelled():
        return LaunchResult(spec.command, 130, "OpenShell lane cancelled", interrupted=True)
    return LaunchResult(spec.command, 1, "OpenShell OAuth route unavailable")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plan_policy(target: OfflinePiPlanTarget) -> bytes:
    gateway = target.gateway
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", gateway.profile)
        or type(gateway.max_sandboxes) is not int or gateway.max_sandboxes < 1
        or not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", gateway.image)
        or gateway.oauth_route not in thin_pi_oauth.CREDENTIAL_ROUTES or gateway.pi_argv != ("pi",)
        or not gateway.guest_workdir.startswith("/") or not _safe_relative(gateway.guest_workdir[1:])
        or not re.fullmatch(r"/[A-Za-z0-9._/-]+", gateway.guest_workdir)
        or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", target.base_sha)
        or type(target.timeout_seconds) is not int or target.timeout_seconds <= _PLAN_CLEANUP_SECONDS
        or target.timeout_seconds > _DEFAULT_EXEC_TIMEOUT
    ):
        raise _Refused("offline Pi planning target has invalid profile, image, base or deadline")
    data = _read_return(gateway.policy, 64 * 1024)
    if _sha256(data) != target.policy_sha256:
        raise _Refused("offline Pi planning policy digest mismatch")
    document = yaml.safe_load(data)
    if not isinstance(document, dict) or document.get("network_policies") != {}:
        raise _Refused("offline Pi planning requires an empty network policy")
    filesystem = document.get("filesystem_policy")
    writable = filesystem.get("read_write") if isinstance(filesystem, dict) else None
    if not isinstance(writable, list) or not {gateway.guest_workdir, "/tmp"}.issubset(writable):
        raise _Refused("offline Pi planning policy is missing required write roots")
    return data


def _caller_pi_version(gateway: _Gateway) -> str:
    package = json.loads(_read_return(gateway.pi_package_root / "package.json", 64 * 1024))
    version = package.get("version") if isinstance(package, dict) and package.get("name") == _PI_PACKAGE else None
    if not isinstance(version, str) or not _PI_VERSION.fullmatch(version):
        raise _Refused("caller Pi package version is unknown")
    return version


def _plan_return(data: bytes, expected: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        member = archive.next()
        if (member is None or member.name != expected or member.type != tarfile.REGTYPE
                or member.size < 1 or member.size > _MAX_PLAN_BYTES or member.pax_headers
                or member.offset != 0 or member.offset_data != tarfile.BLOCKSIZE):
            raise _Refused("sandbox returned an unexpected plan file")
        # Reject any second member, extension record or concatenated archive.
        padding = data[member.offset_data + member.size:]
        if len(data) - archive.offset < 2 * tarfile.BLOCKSIZE or any(padding):
            raise _Refused("sandbox returned unexpected data alongside the plan")
        return data[member.offset_data:member.offset_data + member.size]


@dataclass(frozen=True)
class _PlanInput:
    path: str
    mode: str
    object_id: str
    size: int


class PiPlanRun:
    """One explicitly scripted attempt, owned by the standalone runner."""

    def __init__(self, target: OfflinePiPlanTarget, repo: Path, roadmap: Path, alias: str, cancel_event):
        from .prompts import _expected_plan_artifact_path
        from .roadmap_lint import parse_roadmap_banner_status

        self.target, self.repo, self.alias = target, repo, alias
        self.roadmap = select_roadmap(repo, roadmap)
        if parse_roadmap_banner_status(self.roadmap.read_text(encoding="utf-8"), str(self.roadmap)) != "active":
            raise _Refused("offline Pi planning requires an explicitly selected active roadmap")
        self.cancel_event = cancel_event
        self.policy = _plan_policy(target)
        self.deadline = time.monotonic() + target.timeout_seconds
        self.work_deadline = self.deadline - _PLAN_CLEANUP_SECONDS
        self.path = _expected_plan_artifact_path(self.roadmap, alias)
        self.destination = repo / self.path
        self.committed = False
        self.publication: Publication | None = None
        self.evidence: dict[str, object] = {
            "route": "offline_pi_plan", "verdict": "refused", "attempt_id": uuid.uuid4().hex,
        }
        self.staged: Path | None = None
        self.published: os.stat_result | None = None
        self.repo_identity = repo.stat()

    def cancelled(self) -> bool:
        return (self.cancel_event is not None and self.cancel_event.is_set()) or stop_requested(self.repo)

    def _budget(self, ceiling, *, cleanup_reserved=False):
        if self.cancelled():
            raise _Cancelled
        deadline = self.work_deadline if cleanup_reserved else self.deadline
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("offline Pi planning", self.target.timeout_seconds)
        return min(ceiling, remaining)

    def check(self):
        self._budget(self.target.timeout_seconds)

    def _git(self, repo, *args):
        command = host_git(repo, *args, offline=True, capture_output=True, timeout=self._budget(10))
        self.check()
        if command.returncode:
            raise _Refused(f"offline Pi planning Git {args[0]} failed")
        return command.stdout

    def check_destination(self):
        marker = intent_path(self.repo, self.roadmap)
        if os.path.lexists(marker):
            raise _Refused(f"Existing offline Pi publication at {marker}. Inspect the plan and ledger first.")
        manifest_plan, conflict = manifest_plan_artifact(self.repo, self.alias, self.roadmap)
        if manifest_plan is not None or conflict is not None:
            raise _Refused("offline Pi planning found a manifest plan or conflict")
        if (not _PLAN_PATH.fullmatch(self.path) or self.destination.resolve() != self.destination
                or os.path.lexists(self.destination)
                or find_plan_artifact(self.repo, self.alias, roadmap=self.roadmap) is not None):
            raise _Refused("offline Pi planning destination already exists or is unsafe")

    def check_inputs(self) -> list[_PlanInput]:
        self.check_destination()
        root = self._git(self.repo, "rev-parse", "--show-toplevel").rstrip(b"\n")
        base = self._git(self.repo, "rev-parse", "HEAD").strip().decode("ascii")
        if (os.fsdecode(root) != str(self.repo) or base != self.target.base_sha
                or not os.path.samestat(self.repo_identity, self.repo.stat())):
            raise _Refused("offline Pi planning worktree or pinned base changed")
        if self._git(self.repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
            raise _Refused("offline Pi planning requires a clean tracked worktree")
        if self.roadmap.resolve() != self.roadmap or select_roadmap(self.repo, self.roadmap) != self.roadmap:
            raise _Refused("offline Pi planning roadmap identity changed")
        entries = []
        size = 0
        for item in self._git(self.repo, "ls-tree", "-rlz", base).split(b"\0"):
            if not item:
                continue
            metadata, raw = item.split(b"\t", 1)
            mode, kind, oid, length = metadata.decode("ascii").split()
            path = os.fsdecode(raw)
            if (kind != "blob" or mode not in {"100644", "100755"} or not _safe_relative(path, patch=True)
                    or path == ".phase-loop" or path.startswith((".phase-loop/", ".codex/phase-loop/"))):
                raise _Refused("offline Pi planning found an unsupported tracked input")
            length_bytes = int(length)
            size += length_bytes
            if size > _PLAN_UPLOAD_BYTES or len(entries) >= 4096:
                raise _Refused("offline Pi planning snapshot exceeds the precomputed upload limit")
            entries.append(_PlanInput(path, mode, oid, length_bytes))
        paths = {entry.path for entry in entries}
        if (paths != set(self.target.approved_inputs) or self.roadmap.relative_to(self.repo).as_posix() not in paths):
            raise _Refused("offline Pi planning requires approval for the complete pinned tracked tree")
        return entries

    def check_spec(self, spec: LaunchSpec) -> None:
        if (spec.executor != "pi" or spec.prompt_bundle.product_action != "plan"
                or spec.harness_lane_assignment is not None or Path(spec.wrapped_cwd).resolve() != self.repo):
            raise _Refused("offline Pi planning launch changed after dispatch resolution")

    def preflight(self, spec: LaunchSpec) -> AuthPreflightResult:
        from .launcher import AuthPreflightResult

        try:
            self.check()
            result = self.target.preflight(spec, check_cancel=self.check)
            self.check()
            if isinstance(result, AuthPreflightResult):
                return result
        except (_Cancelled, subprocess.TimeoutExpired):
            pass
        return AuthPreflightResult(ok=False, metadata={"scripted": True},
                                   blocker_class="offline_pi_plan_preflight",
                                   blocker_summary="Offline Pi planning preflight failed, expired or was cancelled.")

    def _blob(self, entry: _PlanInput) -> bytes:
        self.check()
        source = self.repo / entry.path
        if source.resolve() != source:
            raise _Refused("offline Pi planning tracked input changed")
        data = _read_return(source, entry.size)
        hasher = hashlib.sha256 if len(entry.object_id) == 64 else hashlib.sha1
        if (len(data) != entry.size or hasher(f"blob {entry.size}\0".encode() + data).hexdigest() != entry.object_id
                or bool(source.stat().st_mode & stat.S_IXUSR) != (entry.mode == "100755")):
            raise _Refused("offline Pi planning tracked input differs from its pinned blob")
        self.check()
        return data

    def _stage(self, scratch: Path, spec: LaunchSpec) -> tuple[Path, Path]:
        files: dict[str, str] = {}

        def write(relative: str, content: bytes, executable: bool = False):
            self.check()
            if not _safe_relative(relative) or relative in files:
                raise _Refused("offline Pi planning input path conflicts")
            path = scratch / "input" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(content)
            path.chmod(0o755 if executable else 0o644)
            files[relative] = _sha256(content)

        # Pi's normal context describes its repo-local package. Materialize the
        # approved pack beside the guest prompt at the paths named there.
        packs = {f"phase-loop-pi/skills/{skill}/": skill for skill in spec.prompt_bundle.expected_skill_pack}
        for entry in self.check_inputs():
            data = self._blob(entry)
            write(f"repo/{entry.path}", data, entry.mode == "100755")
            for prefix, skill in packs.items():
                if entry.path.startswith(prefix):
                    write(f"skills/{skill}/{entry.path[len(prefix):]}", data)
        for relative, content in spec.prompt_bundle.skill_reference_files:
            if not relative.startswith("skills/") or files.get(relative) != _sha256(content):
                raise _Refused("offline Pi planning cannot bind a prompt skill reference to tracked bytes")
        instructions = []
        for skill in packs.values():
            path = f"skills/{skill}/SKILL.md"
            if path not in files:
                raise _Refused("offline Pi planning skill material is missing")
            skill_text = (scratch / "input" / path).read_text(encoding="utf-8")
            for reference in re.findall(r"(?<![\w/])(?:\./)?(references/[\w./-]+)", skill_text):
                destination = f"skills/{skill}/{reference}"
                if destination not in files and not any(
                    source.startswith(destination.rstrip("/") + "/") for source in files
                ):
                    raise _Refused("offline Pi planning skill reference is missing")
            instructions.append(f"- `../{path}`")
        roadmap_rel = self.roadmap.relative_to(self.repo).as_posix()
        prompt = (
            f"Plan phase {self.alias} of `{roadmap_rel}` and write only `{self.path}`.\n"
            "Read the tracked skills beside the prompt at these paths relative to the repo:\n"
            + "\n".join(instructions)
            + "\nDev0 runs validate_plan_doc.py, validate-plan-hints and artifact discovery on the returned plan. "
            "Do not run local validators, use ambient tools or update runner state. "
            "Emit only one PhaseLoopCloseout JSON object with terminal_status planned and verification_status "
            f"not_run on success, dirty_paths [\"{self.path}\"], and no produced gates or next action.\n\n"
            + spec.prompt_bundle.body.replace(f"{self.repo}/", "")
        )
        write("prompt.txt", prompt.encode("utf-8"))
        manifest = json.dumps({"base_sha": self.target.base_sha, "roadmap": roadmap_rel, "files": files},
                              sort_keys=True, separators=(",", ":")).encode()
        write("phase-loop-input-manifest.json", manifest)
        self.evidence["input_sha256"] = _sha256(manifest)
        total = 2 * tarfile.BLOCKSIZE
        stage = scratch / "input"
        for path in files:
            size = (stage / path).stat().st_size
            total += tarfile.BLOCKSIZE * (1 + math.ceil(size / tarfile.BLOCKSIZE))
        self._bound_upload(math.ceil(total / tarfile.RECORDSIZE) * tarfile.RECORDSIZE)
        bundle = scratch / "input.tar"
        with tarfile.open(bundle, "w", format=tarfile.USTAR_FORMAT) as archive:
            for path in sorted(files):
                self.check()
                archive.add(stage / path, arcname=path, recursive=False)
        self._bound_upload(bundle.stat().st_size)
        return bundle, stage / "repo"

    def _bound_upload(self, size: int) -> None:
        transfer = math.ceil(size / _PLAN_UPLOAD_BYTES_PER_SECOND) + 2
        if size > _PLAN_UPLOAD_BYTES or transfer >= self._budget(_TRANSFER_TIMEOUT, cleanup_reserved=True):
            raise _Refused("offline Pi planning snapshot cannot fit the upload and cleanup budget")

    def _save_recovery(self, path: Path, job: _SandboxJob, state: str) -> None:
        record = {
            "sandbox": job.name, "profile": job.gateway.profile, "labels": job.labels,
            "input_sha256": self.evidence["input_sha256"], "state": state,
        }
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pi-plan-recovery-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(json.dumps(record, sort_keys=True).encode() + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temporary, path)
                directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                temporary.unlink(missing_ok=True)

    def _teardown(self, path: Path, job: _SandboxJob) -> None:
        if not job.creating:
            return
        target = self.target
        # An overrun must not consume the bounded budget for verified deletion.
        end = time.monotonic() + _PLAN_CLEANUP_SECONDS

        def budget():
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("offline Pi planning cleanup", _PLAN_CLEANUP_SECONDS)
            return remaining

        state = "relay_unverified"
        try:
            if not target.relay_stopped():
                raise _Refused("offline Pi planning relay exit is unverified")
            state = "ownership_unverified" if job.created else "create_unknown"
            lookup = target.cli(job.gateway, "get", job.name, "-o", "json", timeout=budget())
            if lookup.returncode:
                raise _Refused("offline Pi planning cannot verify sandbox ownership")
            observed = json.loads(lookup.stdout)
            labels = observed.get("labels") if isinstance(observed, dict) else None
            if (not isinstance(labels, dict) or observed.get("name") != job.name
                    or observed.get("workspace") != _WORKSPACE
                    or any(labels.get(key) != value for key, value in job.labels.items())):
                state = "ownership_unverified"
                raise _Refused("offline Pi planning cannot verify sandbox ownership")
            state = "delete_unverified"
            self._save_recovery(path, job, "delete_pending")
            reply = target.cli(job.gateway, "delete", job.name, timeout=budget())
            if reply.returncode:
                raise _Refused("offline Pi planning sandbox deletion failed")
            for item in _inventory(job.gateway, end, None, target.cli):
                if not isinstance(item.get("name"), str) or item["name"] == job.name:
                    raise _Refused("offline Pi planning could not verify sandbox deletion")
            budget()
            state = "deleted"
        finally:
            self._save_recovery(path, job, state)
        self.evidence["cleanup_confirmed"] = True

    def _trusted_validation(self, staged_repo: Path, plan: Path) -> None:
        self.check()
        self._git(staged_repo, "init", "-q", "--template=")
        self._git(staged_repo, "add", "-f", "-A", "--", ".", f":(exclude){self.path}")
        validator = Path(__file__).parent / "skills_bundle/claude-plan-phase/scripts/validate_plan_doc.py"
        # Pin the already loaded runtime's package root even when iterating
        # against source. The validator's repo-context imports cannot select
        # a phase_loop_runtime from the checked-out input tree.
        script = (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "import phase_loop_runtime; path = sys.argv.pop(1); "
            "runpy.run_path(path, run_name='__main__')"
        )
        hints_script = (
            "import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from phase_loop_runtime.planner_validation import cli_main; "
            "raise SystemExit(cli_main(sys.argv[1], as_json=True))"
        )
        package_parent = str(Path(__file__).resolve().parents[1])
        env = host_git_env(offline=True)
        env["PATH"] = str(Path(trusted_host_executable("git")).parent)
        for tool, args in (
            ("validate_plan_doc.py", [script, package_parent, str(validator)]),
            ("validate-plan-hints", [hints_script, package_parent]),
        ):
            result = _run_child([sys.executable, "-IB", "-c", *args, str(plan)],
                                timeout=self._budget(15), cancelled=self.cancelled, env=env, cwd=staged_repo)
            self.check()
            if result.returncode:
                raise _Refused(f"offline Pi planning failed caller validation: {tool}")
        roadmap = staged_repo / self.roadmap.relative_to(self.repo)
        if (plan_artifact_diagnostic(staged_repo, plan, roadmap, self.alias) is not None
                or find_plan_artifact(staged_repo, self.alias, roadmap=roadmap) != plan):
            raise _Refused("offline Pi planning staged artifact was not discoverable")
        self.check()

    def launch(self, spec: LaunchSpec, *, artifacts: dict[str, Path], dry_run=False, **_kwargs) -> LaunchResult:
        from .launcher import _result_with_spec

        return _result_with_spec(self._launch(spec, artifacts, dry_run), spec)

    def _launch(self, spec: LaunchSpec, artifacts: dict[str, Path], dry_run: bool) -> LaunchResult:
        from .launcher import LaunchResult

        if dry_run:
            return LaunchResult(spec.command, None, dry_run=True, executor="pi")
        target = self.target
        gateway = target.gateway
        try:
            self.check()
            self.check_spec(spec)
            model = _lane_model(spec) or gateway.pi_model
            if not model or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", model):
                raise _Refused("offline Pi planning requires a resolved Pi model")
            caller_version = _caller_pi_version(gateway)
            self.evidence.update(caller_pi_version=caller_version, guest_pi_version=None, profile=gateway.profile,
                                 base_sha=target.base_sha, policy_sha256=target.policy_sha256,
                                 image=gateway.image, oauth_route=gateway.oauth_route, cleanup_confirmed=False,
                                 model=model, effort=spec.selected_effort)
            scratch = Path(tempfile.mkdtemp(prefix="pl-pi-plan-", dir=artifacts["tmp"]))
            bundle, stage = self._stage(scratch, spec)
            policy_path = scratch / "policy.yaml"
            policy_path.write_bytes(self.policy)
            recovery = artifacts["root"] / "pi-plan-recovery.json"
            owner = _owner()
            job = _SandboxJob(gateway, target.timeout_seconds + _PLAN_CLEANUP_SECONDS + _TTL_SLACK,
                              {_OWNER_LABEL: owner, _PLAN_LABEL: uuid.uuid4().hex}, planning=True)

            def budget(ceiling):
                return self._budget(ceiling, cleanup_reserved=True)

            def before_create():
                self._bound_upload(bundle.stat().st_size)
                job.labels["expires"] = str(math.ceil(time.time() + job.ttl))
                self.evidence["sandbox"] = job.name
                self.evidence["run_label"] = job.labels[_PLAN_LABEL]
                self._save_recovery(recovery, job, "create_pending")

            def argv():
                workdir = gateway.guest_workdir
                return (["sh", "-eu", "-c", _RUN_PLAN, "phase-loop-plan", workdir, self.path, caller_version,
                         "pi", "--print", "--no-session", "--no-extensions", "--model", model,
                         "--thinking", spec.selected_effort or "off", f"@{workdir}/prompt.txt"],
                        spec.launch_timeout_seconds or target.timeout_seconds)

            def receive(download, _bundle_root):
                self.check()
                version = download("phase-loop-pi-version.txt", 256).decode("ascii").strip()
                if _PI_VERSION.fullmatch(version):
                    self.evidence["guest_pi_version"] = version
                if self.evidence["guest_pi_version"] != caller_version:
                    raise _Refused("offline Pi planning guest Pi version is unknown or differs from the caller")
                output = download("phase-loop-result.txt", 16 * 1024)
                plan = _plan_return(download("phase-loop-plan.tar", _MAX_PLAN_BYTES + tarfile.RECORDSIZE), self.path)
                self.check()
                return output, plan

            version = target.cli(gateway, "version", timeout=budget(_PROBE_TIMEOUT), cancelled=self.cancelled)
            if version.returncode or version.stdout.strip() != b"openshell 0.1.12":
                raise _Refused("offline Pi planning requires OpenShell CLI v0.1.12")
            while True:
                capacity = _available(gateway, owner, self.cancelled, self.work_deadline,
                                      cli=target.cli, planning=True)
                if capacity is _Admission.READY:
                    break
                if capacity is _Admission.UNAVAILABLE:
                    raise _Refused("offline Pi planning inventory is unavailable")
                pause = budget(0.1)
                if self.cancel_event is None:
                    time.sleep(pause)
                else:
                    self.cancel_event.wait(pause)
            output, content = _transport(
                job, prepare=lambda: bundle, argv=argv, receive=receive,
                teardown=lambda: self._teardown(recovery, job), budget=budget, cancelled=self.cancelled,
                cli=target.cli, stage_relay=target.stage_relay, relay=target.relay, env=lambda: {},
                policy=policy_path, before_create=before_create,
                after_create=lambda: self._save_recovery(recovery, job, "created"),
            )
            self.check()
            closeout = json.loads(output)
            if closeout != {
                "terminal_status": "planned", "verification_status": "not_run", "dirty_paths": [self.path],
                "produced_if_gates": [], "next_action": None, "blocker_class": None, "blocker_summary": None,
                "human_required": False, "required_human_inputs": [],
            } or closeout.get("human_required") is not False:
                raise _Refused("offline Pi planning rejected the guest closeout")
            staged_plan = stage / self.path
            staged_plan.parent.mkdir(parents=True, exist_ok=True)
            staged_plan.write_bytes(content)
            self._trusted_validation(stage, staged_plan)
            self.staged = staged_plan
            self.evidence.update(plan_sha256=_sha256(content), caller_validation={
                "validate_plan_doc": "passed", "validate_plan_hints": "passed", "discovery": "passed",
            })
            return LaunchResult(spec.command, 0, json.dumps(closeout), executor="pi")
        except (Exception, KeyboardInterrupt) as error:
            return self.failure(LaunchResult(spec.command, 0, executor="pi"), error)

    def failure(self, result: LaunchResult, error: BaseException) -> LaunchResult:
        interrupted = isinstance(error, (_Cancelled, KeyboardInterrupt))
        timed_out = isinstance(error, subprocess.TimeoutExpired)
        summary = ("offline Pi planning cancelled" if interrupted else "offline Pi planning timed out" if timed_out
                   else str(error) if isinstance(error, _Refused) else "offline Pi planning operation refused")
        return replace(result, returncode=130 if interrupted else 124 if timed_out else 1, output=summary,
                       interrupted=interrupted, timed_out=timed_out)

    def finish(self, result: LaunchResult, spec: LaunchSpec, *, parse_closeout):
        if result.failed or result.dry_run:
            return result, None
        try:
            self.check()
            closeout = parse_closeout(result, spec)
            self.check()
            if (closeout.get("automation_status") != "planned" or closeout.get("automation_parse_error")
                    or not closeout.get("native_closeout_payload")):
                raise _Refused("offline Pi planning closeout validation failed")
            published = self._publish(result)
            return published, None if published.failed else closeout
        except (_Cancelled, KeyboardInterrupt, _Refused, subprocess.TimeoutExpired) as error:
            return self.failure(result, error), None

    def _publish(self, result: LaunchResult) -> LaunchResult:
        try:
            self.check()
            if self.staged is None or not self.evidence.get("cleanup_confirmed"):
                raise _Refused("offline Pi planning has no validated result with confirmed cleanup")
            for entry in self.check_inputs():
                self._blob(entry)
            self.check_destination()
            content = _read_return(self.staged, _MAX_PLAN_BYTES)
            if _sha256(content) != self.evidence["plan_sha256"]:
                raise _Refused("offline Pi planning staged result changed")
            parent = self.destination.parent
            parent.mkdir(exist_ok=True)
            dirfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                try:
                    self._publish_file(dirfd, content)
                finally:
                    os.close(dirfd)
            except BaseException as primary:
                try:
                    self.rollback_publication()
                except BaseException as cleanup:
                    primary.add_note(f"Pi publication cleanup failed ({type(cleanup).__name__})")
                raise
            return result
        except (_Cancelled, KeyboardInterrupt, ValueError, OSError, subprocess.SubprocessError) as error:
            return self.failure(result, error)

    def _publish_file(self, dirfd: int, content: bytes) -> None:
        destination = self.destination.name
        temporary = ".pi-plan-" + uuid.uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dirfd)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                identity = os.fstat(stream.fileno())
                self.check()
                self.publication = Publication.begin(
                    self.repo, self.roadmap, self.alias, self.path, identity, self.evidence,
                )
                # Track the staged inode before link so rollback can also
                # settle an interrupted link without deleting a competing file.
                self.published = identity
                self.check()
                os.link(temporary, destination, src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
                self.check()
                if (find_plan_artifact(self.repo, self.alias, roadmap=self.roadmap) != self.destination
                        or not os.path.samestat(identity, self.destination.lstat())
                        or _sha256(_read_return(self.destination, _MAX_PLAN_BYTES)) != self.evidence["plan_sha256"]):
                    raise _Refused("offline Pi planning published artifact was not rediscovered")
                os.fsync(dirfd)
                # This last check ends the cancellable publication window.
                self.check()
        finally:
            os.unlink(temporary, dir_fd=dirfd)

    def rollback_publication(self) -> None:
        if self.published is not None:
            try:
                current = self.destination.lstat()
            except FileNotFoundError:
                current = None
            if current is not None and os.path.samestat(self.published, current):
                self.destination.unlink()
            self.published = None
        self.retire_publication()

    def retire_publication(self) -> None:
        if self.publication is not None:
            self.publication.retire()
            self.publication = None
