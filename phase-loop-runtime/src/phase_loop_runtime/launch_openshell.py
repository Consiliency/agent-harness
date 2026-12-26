"""v13 LANEEXEC SL-9: OpenShell remote execution, renewal, fencing, bridge and recovery.

Implements approved Plan v19 and owner-authorized ``LANEEXEC-v1-errata-8`` (binding §12):

* **E8-1**: Coordinator-enforced E8-1 renewal bounds (strict ``coord_now < op_deadline_coord``,
  ``<= +T/3`` incremental cap, ``<= send_mono + T - skew`` via ``max_grant_coord_expires_at``),
  atomic pure-in-memory :class:`LifetimeHorizon` compare-and-transition sampling the clock
  strictly inside ``_horizon_lock``, lock-free watchdog ``kill_lease`` dispatch, and 3-state
  on-disk renewal persistence with monotonic non-lowering ``recovery_mono_until`` and
  ``recovery_coord_until``.
* **E8-2**: L-S4 gone/settled status projection (never fabricating ``finished`` without a
  LaneExec terminal record).
* **E8-3**: Offline ``openshell_laneexec.v1`` adapter boundary; stock ``openshell_transport``
  and ``placement_bridge.ForwardTcpUnixBridge`` (IF-XR-3) remain unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path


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
import secrets
import select
import signal
import stat
import subprocess
import threading
import time
from typing import Any, Callable, Mapping, Protocol, Sequence

from . import launch_return, openshell_artifacts
from .convergence.adapters.patch_return import ProposalReturn, WorkerHandoff
from .launch_lifetime import LaunchLifetime
from .launch_process_contract import (
    LaunchEvidence,
    LaunchRequest,
    LaunchResponse,
    PreparedPaths,
    ReturnDescriptor,
    SnapshotEvidence,
    Termination,
)
from .openshell_backend import (
    LANEEXEC_OPENSHELL_PROTOCOL,
    OpenShellBridgeForwarder,
    require_laneexec_protocol,
)
from .sandbox_placement import (
    ANSWER_BOUND_S,
    Debt,
    PlacementLifecycle,
    _fsync_directory,
)
from .supervised_envelope_v2 import parse_v2

__all__ = [
    "DEFAULT_SKEW_S",
    "KILL_GRACE_S",
    "FAIL_CLOSED_MARGIN_S",
    "MINIMUM_TTL_S",
    "LANEEXEC_OPENSHELL_PROTOCOL",
    "LifetimeHorizon",
    "NamespaceInitHandle",
    "RenewRequest",
    "RenewReply",
    "KillResult",
    "UploadResult",
    "ExecOutcome",
    "OpenShellRemoteEffects",
    "RemoteRenewalStore",
    "RemoteRenewalController",
    "FakeOpenShellCoordinator",
    "OpenShellRemoteClient",
    "spawn_bwrap_namespace",
    "verify_namespace_init",
    "run_staged",
]

DEFAULT_SKEW_S = 1.0
KILL_GRACE_S = 10.0
FAIL_CLOSED_MARGIN_S = 5.0
MINIMUM_TTL_S = 45.0


# -- Atomic horizon compare-and-transition (Plan v19 §2.2) -------------------------------


class LifetimeHorizon:
    """Shared atomic compare-and-transition between watchdog fencing and renewal acceptance.

    ``_horizon_lock`` is strictly pure-in-memory (O(1), zero I/O, zero RPCs, zero other locks)
    and NEVER shared with transport ``_state_lock`` or ``launch_operation_lock``. Both
    ``try_fence_at_cutoff`` and ``try_accept_renewal`` sample ``self._clock()`` strictly
    inside ``_horizon_lock`` (no caller-sampled timestamps)."""

    def __init__(
        self,
        *,
        ttl_s: float,
        initial_h: float,
        clock: Callable[[], float] = time.monotonic,
        skew_s: float = DEFAULT_SKEW_S,
        fenced_event: threading.Event | None = None,
    ) -> None:
        if not (math.isfinite(ttl_s) and ttl_s >= MINIMUM_TTL_S):
            raise ValueError("ttl_s below minimum_ttl_s")
        if not (math.isfinite(skew_s) and 0.0 <= skew_s < ttl_s / 6.0):
            raise ValueError("skew_s out of valid range")
        self.ttl_s = float(ttl_s)
        self.skew_s = float(skew_s)
        self._clock = clock
        self._horizon_lock = threading.Lock()
        self.fenced = fenced_event if fenced_event is not None else threading.Event()
        self._state = "ACTIVE"
        self._epoch = 0
        self._confirmed_h = float(initial_h)
        self._cutoff = self._confirmed_h + 2.0 * (self.ttl_s / 3.0)
        self._renewals = 0

    def snapshot(self) -> tuple[str, int, float, float, int]:
        with self._horizon_lock:
            return (
                self._state,
                self._epoch,
                self._confirmed_h,
                self._cutoff,
                self._renewals,
            )

    @property
    def confirmed_h(self) -> float:
        with self._horizon_lock:
            return self._confirmed_h

    @property
    def cutoff(self) -> float:
        with self._horizon_lock:
            return self._cutoff

    @property
    def renewals(self) -> int:
        with self._horizon_lock:
            return self._renewals

    @property
    def state(self) -> str:
        with self._horizon_lock:
            return self._state

    def try_fence_at_cutoff(self) -> bool:
        """Watchdog atomic transition: ACTIVE & clock() >= cutoff -> FENCED."""
        fenced_now, _, _ = self.try_fence_at_cutoff_detail()
        return fenced_now

    def try_fence_at_cutoff_detail(self) -> tuple[bool, float, float]:
        """Atomically test & fence at cutoff inside ``_horizon_lock``, returning
        ``(fenced_now, confirmed_h, cutoff)`` from the exact same lock acquisition."""
        with self._horizon_lock:
            if self._state != "ACTIVE":
                return (False, self._confirmed_h, self._cutoff)
            if self._clock() < self._cutoff:
                return (False, self._confirmed_h, self._cutoff)
            self._state = "FENCED"
            self.fenced.set()
            return (True, self._confirmed_h, self._cutoff)

    def try_accept_renewal(
        self, *, expected_epoch: int, new_h: float, new_cutoff: float
    ) -> bool:
        """Publisher atomic transition: ACTIVE & epoch==expected & clock() < cutoff -> advance."""
        with self._horizon_lock:
            if self._state != "ACTIVE" or self._epoch != expected_epoch:
                return False
            if self._clock() >= self._cutoff:
                return False
            self._epoch += 1
            self._confirmed_h = float(new_h)
            self._cutoff = float(new_cutoff)
            self._renewals += 1
            return True

    def force_fence(self) -> bool:
        """Unconditionally transition ACTIVE -> FENCED (cancel / bridge loss / fatal fault)."""
        with self._horizon_lock:
            if self._state != "ACTIVE":
                return False
            self._state = "FENCED"
            self.fenced.set()
            return True


# -- Verified namespace-init handle (Plan v19 §3) ----------------------------------------


@dataclass
class NamespaceInitHandle:
    """Verified handle to the actual PID-namespace init (PID 1), independent of the outer
    ``bwrap`` wrapper process."""

    init_pid: int
    init_pidfd: int
    pid_namespace: str
    wrapper: subprocess.Popen[bytes] | None
    _closed: bool = False

    def exited(self) -> bool:
        """Positive kernel-enforced proof that PID 1 (and every descendant in its PID
        namespace, including ``setsid()`` children) has exited and been reaped."""
        if self._closed:
            return True
        readable, _, _ = select.select([self.init_pidfd], [], [], 0.0)
        return bool(readable)

    def kill_namespace(self) -> None:
        """Send SIGKILL directly to namespace PID 1 via pinned ``pidfd``."""
        if self._closed:
            return
        try:
            signal.pidfd_send_signal(self.init_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if self.wrapper is not None and self.wrapper.poll() is None:
            try:
                self.wrapper.kill()
            except OSError:
                pass

    def wait_exited(self, timeout_s: float) -> bool:
        if self._closed:
            return True
        readable, _, _ = select.select([self.init_pidfd], [], [], max(0.0, float(timeout_s)))
        return bool(readable)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                os.close(self.init_pidfd)
            except OSError:
                pass
        if self.wrapper is not None:
            try:
                self.wrapper.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                pass


def verify_namespace_init(init_pid: int, expected_ns_id: int) -> NamespaceInitHandle:
    """Open and verify ``os.pidfd_open(init_pid)`` against ``/proc/self/fdinfo`` and
    ``/proc/<init_pid>/ns/pid`` before trusting it as namespace init."""
    if type(init_pid) is not int or init_pid <= 0:
        raise RuntimeError("namespace_init_unverified")
    pidfd = os.pidfd_open(init_pid, getattr(os, "PIDFD_NONBLOCK", os.O_NONBLOCK))
    try:
        fdinfo = Path(f"/proc/self/fdinfo/{pidfd}").read_text(encoding="utf-8")
        pid_ok = False
        nspid_ok = False
        for line in fdinfo.splitlines():
            if line.startswith("Pid:"):
                parts = line.split()
                pid_ok = len(parts) == 2 and parts[1] == str(init_pid)
            elif line.startswith("NSpid:"):
                parts = line.split()[1:]
                nspid_ok = len(parts) >= 2 and parts[0] == str(init_pid) and parts[-1] == "1"
        ns_self = os.readlink("/proc/self/ns/pid")
        ns_init = os.readlink(f"/proc/{init_pid}/ns/pid")
        expected_ns = f"pid:[{expected_ns_id}]"
        if not (pid_ok and nspid_ok and ns_init == expected_ns and ns_init != ns_self):
            raise RuntimeError("namespace_init_unverified")
    except BaseException:
        try:
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.close(pidfd)
        except OSError:
            pass
        raise
    return NamespaceInitHandle(
        init_pid=init_pid,
        init_pidfd=pidfd,
        pid_namespace=expected_ns,
        wrapper=None,
    )


def spawn_bwrap_namespace(
    command: list[str],
    *,
    die_with_parent: bool = True,
    bwrap_path: str = "/usr/bin/bwrap",
    extra_binds: list[str] | None = None,
    cwd: str | None = None,
    info_timeout_s: float = 5.0,
) -> NamespaceInitHandle:
    """Spawn a PID-namespace isolated process using ``bwrap --unshare-pid --as-pid-1
    --info-fd <wfd>`` and return a verified :class:`NamespaceInitHandle`."""
    r_fd, w_fd = os.pipe()
    os.set_inheritable(w_fd, True)
    argv = [
        bwrap_path,
        "--ro-bind",
        "/",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--unshare-pid",
        "--as-pid-1",
    ]
    if die_with_parent:
        argv.append("--die-with-parent")
    if extra_binds:
        argv.extend(extra_binds)
    argv.extend(["--info-fd", str(w_fd), "--", *command])
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            argv,
            pass_fds=(w_fd,),
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    finally:
        os.close(w_fd)
    chunks: list[bytes] = []
    deadline = time.monotonic() + info_timeout_s
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError("namespace_info_timeout")
            readable, _, _ = select.select([r_fd], [], [], min(left, 0.2))
            if not readable:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(r_fd, 4096)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(r_fd)
    try:
        info = _loads_strict(b"".join(chunks))
        if not isinstance(info, dict):
            raise ValueError("namespace init info must be a JSON object")
        init_pid = int(info["child-pid"])
        ns_id = int(info["pid-namespace"])
        handle = verify_namespace_init(init_pid, ns_id)
        handle.wrapper = proc
        return handle
    except BaseException:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        raise


# -- Versioned adapter protocol: openshell_laneexec.v1 (Plan v19 §1 & §2) ----------------


@dataclass(frozen=True)
class RenewRequest:
    lease_id: str
    generation: str
    sandbox_id: str
    renewal_op_id: str
    expected_renewal_seq: int
    op_deadline_coord: float
    max_grant_coord_expires_at: float


@dataclass(frozen=True)
class RenewReply:
    ok: bool
    code: str | None = None
    lease_id: str = ""
    generation: str = ""
    sandbox_id: str = ""
    renewal_op_id: str = ""
    expected_renewal_seq: int = -1
    granted_coord_expires_at: float = 0.0
    rem_s: float = 0.0
    coord_now: float = 0.0
    lifetime_exceeded: bool = False


def _safe_finite_float(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        out = float(val)
    except OverflowError:
        return None
    return out if math.isfinite(out) else None


@dataclass(frozen=True)
class KillResult:
    ok: bool
    writers_ended: bool
    init_pidfd_exited: bool
    coord_now: float
    code: str | None = None


@dataclass(frozen=True)
class UploadResult:
    outcome: str  # "uploaded" | "confirmed_empty" | "unknown" | "duplicate_binding"
    code: str | None = None
    seed_reason: str | None = None
    rollback_cause: str | None = None


@dataclass(frozen=True)
class ExecOutcome:
    exit_code: int | None
    termination_reason: str  # "completed" | "cancelled" | "timed_out" | "failed_to_start" | "uncertain"
    termination_by: str | None = None
    code: str | None = None
    result_bytes: bytes | None = None
    patch_bytes: bytes | None = None
    proposal: ProposalReturn | None = None
    writers_ended: bool | None = None
    init_pidfd_exited: bool | None = None
    worker_invocations: int = 1
    lifetime_exceeded: bool = False
    worker_handoff: WorkerHandoff | None = None


class OpenShellRemoteEffects(Protocol):
    protocol_version: str

    def restriction_manifest_bytes(
        self, req: LaunchRequest, paths: PreparedPaths, template: object
    ) -> bytes: ...

    def helper_pin(self) -> tuple[str, str]: ...

    def open_generation(
        self,
        *,
        lease_id: str,
        generation: str,
        sandbox_id: str,
        ttl_s: float,
        skew_s: float,
        lease_max_life_end: float,
    ) -> tuple[float, float, float]:
        """Return ``(initial_coord_expires_at, initial_rem_s, coord_now)``."""
        ...

    def upload_staged(
        self,
        *,
        lease_id: str,
        generation: str,
        run_id: str,
        staged_tree_fd: int,
        staged_scratch_fd: int,
        snapshot_sha256: str,
        seed_sha256: str | None,
    ) -> UploadResult: ...

    def renew_lease(self, request: RenewRequest, *, timeout_s: float) -> RenewReply: ...

    def kill_lease(
        self, lease_id: str, generation: str, *, deadline: float | None = None
    ) -> KillResult: ...

    def exec_and_wait(
        self,
        *,
        lease_id: str,
        generation: str,
        argv: list[str],
        helper_path: str,
        helper_digest: str,
        manifest_bytes: bytes,
        bridge_forwarder: OpenShellBridgeForwarder | None,
        cancelled: threading.Event,
        fenced: threading.Event,
        timeout_s: float,
    ) -> ExecOutcome: ...

    def status(self, lease_id: str, generation: str) -> dict[str, object]: ...

    def abort_or_cancel(self, lease_id: str, generation: str) -> None: ...


# -- 3-State On-Disk Renewal Store (Plan v19 §2.3) ---------------------------------------


def _write_temp_and_fsync(directory: Path, name: str, payload: Mapping[str, object]) -> Path:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    tmp = directory / f".{name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.close(fd)
    return tmp


class RemoteRenewalStore:
    """Explicit 3-state on-disk persistence in ``<launch_root>/remote/<generation>.json``.

    States:
      - **State A (IDLE)**: ``pending is None``.
      - **State B (PENDING_INFLIGHT)**: ``pending = {..., candidate: None}``, ``confirmed`` unchanged.
      - **State C (PENDING_CANDIDATE)**: ``pending = {..., candidate: {...}}``, ``confirmed`` unchanged.

    ``recovery_mono_until`` and ``recovery_coord_until`` are monotonic high-water bounds
    that are NEVER lowered across any state transition (including State C -> State A)."""

    def __init__(
        self,
        lifecycle: PlacementLifecycle,
        *,
        reservation_id: str,
        request_id: str,
        generation: str,
        clock: Callable[[], float],
        hooks: Mapping[str, Callable[[], None]] | None = None,
    ) -> None:
        self.life = lifecycle
        self.reservation_id = reservation_id
        self.request_id = request_id
        self.generation = generation
        self.clock = clock
        self.hooks = dict(hooks or {})
        self.life._launch_prepare()
        self.remote_dir = self.life._launch_dir("remote")
        self.path = self.remote_dir / f"{generation}.json"

    def _hook(self, name: str) -> None:
        cb = self.hooks.get(name)
        if callable(cb):
            cb()

    def init_state_a(
        self,
        *,
        lease_id: str,
        sandbox_id: str,
        ttl_s: float,
        skew_s: float,
        lease_max_life_end: float,
        confirmed_mono_h: float,
        confirmed_coord_expires_at: float,
        coord_clock_anchor: float,
        mono_anchor: float,
    ) -> dict[str, object]:
        confirmed_mono_until = confirmed_mono_h + ttl_s
        state: dict[str, object] = {
            "version": 1,
            "reservation_id": self.reservation_id,
            "request_id": self.request_id,
            "generation": self.generation,
            "lease_id": lease_id,
            "sandbox_id": sandbox_id,
            "boot_id": self.life._boot_id(),
            "ttl_s": float(ttl_s),
            "skew_s": float(skew_s),
            "lease_max_life_end": float(lease_max_life_end),
            "recovery_mono_until": float(confirmed_mono_until),
            "recovery_coord_until": float(confirmed_coord_expires_at),
            "confirmed": {
                "renewal_seq": 0,
                "confirmed_mono_h": float(confirmed_mono_h),
                "confirmed_mono_until": float(confirmed_mono_until),
                "confirmed_coord_expires_at": float(confirmed_coord_expires_at),
                "coord_clock_anchor": float(coord_clock_anchor),
                "mono_anchor": float(mono_anchor),
                "renewals_count": 0,
            },
            "pending": None,
        }
        tmp = _write_temp_and_fsync(self.remote_dir, f"{self.generation}.json", state)
        os.replace(tmp, self.path)
        _fsync_directory(self.remote_dir)
        _fsync_directory(self.life.launch_root)
        return state

    def read(self) -> dict[str, object] | None:
        return self.life.read_remote_state(self.generation)

    def _commit_guarded(
        self,
        payload: Mapping[str, object],
        *,
        horizon: LifetimeHorizon,
        old_cutoff: float,
        after_replace_hook: str | None = None,
        during_fsync_hook: str | None = None,
    ) -> bool:
        """Write & fsync temp OUTSIDE locks, acquire brief ``launch_operation_lock`` to
        verify unfenced & ``< old_cutoff`` + ``os.replace``, then ``fsync(remote_dir)``
        OUTSIDE locks."""
        tmp = _write_temp_and_fsync(self.remote_dir, f"{self.generation}.json", payload)
        replaced = False
        try:
            left = max(0.0, old_cutoff - self.clock())
            if horizon.fenced.is_set() or left <= 0.0:
                return False
            with self.life.launch_operation_lock(
                self.reservation_id, self.generation, timeout_s=min(ANSWER_BOUND_S, left)
            ) as held:
                if not held:
                    return False
                disp = self.life._launch_read("dispositions", self.generation)
                if (
                    horizon.fenced.is_set()
                    or (disp is not None and disp.get("fenced") is True)
                    or self.clock() >= old_cutoff
                ):
                    return False
                os.replace(tmp, self.path)
                replaced = True
        finally:
            if not replaced:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        if after_replace_hook:
            self._hook(after_replace_hook)
        if during_fsync_hook:
            self._hook(during_fsync_hook)
        _fsync_directory(self.remote_dir)
        return True

    def write_state_b(
        self,
        current: Mapping[str, object],
        *,
        horizon: LifetimeHorizon,
        old_cutoff: float,
        renewal_op_id: str,
        expected_renewal_seq: int,
        send_mono: float,
        pending_renewal_mono_until: float,
        pending_renewal_coord_until: float,
        op_deadline_coord: float,
    ) -> dict[str, object] | None:
        nxt = dict(current)
        nxt["recovery_mono_until"] = max(
            float(current["recovery_mono_until"]), float(pending_renewal_mono_until)
        )
        nxt["recovery_coord_until"] = max(
            float(current["recovery_coord_until"]), float(pending_renewal_coord_until)
        )
        nxt["pending"] = {
            "renewal_op_id": renewal_op_id,
            "expected_renewal_seq": int(expected_renewal_seq),
            "send_mono": float(send_mono),
            "pending_renewal_mono_until": float(pending_renewal_mono_until),
            "pending_renewal_coord_until": float(pending_renewal_coord_until),
            "op_deadline_coord": float(op_deadline_coord),
            "candidate": None,
        }
        ok = self._commit_guarded(nxt, horizon=horizon, old_cutoff=old_cutoff)
        if ok:
            self._hook("after_state_b")
            return nxt
        return None

    def write_state_c(
        self,
        current: Mapping[str, object],
        *,
        horizon: LifetimeHorizon,
        old_cutoff: float,
        candidate: Mapping[str, object],
    ) -> dict[str, object] | None:
        pending = dict(current["pending"])  # type: ignore[arg-type]
        pending["candidate"] = dict(candidate)
        nxt = dict(current)
        # Keep `confirmed` UNCHANGED (old heartbeat) while candidate is pending!
        nxt["pending"] = pending
        nxt["recovery_mono_until"] = max(
            float(current["recovery_mono_until"]),
            float(pending["pending_renewal_mono_until"]),
            float(candidate["new_mono_until"]),
        )
        nxt["recovery_coord_until"] = max(
            float(current["recovery_coord_until"]),
            float(pending["pending_renewal_coord_until"]),
            float(candidate["new_coord_expires_at"]),
        )
        ok = self._commit_guarded(
            nxt,
            horizon=horizon,
            old_cutoff=old_cutoff,
            after_replace_hook="after_state_c_replace",
        )
        if ok:
            self._hook("after_state_c_fsync")
            return nxt
        return None

    def commit_state_a(
        self,
        current: Mapping[str, object],
        *,
        horizon: LifetimeHorizon,
        old_cutoff: float,
    ) -> dict[str, object] | None:
        pending = current["pending"]
        assert isinstance(pending, Mapping) and isinstance(pending.get("candidate"), Mapping)
        cand = pending["candidate"]
        nxt = dict(current)
        # NEVER lower recovery_mono_until or recovery_coord_until!
        nxt["recovery_mono_until"] = max(
            float(current["recovery_mono_until"]),
            float(pending["pending_renewal_mono_until"]),
            float(cand["new_mono_until"]),
        )
        nxt["recovery_coord_until"] = max(
            float(current["recovery_coord_until"]),
            float(pending["pending_renewal_coord_until"]),
            float(cand["new_coord_expires_at"]),
        )
        nxt["confirmed"] = {
            "renewal_seq": int(cand["renewal_seq"]),
            "confirmed_mono_h": float(cand["new_mono_h"]),
            "confirmed_mono_until": float(cand["new_mono_until"]),
            "confirmed_coord_expires_at": float(cand["new_coord_expires_at"]),
            "coord_clock_anchor": float(cand["coord_clock_anchor"]),
            "mono_anchor": float(cand["mono_anchor"]),
            "renewals_count": int(cand["renewals_count"]),
        }
        nxt["pending"] = None
        ok = self._commit_guarded(
            nxt,
            horizon=horizon,
            old_cutoff=old_cutoff,
            after_replace_hook="after_state_a_replace",
            during_fsync_hook="during_state_a_fsync",
        )
        return nxt if ok else None


# -- Watchdog + Renewal Controller (Plan v19 §2.1–§2.4) ----------------------------------


class RemoteRenewalController:
    """Runs the lock-free watchdog teardown dispatcher and the bounded renewal loop."""

    def __init__(
        self,
        *,
        lifecycle: PlacementLifecycle,
        store: RemoteRenewalStore,
        horizon: LifetimeHorizon,
        remote: OpenShellRemoteEffects,
        lease_id: str,
        sandbox_id: str,
        reservation_id: str,
        request_id: str,
        generation: str,
        initial_state: dict[str, object],
        clock: Callable[[], float],
        on_fence: Callable[[], None] | None = None,
        on_lifetime_exceeded: Callable[[], None] | None = None,
        poll_interval_s: float = 0.01,
        before_accept_hook: Callable[[], None] | None = None,
    ) -> None:
        self.life = lifecycle
        self.store = store
        self.horizon = horizon
        self.remote = remote
        self.lease_id = lease_id
        self.sandbox_id = sandbox_id
        self.reservation_id = reservation_id
        self.request_id = request_id
        self.generation = generation
        self._state_doc = dict(initial_state)
        self.clock = clock
        self._on_fence = on_fence
        self._on_lifetime_exceeded = on_lifetime_exceeded
        self._poll_interval_s = poll_interval_s
        self._before_accept_hook = before_accept_hook
        self.stop = threading.Event()
        self.lifetime_exceeded = threading.Event()
        self.teardown_dispatched = threading.Event()
        self.kill_result: KillResult | None = None
        self._teardown_thread: threading.Thread | None = None
        self._watchdog_thread: threading.Thread | None = None
        self._renew_thread: threading.Thread | None = None

    def dispatch_lock_free_teardown(self, *, deadline: float) -> None:
        """Immediately dispatch ``kill_lease`` on a dedicated teardown thread with ZERO
        transport ``_state_lock`` and ZERO filesystem locks, then run async abort/fence."""
        if self.teardown_dispatched.is_set():
            return
        self.teardown_dispatched.set()

        def _teardown() -> None:
            try:
                self.kill_result = self.remote.kill_lease(
                    self.lease_id, self.generation, deadline=deadline
                )
            except Exception:
                self.kill_result = KillResult(False, False, False, 0.0, "kill_failed")
            if callable(self._on_fence):
                try:
                    self._on_fence()
                except Exception:
                    pass
            try:
                self.remote.abort_or_cancel(self.lease_id, self.generation)
            except Exception:
                pass
            try:
                self.life.fence_launch(
                    self.reservation_id,
                    self.request_id,
                    self.generation,
                    cause="renewal_lost",
                    deadline=deadline,
                )
            except Exception:
                pass

        self._teardown_thread = threading.Thread(
            target=_teardown, name=f"openshell-teardown-{self.generation[:8]}", daemon=True
        )
        self._teardown_thread.start()

    def _watchdog_loop(self) -> None:
        while not self.stop.is_set() and not self.horizon.fenced.is_set():
            fenced_now, fenced_h, cutoff = self.horizon.try_fence_at_cutoff_detail()
            if fenced_now:
                # Strictly lock-free teardown dispatch BEFORE any _state_lock / fs locks,
                # using the exact confirmed_h captured atomically inside _horizon_lock!
                self.dispatch_lock_free_teardown(deadline=fenced_h + self.horizon.ttl_s)
                return
            remaining = cutoff - self.clock()
            self.stop.wait(min(self._poll_interval_s, max(0.0, remaining)))

    def renew_once_for_current_window(self) -> bool:
        """Execute one bounded renewal attempt for the current confirmed window."""
        state_name, epoch, old_h, old_cutoff, _ = self.horizon.snapshot()
        if state_name != "ACTIVE" or self.stop.is_set():
            return False
        T = self.horizon.ttl_s
        skew = self.horizon.skew_s
        confirmed = self._state_doc["confirmed"]
        assert isinstance(confirmed, Mapping)
        old_seq = int(confirmed["renewal_seq"])
        old_count = int(confirmed["renewals_count"])
        confirmed_coord_exp = float(confirmed["confirmed_coord_expires_at"])
        c0 = float(confirmed["coord_clock_anchor"])
        m0 = float(confirmed["mono_anchor"])
        lease_max_life_end = float(self._state_doc["lease_max_life_end"])

        # Re-use per-window renewal_op_id across retries within this window so retries
        # are idempotent at the coordinator (E8-1).
        pending = self._state_doc.get("pending")
        if (
            isinstance(pending, Mapping)
            and int(pending.get("expected_renewal_seq", -1)) == old_seq
            and isinstance(pending.get("renewal_op_id"), str)
        ):
            op_id = str(pending["renewal_op_id"])
            send_mono = float(pending["send_mono"])
            op_deadline_coord = float(pending["op_deadline_coord"])
            max_grant_coord = float(pending["pending_renewal_coord_until"])
        else:
            send_mono = self.clock()
            if send_mono >= old_cutoff:
                return False
            dt_send = max(0.0, send_mono - m0)
            op_id = secrets.token_hex(16)
            op_deadline_coord = min(
                confirmed_coord_exp - T / 3.0,
                c0 + (old_cutoff - m0) - skew,
            )
            max_grant_coord = min(
                lease_max_life_end,
                c0 + dt_send + T - 2.0 * skew,
                confirmed_coord_exp + T / 3.0,
            )
            pending_mono_until = send_mono + T
            doc_b = self.store.write_state_b(
                self._state_doc,
                horizon=self.horizon,
                old_cutoff=old_cutoff,
                renewal_op_id=op_id,
                expected_renewal_seq=old_seq,
                send_mono=send_mono,
                pending_renewal_mono_until=pending_mono_until,
                pending_renewal_coord_until=max_grant_coord,
                op_deadline_coord=op_deadline_coord,
            )
            if doc_b is None:
                return False
            self._state_doc = doc_b

        rpc_budget = min(T / 3.0, max(0.0, old_cutoff - self.clock()))
        if rpc_budget <= 0.0:
            return False
        req = RenewRequest(
            lease_id=self.lease_id,
            generation=self.generation,
            sandbox_id=self.sandbox_id,
            renewal_op_id=op_id,
            expected_renewal_seq=old_seq,
            op_deadline_coord=op_deadline_coord,
            max_grant_coord_expires_at=max_grant_coord,
        )
        try:
            reply = self.remote.renew_lease(req, timeout_s=rpc_budget)
        except Exception:
            return False
        t_recv = self.clock()
        # Validate reply type, exact identity, and strict runtime field types (including
        # finite numeric fields, guarding against huge-int OverflowError) FIRST before
        # inspecting lifetime_exceeded or firing any callback.
        if (
            not isinstance(reply, RenewReply)
            or type(reply.ok) is not bool
            or type(reply.lifetime_exceeded) is not bool
            or (reply.code is not None and type(reply.code) is not str)
            or type(reply.expected_renewal_seq) is not int
            or type(reply.lease_id) is not str
            or type(reply.generation) is not str
            or type(reply.sandbox_id) is not str
            or type(reply.renewal_op_id) is not str
            or reply.lease_id != self.lease_id
            or reply.generation != self.generation
            or reply.sandbox_id != self.sandbox_id
            or reply.renewal_op_id != op_id
            or reply.expected_renewal_seq != old_seq
        ):
            return False
        rem_s = _safe_finite_float(reply.rem_s)
        granted_exp = _safe_finite_float(reply.granted_coord_expires_at)
        coord_now = _safe_finite_float(reply.coord_now)
        if rem_s is None or granted_exp is None or coord_now is None:
            return False
        if reply.lifetime_exceeded:
            if reply.ok:
                return False
            self.lifetime_exceeded.set()
            if callable(self._on_lifetime_exceeded):
                self._on_lifetime_exceeded()
            return False
        if (
            not reply.ok
            or t_recv >= old_cutoff
            or not (0.0 < rem_s <= T - skew)
            or not (granted_exp <= max_grant_coord + 1e-9)
        ):
            return False

        new_h = t_recv + rem_s + skew - T
        if not (math.isfinite(new_h) and new_h <= t_recv + 1e-9 and new_h > old_h):
            return False
        new_cutoff = new_h + 2.0 * (T / 3.0)
        new_mono_until = new_h + T
        new_c0 = granted_exp - rem_s
        candidate = {
            "renewal_seq": old_seq + 1,
            "new_mono_h": new_h,
            "new_mono_until": new_mono_until,
            "new_coord_expires_at": granted_exp,
            "coord_clock_anchor": new_c0,
            "mono_anchor": t_recv,
            "renewals_count": old_count + 1,
        }
        doc_c = self.store.write_state_c(
            self._state_doc,
            horizon=self.horizon,
            old_cutoff=old_cutoff,
            candidate=candidate,
        )
        if doc_c is None:
            return False
        self._state_doc = doc_c
        if callable(self._before_accept_hook):
            self._before_accept_hook()
        # Atomic compare-and-transition sampling clock() strictly inside _horizon_lock!
        # Only promote State C -> State A AFTER atomic acceptance succeeds so a rejected late
        # renewal NEVER overwrites durable confirmed heartbeat (disk stays in conservative State C).
        if not self.horizon.try_accept_renewal(
            expected_epoch=epoch, new_h=new_h, new_cutoff=new_cutoff
        ):
            return False
        doc_a = self.store.commit_state_a(
            self._state_doc,
            horizon=self.horizon,
            old_cutoff=new_cutoff,
        )
        if doc_a is not None:
            self._state_doc = doc_a
        return True

    def _renew_loop(self) -> None:
        third = self.horizon.ttl_s / 3.0
        while not self.stop.is_set() and not self.horizon.fenced.is_set() and not self.lifetime_exceeded.is_set():
            _, _, h, cutoff, _ = self.horizon.snapshot()
            wait_s = h + third - self.clock()
            if wait_s > 0:
                self.stop.wait(min(self._poll_interval_s, wait_s))
                continue
            if self.stop.is_set() or self.horizon.fenced.is_set():
                return
            if self.clock() >= cutoff:
                if self.horizon.try_fence_at_cutoff():
                    self.dispatch_lock_free_teardown(deadline=h + self.horizon.ttl_s)
                return
            if self.renew_once_for_current_window():
                continue
            if self.stop.is_set() or self.horizon.fenced.is_set() or self.lifetime_exceeded.is_set():
                return
            self.stop.wait(min(self._poll_interval_s, max(0.0, cutoff - self.clock())))

    def start(self) -> None:
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, name=f"openshell-wd-{self.generation[:8]}", daemon=True
        )
        self._renew_thread = threading.Thread(
            target=self._renew_loop, name=f"openshell-ren-{self.generation[:8]}", daemon=True
        )
        self._watchdog_thread.start()
        self._renew_thread.start()

    def close(self, *, join_timeout_s: float = 2.0) -> None:
        self.stop.set()
        for t in (self._watchdog_thread, self._renew_thread, self._teardown_thread):
            if t is not None and t.is_alive():
                t.join(timeout=join_timeout_s)


# -- Offline Fake Coordinator & Client (`openshell_laneexec.v1`, test-only) --------------


@dataclass
class _CoordinatorGeneration:
    lease_id: str
    generation: str
    sandbox_id: str
    ttl_s: float
    skew_s: float
    lease_max_life_end: float
    coord_not_after: float
    renewal_seq: int = 0
    closing: bool = False
    admission_closed: bool = False
    state: str = "active"
    applied_ops: dict[str, float] = None  # type: ignore[assignment]
    ns_handle: NamespaceInitHandle | None = None
    exec_count: int = 0
    uploaded_tree: dict[str, bytes] = None  # type: ignore[assignment]
    uploaded_scratch: dict[str, bytes] = None  # type: ignore[assignment]
    cleanup_debt: bool = False
    exec_in_flight: bool = False
    kill_event: threading.Event = None  # type: ignore[assignment]
    lock: threading.Lock = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.applied_ops is None:
            self.applied_ops = {}
        if self.uploaded_tree is None:
            self.uploaded_tree = {}
        if self.uploaded_scratch is None:
            self.uploaded_scratch = {}
        if self.kill_event is None:
            self.kill_event = threading.Event()
        if self.lock is None:
            self.lock = threading.Lock()


def _read_dir_tree_from_fd(root_fd: int) -> dict[str, bytes]:
    """Read regular files strictly through an open directory descriptor (never re-opening
    any external source path)."""
    files: dict[str, bytes] = {}

    def _walk(dir_fd: int, prefix: str) -> None:
        for name in sorted(os.listdir(dir_fd)):
            rel = f"{prefix}/{name}" if prefix else name
            st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
                try:
                    _walk(child_fd, rel)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(st.st_mode):
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
                try:
                    with os.fdopen(fd, "rb") as stream:
                        files[rel] = stream.read()
                except BaseException:
                    raise
            elif stat.S_ISLNK(st.st_mode):
                files[rel] = b"symlink:" + os.readlink(name, dir_fd=dir_fd).encode("utf-8")

    _walk(root_fd, "")
    return files


class FakeOpenShellCoordinator:
    """Offline test-only coordinator implementing ``openshell_laneexec.v1`` (E8-3).

    Constructed exclusively by tests; never reachable from shipped configuration."""

    protocol_version = LANEEXEC_OPENSHELL_PROTOCOL

    def __init__(
        self,
        *,
        coord_clock: Callable[[], float] = time.monotonic,
        helper_path: str = "/usr/libexec/agent-toolkit/landlock-exec",
        helper_digest: str | None = None,
        manifest_bytes: bytes = b'{"version":1,"policy":"openshell-laneexec-fixture"}',
        upload_fault: UploadResult | None = None,
        renew_fault: Callable[[RenewRequest, _CoordinatorGeneration], RenewReply | None] | None = None,
        exec_runner: Callable[..., ExecOutcome] | None = None,
        use_real_bwrap_namespace: bool = False,
        bwrap_child_cmd: list[str] | None = None,
        swallow_renew_failure_mutation: bool = False,
        rollback_unknown_upload_mutation: bool = False,
        upload_from_source_mutation: Path | None = None,
    ) -> None:
        self.coord_clock = coord_clock
        self._helper_path = helper_path
        self._helper_digest = helper_digest or ("a" * 64)
        self._manifest_bytes = bytes(manifest_bytes)
        self.upload_fault = upload_fault
        self.renew_fault = renew_fault
        self.exec_runner = exec_runner
        self.use_real_bwrap_namespace = bool(use_real_bwrap_namespace)
        self.bwrap_child_cmd = list(bwrap_child_cmd) if bwrap_child_cmd is not None else None
        # Explicit mutation-control switches (used strictly by SL-9 negative controls).
        self.swallow_renew_failure_mutation = swallow_renew_failure_mutation
        self.rollback_unknown_upload_mutation = rollback_unknown_upload_mutation
        self.upload_from_source_mutation = upload_from_source_mutation
        self._generations: dict[tuple[str, str], _CoordinatorGeneration] = {}
        self._registry_lock = threading.Lock()
        self.kill_calls: list[tuple[str, str]] = []
        self.renew_calls: list[RenewRequest] = []
        self.exec_calls: list[dict[str, object]] = []
        self.upload_calls: int = 0

    def restriction_manifest_bytes(
        self, req: LaunchRequest, paths: PreparedPaths, template: object
    ) -> bytes:
        return self._manifest_bytes

    def helper_pin(self) -> tuple[str, str]:
        return self._helper_path, self._helper_digest

    def fixture_image_runtime(self, _image: object) -> dict[str, object]:
        return {
            "version": 3,
            "helper": {
                "path": self._helper_path,
                "version": 1,
                "sha256": self._helper_digest,
            },
            "node": {
                "path": "/opt/node/bin/node",
                "sha256": "b" * 64,
            },
            "launcher": {
                "path": "/opt/toolkit",
                "files": {"runner.mjs": "c" * 64},
            },
            "trees": ["/opt/node", "/opt/toolkit"],
        }

    def get_generation(self, lease_id: str, generation: str) -> _CoordinatorGeneration | None:
        with self._registry_lock:
            return self._generations.get((lease_id, generation))

    def open_generation(
        self,
        *,
        lease_id: str,
        generation: str,
        sandbox_id: str,
        ttl_s: float,
        skew_s: float,
        lease_max_life_end: float,
    ) -> tuple[float, float, float]:
        now = self.coord_clock()
        initial_expiry = min(now + (ttl_s - skew_s), lease_max_life_end)
        gen = _CoordinatorGeneration(
            lease_id=lease_id,
            generation=generation,
            sandbox_id=sandbox_id,
            ttl_s=float(ttl_s),
            skew_s=float(skew_s),
            lease_max_life_end=float(lease_max_life_end),
            coord_not_after=initial_expiry,
        )
        with self._registry_lock:
            self._generations[(lease_id, generation)] = gen
        return initial_expiry, initial_expiry - now, now

    def upload_staged(
        self,
        *,
        lease_id: str,
        generation: str,
        run_id: str,
        staged_tree_fd: int,
        staged_scratch_fd: int,
        snapshot_sha256: str,
        seed_sha256: str | None,
    ) -> UploadResult:
        self.upload_calls += 1
        gen = self.get_generation(lease_id, generation)
        if gen is None:
            return UploadResult("confirmed_empty", "sandbox_launch_upload_refused", rollback_cause="upload_refused_empty")
        with gen.lock:
            if gen.closing or gen.admission_closed:
                return UploadResult("confirmed_empty", "sandbox_launch_upload_refused", rollback_cause="upload_refused_empty")
            if self.upload_fault is not None:
                return self.upload_fault
            if self.upload_from_source_mutation is not None:
                # Mutation control ONLY: reads original source path instead of staged_fd!
                mut_files: dict[str, bytes] = {}
                root = Path(self.upload_from_source_mutation)
                for p in sorted(root.rglob("*")):
                    if p.is_file():
                        mut_files[p.relative_to(root).as_posix()] = p.read_bytes()
                gen.uploaded_tree = mut_files
            else:
                gen.uploaded_tree = _read_dir_tree_from_fd(staged_tree_fd)
            gen.uploaded_scratch = _read_dir_tree_from_fd(staged_scratch_fd)
            return UploadResult("uploaded")

    def _enforce_expiry(self, gen: _CoordinatorGeneration) -> bool:
        """Coordinator-side expiry enforcement: if ``coord_clock() >= coord_not_after``
        or ``>= lease_max_life_end``, close admission, mark expired, signal kill_event,
        and kill any attached namespace outside ``gen.lock``."""
        now = self.coord_clock()
        ns_to_kill: NamespaceInitHandle | None = None
        expired = False
        with gen.lock:
            if now >= gen.coord_not_after or now >= gen.lease_max_life_end:
                expired = True
                gen.closing = True
                gen.admission_closed = True
                if gen.state == "active":
                    gen.state = "lifetime_exceeded" if now >= gen.lease_max_life_end else "expired"
                gen.kill_event.set()
                ns_to_kill = gen.ns_handle
        if ns_to_kill is not None and not ns_to_kill.exited():
            ns_to_kill.kill_namespace()
        return expired

    def renew_lease(self, request: RenewRequest, *, timeout_s: float) -> RenewReply:
        self.renew_calls.append(request)
        gen = self.get_generation(request.lease_id, request.generation)
        if gen is None:
            return RenewReply(
                ok=False,
                code="unknown_lease",
                lease_id=request.lease_id,
                generation=request.generation,
                sandbox_id=request.sandbox_id,
                renewal_op_id=request.renewal_op_id,
                expected_renewal_seq=request.expected_renewal_seq,
            )
        with gen.lock:
            now = self.coord_clock()
            if self.renew_fault is not None:
                injected = self.renew_fault(request, gen)
                if injected is not None:
                    return injected
            if gen.closing or gen.admission_closed:
                return RenewReply(
                    ok=False,
                    code="lease_fenced",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    coord_now=now,
                )
            if now >= gen.lease_max_life_end:
                gen.state = "lifetime_exceeded"
                gen.closing = True
                gen.admission_closed = True
                gen.kill_event.set()
                return RenewReply(
                    ok=False,
                    code="lifetime_exceeded",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    coord_now=now,
                    lifetime_exceeded=True,
                )
            if now >= gen.coord_not_after:
                gen.state = "expired"
                gen.closing = True
                gen.admission_closed = True
                gen.kill_event.set()
                return RenewReply(
                    ok=False,
                    code="expired",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    coord_now=now,
                    lifetime_exceeded=False,
                )
            # Idempotent replay for the exact renewal_op_id (never re-extends!).
            if request.renewal_op_id in gen.applied_ops:
                stored = gen.applied_ops[request.renewal_op_id]
                rem = max(0.0, stored - now)
                return RenewReply(
                    ok=rem > 0.0,
                    code=None if rem > 0.0 else "expired",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    granted_coord_expires_at=stored,
                    rem_s=rem,
                    coord_now=now,
                )
            if request.expected_renewal_seq != gen.renewal_seq:
                return RenewReply(
                    ok=False,
                    code="renewal_seq_mismatch",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    coord_now=now,
                )
            # Strict `<` coordinator-side admission deadline (Plan v19 §2.1)!
            if now >= request.op_deadline_coord:
                return RenewReply(
                    ok=False,
                    code="renewal_deadline_exceeded",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    coord_now=now,
                )
            # All 3 E8-1 limits enforced simultaneously:
            target_expiry = min(
                now + (gen.ttl_s - gen.skew_s),
                gen.coord_not_after + gen.ttl_s / 3.0,
                request.max_grant_coord_expires_at,
                gen.lease_max_life_end,
            )
            if target_expiry <= now or target_expiry <= gen.coord_not_after:
                return RenewReply(
                    ok=False,
                    code="lifetime_exceeded" if now + 1e-6 >= gen.lease_max_life_end else "renewal_capped",
                    lease_id=gen.lease_id,
                    generation=gen.generation,
                    sandbox_id=gen.sandbox_id,
                    renewal_op_id=request.renewal_op_id,
                    expected_renewal_seq=request.expected_renewal_seq,
                    coord_now=now,
                    lifetime_exceeded=(gen.coord_not_after >= gen.lease_max_life_end - 1e-9),
                )
            gen.applied_ops[request.renewal_op_id] = target_expiry
            gen.renewal_seq += 1
            gen.coord_not_after = target_expiry
            return RenewReply(
                ok=True,
                lease_id=gen.lease_id,
                generation=gen.generation,
                sandbox_id=gen.sandbox_id,
                renewal_op_id=request.renewal_op_id,
                expected_renewal_seq=request.expected_renewal_seq,
                granted_coord_expires_at=target_expiry,
                rem_s=target_expiry - now,
                coord_now=now,
            )

    def kill_lease(
        self, lease_id: str, generation: str, *, deadline: float | None = None
    ) -> KillResult:
        self.kill_calls.append((lease_id, generation))
        gen = self.get_generation(lease_id, generation)
        now = self.coord_clock()
        if gen is None:
            return KillResult(True, True, True, now)
        with gen.lock:
            gen.closing = True
            gen.admission_closed = True
            gen.state = "killed"
            gen.kill_event.set()
            ns = gen.ns_handle
        for _ in range(3):
            if ns is not None:
                ns.kill_namespace()
                wait_s = 1.0 if deadline is None else max(0.0, min(1.0, deadline - self.coord_clock()))
                ns_exited = ns.wait_exited(wait_s)
            else:
                ns_exited = True
            with gen.lock:
                current_ns = gen.ns_handle
                if current_ns is not ns:
                    # A namespace was attached (or replaced) after our snapshot; kill & check it too.
                    ns = current_ns
                    exited = False
                    gen.cleanup_debt = True
                    continue
                # Never claim exited while an exec is still in flight or namespace is alive.
                exited = ns_exited and (not gen.exec_in_flight) and (current_ns is None or current_ns.exited())
                gen.cleanup_debt = not exited
                break
        return KillResult(
            ok=exited,
            writers_ended=exited,
            init_pidfd_exited=exited,
            coord_now=self.coord_clock(),
            code=None if exited else "namespace_still_alive",
        )

    def can_audit_return(self, lease_id: str, generation: str) -> bool:
        gen = self.get_generation(lease_id, generation)
        if gen is None:
            return False
        self._enforce_expiry(gen)
        with gen.lock:
            if gen.exec_in_flight:
                gen.cleanup_debt = True
                return False
            if gen.ns_handle is not None and not gen.ns_handle.exited():
                gen.cleanup_debt = True
                return False
            gen.cleanup_debt = False
            return True

    def can_readmit(self, lease_id: str, generation: str) -> bool:
        gen = self.get_generation(lease_id, generation)
        if gen is None:
            return True
        self._enforce_expiry(gen)
        with gen.lock:
            if gen.exec_in_flight:
                gen.cleanup_debt = True
                return False
            if gen.ns_handle is not None and not gen.ns_handle.exited():
                gen.cleanup_debt = True
                return False
            if gen.state == "active" and self.coord_clock() < gen.coord_not_after:
                return False
            gen.cleanup_debt = False
            return True

    def attach_namespace(self, lease_id: str, generation: str, handle: NamespaceInitHandle) -> None:
        gen = self.get_generation(lease_id, generation)
        if gen is None:
            raise ValueError("unknown generation")
        with gen.lock:
            gen.ns_handle = handle

    def status(self, lease_id: str, generation: str) -> dict[str, object]:
        gen = self.get_generation(lease_id, generation)
        now = self.coord_clock()
        if gen is None:
            return {
                "state": "gone",
                "writers_ended": False,
                "init_pidfd_exited": False,
                "coord_now": now,
                "coord_observed_expiry": None,
            }
        self._enforce_expiry(gen)
        with gen.lock:
            if gen.ns_handle is not None:
                exited = (not gen.exec_in_flight) and gen.ns_handle.exited()
                gen.cleanup_debt = not exited
            else:
                exited = (not gen.exec_in_flight) and (
                    gen.closing or gen.state in ("killed", "expired", "lifetime_exceeded")
                )
            st = gen.state
            if st == "active" and now >= gen.coord_not_after:
                st = "expired"
            return {
                "state": st,
                "writers_ended": exited,
                "init_pidfd_exited": exited,
                "coord_now": now,
                "coord_observed_expiry": gen.coord_not_after,
                "cleanup_debt": gen.cleanup_debt,
            }

    def exec_and_wait(
        self,
        *,
        lease_id: str,
        generation: str,
        argv: list[str],
        helper_path: str,
        helper_digest: str,
        manifest_bytes: bytes,
        bridge_forwarder: OpenShellBridgeForwarder | None,
        cancelled: threading.Event,
        fenced: threading.Event,
        timeout_s: float,
    ) -> ExecOutcome:
        gen = self.get_generation(lease_id, generation)
        if gen is None:
            return ExecOutcome(None, "failed_to_start", "harness", "sandbox_launch_refused", worker_invocations=0)
        if self._enforce_expiry(gen):
            return ExecOutcome(
                None,
                "cancelled",
                "harness",
                "sandbox_launch_liveness_lost",
                writers_ended=self.can_audit_return(lease_id, generation),
                init_pidfd_exited=self.can_audit_return(lease_id, generation),
                worker_invocations=0,
            )
        with gen.lock:
            now = self.coord_clock()
            if now >= gen.coord_not_after or now >= gen.lease_max_life_end:
                gen.closing = True
                gen.admission_closed = True
                gen.state = "expired"
                return ExecOutcome(None, "cancelled", "harness", "sandbox_launch_liveness_lost", worker_invocations=0)
            if gen.closing or gen.admission_closed or gen.exec_count > 0:
                return ExecOutcome(None, "failed_to_start", "harness", "sandbox_launch_exec_claimed", worker_invocations=0)
            gen.exec_count += 1
            gen.exec_in_flight = True
        expiry_stop = threading.Event()
        auto_ns: NamespaceInitHandle | None = None
        watcher: threading.Thread | None = None
        try:
            self.exec_calls.append(
                {
                    "lease_id": lease_id,
                    "generation": generation,
                    "argv": list(argv),
                    "helper_path": helper_path,
                    "helper_digest": helper_digest,
                    "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                    "has_bridge": bridge_forwarder is not None,
                }
            )
            if self.use_real_bwrap_namespace and gen.ns_handle is None:
                cmd = self.bwrap_child_cmd or ["/bin/sh", "-c", "sleep 30"]
                auto_ns = spawn_bwrap_namespace(cmd, die_with_parent=False)
                with gen.lock:
                    gen.ns_handle = auto_ns
                    already_closing = gen.closing or gen.state in ("killed", "expired", "lifetime_exceeded")
                if already_closing:
                    auto_ns.kill_namespace()

            def _expiry_watcher() -> None:
                while not expiry_stop.is_set():
                    if self._enforce_expiry(gen):
                        return
                    with gen.lock:
                        still_live_ns = gen.ns_handle is not None and not gen.ns_handle.exited()
                        in_flight = gen.exec_in_flight
                    if not in_flight and not still_live_ns:
                        return
                    expiry_stop.wait(0.01)

            candidate_watcher = threading.Thread(
                target=_expiry_watcher, name=f"coord-expiry-{generation[:8]}", daemon=True
            )
            candidate_watcher.start()
            watcher = candidate_watcher
            if self.exec_runner is not None:
                outcome = self.exec_runner(
                    gen=gen,
                    argv=argv,
                    helper_path=helper_path,
                    helper_digest=helper_digest,
                    manifest_bytes=manifest_bytes,
                    bridge_forwarder=bridge_forwarder,
                    cancelled=cancelled,
                    fenced=fenced,
                    timeout_s=timeout_s,
                )
            else:
                outcome = ExecOutcome(
                    exit_code=0,
                    termination_reason="completed",
                    termination_by=None,
                    code=None,
                    worker_invocations=1,
                )
            return outcome
        finally:
            with gen.lock:
                gen.exec_in_flight = False
                keep_watching = gen.ns_handle is not None and not gen.ns_handle.exited()
            if not keep_watching:
                expiry_stop.set()
                try:
                    if watcher is not None:
                        watcher.join(timeout=1.0)
                finally:
                    self._enforce_expiry(gen)
            else:
                self._enforce_expiry(gen)

    def abort_or_cancel(self, lease_id: str, generation: str) -> None:
        return None


class OpenShellRemoteClient:
    """Client wrapper carrying ``_state_lock`` to verify that watchdog ``kill_lease``
    dispatch NEVER blocks on ``_state_lock`` (Plan v19 §2.4)."""

    protocol_version = LANEEXEC_OPENSHELL_PROTOCOL

    def __init__(self, coordinator: FakeOpenShellCoordinator) -> None:
        self.coordinator = coordinator
        self._state_lock = threading.Lock()
        self.aborted: list[tuple[str, str]] = []

    def restriction_manifest_bytes(self, req: LaunchRequest, paths: PreparedPaths, template: object) -> bytes:
        return self.coordinator.restriction_manifest_bytes(req, paths, template)

    def helper_pin(self) -> tuple[str, str]:
        return self.coordinator.helper_pin()

    def open_generation(self, **kwargs: Any) -> tuple[float, float, float]:
        with self._state_lock:
            return self.coordinator.open_generation(**kwargs)

    def upload_staged(self, **kwargs: Any) -> UploadResult:
        with self._state_lock:
            return self.coordinator.upload_staged(**kwargs)

    def renew_lease(self, request: RenewRequest, *, timeout_s: float) -> RenewReply:
        with self._state_lock:
            return self.coordinator.renew_lease(request, timeout_s=timeout_s)

    def kill_lease(self, lease_id: str, generation: str, *, deadline: float | None = None) -> KillResult:
        # Deliberately NEVER acquires self._state_lock!
        return self.coordinator.kill_lease(lease_id, generation, deadline=deadline)

    def exec_and_wait(self, **kwargs: Any) -> ExecOutcome:
        return self.coordinator.exec_and_wait(**kwargs)

    def status(self, lease_id: str, generation: str) -> dict[str, object]:
        return self.coordinator.status(lease_id, generation)

    def can_audit_return(self, lease_id: str, generation: str) -> bool:
        return self.coordinator.can_audit_return(lease_id, generation)

    def can_readmit(self, lease_id: str, generation: str) -> bool:
        return self.coordinator.can_readmit(lease_id, generation)

    def abort_or_cancel(self, lease_id: str, generation: str) -> None:
        with self._state_lock:
            self.aborted.append((lease_id, generation))
            self.coordinator.abort_or_cancel(lease_id, generation)


# -- SL-9 Entry Point: run_staged (Plan v19 §1–§5) ---------------------------------------


def _refusal_response(req: LaunchRequest, code: str, *, seed_reason: str | None = None) -> LaunchResponse:
    return LaunchResponse(
        request_id=req.request_id,
        reservation_id=req.reservation.reservation_id,
        attempt_id=None,
        state="refused",
        code=code,
        snapshot_reason=None,
        seed_reason=seed_reason,
        admission_diagnostic=None,
        termination=None,
        worker_invocations=0,
        envelope_digest=None,
        scratch_path=None,
        tree_path=None,
        return_=None,
        evidence=None,
        caller_context=dict(req.caller_context),
    )


def _uncertain_response(
    req: LaunchRequest,
    paths: PreparedPaths,
    code: str,
    *,
    envelope_digest: str | None,
    worker_invocations: int = 0,
) -> LaunchResponse:
    return LaunchResponse(
        request_id=req.request_id,
        reservation_id=req.reservation.reservation_id,
        attempt_id=paths.run_id,
        state="uncertain",
        code=code,
        snapshot_reason=None,
        seed_reason=None,
        admission_diagnostic=None,
        termination=None,
        worker_invocations=worker_invocations,
        envelope_digest=envelope_digest,
        scratch_path=paths.scratch_path,
        tree_path=paths.tree_path,
        return_=None,
        evidence=None,
        caller_context=dict(req.caller_context),
    )


def run_staged(
    handoff: Any,
    *,
    staged: Any,
    return_dir: Path,
    lifetime: LaunchLifetime,
    effects: Any = None,
    stage: Path | None = None,
    blobs: Mapping[str, bytes] | None = None,
    recipe: Mapping[str, object] | None = None,
    req: LaunchRequest | None = None,
    paths: PreparedPaths | None = None,
    owner: Mapping[str, object] | None = None,
    cancelled: threading.Event | None = None,
) -> LaunchResponse:
    """Execute one staged OpenShell launch after the exec claim (LANEEXEC SL-9)."""
    from .launch_supervisor import _predicate_releases, _rollback

    if effects is None or req is None or paths is None or recipe is None or blobs is None or owner is None:
        raise ValueError("openshell run_staged requires supervisor context")
    life: PlacementLifecycle = effects.lifecycle
    # Renewal and same-boot recovery MUST share the exact same monotonic clock domain
    # (never mixing wall-clock time.time with time.monotonic).
    clock = life.monotonic_clock
    cancel_ev = cancelled if cancelled is not None else threading.Event()
    envelope_digest = parse_v2(blobs["envelope"]).value["envelope_digest"]
    snap_ev = SnapshotEvidence.from_json(_loads_strict(blobs["snapshot"]))

    remote = effects.remote_effects
    try:
        require_laneexec_protocol(remote)
    except Exception:
        return _uncertain_response(
            req, paths, "sandbox_launch_route_disabled", envelope_digest=envelope_digest
        )

    att = recipe.get("remote_attestation")
    if (
        not isinstance(att, Mapping)
        or "manifest" not in blobs
        or not isinstance(blobs["manifest"], (bytes, bytearray))
        or not blobs["manifest"]
    ):
        return _uncertain_response(
            req, paths, "sandbox_launch_template_refused", envelope_digest=envelope_digest
        )
    manifest_bytes = bytes(blobs["manifest"])
    if hashlib.sha256(manifest_bytes).hexdigest() != att.get("manifest_sha256"):
        return _uncertain_response(
            req, paths, "sandbox_launch_template_refused", envelope_digest=envelope_digest
        )
    try:
        helper_path, helper_digest = remote.helper_pin()
    except Exception:
        return _uncertain_response(
            req, paths, "sandbox_launch_template_refused", envelope_digest=envelope_digest
        )
    argv = list(recipe["argv"])  # type: ignore[arg-type]
    # Enforce exact match with the admitted reviewed image pin & template wrapper chain[0].
    # Templates already place [helper_path, "--policy", {slot: "manifest"}, "--", ...].
    if (
        helper_path != att.get("helper_path")
        or helper_digest != att.get("helper_sha256")
        or not argv
        or argv[0] != helper_path
        or "--policy" not in argv
    ):
        if _rollback(handoff, effects, "upload_refused_empty"):
            return _refusal_response(req, "sandbox_launch_template_refused")
        return _uncertain_response(
            req, paths, "sandbox_placement_lost_after_launch", envelope_digest=envelope_digest
        )

    ttl_s = float(recipe["ttl_s"])  # type: ignore[arg-type]
    skew_s = float(getattr(remote, "skew_s", DEFAULT_SKEW_S))
    if ttl_s < MINIMUM_TTL_S or not (0.0 <= skew_s < ttl_s / 6.0):
        return _uncertain_response(
            req, paths, "sandbox_launch_lifetime_unbounded", envelope_digest=envelope_digest
        )

    lease_id = req.reservation.reservation_id
    sandbox_id = req.reservation.target.name or paths.run_id
    max_life_s = float(getattr(remote, "max_lifetime_s", 3600.0))
    init_coord_exp, init_rem_s, coord_now = remote.open_generation(
        lease_id=lease_id,
        generation=handoff.generation,
        sandbox_id=sandbox_id,
        ttl_s=ttl_s,
        skew_s=skew_s,
        lease_max_life_end=coord_now_plus(remote, max_life_s),
    )
    t_claim = clock()
    initial_h = t_claim + init_rem_s + skew_s - ttl_s
    c0 = init_coord_exp - init_rem_s

    horizon = LifetimeHorizon(
        ttl_s=ttl_s,
        initial_h=initial_h,
        clock=clock,
        skew_s=skew_s,
        fenced_event=lifetime.fenced,
    )
    store = RemoteRenewalStore(
        life,
        reservation_id=handoff.reservation_id,
        request_id=handoff.request_id,
        generation=handoff.generation,
        clock=clock,
        hooks=getattr(remote, "store_hooks", None),
    )
    initial_doc = store.init_state_a(
        lease_id=lease_id,
        sandbox_id=sandbox_id,
        ttl_s=ttl_s,
        skew_s=skew_s,
        lease_max_life_end=coord_now + max_life_s,
        confirmed_mono_h=initial_h,
        confirmed_coord_expires_at=init_coord_exp,
        coord_clock_anchor=c0,
        mono_anchor=t_claim,
    )

    bridge_lost = threading.Event()
    controller = RemoteRenewalController(
        lifecycle=life,
        store=store,
        horizon=horizon,
        remote=remote,
        lease_id=lease_id,
        sandbox_id=sandbox_id,
        reservation_id=handoff.reservation_id,
        request_id=handoff.request_id,
        generation=handoff.generation,
        initial_state=initial_doc,
        clock=clock,
        on_fence=cancel_ev.set,
        on_lifetime_exceeded=cancel_ev.set,
        before_accept_hook=getattr(remote, "before_accept_hook", None),
    )
    controller.start()

    bridge_forwarder: OpenShellBridgeForwarder | None = None
    try:
        # Step 1: Upload strictly from staged_tree_fd and staged_scratch_fd.
        upload = remote.upload_staged(
            lease_id=lease_id,
            generation=handoff.generation,
            run_id=paths.run_id,
            staged_tree_fd=staged.tree_fd,
            staged_scratch_fd=staged.scratch_fd,
            snapshot_sha256=staged.snapshot_sha256,
            seed_sha256=staged.seed_sha256,
        )
        if upload.outcome == "confirmed_empty":
            controller.close()
            cause = upload.rollback_cause or "upload_refused_empty"
            if _rollback(handoff, effects, cause):
                code = upload.code or (
                    "sandbox_launch_seed_refused"
                    if upload.seed_reason == "scratch_unprovisioned"
                    else "sandbox_launch_upload_refused"
                )
                return _refusal_response(req, code, seed_reason=upload.seed_reason)
            return _uncertain_response(
                req,
                paths,
                upload.code or "sandbox_launch_upload_refused",
                envelope_digest=envelope_digest,
                worker_invocations=0,
            )
        if upload.outcome in ("unknown", "duplicate_binding"):
            controller.close()
            # Mutation control: rolling back an unknown upload violates x-exec.claim_rollback!
            if getattr(remote, "rollback_unknown_upload_mutation", False):
                _rollback(handoff, effects, "upload_refused_empty")
                return _refusal_response(req, "sandbox_launch_upload_refused")
            life.write_cleanup_debt(
                *handoff.ids,
                debt=Debt("start_unknown", False, "inapplicable", False, False),
                deadline=time.monotonic() + ANSWER_BOUND_S,
            )
            return _uncertain_response(
                req,
                paths,
                upload.code or "sandbox_launch_upload_refused",
                envelope_digest=envelope_digest,
                worker_invocations=0,
            )

        # Step 2: Optional bridge forwarder relaying directly to the reservation's
        # existing PLACECLI ForwardTcpUnixBridge socket (IF-XR-3: bridge unchanged).
        if req.reservation.bridge is not None:
            def _on_bridge_loss() -> None:
                bridge_lost.set()
                cancel_ev.set()

            bridge_forwarder = OpenShellBridgeForwarder(
                session_id=paths.run_id,
                generation=handoff.generation,
                on_loss=_on_bridge_loss,
                target_socket_path=req.reservation.bridge.socket_path,
            )

        # Step 3: Mark durable start intent under operation lock before exec.
        with life.launch_operation_lock(
            handoff.reservation_id, handoff.generation, timeout_s=ANSWER_BOUND_S
        ) as op_held:
            if not op_held or not life.mark_start_intent(
                *handoff.ids, deadline=time.monotonic() + ANSWER_BOUND_S
            ):
                return _uncertain_response(
                    req, paths, "sandbox_placement_lost_after_launch", envelope_digest=envelope_digest
                )

        started_at = clock()
        lifetime.started(started_at)

        # Step 4: Single exec in sandbox.
        outcome = remote.exec_and_wait(
            lease_id=lease_id,
            generation=handoff.generation,
            argv=argv,
            helper_path=helper_path,
            helper_digest=helper_digest,
            manifest_bytes=manifest_bytes,
            bridge_forwarder=bridge_forwarder,
            cancelled=cancel_ev,
            fenced=horizon.fenced,
            timeout_s=float(req.timeout_seconds),
        )
        duration_ms = max(0, int((clock() - started_at) * 1000))
        controller.close()

        # Mutation control: swallowing renewal failure allows continuing past cutoff!
        swallow_mut = bool(getattr(remote, "swallow_renew_failure_mutation", False))
        fenced_lost = horizon.fenced.is_set() and not swallow_mut
        lifetime_exceeded = controller.lifetime_exceeded.is_set() or outcome.lifetime_exceeded

        # Confirm positive teardown & PID-1 namespace exit via coordinator can_audit_return
        # (never trusting unverified ExecOutcome defaults).
        can_audit = getattr(remote, "can_audit_return", None)
        if fenced_lost or bridge_lost.is_set() or lifetime_exceeded or outcome.termination_reason != "completed":
            if (
                controller.kill_result is not None
                and controller.kill_result.writers_ended
                and controller.kill_result.init_pidfd_exited
            ):
                writers_ended = True
            else:
                kr = remote.kill_lease(lease_id, handoff.generation, deadline=clock() + ANSWER_BOUND_S)
                writers_ended = kr.writers_ended and kr.init_pidfd_exited
            if callable(can_audit):
                writers_ended = writers_ended and bool(can_audit(lease_id, handoff.generation))
        else:
            if callable(can_audit):
                writers_ended = bool(can_audit(lease_id, handoff.generation))
            else:
                writers_ended = (outcome.writers_ended is True) and (outcome.init_pidfd_exited is True)
        if outcome.writers_ended is False or outcome.init_pidfd_exited is False:
            writers_ended = False

        # Record cleanup debt reflecting positive init_pidfd exit evidence only.
        debt_cause = (
            "renewal_lost"
            if fenced_lost
            else "cancel"
            if (bridge_lost.is_set() or outcome.termination_reason == "cancelled")
            else "collection_unknown"
        )
        life.write_cleanup_debt(
            *handoff.ids,
            debt=Debt(debt_cause, writers_ended, "inapplicable", writers_ended, False),
            deadline=time.monotonic() + ANSWER_BOUND_S,
        )

        # Determine wire code and Termination.
        # Gate ALL non-uncertain branches (including fenced_lost, bridge_lost, and
        # lifetime_exceeded) on positive PID-1 exit proof before any return publication.
        if not writers_ended:
            uncertain_code = (
                "sandbox_placement_lost_after_launch"
                if (fenced_lost or bridge_lost.is_set() or lifetime_exceeded)
                else (outcome.code or "sandbox_placement_lost_after_launch")
            )
            return _uncertain_response(
                req,
                paths,
                uncertain_code,
                envelope_digest=envelope_digest,
                worker_invocations=outcome.worker_invocations,
            )
        if fenced_lost:
            code: str | None = "sandbox_launch_liveness_lost"
            term = Termination("cancelled", "SIGKILL", "harness")
        elif bridge_lost.is_set():
            code = "sandbox_launch_bridge_lost"
            term = Termination("cancelled", "SIGTERM", "harness")
        elif lifetime_exceeded:
            code = None
            term = Termination("timed_out", None, "harness")
        elif outcome.termination_reason == "uncertain":
            return _uncertain_response(
                req,
                paths,
                outcome.code or "sandbox_placement_lost_after_launch",
                envelope_digest=envelope_digest,
                worker_invocations=outcome.worker_invocations,
            )
        else:
            code = outcome.code
            term_by = outcome.termination_by or ("worker" if outcome.termination_reason == "completed" else "harness")
            term = Termination(outcome.termination_reason, None, term_by)

        # Step 5: Establish one return deadline via lifetime.terminated(), then run
        # bounded fail-closed withholding -> guarded publication -> single terminal commit.
        lifetime.terminated()
        return_budget_s = float(recipe["return_budget_s"])  # type: ignore[arg-type]
        return_deadline_eff = (
            float(lifetime.return_deadline)
            if lifetime.return_deadline is not None
            else effects.clock() + return_budget_s
        )
        return_deadline_mono = time.monotonic() + max(0.0, return_deadline_eff - effects.clock())

        def _return_remaining() -> float:
            return min(
                return_deadline_eff - effects.clock(),
                return_deadline_mono - time.monotonic(),
            )

        def _evaluate_and_publish(
            raw: bytes,
            *,
            kind: str,
            fmt: str,
            filename: str,
            base_commit: str | None,
        ) -> tuple[ReturnDescriptor | None, str | None, LaunchResponse | None]:
            if handoff.withhold_required:
                rem = _return_remaining()
                if rem <= 0.0:
                    return None, "sandbox_launch_result_withheld", None
                if handoff.local_verdict is not None:
                    if not _predicate_releases(handoff.local_verdict, raw, rem):
                        return None, "sandbox_launch_result_withheld", None
                elif effects.verdict is not None:
                    try:
                        released = effects.verdict(raw, return_deadline_eff) is False
                    except Exception:
                        released = False
                    if not released:
                        return None, "sandbox_launch_result_withheld", None
                else:
                    return None, "sandbox_launch_result_withheld", None
            pub_rem = _return_remaining()
            if pub_rem <= 0.0:
                return None, "sandbox_launch_result_invalid", None
            digest_hex = hashlib.sha256(raw).hexdigest()
            published_path = life.publish_launch_return(
                handoff.reservation_id,
                handoff.request_id,
                handoff.generation,
                paths.run_id,
                data=raw,
                filename=filename,
                owner=owner,
                sha256=digest_hex,
                byte_length=len(raw),
                deadline=time.monotonic() + min(pub_rem, ANSWER_BOUND_S),
            )
            if published_path is None:
                if _return_remaining() <= 0.0:
                    return None, "sandbox_launch_result_invalid", None
                return (
                    None,
                    None,
                    _uncertain_response(
                        req,
                        paths,
                        "sandbox_placement_lost_after_launch",
                        envelope_digest=envelope_digest,
                        worker_invocations=outcome.worker_invocations,
                    ),
                )
            if _return_remaining() <= 0.0:
                return None, "sandbox_launch_result_invalid", None
            return (
                ReturnDescriptor(
                    kind=kind,
                    format=fmt,
                    path=str(published_path),
                    sha256=digest_hex,
                    byte_length=len(raw),
                    base_commit=base_commit,
                ),
                None,
                None,
            )

        return_desc: ReturnDescriptor | None = None
        ret_code: str | None = None
        cap = int(recipe["return_max_bytes"])  # type: ignore[arg-type]
        if req.result_kind == "result":
            raw = outcome.result_bytes
            if raw is None or len(raw) > min(cap, launch_return.RESULT_CAP) or not launch_return._strict_object(raw):
                ret_code = "sandbox_launch_result_invalid"
            else:
                return_desc, ret_code, early_uncertain = _evaluate_and_publish(
                    raw,
                    kind="result",
                    fmt="json_object",
                    filename="result.json",
                    base_commit=None,
                )
                if early_uncertain is not None:
                    return early_uncertain
        elif (
            req.result_kind == "patch"
            and term.reason == "completed"
            and not fenced_lost
            and not bridge_lost.is_set()
            and not lifetime_exceeded
        ):
            # L-S5 / x-return.patch: patch return is published ONLY on normal "completed"
            # termination AND only with validated ProposalReturn audit evidence (matching
            # launch_return._collect_patch: status table, cap, masked-path baselines, digest,
            # and binary literal limits). Non-completed terminations yield null with no extra code.
            proposal = outcome.proposal
            patch_cap = min(cap, launch_return.PATCH_CAP_MAX)
            if proposal is None:
                if outcome.patch_bytes is not None:
                    ret_code = "sandbox_launch_audit_failed"
            elif not isinstance(proposal, ProposalReturn):
                ret_code = "sandbox_launch_audit_failed"
            elif proposal.status not in launch_return.PROPOSAL_STATUS_TABLE:
                ret_code = "sandbox_launch_audit_failed"
            elif proposal.status != "returned":
                ret_code = launch_return.PROPOSAL_STATUS_TABLE[proposal.status]
            elif (
                type(proposal.byte_length) is not int
                or proposal.byte_length < 0
                or proposal.byte_length > patch_cap
            ):
                ret_code = "sandbox_launch_result_invalid"
            elif any(
                launch_return._masked(b.path, req.snapshot.masks, req.snapshot.mask_dirs)
                for b in proposal.baselines
            ):
                ret_code = "sandbox_launch_audit_failed"
            elif (
                outcome.patch_bytes is None
                or not isinstance(proposal.proposal_bytes_digest, str)
                or not isinstance(snap_ev.base_commit, str)
            ):
                ret_code = "sandbox_launch_audit_failed"
            elif len(outcome.patch_bytes) > patch_cap:
                ret_code = "sandbox_launch_result_invalid"
            elif (
                len(outcome.patch_bytes) != proposal.byte_length
                or hashlib.sha256(outcome.patch_bytes).hexdigest() != proposal.proposal_bytes_digest
            ):
                ret_code = "sandbox_launch_audit_failed"
            else:
                binary_limits = openshell_artifacts.Limits(1 << 30, 1 << 26, 200000, 1 << 26, 1 << 26)
                patch_bound = openshell_artifacts.Bound(return_deadline_mono, horizon.fenced.is_set)
                try:
                    openshell_artifacts.check_binary_literals(
                        outcome.patch_bytes, binary_limits, patch_bound
                    )
                except openshell_artifacts.Refused:
                    ret_code = "sandbox_launch_result_invalid"
                else:
                    return_desc, ret_code, early_uncertain = _evaluate_and_publish(
                        outcome.patch_bytes,
                        kind="patch",
                        fmt="worker_proposal_bytes",
                        filename="proposal.patch",
                        base_commit=snap_ev.base_commit,
                    )
                    if early_uncertain is not None:
                        return early_uncertain

        evidence = LaunchEvidence(
            snapshot=snap_ev,
            launch_digest=None,
            template_sha256=req.command.template_sha256,
            image_digest=req.image_digest,
            policy_digest=req.reservation.policy_digest,
            egress_sha256=req.reservation.egress_sha256,
            transport_id=req.reservation.transport_id,
            caps_sha256=recipe.get("caps_sha256") if isinstance(recipe.get("caps_sha256"), str) else None,
            bridge_attached=bridge_forwarder is not None,
            stdout_sha256=None,
            stderr_sha256=None,
            exit_status=outcome.exit_code,
            duration_ms=duration_ms,
            renewals=horizon.renewals,
        )
        terminal = LaunchResponse(
            request_id=req.request_id,
            reservation_id=req.reservation.reservation_id,
            attempt_id=paths.run_id,
            state="finished",
            code=code or ret_code,
            snapshot_reason=None,
            seed_reason=None,
            admission_diagnostic=None,
            termination=term,
            worker_invocations=outcome.worker_invocations,
            envelope_digest=envelope_digest,
            scratch_path=paths.scratch_path,
            tree_path=paths.tree_path,
            return_=return_desc,
            evidence=evidence,
            caller_context=dict(req.caller_context),
        )
        committed = life.commit_launch_terminal(
            handoff.reservation_id,
            handoff.request_id,
            handoff.generation,
            response=terminal,
            owner=owner,
            before_phase="supervisor",
            deadline=time.monotonic() + ANSWER_BOUND_S,
        )
        if not committed:
            return _uncertain_response(
                req,
                paths,
                "sandbox_placement_lost_after_launch",
                envelope_digest=envelope_digest,
                worker_invocations=outcome.worker_invocations,
            )
        return terminal
    finally:
        controller.close()
        if bridge_forwarder is not None:
            bridge_forwarder.close()


def coord_now_plus(remote: object, delta_s: float) -> float:
    coord_clock = getattr(remote, "coord_clock", None)
    if callable(coord_clock):
        return float(coord_clock()) + delta_s
    inner = getattr(remote, "coordinator", None)
    inner_clock = getattr(inner, "coord_clock", None)
    if callable(inner_clock):
        return float(inner_clock()) + delta_s
    return time.monotonic() + delta_s


def capture_canary_evidence_summary(
    response: LaunchResponse,
    *,
    target_host: str,
    route: str,
    client_ou: str,
    declared_providers: Sequence[str],
    toolkit_shim: Mapping[str, Any] | None,
    captured_at: str,
    release_confirmed: bool,
    release_confirmed_at: str | None = None,
    source_kind: str = "live_operational",
    offline_fixture: bool = False,
) -> dict[str, Any]:
    """Build a ``metadata_only`` ``activate_pi_shim_canary_bundle.v1`` summary from a
    finished :class:`LaunchResponse` without altering any frozen PLACECLI/LANEEXEC wire schema.

    Raises ``ValueError("credential_sentinel_detected")`` if any supplied field contains a
    credential sentinel, keeping secrets out of canary evidence records.
    """
    from .activate_canary import CANARY_BUNDLE_SCHEMA, _contains_credential_sentinel

    ev = response.evidence
    ret = response.return_
    term = response.termination
    providers = sorted({str(p).strip().lower() for p in declared_providers if isinstance(p, str) and p.strip()})
    egress_sha = ev.egress_sha256 if ev is not None else None
    proposal_payload: dict[str, Any] | None = None
    audit_binding: dict[str, Any] | None = None
    if ret is not None and ret.kind == "patch":
        proposal_payload = {
            "kind": ret.kind,
            "format": ret.format,
            "sha256": ret.sha256,
            "byte_length": ret.byte_length,
            "base_commit": ret.base_commit,
            "bounded": type(ret.byte_length) is int and 0 <= ret.byte_length <= launch_return.PATCH_CAP_MAX,
            "max_bytes": launch_return.PATCH_CAP_MAX,
            "audit_status": "returned" if response.code is None else str(response.code),
        }
        audit_binding = {
            "attempt_id": response.attempt_id,
            "reservation_id": response.reservation_id,
            "envelope_digest": response.envelope_digest,
            "proposal_sha256": ret.sha256,
        }
    summary: dict[str, Any] = {
        "schema": CANARY_BUNDLE_SCHEMA,
        "source_kind": source_kind,
        "offline_fixture": offline_fixture,
        "is_synthetic": False,
        "target_host": target_host,
        "captured_at": captured_at,
        "route": route,
        "client_ou": client_ou,
        "toolkit_shim": dict(toolkit_shim) if isinstance(toolkit_shim, Mapping) else None,
        "request_id": response.request_id,
        "reservation_id": response.reservation_id,
        "attempt_id": response.attempt_id,
        "envelope_digest": response.envelope_digest,
        "image_digest": ev.image_digest if ev is not None else None,
        "policy_digest": ev.policy_digest if ev is not None else None,
        "egress_sha256": egress_sha,
        "declared_providers": providers,
        "v2_envelope_binding": {
            "providers": providers,
            "egress_sha256": egress_sha,
            "envelope_digest": response.envelope_digest,
            "client_ou": client_ou,
        },
        "bridge": {
            "kind": "forward_tcp_unix",
            "attached": bool(ev.bridge_attached) if ev is not None else False,
            "transport_id": ev.transport_id if ev is not None else None,
            "egress_sha256": egress_sha,
        },
        "proposal": proposal_payload,
        "run_status": {
            "state": response.state,
            "code": response.code,
            "termination_reason": term.reason if term is not None else None,
            "worker_invocations": response.worker_invocations,
            "attempt_id": response.attempt_id,
            "envelope_digest": response.envelope_digest,
        },
        "audit_binding": audit_binding,
        "release": {
            "confirmed": release_confirmed,
            "reservation_id": response.reservation_id,
            "confirmed_at": release_confirmed_at,
        },
    }
    if _contains_credential_sentinel(summary):
        raise ValueError("credential_sentinel_detected")
    return summary
