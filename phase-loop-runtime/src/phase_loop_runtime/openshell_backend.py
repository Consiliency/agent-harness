"""Unregistered finite implementation integration; production construction is closed.

Injected adapters are trusted runtime code, never objects reconstructed from worker
claims. Model mode exercises lifecycle wiring, not ExecutingBackend conformance:
endpoint expiry, materialization, isolation and provenance remain unqualified.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Protocol

from .openshell_artifacts import Bound, Identity, Refused, SourceBundle, canonical, digest, validate_result
from .openshell_journal import JournalSession, ReaperAdapter
from .openshell_transport import CallerAllowance, CoordinatorError, TransportError, UnsupportedCapability
from .placement_contract import coordinator_code
from .openshell_worker import preflight_worker, seal_request, unwrap_worker_result
from .executable_dependency_startup import refuse_unwired_dependency_route
from .executable_dependency import ExecutableDependencyError
from .placement_lease import LiveLeaseBackend
from .sandbox_placement import (
    BackendReceipt, Declaration, ExecProgress, ExecResult, ExecSpec, OperationBound,
    PlacementUnavailable, _END_REACHED, _TIMEOUT,
)


@dataclass(frozen=True)
class StageBinding:
    workspace: str
    owner_id: str
    lease_id: str
    generation: str
    source_sha256: str


class StageAdapter(Protocol):
    """Must atomically publish verified source under the lease's cleanup obligation.

    Cancellation prevents publication; uncertainty never permits replay. A real
    implementation must own bounded partial-state cleanup and endpoint fixed ends.
    """
    def validate_configuration(self) -> None: ...

    async def commit(self, binding: StageBinding, bundle: SourceBundle,
                     bound: OperationBound) -> StageBinding: ...


class WorkerAdapter(Protocol):
    """Installed runtime mapping and independent native evidence validation.

    Validation must cover immutable image/program, isolation, channel provenance,
    and native completion from trusted runtime inputs. No adapter is provided here.
    Model fixtures explicitly cannot establish those production properties.
    """
    image_sha256: str

    def validate_configuration(self) -> None: ...

    def create_request(self): ...

    def exec_request(self, wire: bytes, end_s: float): ...

    def validate_native(self, identity: Identity, envelope: bytes, bound: Bound) -> None: ...


class _LiveCancellation:
    def __init__(self, backend):
        self.backend = backend

    def is_set(self):
        backend = self.backend
        return (backend._cancelled.is_set() or not backend._session.lease.held or
                backend._session.lease.fenced)


def _whole_nanoseconds(seconds: float) -> int:
    """The whole nanoseconds in ``seconds``, exactly: ``int(seconds * 1e9)`` can round up."""
    numerator, denominator = seconds.as_integer_ratio()
    return numerator * 10**9 // denominator


def _observe_task(task):
    # Consume late exceptions without logging remote exception chains or payloads.
    if not task.cancelled():
        task.exception()


_PRODUCTION_BACKEND_WORKLOADS = frozenset({"qualification", "implementation"})


def _canonical_sha256_digest(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("sha256:"):
        hex_part = text[7:]
    else:
        hex_part = text
    if len(hex_part) != 64 or any(ch not in "0123456789abcdef" for ch in hex_part):
        return None
    return f"sha256:{hex_part}"


class OpenShellBackend(LiveLeaseBackend):
    """Single-use driver adapter on an injected dedicated loop, model-only for now.

    Does not own the channel/loop, register itself, enroll an owner, recover a live
    handle or claim physical conformance. Use ReaperAdapter separately for recovery.
    """
    name = "openshell-model"

    def __init__(self, client, exec_channel, *, loop, workspace: str, owner_id: str,
                 bundle: SourceBundle, stage: StageAdapter, worker: WorkerAdapter,
                 task: str, tests: tuple[str, ...], login_store, request_cap: int,
                 message_cap: int, quarantine: Path, model_only: bool = False, ttl_s: int = 3600,
                 _qualification_context=None):
        if model_only is not True:
            from .activate_readiness import QualificationAuthorityContext

            worker_digest = _canonical_sha256_digest(getattr(worker, "image_sha256", None))
            if (
                not isinstance(_qualification_context, QualificationAuthorityContext)
                or _qualification_context.target_kind != "openshell"
                or _qualification_context.workload not in _PRODUCTION_BACKEND_WORKLOADS
                or worker is None
                or worker_digest != _qualification_context.image_digest
            ):
                raise Refused("production_adapters_unqualified")
            self.name = "openshell-production"
            self._qualification_context = _qualification_context
        else:
            self._qualification_context = None
        if stage is None or worker is None:
            raise Refused("required_adapter_unavailable")
        stage.validate_configuration()
        worker.validate_configuration()
        bundle.validate()
        if (type(request_cap) is not int or request_cap <= 0 or
                type(message_cap) is not int or message_cap <= 0):
            raise Refused("invalid_caps")
        if type(ttl_s) is not int or not 1 <= ttl_s <= 3600:
            raise Refused("invalid_ttl")
        self._ttl = ttl_s
        self._expiry = self._renew_at = self._life_end = None
        self._bridge = ReaperAdapter(client, loop=loop, owner_id=owner_id)
        self._bridge.validate_reaper_context()
        self._client, self._exec_channel = client, exec_channel
        self._workspace, self._owner = workspace, owner_id
        self._bundle, self._stage, self._worker = bundle, stage, worker
        self._task, self._tests, self._login_store = task, tests, login_store
        self._request_cap, self._message_cap, self._quarantine = request_cap, message_cap, quarantine
        self._session = None
        self._binding = None
        self._committed = False
        self._commit_attempted = False
        self._sealed = False
        self._executed = False
        self._stream = None
        self._identity = None
        self._wire_digest = None
        self._end = None
        self._cancelled = threading.Event()
        self._lock = threading.Lock()

    def capabilities(self):
        return frozenset()  # No C5 qualification is supplied by the model.

    def declaration(self):
        return Declaration()

    def available(self, request):
        expected_workload = (
            self._qualification_context.workload
            if self._qualification_context is not None
            else "implementation"
        )
        return (request.workload == expected_workload and
                type(request.deadline_s) in (int, float) and
                math.isfinite(request.deadline_s) and request.deadline_s > 0 and
                request.snapshot_sha256 == self._bundle.sha256)

    def endpoint(self, root):
        return None  # Explicit in-process model; no production endpoint constructor.

    def bind_live_lease(self, lease):
        self._bridge.validate_reaper_context()
        with self._lock:
            if self._session is not None or lease.owner_id != self._owner:
                raise Refused("lease_binding_invalid")
            self._session = JournalSession(lease, self._client, self._exec_channel)
            self._life_end = time.monotonic() + max(0, 86400 - max(0, time.time() - lease._entry['created_at']))
            return self._session

    def _live(self):
        if self._session is None:
            raise Refused("lease_unbound")
        self._session.lease.validate_live_binding(self._session)
        if self._cancelled.is_set():
            raise Refused("cancelled")
        return self._session

    def _request(self, request):
        session = self._live()
        if (not self.available(request) or request.owner_id != self._owner or
                request.lease_id != session.lease.lease_id):
            raise Refused("request_binding_invalid")
        if self._qualification_context is not None and not self._qualification_context.authorizes(
            workload=request.workload,
            target_kind="openshell",
            target_name=self._qualification_context.target_name,
            transport_id=self._qualification_context.transport_id,
            image_digest=_canonical_sha256_digest(self._worker.image_sha256) or "",
        ):
            raise Refused("request_binding_invalid")
        return session

    def _run(self, coroutine, bound, *, cleanup=False):
        # Unlike a blocking future.result(timeout), this observes cancellation while
        # a stage adapter is suspended. Late coroutine results never grant ownership.
        tasks = []
        stop = threading.Event()

        async def observed():
            task = asyncio.current_task()
            tasks.append(task)
            task.add_done_callback(_observe_task)
            if stop.is_set():
                coroutine.close()
                raise asyncio.CancelledError()
            return await coroutine

        def cancel_task():
            if tasks:
                tasks[0].cancel()

        try:
            self._bridge.validate_reaper_context()
            if bound is None:
                raise UnsupportedCapability()
            end = Bound(time.monotonic() + bound.timeout_s, bound.cancelled.is_set)
            end.check()
            future = asyncio.run_coroutine_threadsafe(observed(), self._bridge._loop)
        except BaseException:
            coroutine.close()
            raise
        try:
            while True:
                left = end.check()
                try:
                    result = future.result(timeout=min(left, 0.02))
                    end.check()
                    return result
                except TimeoutError:
                    if future.done():
                        return future.result()
        except BaseException as exc:
            stop.set()
            self._bridge._loop.call_soon_threadsafe(cancel_task)
            if not cleanup:
                self._session.lease.fence()
            if isinstance(exc, Refused) and str(exc) == "end_reached":
                raise PlacementUnavailable(_TIMEOUT, uncertain=True) from None
            raise

    def admit(self, request, bound):
        session = self._request(request)  # finite deadline refusal before CREATE
        try:
            refuse_unwired_dependency_route("openshell")
            create = self._worker.create_request()
            if self._qualification_context is not None:
                create_image = create.get("image") if isinstance(create, dict) else None
                create_digest = (
                    create_image.rsplit("@", 1)[-1]
                    if isinstance(create_image, str) and "@" in create_image
                    else ""
                )
                if not self._qualification_context.authorizes(
                    workload=request.workload,
                    target_kind="openshell",
                    target_name=self._qualification_context.target_name,
                    transport_id=self._qualification_context.transport_id,
                    image_digest=create_digest,
                ):
                    raise ValueError("qualification_scope_mismatch")
            preflight_worker(self._bundle, create, task=self._task, tests=self._tests,
                             deadline_s=request.deadline_s, request_cap=self._request_cap,
                             generation=session.reference, exec_request=self._worker.exec_request)
        except (ValueError, ExecutableDependencyError) as error:
            raise PlacementUnavailable("sandbox_placement_refused", str(error), uncertain=False) from None

        async def admit():
            allowance = CallerAllowance(bound)
            reserve = dict(workload=request.workload, ttl_s=self._ttl,
                           image_digest=create['image'].rsplit('@', 1)[-1],
                           policy_digest=create['policy_digest'])
            try:
                observed = await session.admit(reserve, create, allowance)
            except TransportError as error:
                raise self._placement_error(error, 'reserve' if session.lease._entry.get(
                    'create_sent_at') is None else 'create') from None
            self._track_expiry(observed)
            self._binding = StageBinding(self._workspace, self._owner, request.lease_id,
                                         session.reference, self._bundle.sha256)

        return self._run(admit(), bound)

    @staticmethod
    def _placement_error(error, phase):
        uncertain = error.uncertain or error.code == 'unavailable' and phase != 'reserve'
        if uncertain:
            code = ('sandbox_placement_release_unconfirmed' if error.code == 'duplicate_binding'
                    else _TIMEOUT)
        elif error.code == 'unavailable' and phase == 'reserve':
            code = 'sandbox_placement_unreachable'
        elif error.code.startswith('sandbox_placement_'):
            code = error.code
        elif isinstance(error, CoordinatorError):
            code = coordinator_code(error.code) or 'sandbox_placement_refused'
        else:
            code = 'sandbox_placement_refused'
        refusal = PlacementUnavailable(code, getattr(error, 'reason', None),
                                       uncertain=uncertain)
        return refusal

    def _track_expiry(self, value):
        now = time.monotonic()
        expiry = datetime.fromisoformat(value['expires_at'].replace('Z', '+00:00'))
        self._expiry = min(self._life_end, now + self._ttl, now + max(0, (
            expiry - datetime.now(timezone.utc)).total_seconds()))
        self._renew_at = now + max(0, self._expiry - now) / 2

    def commit(self, prepared, request, bound=None):
        session = self._request(request)
        if prepared.snapshot_sha256 != self._bundle.sha256 or self._binding is None:
            raise Refused("source_binding_invalid")
        with self._lock:
            if self._commit_attempted:
                raise Refused("commit_not_repeatable")
            self._commit_attempted = True

        async def commit():
            receipt = await self._stage.commit(self._binding, self._bundle, bound)
            self._live()
            if (bound.cancelled.is_set() or type(receipt) is not StageBinding or
                    any(type(value) is not str for value in (
                        receipt.workspace, receipt.owner_id, receipt.lease_id,
                        receipt.generation, receipt.source_sha256)) or
                    self._binding != receipt):
                session.lease.fence()
                raise Refused("stage_binding_mismatch")
            session.lease.confirm_commit_ref(session, self._binding.generation)
            self._committed = True
            return BackendReceipt("committed", self._binding.generation, self._binding.source_sha256)

        return self._run(commit(), bound)

    def seal(self, request):
        self._request(request)
        with self._lock:
            if not self._committed or self._sealed:
                raise Refused("seal_not_permitted")
            self._sealed = True
        # Counting from before sealing shortens, never extends, the client end.
        self._end = time.monotonic() + request.deadline_s
        raw_image_sha = self._worker.image_sha256
        bare_image_sha = (
            raw_image_sha.split(":", 1)[1]
            if isinstance(raw_image_sha, str) and raw_image_sha.startswith("sha256:")
            else raw_image_sha
        )
        identity, wire = seal_request(
            self._bundle, nonce=secrets.token_hex(32), generation=self._binding.generation,
            image_sha256=bare_image_sha, task=self._task, tests=self._tests,
            must_end_within_s=request.deadline_s, login_store=self._login_store(),
            request_cap=self._request_cap)
        self._live()
        self._identity, self._wire_digest = identity, digest(wire)
        return ExecSpec("implementation", wire, request.deadline_s,
                        self._result_bound().check(), self._bundle.limits.output_bytes)

    def _result_bound(self):
        return Bound(min(self._end, self._expiry, self._life_end), lambda: self._cancelled.is_set() or
                     not self._session.lease.held or self._session.lease.fenced)

    def execute(self, sandbox_ref, spec, bound):
        session = self._live()
        with self._lock:
            if (self._executed or self._identity is None or sandbox_ref != self._binding.generation or
                    spec.workload != "implementation" or digest(spec.request) != self._wire_digest or
                    spec.deadline_s is None or spec.must_end_within_s is None or
                    not math.isfinite(spec.must_end_within_s) or spec.must_end_within_s <= 0 or
                    spec.output_cap_bytes != self._bundle.limits.output_bytes):
                raise Refused("execute_not_permitted")
            self._executed = True
        self._end = min(self._end, self._life_end, time.monotonic() + spec.must_end_within_s)
        self._cancelled = bound.cancelled

        async def execute():
            left = self._result_bound().check()
            # The wire carries whole nanoseconds. Round the bound down to one before the
            # adapter converts it, and compare as integers: in floats a conversion of a
            # valid bound can land just above it (agent-harness#2594).
            left_ns = _whole_nanoseconds(left)
            wire = self._worker.exec_request(spec.request, left_ns / 1e9)
            timeout_ns = wire.execution_timeout.seconds * 10**9 + wire.execution_timeout.nanos
            if (wire.stdin != spec.request or wire.environment or not wire.command or
                    not wire.workdir.startswith("/") or not wire.no_login_shell or wire.tty or
                    not 0 < timeout_ns <= left_ns):
                raise Refused("worker_mapping_invalid")
            self._stream = await session.dispatch(
                wire, CallerAllowance(bound), stream_allowance=CallerAllowance(
                    OperationBound(self._result_bound().check(), _LiveCancellation(self))),
                output_cap_bytes=spec.output_cap_bytes, message_cap=self._message_cap)
            self._stream._task.add_done_callback(_observe_task)
            self._live()
            return BackendReceipt("launched", sandbox_ref, self._bundle.sha256)

        return self._run(execute(), bound)

    def wait(self, sandbox_ref, wait_s):
        self._live()
        if self._stream is None or sandbox_ref != self._binding.generation:
            raise Refused("stream_unavailable")
        try:
            remaining = self._result_bound().check()
        except Refused as exc:
            if str(exc) == "end_reached":
                raise PlacementUnavailable(_END_REACHED) from None
            raise
        raw = self._run(self._stream.wait(min(wait_s, remaining)),
                        OperationBound(min(wait_s + 0.1, remaining), self._cancelled))
        self._result_bound().check()
        if raw is None:
            return ExecProgress(sandbox_ref, 0)  # No invented progress.
        if raw.exit_code != 0 or raw.stderr:
            raise Refused("worker_incomplete")
        artifact, evidence = unwrap_worker_result(raw.stdout, self._bundle, self._identity)
        self._worker.validate_native(self._identity, artifact, self._result_bound())
        patch = validate_result(self._identity, artifact, self._bundle,
                                self._quarantine, self._result_bound())
        # Worker identity hashes canonical credential-free metadata. C9 hashes the
        # exact secret-bearing request bytes. Never substitute one for the other.
        result_value = {"request_sha256": self._wire_digest,
                        "worker_request_sha256": self._identity.request_sha256,
                        "quarantine": str(patch.path), "patch_sha256": patch.sha256,
                        "required_next_step": patch.required_next_step}
        if evidence is not None:
            # Never treat echoed reclaims as coordinator authority. Observation was
            # validated and retained by SL-2; worker evidence stays client-reported.
            evidence["reclaims"] = self._session.observation.get("reclaims", [])
            self._result_bound().check()
            record = canonical(evidence)
            path = self._quarantine / "worker-evidence.json"
            with path.open("xb") as stream:
                stream.write(record)
                stream.flush()
                os.fsync(stream.fileno())
            directory = os.open(self._quarantine, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            result_value.update(worker_evidence=evidence, worker_evidence_path=str(path),
                                worker_evidence_sha256=digest(record))
        result = canonical(result_value)
        self._result_bound().check()
        if len(result) > self._bundle.limits.output_bytes:
            raise Refused("result_limit")
        return ExecResult(sandbox_ref, 0, result, False)

    def kill(self, lease_id, bound):
        if self._session is None or lease_id != self._session.lease.lease_id:
            raise Refused("lease_binding_invalid")
        self._session.lease.fence()
        return self._run(self._session.kill(CallerAllowance(bound)), bound, cleanup=True)

    def cancel(self, sandbox_ref, bound):
        if self._binding is None or sandbox_ref != self._binding.generation:
            raise Refused("generation_mismatch")
        return self.kill(self._session.lease.lease_id, bound)

    def list_owned(self, owner_id, bound):
        if owner_id != self._owner or self._session is None:
            raise Refused("owner_mismatch")
        return self._run(self._session.list_owned(CallerAllowance(bound)), bound, cleanup=True)

    def release(self, prepared, bound=None):
        if bound is None:
            raise UnsupportedCapability()
        return self._run(self._session.release(CallerAllowance(bound)), bound, cleanup=True)

    def renew(self, sandbox_ref, until_s, bound):
        session = self._live()
        if sandbox_ref != session.reference or type(until_s) not in (int, float) or not math.isfinite(until_s):
            raise Refused('invalid_renew')
        now = time.monotonic()
        if now >= self._expiry or now >= self._life_end:
            session.lease.fence()
            raise PlacementUnavailable(_END_REACHED)
        if now < self._renew_at:
            return  # Existing authoritative expiry still covers the half-TTL window.
        extend = min(self._ttl, 3600, math.floor(until_s), math.floor(self._life_end - now))
        if extend < 1:
            session.lease.fence()
            raise PlacementUnavailable(_END_REACHED)

        async def renew():
            allowance = CallerAllowance(bound)
            try:
                observed = await self._client.renew(session.client_uuid, extend, allowance)
                session._observe(observed)
                if observed['flags']['expired'] or observed['flags']['fenced']:
                    raise TransportError('lease_not_ready', uncertain=True)
                self._track_expiry(observed)
            except TransportError as error:
                if error.code == 'lifetime_exceeded':
                    # End the fixed execution window before the last known expiry.
                    self._end = min(self._end or self._expiry, self._expiry)
                await session.reconcile(allowance)
                raise self._placement_error(error, 'renew') from None
        return self._run(renew(), bound)


LANEEXEC_OPENSHELL_PROTOCOL = "openshell_laneexec.v1"


def require_laneexec_protocol(adapter: object) -> None:
    """Fail closed unless ``adapter`` explicitly declares ``openshell_laneexec.v1`` (E8-3).

    Stock ``openshell_transport`` / ``OpenShellBackend`` instances lack this protocol
    marker and are always refused fail-closed."""
    if adapter is None or getattr(adapter, "protocol_version", None) != LANEEXEC_OPENSHELL_PROTOCOL:
        raise Refused("openshell_laneexec_protocol_required")


class OpenShellBridgeForwarder:
    """Backend side of the ``ForwardTcpUnixBridge`` attachment (IF-XR-3).

    ``placement_bridge.ForwardTcpUnixBridge`` stays unchanged: the requester connects
    to ``BridgeHandle.descriptor.socket_path``, and the unchanged helper connects
    outward to ``upstream`` owned by this forwarder. ``on_loss`` is bound strictly to
    ``(session_id, generation)`` and fires at most once for the active session."""

    def __init__(
        self,
        *,
        session_id: str,
        generation: str,
        on_loss: object = None,
        guest_sink: object = None,
        upstream_dir: Path | None = None,
        target_socket_path: str | None = None,
    ) -> None:
        import socket as _socket
        import tempfile as _tempfile

        if not session_id or not generation:
            raise ValueError("session_id and generation required")
        self.session_id = session_id
        self.generation = generation
        self._on_loss = on_loss
        self._guest_sink = guest_sink
        self._target_socket_path = target_socket_path
        self._lock = threading.Lock()
        self._closed = False
        self._loss_fired = False
        self._connections: list[object] = []
        self._owned_dir: Path | None = None
        if upstream_dir is None:
            self._owned_dir = Path(_tempfile.mkdtemp(prefix="osb-", dir="/tmp"))
            os.chmod(self._owned_dir, 0o700)
            sock_dir = self._owned_dir
        else:
            sock_dir = Path(upstream_dir)
            sock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._sock_path = sock_dir / f"{generation[:16]}.sock"
        self._server = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        self._server.bind(str(self._sock_path))
        os.chmod(self._sock_path, 0o600)
        self._server.listen(4)
        self._server.settimeout(0.05)
        self.upstream: str = str(self._sock_path)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _fire_loss(self, session_id: str, generation: str) -> None:
        with self._lock:
            if (
                self._loss_fired
                or session_id != self.session_id
                or generation != self.generation
            ):
                return
            self._loss_fired = True
            callback = self._on_loss
        if callable(callback):
            callback()

    def _accept_loop(self) -> None:
        sid, gen = self.session_id, self.generation
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                if not self._stop.is_set():
                    self._fire_loss(sid, gen)
                return
            with self._lock:
                if self._closed:
                    conn.close()
                    return
                self._connections.append(conn)
            threading.Thread(
                target=self._serve_conn, args=(conn, sid, gen), daemon=True
            ).start()

    def _serve_conn(self, conn, session_id: str, generation: str) -> None:
        import select as _select
        import socket as _socket

        if self._target_socket_path is not None:
            peer = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            try:
                peer.settimeout(2.0)
                peer.connect(self._target_socket_path)
                peer.settimeout(0.2)
                conn.settimeout(0.2)
                with self._lock:
                    if self._closed:
                        peer.close()
                        conn.close()
                        return
                    self._connections.append(peer)
                active = [conn, peer]
                while active and not self._stop.is_set():
                    try:
                        readable, _, _ = _select.select(active, [], [], 0.05)
                    except (OSError, ValueError):
                        return
                    for sock in readable:
                        other = peer if sock is conn else conn
                        try:
                            chunk = sock.recv(65536)
                        except OSError:
                            return
                        if not chunk:
                            # Normal per-connection EOF: propagate half-close and finish this pair
                            # without treating a completed short-lived connection as bridge loss.
                            active.remove(sock)
                            try:
                                other.shutdown(_socket.SHUT_WR)
                            except OSError:
                                pass
                            continue
                        try:
                            other.sendall(chunk)
                        except OSError:
                            return
            except OSError:
                if not self._stop.is_set():
                    self._fire_loss(session_id, generation)
            finally:
                for sock in (conn, peer):
                    try:
                        sock.close()
                    except OSError:
                        pass
            return

        try:
            conn.settimeout(0.2)
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(65536)
                except TimeoutError:
                    continue
                if not chunk:
                    # Normal client EOF on an individual connection is NOT bridge-session loss.
                    return
                if callable(self._guest_sink):
                    reply = self._guest_sink(chunk)
                    if reply:
                        conn.sendall(reply)
                else:
                    conn.sendall(chunk)
        except OSError:
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def simulate_loss(self, *, session_id: str | None = None, generation: str | None = None) -> None:
        """Drop active upstream connections and notify the bound generation once."""
        sid = self.session_id if session_id is None else session_id
        gen = self.generation if generation is None else generation
        if sid != self.session_id or gen != self.generation:
            return
        with self._lock:
            conns = list(self._connections)
        for conn in conns:
            try:
                conn.close()
            except OSError:
                pass
        self._fire_loss(sid, gen)

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            self._closed = True
            conns = list(self._connections)
            self._connections.clear()
        for conn in conns:
            try:
                conn.close()
            except OSError:
                pass
        try:
            self._server.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)
        try:
            self._sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        if self._owned_dir is not None:
            try:
                self._owned_dir.rmdir()
            except OSError:
                pass


def register_production_backend(
    client,
    exec_channel,
    *,
    qualification_context,
    loop,
    workspace: str,
    owner_id: str,
    bundle: SourceBundle,
    stage: StageAdapter,
    worker: WorkerAdapter,
    task: str,
    tests: tuple[str, ...],
    login_store,
    request_cap: int,
    message_cap: int,
    quarantine: Path,
    ttl_s: int = 3600,
) -> OpenShellBackend:
    """Construct a run-scoped production :class:`OpenShellBackend` bound to a verified
    :class:`~phase_loop_runtime.activate_readiness.QualificationAuthorityContext`.

    Refuses ``production_adapters_unqualified`` when no verified openshell qualification
    context is provided or when ``worker.image_sha256`` does not match the context's
    bound ``image_digest``. Never contacts a live remote host on construction.
    """
    from .activate_readiness import QualificationAuthorityContext

    if not isinstance(qualification_context, QualificationAuthorityContext):
        raise Refused("production_adapters_unqualified")
    if qualification_context.target_kind != "openshell":
        raise Refused("production_adapters_unqualified")
    if qualification_context.workload not in _PRODUCTION_BACKEND_WORKLOADS:
        raise Refused("production_adapters_unqualified")
    worker_digest = _canonical_sha256_digest(getattr(worker, "image_sha256", None))
    if worker is None or worker_digest != qualification_context.image_digest:
        raise Refused("production_adapters_unqualified")
    return OpenShellBackend(
        client,
        exec_channel,
        loop=loop,
        workspace=workspace,
        owner_id=owner_id,
        bundle=bundle,
        stage=stage,
        worker=worker,
        task=task,
        tests=tests,
        login_store=login_store,
        request_cap=request_cap,
        message_cap=message_cap,
        quarantine=quarantine,
        model_only=False,
        ttl_s=ttl_s,
        _qualification_context=qualification_context,
    )
