"""Bounded, credential-stripped adapter execution primitives.

An adapter performs exactly one non-coordinating provider action and returns a
:class:`ConvergenceResultEnvelope`. It never drives a train, publishes, merges,
releases, or packages, and it imports no coordinator, publisher, or broker
effect path.

Four bounds hold on every execution:

* **Identity.** ``argv[0]`` must name the expected provider executable exactly.
  A prefix match would admit a look-alike such as ``codex-rogue``.
* **Environment.** The child inherits only what survives the two pure scrubbers
  this package is permitted to use -- the subscription scrubber and the
  mutation-credential stripper -- so no mutation credential, vendor API key, or
  endpoint escape reaches it. The provider's own scratch is then decided via
  :func:`sandbox_policy.child_scratch_env` (agent-harness#1147): under
  ``CHILD_SCRATCH_RELOCATE``, unset ``TMPDIR`` / ``CLAUDE_CODE_TMPDIR``
  variables whose defaults would land in RAM are pointed at the runtime's own
  private disk-backed dir (explicit caller values and already disk-backed
  defaults are preserved). When relocation is needed and no suitable private
  disk-backed dir is available, it warns once and falls back to RAM by default,
  refusing only when ``PHASE_LOOP_SANDBOX_REFUSE_RAM`` is truthy (``1``,
  ``true``, or ``yes``). Frozen-capture launches instead pass
  ``CHILD_SCRATCH_FROZEN_CAPTURE`` without relocating scratch. Every decided
  environment sets ``PHASE_LOOP_SCRATCH_DECIDED``.
* **Time and process group.** The child runs in its own session. Non-review
  actions use the requested wall-clock timeout; review actions have no such
  deadline. Cleanup sends SIGKILL to the owned process group and waits for the
  leader; this is not a guarantee about descendants that leave that group.
* **Output.** Each pipe is limited in bytes before accumulation, and the
  returned diagnostic is a fixed metadata-only phrase. Provider text is never
  copied into the envelope, so a credential the provider printed cannot be
  laundered into a result.

Unparseable, unknown, or truncated provider output is blocked rather than
reported as success.
"""
from __future__ import annotations
from contextlib import ExitStack
import contextvars

import hashlib
import json
import math
import threading


_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
from datetime import datetime, timezone
from typing import Callable, Mapping
import os
import selectors
import signal
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from phase_loop_runtime import sandbox_policy
from phase_loop_runtime.advisor_board.backing import scrub_subscription_env
from phase_loop_runtime.convergence.broker.credsep import strip_mutation_credentials
from phase_loop_runtime.convergence.contracts import AdmissionRequest
from phase_loop_runtime.train_ledger import ConvergenceResultEnvelope, ConvergenceResultStatus

_ALLOWED_ACTIONS = frozenset({"execute", "repair", "review"})
#: Bounds on the request shape and on what a child may hand back.
_MAX_ARGV = 64
_MAX_TIMEOUT_SECONDS = 3600.0
_MAX_OUTPUT_BYTES = 64 * 1024

#: Fixed, metadata-only diagnostics. Provider output never appears in an
#: envelope, so a secret the provider printed cannot travel with the result.
_DETAIL_OUT_OF_BOUNDS = "adapter command is not the expected provider executable"
_DETAIL_BAD_CWD = "adapter working directory is outside bounded execution"
_DETAIL_TIMEOUT = "adapter exceeded its bounded execution time"
_DETAIL_SPAWN_FAILED = "adapter could not be executed"
_DETAIL_NONZERO = "adapter exited non-zero"
_DETAIL_MALFORMED = "adapter returned no parseable convergence result"
_DETAIL_OK = "adapter returned a bounded convergence result"
_DETAIL_OVERFLOW = "adapter exceeded its bounded output size"
_DETAIL_CLEANUP = "adapter process cleanup failed"
_DETAIL_NO_SCRATCH = "adapter has no disk-backed scratch and RAM fallback is refused"


@dataclass(frozen=True)
class AdapterExecutionRequest:
    attempt_id: str
    admission: AdmissionRequest
    argv: tuple[str, ...]
    cwd: Path
    timeout_seconds: float
    allowed_action: str
    evidence_references: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.argv or self.timeout_seconds <= 0 or self.allowed_action not in _ALLOWED_ACTIONS:
            raise ValueError("adapter request is outside bounded execution contract")
        if len(self.argv) > _MAX_ARGV or not all(
            isinstance(item, str) and item for item in self.argv
        ):
            raise ValueError("adapter argv is outside bounded execution contract")
        if self.timeout_seconds > _MAX_TIMEOUT_SECONDS:
            raise ValueError("adapter timeout is outside bounded execution contract")
        if self.admission.attempt_id != self.attempt_id:
            raise ValueError("adapter request must preserve admission attempt id")
        # The admission's exact-version predicate is the binding an adapter
        # carries into the provider call. A whitespace-only predicate is truthy
        # -- so it clears the shared ``AdmissionRequest`` check -- but binds
        # nothing, which is exactly the shape this bound has to reject.
        if not self.admission.expected_version_predicate.strip():
            raise ValueError("adapter request requires a nonempty expected-version predicate")


def _child_environment() -> dict[str, str]:
    """The bounded child environment, built only from the permitted pure scrubbers, then
    given the provider-launch scratch decision."""

    return sandbox_policy.child_scratch_env(
        strip_mutation_credentials(scrub_subscription_env(os.environ)),
        sandbox_policy.CHILD_SCRATCH_RELOCATE,
    )


def _envelope(status: ConvergenceResultStatus, attempt_id: str, detail: str) -> ConvergenceResultEnvelope:
    return ConvergenceResultEnvelope(status, attempt_id, detail)


def run_bounded(request: AdapterExecutionRequest, *, provider: str) -> ConvergenceResultEnvelope:
    """Run one bounded provider action and normalize it into the frozen envelope.

    Keep an operation exception even if later cleanup is interrupted.
    """

    if Path(request.argv[0]).name != provider:
        return _envelope(ConvergenceResultStatus.BLOCKED, request.attempt_id, _DETAIL_OUT_OF_BOUNDS)
    if not request.cwd.is_dir():
        return _envelope(ConvergenceResultStatus.BLOCKED, request.attempt_id, _DETAIL_BAD_CWD)
    stdout = bytearray()
    counts = {"stdout": 0, "stderr": 0}
    overflow = expired = False
    returncode = None
    primary_error = cleanup_error = None
    selector = None
    from ... import panel_invoker, sandbox_egress
    from ...seat_provider_compatibility import CompatibilityUnavailable
    profile_stack = ExitStack()
    try:
        environment = _child_environment()
    except sandbox_policy.SandboxSpaceError:
        return _envelope(ConvergenceResultStatus.FAILED, request.attempt_id, _DETAIL_NO_SCRATCH)
    command = list(request.argv)
    role = panel_invoker.SeatLaunchRole.EXECUTOR_TRUSTED
    profile = panel_invoker.SeatProfile(env=environment)
    try:
        with panel_invoker.teardown_failure_first():
            if request.allowed_action == "review":
                role = panel_invoker.SeatLaunchRole.PROVIDER_REVIEW
                prefix = profile_stack.enter_context(sandbox_egress.isolated_network(timeout_s=None, required=True))
                token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(prefix)
                profile_stack.callback(panel_invoker._EGRESS_LAUNCH_PREFIX.reset, token)
                command, profile = profile_stack.enter_context(panel_invoker._seat_command_profile(
                    command, env=environment, cwd=request.cwd, readonly_paths=(request.cwd,),
                ))
            process = panel_invoker.launch_owned(
                command, role=role, profile=profile,
                cwd=str(request.cwd),
                env=environment,
                bufsize=0,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
    except (OSError, sandbox_egress.EgressUnavailable) as exc:
        profile_stack.close()
        detail = _DETAIL_SPAWN_FAILED
        if isinstance(exc, CompatibilityUnavailable):  # Our own fixed reason and action.
            detail = panel_invoker._typed_refusal_code(exc) or detail
        return _envelope(ConvergenceResultStatus.FAILED, request.attempt_id, detail)
    except BaseException as primary:
        try:
            profile_stack.close()
        except BaseException as cleanup:
            raise primary from cleanup
        raise
    try:
        deadline = None if request.allowed_action == "review" else time.monotonic() + request.timeout_seconds
        selector = selectors.DefaultSelector()
        for name, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, selectors.EVENT_READ, name)
        while not overflow:
            remaining = deadline - time.monotonic() if deadline is not None else 0.05
            if deadline is not None and remaining <= 0:
                expired = True
                break
            # Keep the leader unreaped until its group is reclaimed: its
            # PID cannot be reused as an unrelated group's identity.
            exited = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if exited is not None:
                returncode = exited.si_status if exited.si_code == os.CLD_EXITED else -exited.si_status
            ready = selector.select(0 if returncode is not None else min(remaining, 0.05))
            if not ready and returncode is not None:
                break
            for key, _mask in ready:
                name = key.data
                try:
                    chunk = os.read(key.fd, min(8192, _MAX_OUTPUT_BYTES + 1 - counts[name]))
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                counts[name] += len(chunk)
                if name == "stdout":
                    stdout.extend(chunk[:_MAX_OUTPUT_BYTES - len(stdout)])
                if counts[name] > _MAX_OUTPUT_BYTES:
                    overflow = True
                    break
    except BaseException as exc:
        primary_error = exc
    finally:
        try:
            if selector is not None:
                selector.close()
        except BaseException as exc:
            cleanup_error = exc
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except BaseException as exc:
            if cleanup_error is None or (
                isinstance(cleanup_error, Exception) and not isinstance(exc, Exception)
            ):
                cleanup_error = exc
        for pipe in (process.stdout, process.stderr):
            try:
                pipe.close()
            except BaseException as exc:
                if cleanup_error is None or (
                    isinstance(cleanup_error, Exception) and not isinstance(exc, Exception)
                ):
                    cleanup_error = exc
        try:
            process.wait(timeout=1)
        except BaseException as exc:
            if cleanup_error is None or (
                isinstance(cleanup_error, Exception) and not isinstance(exc, Exception)
            ):
                cleanup_error = exc
    if primary_error is not None:
        profile_stack.close()
        raise primary_error
    profile_stack.close()
    if cleanup_error is not None:
        if not isinstance(cleanup_error, Exception):
            raise cleanup_error
        return _envelope(ConvergenceResultStatus.DEGRADED, request.attempt_id, _DETAIL_CLEANUP)
    if overflow:
        return _envelope(ConvergenceResultStatus.BLOCKED, request.attempt_id, _DETAIL_OVERFLOW)
    if expired:
        return _envelope(ConvergenceResultStatus.DEGRADED, request.attempt_id, _DETAIL_TIMEOUT)
    if returncode:
        return _envelope(ConvergenceResultStatus.FAILED, request.attempt_id, _DETAIL_NONZERO)
    try:
        decoded = stdout.decode("utf-8")
    except UnicodeDecodeError:
        return _envelope(ConvergenceResultStatus.BLOCKED, request.attempt_id, _DETAIL_MALFORMED)
    return _envelope(_declared_status(decoded), request.attempt_id, _declared_detail(decoded))


def _parse_status(stdout: str | None) -> ConvergenceResultStatus | None:
    """The status a well-formed bounded result declares, or ``None``.

    The caller enforces the byte budget before decoding and parsing.
    """

    try:
        payload = _loads_strict(stdout or "")
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        return ConvergenceResultStatus(payload.get("status"))
    except ValueError:
        return None


def _declared_status(stdout: str | None) -> ConvergenceResultStatus:
    status = _parse_status(stdout)
    return ConvergenceResultStatus.BLOCKED if status is None else status


def _declared_detail(stdout: str | None) -> str:
    return _DETAIL_MALFORMED if _parse_status(stdout) is None else _DETAIL_OK

# Patch-return capture is deliberately separate from the convergence envelope.
PROPOSAL_CAP_MAX = 67_108_864
WORKER_ENV_DROP = frozenset({"SSH_AUTH_SOCK", "SSH_ASKPASS", "GIT_ASKPASS",
    "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"})
WORKER_ENV_DROP_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


@dataclass(frozen=True)
class CaptureRequest:
    attempt_id: str
    argv: tuple[str, ...]
    cwd: Path
    timeout_seconds: int
    stdin: bytes
    proposal_cap: int
    environment: Mapping[str, str]


@dataclass(frozen=True)
class StreamDigest:
    sha256: str
    byte_count: int


@dataclass(frozen=True)
class SpawnRefused:
    reason: str


@dataclass(frozen=True)
class BoundedCapture:
    attempt_id: str
    termination: str
    terminated_by: str
    signal: str | None
    exit_code: int | None
    stdout: StreamDigest
    stderr: StreamDigest
    streams_complete: bool
    proposal: bytes | None
    proposal_overflow: bool
    stdin_delivered: bool
    spawn_count: int
    duration_ns: int | None
    observed_start_utc: str | None
    observed_end_utc: str | None
    exec_binding: str = "path_recheck"


def _worker_scrubbed_environment() -> dict[str, str]:
    return strip_mutation_credentials(scrub_subscription_env(os.environ))


def worker_child_environment(allow: frozenset[str]) -> dict[str, str]:
    scrubbed = _worker_scrubbed_environment()
    kept = {key: value for key, value in scrubbed.items()
            if key not in WORKER_ENV_DROP and not key.startswith(WORKER_ENV_DROP_PREFIXES)
            and key in allow}
    return sandbox_policy.child_scratch_env(kept, sandbox_policy.CHILD_SCRATCH_RELOCATE)


def _nofollow_stat(path: str | os.PathLike[str]) -> os.stat_result | None:
    """Fresh no-follow stat for ``path`` refusing symlinks along its components."""
    target = Path(path)
    if not target.is_absolute() or len(target.parts) < 2:
        return None
    current = Path("/")
    try:
        for part in target.parts[1:-1]:
            current = current / part
            if not stat.S_ISDIR(os.lstat(current).st_mode):
                return None
        leaf = os.lstat(current / target.parts[-1])
    except OSError:
        return None
    return leaf if stat.S_ISREG(leaf.st_mode) else None


_ACTIVE_DESCRIPTOR: contextvars.ContextVar[list[object] | None] = contextvars.ContextVar(
    "_ACTIVE_DESCRIPTOR", default=None,
)


def _descriptor_matches_path(image: int, path: str | os.PathLike[str]) -> bool:
    try:
        held = os.fstat(image)
    except OSError:
        return False
    fresh = _nofollow_stat(path)
    return (fresh is not None
            and (held.st_dev, held.st_ino, held.st_size, held.st_mtime_ns)
            == (fresh.st_dev, fresh.st_ino, fresh.st_size, fresh.st_mtime_ns))


def verify_active_descriptor_image(path: str | os.PathLike[str]) -> bool:
    """Verify any held ELF descriptor for the active ``run_bounded_capture`` call
    against a fresh no-follow stat of ``path`` before the caller records ``running``."""
    active = _ACTIVE_DESCRIPTOR.get()
    if active is None:
        return True
    image = active[0]
    assert isinstance(image, int)
    if not _descriptor_matches_path(image, path):
        return False
    active[1] = True
    return True


def _descriptor_image(path):
    """Hold a no-follow ELF image when descriptor execution is available."""
    if not Path("/proc/self/fd").is_dir() or not Path(path).is_absolute():
        return None
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = Path(path).parts[1:]
        for index, part in enumerate(parts):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if index < len(parts) - 1:
                flags |= os.O_DIRECTORY
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if os.read(fd, 4) != b"\x7fELF":
            os.close(fd)
            return None
        return fd
    except OSError:
        os.close(fd)
        return None


def run_bounded_capture(request: CaptureRequest, *,
                        before_spawn: Callable[[], SpawnRefused | None],
                        cancel: threading.Event, spawn_capability=None) -> BoundedCapture | SpawnRefused:
    if not 1 <= request.proposal_cap <= PROPOSAL_CAP_MAX or request.timeout_seconds <= 0:
        return SpawnRefused("capture_settings_invalid")
    from ... import agy_integrity, panel_invoker
    from ...executable_dependency_startup import refuse_unwired_dependency_route

    if spawn_capability is None:
        refuse_unwired_dependency_route("direct executor")
        qualify_until = time.monotonic() + request.timeout_seconds
        try:
            agy_integrity.trusted_command(request.argv, cancel_event=cancel, deadline=qualify_until)
        except agy_integrity.AgyImageUnqualified as error:
            return SpawnRefused(error.reason or "agy_image_unqualified")
    hashes = {name: hashlib.sha256() for name in ("stdout", "stderr")}
    counts = dict.fromkeys(hashes, 0)
    proposal = bytearray()
    environment, cwd = dict(request.environment), request.cwd
    pass_fds = ()
    image = _descriptor_image(request.argv[0]) if spawn_capability is None else None
    if spawn_capability is not None:
        try:
            environment, cwd, image, pass_fds = spawn_capability.take()
            if panel_invoker._compose_launch_prefix(str(cwd), ()):
                spawn_capability.close()
                return SpawnRefused("route_not_qualified")
        except BaseException:
            spawn_capability.close()
            return SpawnRefused("launch_input_unbound")
    active_descriptor: list[object] | None = [image, False] if (spawn_capability is None and image is not None) else None
    descriptor_token = _ACTIVE_DESCRIPTOR.set(active_descriptor) if active_descriptor is not None else None
    try:
        refusal = before_spawn() if spawn_capability is None else None
    except BaseException:
        if spawn_capability is not None:
            spawn_capability.close()
        elif image is not None:
            os.close(image)
        return SpawnRefused("before_spawn_failed")
    finally:
        if descriptor_token is not None:
            _ACTIVE_DESCRIPTOR.reset(descriptor_token)
    if refusal is not None:
        if spawn_capability is not None:
            spawn_capability.close()
        elif image is not None:
            os.close(image)
        return refusal
    if active_descriptor is not None and not active_descriptor[1]:
        if not _descriptor_matches_path(image, request.argv[0]):
            os.close(image)
            return SpawnRefused("executable_changed")
    exec_binding = "descriptor" if image is not None else "path_recheck"
    start = time.monotonic_ns()
    deadline = time.monotonic() + request.timeout_seconds
    started = datetime.now(timezone.utc).isoformat()
    class BoundaryRefused(Exception):
        def __init__(self, reason):
            self.reason = reason
    def final_boundary(command, descriptors):
        nonlocal start, deadline, started
        if tuple(command) != request.argv:
            raise BoundaryRefused("launch_input_unbound")
        refused = before_spawn()
        if refused is not None:
            raise BoundaryRefused(refused.reason)
        start = time.monotonic_ns()
        deadline = time.monotonic() + request.timeout_seconds
        started = datetime.now(timezone.utc).isoformat()
        return command
    options = dict(agy_cancel_event=cancel, agy_deadline=deadline, agy_lookup_only=True)
    if spawn_capability is not None:
        options.update(
            supervisor=final_boundary, child_scratch=sandbox_policy.CHILD_SCRATCH_FROZEN_CAPTURE,
        )
    try:
        process = panel_invoker.launch_owned(
            list(request.argv), role=panel_invoker.SeatLaunchRole.EXECUTOR_TRUSTED,
            profile=panel_invoker.SeatProfile(env=environment),
            cwd=str(cwd), env=environment, bufsize=0,
            stdin=(subprocess.DEVNULL if spawn_capability is not None and spawn_capability.stdin_mode == "devnull"
                   else subprocess.PIPE), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
            **({"executable": f"/proc/self/fd/{image}", "pass_fds": tuple(sorted(set(pass_fds) | {image}))} if image is not None else {}),
            **options,
        )
    except agy_integrity.AgyImageUnqualified as error:
        return SpawnRefused(error.reason or "agy_image_unqualified")
    except BoundaryRefused as error:
        return SpawnRefused(error.reason)
    except OSError:
        empty = StreamDigest(hashlib.sha256(b"").hexdigest(), 0)
        return BoundedCapture(request.attempt_id, "failed_to_start", "harness", None,
                              None, empty, empty, True, b"", False, False, 1,
                              time.monotonic_ns() - start, started,
                              datetime.now(timezone.utc).isoformat(), exec_binding)
    finally:
        if spawn_capability is not None:
            spawn_capability.close()
        elif image is not None:
            os.close(image)
    termination, by, sig, code = "completed", "worker", None, None
    delivered = not request.stdin
    offset = 0
    reaped = False
    complete = False
    selector = selectors.DefaultSelector()

    def reclaim():
        nonlocal reaped
        if not reaped:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            reaped = True

    try:
        for name, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, selectors.EVENT_READ, name)
        if request.stdin:
            os.set_blocking(process.stdin.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
        elif process.stdin is not None:
            process.stdin.close()
        while selector.get_map() or not reaped:
            if not reaped:
                exited = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                if exited is not None:
                    code = exited.si_status if exited.si_code == os.CLD_EXITED else -exited.si_status
                    reclaim()
                elif cancel.is_set():
                    termination, by, sig = "cancelled", "operator", "SIGKILL"
                    reclaim()
                elif time.monotonic() >= deadline:
                    termination, by, sig = "timed_out", "harness", "SIGKILL"
                    reclaim()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if not reaped:
                    termination, by, sig = "timed_out", "harness", "SIGKILL"
                break
            for key, _mask in selector.select(min(remaining, 0.05)):
                if key.data == "stdin":
                    try:
                        offset += os.write(key.fd, request.stdin[offset:offset + 65536])
                    except BrokenPipeError:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    except BlockingIOError:
                        continue
                    if offset == len(request.stdin):
                        delivered = True
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                else:
                    try:
                        chunk = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    hashes[key.data].update(chunk)
                    counts[key.data] += len(chunk)
                    if key.data == "stdout":
                        proposal.extend(chunk[:max(0, request.proposal_cap - len(proposal))])
        complete = not any(key.data in hashes for key in selector.get_map().values())
    finally:
        reclaim()
        selector.close()
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
    overflow = counts["stdout"] > request.proposal_cap
    return BoundedCapture(request.attempt_id, termination, by, sig, code,
                          *(StreamDigest(hashes[name].hexdigest(), counts[name])
                            for name in ("stdout", "stderr")),
                          complete, None if overflow else bytes(proposal), overflow,
                          delivered, 1, time.monotonic_ns() - start, started,
                          datetime.now(timezone.utc).isoformat(), exec_binding)
