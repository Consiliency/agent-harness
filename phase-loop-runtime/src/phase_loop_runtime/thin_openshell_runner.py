"""Opt-in stock OpenShell transport for autonomous writable Pi lanes."""
from __future__ import annotations

import filecmp
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum, auto
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

import yaml

from .discovery import _owned_pattern_matches
from .governed_review import active_run_mode
from .observability import stop_requested
from .review_stage import host_git, host_git_env, trusted_host_executable
from .run_scratch import active_run_tmp_dir, apply_run_tmp_env
from .sandbox_policy import CHILD_SCRATCH_RELOCATE, candidate_roots, child_scratch_env
from . import thin_pi_oauth

if TYPE_CHECKING:
    from .launcher import LaunchResult, LaunchSpec


CONFIG_ENV = "PHASE_LOOP_THIN_OPENSHELL_CONFIG"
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
    if cancelled is not None and cancelled():
        raise _Cancelled
    argv = ["openshell", "--version"] if args == ("version",) else _command(gateway, "sandbox", *args)
    deadline = time.monotonic() + timeout
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True,
                          env=_cli_env()) as process:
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


def _available(gateway: _Gateway, owner: str, cancelled: Callable[[], bool], deadline: float) -> _Admission:
    """Reserve a slot until create settles, without holding the lock through create."""
    slots = _profile_slots(gateway.profile)
    if not slots.lock.acquire(blocking=False):
        return _Admission.BUSY
    try:
        remaining_slots = gateway.max_sandboxes - slots.creating
        if remaining_slots <= 0:
            return _Admission.BUSY
        try:
            status = _has_room(gateway, owner, cancelled, remaining_slots, deadline)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return _Admission.UNAVAILABLE
        if status is _Admission.READY:
            slots.creating += 1
        return status
    finally:
        slots.lock.release()


def _has_room(gateway: _Gateway, owner: str, cancelled: Callable[[], bool], limit: int,
              deadline: float) -> _Admission:
    deadline = min(deadline, time.monotonic() + _PROBE_TIMEOUT)
    token = ""
    seen = set()
    live = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _Admission.UNAVAILABLE
        args = ["list", "--all-workspaces", "-o", "json"]
        if token:
            args += ["--page-token", token]
        response = _cli(gateway, *args, timeout=remaining, cancelled=cancelled)
        if response.returncode:
            return _Admission.UNAVAILABLE
        page = json.loads(response.stdout)
        if not isinstance(page, dict) or not isinstance(page.get("sandboxes"), list):
            return _Admission.UNAVAILABLE
        for item in page["sandboxes"]:
            if not isinstance(item, dict) or not isinstance(item.get("phase"), str):
                return _Admission.UNAVAILABLE
            labels = item.get("labels")
            name = item.get("name")
            if (isinstance(labels, dict) and labels.get(_OWNER_LABEL) == owner
                    and item.get("workspace") == _WORKSPACE
                    and isinstance(name, str) and _SANDBOX_NAME.fullmatch(name)
                    and str(labels.get("expires", "")).isdigit()
                    and len(str(labels["expires"])) <= 12
                    and int(labels["expires"]) <= time.time()):
                if _delete(gateway, name):
                    continue
            if item["phase"].lower() not in {"completed", "stopped", "error"}:
                live += 1
        token = page.get("next_page_token", "")
        if token == "":
            return _Admission.READY if live < limit else _Admission.BUSY
        if not isinstance(token, str) or token in seen:
            return _Admission.UNAVAILABLE
        seen.add(token)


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
    return os.open(path, flags | os.O_NOFOLLOW)


def _read_return(path: Path, max_bytes: int) -> bytes:
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise _Refused("sandbox returned a non-regular file")
    with open(path, "rb", opener=_no_follow_open) as stream:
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


def _attempt(gateway: _Gateway, spec: LaunchSpec, repo: Path, prepare: Callable[[], tuple[Path, str]],
             owner: str, seconds: int, deadline: float, cancelled: Callable[[], bool]) -> LaunchResult | _Admission:
    from .launcher import LaunchResult

    name = "pl-pi-" + uuid.uuid4().hex[:_SANDBOX_NAME_HEX]
    ttl = seconds + _EXEC_GRACE + 4 * _TRANSFER_TIMEOUT + _TTL_SLACK
    created = False
    creating = False

    def budget(ceiling):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("OpenShell Pi lane", seconds)
        return min(ceiling, remaining)

    try:
        slots = _profile_slots(gateway.profile)
        capacity = _available(gateway, owner, cancelled, deadline)
        if capacity is not _Admission.READY:
            return capacity
        try:
            bundle, base = prepare()
            assignment = spec.harness_lane_assignment.worktree_assignment
            if assignment is not None and assignment.base_sha is not None and assignment.base_sha != base:
                return LaunchResult(spec.command, 1, "OpenShell lane worktree base changed")
            relay_dir = bundle.parent / name
            relay_dir.mkdir(mode=0o700)
            relay_archive = thin_pi_oauth.stage_relay(gateway.toolkit_sandbox, relay_dir)
            expires = int(time.time() + _CREATE_TIMEOUT + ttl)
            creating = True
            create = _cli(
                gateway, "create", "--detach", "--name", name, "--from", gateway.image,
                "--policy", str(gateway.policy), "--no-auto-providers", "--approval-mode", "manual",
                "--label", f"{_OWNER_LABEL}={owner}", "--label", f"expires={expires}",
                "--timeout", str(_PROVISION_TIMEOUT), "--create-retry-timeout", str(_CREATE_RETRY_TIMEOUT),
                "--", "sleep", str(ttl), timeout=budget(_CREATE_TIMEOUT), cancelled=cancelled,
            )
        finally:
            with slots.lock:
                slots.creating -= 1
        if create.returncode:
            return LaunchResult(spec.command, 1, "OpenShell sandbox create failed")
        created = True
        workdir = gateway.guest_workdir
        for source, destination in (
            (bundle, f"{workdir}/phase-loop-input.tar"), (relay_archive, f"{workdir}/phase-loop-relay.tar"),
        ):
            uploaded = _cli(gateway, "upload", name, str(source), destination, "--no-git-ignore",
                            timeout=budget(_TRANSFER_TIMEOUT), cancelled=cancelled)
            if uploaded.returncode:
                return LaunchResult(spec.command, 1, "OpenShell sandbox upload failed")
        if cancelled():
            raise _Cancelled
        model = _lane_model(spec) or gateway.pi_model
        if not model:  # run_lane only offers eligible profiles; keep the guard fail-closed.
            return LaunchResult(spec.command, 1, _NO_MODEL)
        model_args = ["--model", model]

        def check_cancel():
            if cancelled():
                raise _Cancelled

        argv = ["sh", "-eu", "-c", _RUN_PI, "phase-loop-pi", workdir, *gateway.pi_argv,
                "--print", "--no-session", "--no-extensions", *model_args,
                "--thinking", spec.selected_effort or "off", f"@{workdir}/prompt.txt"]
        thin_pi_oauth.run(gateway, name, argv, relay_dir, seconds=budget(seconds),
                          env=_cli_env(), command=_command, check_cancel=check_cancel)
        for file in ("phase-loop-result.txt", "phase-loop.patch"):
            try:
                downloaded = _cli(gateway, "download", name, f"{workdir}/{file}", str(bundle.parent / file),
                                  timeout=budget(_TRANSFER_TIMEOUT), cancelled=cancelled)
            except subprocess.TimeoutExpired:
                return LaunchResult(spec.command, 1, "OpenShell download timed out")
            if downloaded.returncode:
                raise _Refused("OpenShell download failed")
        output = _read_return(bundle.parent / "phase-loop-result.txt", _MAX_RESULT_BYTES)
        patch = _read_return(bundle.parent / "phase-loop.patch", _MAX_PATCH_BYTES)
        _apply_patch(repo, bundle.parent / "input" / "repo", base,
                     spec.harness_lane_assignment.owned_files, patch, cancelled)
        return LaunchResult(spec.command, 0, output.decode("utf-8", errors="replace"))
    except (_Cancelled, KeyboardInterrupt):
        return LaunchResult(spec.command, 130, "OpenShell lane cancelled", interrupted=True)
    except subprocess.TimeoutExpired:
        if creating and not created and time.monotonic() < deadline:
            return LaunchResult(spec.command, 1, "OpenShell sandbox create timed out")
        return LaunchResult(spec.command, 124, "OpenShell lane timed out", timed_out=True)
    except thin_pi_oauth.RelayFailure as error:
        return LaunchResult(spec.command, 1, str(error), failure_category=error.category,
                            retry_after_seconds=error.retry_after_seconds)
    except (_Refused, thin_pi_oauth.ToolkitRefused) as error:
        return LaunchResult(spec.command, 1, str(error))
    except (OSError, ValueError, subprocess.SubprocessError):
        return LaunchResult(spec.command, 1, "OpenShell Pi OAuth relay or patch refused")
    finally:
        if created:
            _delete(gateway, name)
        elif creating:
            try:
                found = _cli(gateway, "get", name, "-o", "json", timeout=_PROBE_TIMEOUT)
                if found.returncode == 0:
                    _delete(gateway, name)
            except (OSError, subprocess.TimeoutExpired):
                pass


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
    owner = hashlib.sha256(f"{socket.gethostname()}:{os.getuid()}".encode()).hexdigest()[:16]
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
