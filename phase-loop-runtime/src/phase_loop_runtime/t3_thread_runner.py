"""Opt-in supervised Codex execution in a target-host T3 worktree."""

from __future__ import annotations

import http.client
import json
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .governed_review import active_run_mode
from .openshell_artifacts import Refused as ProcessRefused
from .review_stage import host_git, trusted_host_executable
from .t3_lane_bundle import BASE_UNAVAILABLE_EXIT, BaseUnavailable, bundle_base
from .t3_mcp import T3Client, T3Refused, read_bearer
from .thin_openshell_runner import (
    _apply_patch,
    _Cancelled,
    _git,
    _lane_cancelled,
    _MAX_PATCH_BYTES,
    _snapshot,
)

CONFIG_ENV = "PHASE_LOOP_T3_CODEX_CONFIG"
_MODE = "auto-accept-edits"
_TERMINAL = {"completed", "failed", "cancelled", "interrupted", "rolled_back"}
_TITLE = "Phase Loop lane "
_SLOT_LOCK = threading.Lock()
_PREPARING: dict[str, int] = {}
_ERRORS = (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, subprocess.SubprocessError)
_MAX_REPLY_BYTES = 128 * 1024
_REPLY_CHARS = 20_000


class _Deadline(TimeoutError):
    """The lane deadline, distinct from a call's own timeout."""


@dataclass(frozen=True)
class Host:
    origin: str
    project_id: str
    instance_id: str
    model: str
    bearer_file: Path
    ssh_target: str
    ssh_identity: Path
    ssh_known_hosts: Path
    max_lanes: int
    ssh_port: int = 22


def enabled_for(spec, *, dry_run: bool) -> bool:
    assignment = getattr(spec, "harness_lane_assignment", None)
    return (
        os.name == "posix" and not dry_run and bool(os.environ.get(CONFIG_ENV))
        and active_run_mode() == "autonomous"
        and spec.executor == "codex" and (spec.prompt_bundle.product_action or "execute") == "execute"
        and assignment is not None and assignment.work_unit_kind == "lane_execute"
    )


def _hosts() -> list[Host]:
    config = Path(os.environ[CONFIG_ENV]).expanduser().resolve()
    entries = json.loads(config.read_bytes())
    if not isinstance(entries, list) or not entries:
        raise T3Refused("expected a nonempty list of T3 lane hosts")
    hosts = []
    for entry in entries:
        cap = entry.get("max_lanes", 1)
        if entry.get("supervised") is not True or type(cap) is not int or not 1 <= cap <= 100:
            raise T3Refused("invalid T3 supervision or max_lanes setting")
        target = entry["ssh_target"]
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9_.-]*", target):
            raise T3Refused("invalid T3 lane SSH target")
        port = entry.get("ssh_port", 22)
        if type(port) is not int or not 1 <= port <= 65535:
            raise T3Refused("invalid T3 lane SSH port")
        hosts.append(Host(entry["origin"], entry["project_id"], entry["instance_id"], entry["model"],
                          config.parent / entry["bearer_file"], target, config.parent / entry["ssh_identity"],
                          config.parent / entry["ssh_known_hosts"], cap, port))
    return hosts


def _ssh(host: Host, timeout: float, *args: str, limit: int = 16 * 1024,
         payload: bytes | None = None) -> bytes:
    flags = [
        "BatchMode=yes", "IdentitiesOnly=yes", "IdentityAgent=none", "ClearAllForwardings=yes",
        "StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null", f"UserKnownHostsFile={host.ssh_known_hosts}",
    ]
    argv = [trusted_host_executable("ssh"), "-F", "/dev/null", "-T", "-p", str(host.ssh_port),
            "-i", str(host.ssh_identity)]
    for flag in flags:
        argv.extend(["-o", flag])
    # The target authorized_keys entry forces t3_lane_git. No shell input or
    # provider credentials travel with the helper command. Only the bundle
    # import receives input, as binary data on stdin.
    argv.extend(["--", host.ssh_target, shlex.join(args)])
    with tempfile.TemporaryFile() as output:
        stdin = {"stdin": subprocess.DEVNULL} if payload is None else {"input": payload}
        result = subprocess.run(argv, **stdin, stdout=output, stderr=subprocess.DEVNULL,
                                timeout=timeout, check=False)
        output.seek(0)
        data = output.read(limit + 1)
    if len(data) > limit:
        raise T3Refused(f"T3 Git helper output exceeded its limit during {args[0]}")
    if result.returncode == BASE_UNAVAILABLE_EXIT and args[0] == "prepare":
        details = json.loads(data)
        raise BaseUnavailable(details["root"], details["prerequisite"])
    if result.returncode:
        if args[0] == "prepare-bundle":
            raise T3Refused("assigned base is not available: the T3 target refused the base bundle")
        raise T3Refused(f"T3 Git helper refused or failed during {args[0]}")
    return data


def _reserve(host, repo: Path, root: str, branch: str, base: str, scratch: Path, budget, cancelled, prepare) -> bytes:
    def git(*args: str) -> bytes:
        return host_git(repo, *args, offline=True, check=True, capture_output=True, timeout=budget(5)).stdout

    # Offer recent ancestors only. The target makes the choice based on what
    # its clone actually has, without resolving Git ancestry on a shared remote.
    candidates = git("rev-list", "--first-parent", "--max-count=33", base).decode("ascii").splitlines()[1:]
    prepare_args = (branch, base, host.project_id, host.instance_id, str(host.max_lanes))
    try:
        return prepare("prepare", *prepare_args, *candidates)
    except BaseUnavailable as missing:
        if missing.root != root or (missing.prerequisite is not None and missing.prerequisite not in candidates):
            raise T3Refused("T3 Git helper returned a mismatched clone or bundle prerequisite") from None
        if cancelled():
            raise _Cancelled
        objects = Path(os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-path", "objects").rstrip(b"\n")))
        try:
            bundle = bundle_base(scratch, objects, base, missing.prerequisite, seconds=budget(25), cancelled=cancelled)
        except ProcessRefused as error:
            if cancelled():
                raise _Cancelled from None
            budget(1)
            if str(error) == "output_limit":
                raise T3Refused("assigned base is not available on the T3 target and its bundle exceeds 64 MiB") from None
            raise T3Refused("assigned base is not available on the T3 target and its bundle could not be built") from None
        except ValueError:
            raise T3Refused("assigned base is not available on the T3 target and its bundle could not be built") from None
        if cancelled():
            raise _Cancelled
        return prepare("prepare-bundle", *prepare_args, payload=bundle)


def _check_project(project: dict, host: Host) -> str:
    scripts = project.get("scripts")
    if project.get("id") != host.project_id or scripts != [] or project.get("trackedFolders"):
        raise T3Refused("T3 requires a dedicated single-repository project without setup scripts")
    root = project.get("workspaceRoot")
    if not isinstance(root, str) or not root.startswith("/"):
        raise T3Refused("T3 project did not report an absolute workspace root")
    return root


def _check_provider(client: T3Client, host: Host, budget) -> None:
    result = client.call("orchestrator_capabilities", {"search": host.model}, budget(5))
    # Older T3 builds list each provider's runtimeModes. Current builds omit that list and
    # report only the mode this client was granted at sign-in, which caps every launch.
    granted = result.get("runtimeMode")
    for provider in result["providers"]:
        if "runtimeModes" in provider:
            modes = provider["runtimeModes"]
            mode_ok = isinstance(modes, list) and _MODE in modes
        else:
            mode_ok = granted == _MODE
        if (provider["providerInstanceId"] == host.instance_id and provider["driverKind"] == "codex"
                and provider["canRunChildTask"] is True
                and any(model["id"] == host.model for model in provider["models"])
                and mode_ok):
            return
    raise T3Refused("configured Codex provider or model is unavailable on this T3 host")


def _check_room(client: T3Client, host: Host, budget) -> None:
    count = 0
    cursor = None
    seen = set()
    while True:
        args = {"projectId": host.project_id, "titleContains": _TITLE.rstrip(), "limit": 100}
        if cursor is not None:
            args["cursor"] = cursor
        page = client.call("t3_thread_list", args, budget(5))
        count += sum(
            item["title"].startswith(_TITLE) and item["status"] not in _TERMINAL | {"idle"}
            for item in page["threads"]
        )
        if count >= host.max_lanes:
            raise T3Refused("T3 host has no free lane slots")
        cursor = page["nextCursor"]
        if cursor is None:
            return
        if type(cursor) is not int or cursor in seen:
            raise T3Refused("invalid T3 thread list pagination")
        seen.add(cursor)


def _wait(client: T3Client, thread: str, run: str | None, budget, cancelled) -> str:
    while True:
        if cancelled():
            raise _Cancelled
        # Check cancellation between waits, well below T3's 45 s ceiling.
        seconds = budget(12)
        args = {"threadId": thread, "timeoutMs": max(1, int(seconds * 1000))}
        if run is not None:
            args["runId"] = run
        result = client.call("t3_thread_wait", args, budget(seconds + 1))
        if not result["timedOut"] and result["status"] in _TERMINAL | ({"idle"} if run is None else set()):
            return result["status"]


def _reply_page(client, params, run, budget, cancelled):
    if cancelled():
        raise _Cancelled
    result = client.call("t3_thread_read", {**params, "maxCharsPerItem": _REPLY_CHARS}, budget(5))
    detail = result["thread"]
    if (detail["activeRunId"] is not None or detail["latestRunId"] != run
            or detail.get("pendingBackgroundTasks")):
        raise T3Refused("T3 thread changed or still has background work")
    return result


def _read_reply_text(client, thread, run, item, budget, cancelled):
    item_id = item["itemId"]
    parts = []
    offset = size = 0
    while True:
        text = item["text"]
        if not isinstance(text, str) or not text:
            raise T3Refused("T3 returned an incomplete assistant reply")
        parts.append(text)
        size += len(text.encode("utf-8"))
        if size > _MAX_REPLY_BYTES:
            raise T3Refused("T3 assistant reply exceeds the lane limit")
        next_offset = item.get("nextTextOffset")
        if not item["textTruncated"] and next_offset is None:
            return "".join(parts)
        # T3's offsets count UTF-16 code units and never split a surrogate pair.
        if not item["textTruncated"] or next_offset != offset + len(text.encode("utf-16-le")) // 2:
            raise T3Refused("T3 returned invalid assistant reply pagination")
        offset = next_offset
        result = _reply_page(client, {"threadId": thread, "itemId": item_id, "textOffset": offset},
                             run, budget, cancelled)
        items = result["items"]
        if (len(items) != 1 or items[0]["itemId"] != item_id
                or items[0]["runId"] != run or items[0]["type"] != "assistant_message"):
            raise T3Refused("T3 returned a different assistant reply during pagination")
        item = items[0]


def _reply(client: T3Client, thread: str, run: str, budget, cancelled) -> str:
    params = {"threadId": thread, "limit": 10}
    while True:
        result = _reply_page(client, params, run, budget, cancelled)
        # The latest page is returned in ascending timeline order.
        for item in reversed(result["items"]):
            if item["runId"] == run and item["type"] == "assistant_message" and item["text"]:
                return _read_reply_text(client, thread, run, item, budget, cancelled)
        earlier = result.get("earlierPosition")
        if earlier is None:
            raise T3Refused("T3 completed without a final reply")
        if type(earlier) is not int or not 0 <= earlier < params.get("beforePosition", float("inf")):
            raise T3Refused("T3 returned invalid timeline pagination")
        params["beforePosition"] = earlier


def _attempt(host, spec, repo, snapshot, base, budget, cancelled):
    from .launcher import LaunchResult

    client = T3Client(host.origin, read_bearer(host.bearer_file))
    with _SLOT_LOCK:
        if _PREPARING.get(host.origin, 0) >= host.max_lanes:
            raise T3Refused("T3 host has no free local lane slots")
        _PREPARING[host.origin] = _PREPARING.get(host.origin, 0) + 1

    lane_id = uuid.uuid4().hex
    branch = f"phase-loop-t3-{lane_id}"
    thread = link = run = None
    reservation_attempted = reserved = launch_requested = False
    stopped = True
    reply = ""

    def prepare(verb, *args, **kwargs):
        nonlocal reservation_attempted
        timeout = budget(25)
        reservation_attempted = True
        try:
            return _ssh(host, timeout, verb, *args, **kwargs)
        except BaseUnavailable:
            # This response confirms the helper stopped before reserving.
            reservation_attempted = False
            raise

    try:
        project = client.call("t3_project_read", {"projectId": host.project_id}, budget(5))
        root = _check_project(project, host)
        _check_provider(client, host, budget)
        _check_room(client, host, budget)
        if cancelled():
            raise _Cancelled
        reservation = _reserve(host, repo, root, branch, base, snapshot.parent / branch, budget, cancelled, prepare)
        reserved = True
        if reservation.decode().rstrip("\n") != root:
            raise T3Refused("T3 project and forced SSH helper refer to different clones")
        launch_requested = True
        # An idle launch accepts no prompt until the trusted helper verifies the worktree.
        launch = {
            "clientRequestId": lane_id, "title": _TITLE + lane_id, "projectId": host.project_id,
            "runtimeMode": _MODE, "interactionMode": "default",
            "modelSelection": {"instanceId": host.instance_id, "model": host.model},
            "workspaceStrategy": {"type": "worktree", "baseRef": base, "branch": branch,
                                  "startFromOrigin": False, "repositories": []},
        }
        try:
            result = client.call("t3_thread_launch", launch, budget(8))
        except (OSError, http.client.HTTPException):
            # Only the idle launch is replayed, with the same request ID.
            result = client.call("t3_thread_launch", launch, budget(8))
        thread, link = result["threadId"], result["link"]
        while True:
            if cancelled():
                raise _Cancelled
            detail = client.call("t3_thread_read", {"threadId": thread, "limit": 1}, budget(5))["thread"]
            if (detail["runtimeMode"] != _MODE or detail["providerInstanceId"] != host.instance_id
                    or detail["model"] != host.model or detail["latestRunId"] is not None):
                raise T3Refused("T3 changed the lane runtime, provider, model or run")
            if detail["worktreePath"] is not None:
                if detail["branch"] != branch:
                    raise T3Refused("T3 changed the lane worktree branch")
                break
            time.sleep(min(budget(0.2), 0.2))
        _ssh(host, budget(10), "verify", branch, base, detail["worktreePath"])
        if cancelled():
            raise _Cancelled
        stopped = False
        started = client.call("t3_thread_send", {
            "threadId": thread, "mode": "queue", "message": spec.prompt_bundle.render_context(),
            "clientRequestId": lane_id + "-prompt",
        }, budget(8))
        run = started["runId"]
        if _wait(client, thread, run, budget, cancelled) != "completed":
            raise T3Refused("T3 Codex turn failed or was interrupted")
        reply = _reply(client, thread, run, budget, cancelled)
        budget(1)
        stopped = True
        patch = _ssh(host, budget(25), "export", branch, base, limit=_MAX_PATCH_BYTES)
        budget(1)
        _apply_patch(repo, snapshot, base, spec.harness_lane_assignment.owned_files, patch, cancelled)
        result = LaunchResult(spec.command, 0, reply, codex_final_message=reply,
                              codex_turn_completion={"completed": True, "source": "t3_thread"})
    except (_Cancelled, KeyboardInterrupt):
        result = LaunchResult(spec.command, 130, "T3 Codex lane cancelled", interrupted=True)
    except _Deadline:
        result = LaunchResult(spec.command, 124, "T3 Codex lane timed out", timed_out=True)
    except (TimeoutError, subprocess.TimeoutExpired):
        try:
            budget(1)
        except _Deadline:
            result = LaunchResult(spec.command, 124, "T3 Codex lane timed out", timed_out=True)
        else:
            result = LaunchResult(spec.command, 1, "A T3 host operation timed out")
    except _ERRORS as error:
        reason = str(error) if isinstance(error, T3Refused) else "T3 Codex lane failed or refused its patch"
        result = LaunchResult(spec.command, 1, reason)
    finally:
        cleanup = ""
        try:
            if reserved:
                # An unknown launch or unfinished preparation may still create a
                # checkout. Retain the reservation until the operator reconciles it.
                if launch_requested and (thread is None or not _confirm_stop(client, thread, stopped)):
                    raise T3Refused("T3 stop or worktree preparation did not settle")
                _ssh(host, 25, "release", branch, base)
            elif reservation_attempted:
                _ssh(host, 25, "release", branch, base, "--reconcile")
        except _ERRORS:
            operation = "cleanup" if reserved else "reservation reconciliation"
            cleanup = f"\nT3 {operation} unconfirmed for {branch}."
        with _SLOT_LOCK:
            _PREPARING[host.origin] -= 1
            if not _PREPARING[host.origin]:
                del _PREPARING[host.origin]
    if link or cleanup:
        result = replace(result, output=result.output + (f"\nT3 thread {link}" if link else "") + cleanup)
    return result, reserved or bool(cleanup)


def _confirm_stop(client, thread, already_stopped):
    deadline = time.monotonic() + 50

    def cleanup_budget(ceiling):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return min(remaining, ceiling)

    if not already_stopped:
        client.call("t3_thread_interrupt", {"threadId": thread, "stop": True}, cleanup_budget(5))
        _wait(client, thread, None, cleanup_budget, lambda: False)
    detail = client.call("t3_thread_read", {"threadId": thread, "limit": 1}, cleanup_budget(5))["thread"]
    return (
        detail["worktreePath"] is not None and detail["activeRunId"] is None
        and detail["status"] in _TERMINAL | {"idle"} and not detail.get("pendingBackgroundTasks")
    )


def run_lane(spec, *, cancel_event, run_tmp_dir):
    from .launcher import LaunchResult

    def cancelled():
        return _lane_cancelled(spec, cancel_event)

    if not enabled_for(spec, dry_run=False):
        return LaunchResult(spec.command, 1, "T3 Codex lane requires supervised autonomous opt-in")
    try:
        timeout = spec.launch_timeout_seconds
        if type(timeout) is not int or timeout <= 0:
            raise T3Refused("T3 Codex lane needs a positive launch timeout")
        deadline = time.monotonic() + timeout

        def budget(ceiling):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _Deadline
            return min(remaining, ceiling)

        repo = Path(spec.wrapped_cwd).resolve()
        assignment = spec.harness_lane_assignment.worktree_assignment
        hosts = _hosts()
        with tempfile.TemporaryDirectory(prefix="pl-t3-", dir=run_tmp_dir) as temporary:
            stage = Path(temporary)
            base = _snapshot(repo, stage, "")
            if (assignment is None or assignment.base_sha != base
                    or _git(repo, "status", "--porcelain", "--untracked-files=all")):
                raise T3Refused("T3 Codex lane requires a clean worktree at its assigned base")
            last_refusal = None
            for host in hosts:
                if spec.selected_model not in {None, "auto", host.model}:
                    continue
                try:
                    result, stop_search = _attempt(host, spec, repo, stage / "repo", base, budget, cancelled)
                except T3Refused as error:
                    last_refusal = str(error)
                    continue
                except _Deadline:
                    raise
                except (TimeoutError, subprocess.TimeoutExpired):
                    budget(1)
                    last_refusal = "A T3 host operation timed out"
                    continue
                except _ERRORS:
                    continue
                if stop_search or result.interrupted or result.timed_out:
                    return result
                last_refusal = result.output
            budget(1)
            return LaunchResult(spec.command, 1, last_refusal or "No configured T3 Codex lane host is ready")
    except (_Cancelled, KeyboardInterrupt):
        return LaunchResult(spec.command, 130, "T3 Codex lane cancelled", interrupted=True)
    except _Deadline:
        return LaunchResult(spec.command, 124, "T3 Codex lane timed out", timed_out=True)
    except _ERRORS as error:
        return LaunchResult(spec.command, 1, str(error) if isinstance(error, T3Refused)
                            else "Invalid T3 Codex lane configuration or worktree")
