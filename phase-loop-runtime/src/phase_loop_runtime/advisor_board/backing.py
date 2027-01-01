"""Provider-backing selection, environment scrubbing and review authorization.

Seats declare a ``homebrew`` or ``omnigent`` backing and a ``subscription`` or
``api_key`` auth lane. The schema requires board opt-in for API-key fallback.
``resolve_seat_env`` removes other vendors' key variables; subscription seats
remove all known vendor key variables and blocked subscription selectors.

Production review operations also require HARDEN isolation authorization. Its
supported subscription routes are declared in ``HARDEN_SUPPORTED_SUBSCRIPTION_ROUTES``;
schema-valid seats alone do not authorize probes or provider launch. This module
prepares and revalidates that authority for the live panel paths.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
import contextlib
import functools
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
import platform
from pathlib import Path
import secrets
import select
import socket
import stat
import subprocess
import tempfile
import threading
import time
import struct
import warnings

_MAX_JSON_DEPTH = 128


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


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _loads_strict(raw: str | bytes | bytearray) -> object:
    text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
import weakref

from .fixtures import DEFAULT_SEATS
from .harness_mapping import (
    _AGY_CANONICAL_GEMINI,
    agy_model_effort,
    gemini_base_model,
    render_agy_model,
    render_seat_invocation,
)
from .registries import DEFAULT_MODEL_REGISTRY, UnknownModelError
from .schema import (
    AUTH_API_KEY,
    AUTH_SUBSCRIPTION,
    BACKING_HOMEBREW,
    BACKING_OMNIGENT,
    PROVIDER_BACKINGS,
    Board,
    Seat,
    seat_vendor_family,
)


# Vendor family -> the provider API-key env var(s) that vendor authenticates with.
# The UNION of all values MUST equal ``panel_invoker._API_KEY_VARS`` so subscription
# scrubbing is byte-equivalent to ``_subscription_env`` today.
VENDOR_API_KEY_VARS: dict[str, tuple[str, ...]] = {
    "codex": ("OPENAI_API_KEY",),
    "claude": ("ANTHROPIC_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY"),
}

# HARDEN's only executable public-review routes.  The parent keeps subscription
# state; a child receives neither credentials nor a provider client, only this
# brokered intended-inference contract and immutable staged input.
#
# The route table is DERIVED, never pinned: a seat's route is its configured
# model resolved through the model registry (``DEFAULT_MODEL_REGISTRY``) and the
# lane's provider renderer (``render_agy_model`` for the agy leg, whose ids embed
# effort).  A literal table pins a moving input -- it silently rewrote a
# fleet-default seat to an older model and refused ids it had never heard of
# (see ``docs/agent-phase-convergence.md``).  ``HARDEN_SUPPORTED_SUBSCRIPTION_ROUTES``
# is kept as the fleet-default view of that resolution for the four broker lanes.
PARENT_UNIX_BROKER_V1 = "parent_unix_broker_v1"
_HARDEN_BROKER_LANES: tuple[str, ...] = ("claude", "codex", "gemini", "grok")
_HARDEN_UNSUPPORTED = "HARDEN review route is unsupported"


def _harden_registry_base_model(harness: str, configured_model: str) -> str:
    """Strip any agy effort embed so the registry sees the canonical model id.

    Both agy spellings are stripped: the ``-<effort>`` suffix on canonical ids and
    the ``" (Effort)"`` embed on legacy display names.
    """
    if harness == "gemini":
        canonical = _AGY_CANONICAL_GEMINI.match(configured_model)
        if canonical:
            return canonical.group(1)
        return gemini_base_model(configured_model)
    return configured_model


def harden_subscription_model(
    harness: str, configured_model: str, effort: str | None = None,
) -> str:
    """Resolve a configured seat model to HARDEN's exact provider route.

    Refuses (``ValueError``) anything that is not a registered model runnable by
    one of the four broker lanes.  Never rewrites one model into another: the
    route is the configured model in the lane's invocation form (agy ids carry
    their effort; every other lane invokes the registry id verbatim).

    ``effort`` is the seat's canonical effort.  The gemini route is bound to it
    through the SAME renderer the leg invokes (``render_seat_invocation``), so the
    authorized route and the rendered ``--model`` argument cannot diverge by
    construction — for canonical ids (``gemini-3.8-flash`` + ``low`` ->
    ``gemini-3.8-flash-low``) and for legacy display names alike
    (``Gemini 3.1 Pro`` + ``high`` -> ``Gemini 3.1 Pro (High)``).  A configured
    model that already embeds an effort disagreeing with ``effort`` is refused,
    never silently re-rendered.  ``effort=None`` keeps the effort-absent form
    (agy's ``high`` default for canonical ids; display names verbatim).
    """
    lane = str(harness or "").lower()
    model = str(configured_model or "").strip()
    if lane not in _HARDEN_BROKER_LANES or not model:
        raise ValueError(_HARDEN_UNSUPPORTED)
    base = _harden_registry_base_model(lane, model)
    try:
        spec = DEFAULT_MODEL_REGISTRY.get(base)
    except UnknownModelError:
        raise ValueError(_HARDEN_UNSUPPORTED) from None
    if lane not in spec.runnable_by:
        raise ValueError(_HARDEN_UNSUPPORTED)
    if lane == "gemini":
        embedded = agy_model_effort(model)
        if effort is not None and embedded is not None and embedded != effort:
            raise ValueError(_HARDEN_UNSUPPORTED)
        try:
            if effort is None:
                return render_agy_model(model)
            return render_seat_invocation(lane, model, effort).model
        except ValueError:
            raise ValueError(_HARDEN_UNSUPPORTED) from None
    return base


HARDEN_SUPPORTED_SUBSCRIPTION_ROUTES: dict[str, str] = {
    str(seat.harness or "").lower(): harden_subscription_model(
        str(seat.harness or "").lower(), seat.model, seat.effort
    )
    for seat in DEFAULT_SEATS
    if str(seat.harness or "").lower() in _HARDEN_BROKER_LANES
}


def harden_subscription_review_board(board: Board) -> Board:
    """Validate every seat against the derived HARDEN routes without rewriting it.

    A seat whose model cannot resolve to a broker route raises here, at
    composition time, instead of at the provider boundary.  The seat keeps its
    configured model: the lane renderer (not this table) owns the invocation form.
    """
    for seat in board.seats:
        harden_subscription_model(
            str(seat.harness or "").lower(), seat.model, seat.effort
        )
    return board


_REVIEW_READONLY_TOOLS = ("Read", "Glob", "Grep", "LS")
_AUTHORIZATION_SEAL = object()
_BROKER_MAX_BYTES = 16384
_BROKER_RESPONSE_MAX_BYTES = 65536
_BROKER_RESPONSE_STATUSES = frozenset({
    "OK", "EMPTY", "TIMEOUT", "ERROR", "DEGRADED", "UNAVAILABLE",
})
_BROKER_TRANSPORT_ALLOWANCE_NS = 2_000_000_000
_PRE_ACTIVATION_FRESHNESS_NS = 30_000_000_000
_LEASES_LOCK = threading.RLock()
_REVIEW_LEASES: dict[int, tuple[weakref.ReferenceType["ReviewIsolationAuthorization"], "_ReviewInvocationLease"]] = {}
_LEG_CLAIMS: dict[int, tuple[weakref.ReferenceType["ReviewLegAuthorization"], "_ReviewLegClaim"]] = {}
_COMPOSITION_AUTHORIZATION: ContextVar["ReviewCompositionAuthorization | None"] = ContextVar(
    "harden_review_composition_authorization", default=None
)
_REVIEW_INSTRUCTIONS_SHA256: ContextVar[str | None] = ContextVar(
    "harden_review_instructions_sha256", default=None
)


@dataclass(frozen=True)
class ReviewMonitoringPolicy:
    requested: str
    effective: str
    admission_window_s: float = 10.0
    model_deadline_s: None = None


def resolve_review_monitoring_policy(
    requested: str, board: object, *, timeouts_by_leg: Mapping | None = None,
    mode: str = "review", capture: bool = False, research: bool = False,
    gateway: bool = False, native_fill_requested: bool = False,
) -> ReviewMonitoringPolicy:
    """Pure whole-board preflight; never probe or replace a requested seat.

    ``native_fill_requested``: the caller supplied a native leg fill (EC-REVIEWTRUTH-14). Under
    heartbeat-only that route is unsupported (CONTRACTS.md, review monitoring policy v1: no native
    host seat); it is refused HERE, before composition, auth, minting or any launch, so a fill can
    never be bound as a usable OK under a policy that excludes it (agent-harness#908 board r4 (d)).
    """
    if requested not in ("bounded", "heartbeat_only"):
        raise ValueError("review_monitoring_policy_invalid")
    if requested == "heartbeat_only":
        if timeouts_by_leg:
            raise ValueError("review_monitoring_timeout_conflict")
        if native_fill_requested:
            raise ValueError("review_monitoring_unsupported_route:native_fill")
        if mode != "review" or capture or research or gateway:
            raise ValueError("review_monitoring_unsupported_transport")
        if getattr(board, "allow_api_key_fallback", False):
            raise ValueError("review_monitoring_unsupported_api_fallback")
        for seat in getattr(board, "seats", ()):
            lane = str(seat.harness or "").lower()
            if (lane not in ("claude", "codex", "grok", "gemini")
                or seat.auth != AUTH_SUBSCRIPTION or seat.backing != BACKING_HOMEBREW
                or seat.host_leg):
                raise ValueError(f"review_monitoring_unsupported_route:{lane or 'unresolved'}")
            harden_subscription_model(lane, seat.model, seat.effort)
    return ReviewMonitoringPolicy(requested, requested)


@dataclass(frozen=True)
class BrokerRequest:
    operation: str
    nonce: str
    harness: str
    model: str
    purpose: str
    input_sha256: str


@dataclass(frozen=True)
class ReviewLegAuthorization:
    """Sealed short-lived authority for exactly one brokered provider leg."""

    operation: str
    purpose: str
    input_sha256: str
    instructions_sha256: str
    canonical_repo_sha256: str
    broker_contract: str
    harness: str
    model: str
    issued_monotonic_ns: int
    expires_monotonic_ns: int
    _seal: object
    monitoring_policy: str = "bounded"


@dataclass(frozen=True)
class ReviewCompositionAuthorization:
    """Short pre-effect authority for a single review-board composition."""

    operation: str
    issued_monotonic_ns: int
    _seal: object


class _ReviewInvocationLease:
    """Private, process-local lifecycle state; it is deliberately not evidence."""

    def __init__(self, authorization: "ReviewIsolationAuthorization") -> None:
        self.lock = threading.RLock()
        self.prepared_monotonic_ns = authorization.issued_monotonic_ns
        self.route_counts = Counter(authorization.routes)
        self.active = False
        self.closed = False
        self.monitoring_policy = authorization.monitoring_policy
        self.cancel_event = threading.Event()


class _ReviewLegClaim:
    """Private single-consumer state for a minted leg capability."""

    def __init__(self, authorization: ReviewLegAuthorization, lease: _ReviewInvocationLease | None) -> None:
        self.lock = threading.Lock()
        self.claimed = False
        self.monitoring_policy = authorization.monitoring_policy
        self.lease = lease


class _BrokerInferenceAdapter:
    """Internal adapter with an owned cancellation and quiescence contract."""

    __slots__ = ("invoke", "cancel", "is_quiescent", "_seal")

    def __init__(
        self,
        invoke: Callable[[], tuple[str, str]],
        cancel: Callable[[], None],
        is_quiescent: Callable[[], bool],
        *,
        seal: object,
    ) -> None:
        self.invoke = invoke
        self.cancel = cancel
        self.is_quiescent = is_quiescent
        self._seal = seal


_ADAPTER_SEAL = object()


def _make_broker_inference_adapter(
    invoke: Callable[[], tuple[str, str]],
    cancel: Callable[[], None],
    is_quiescent: Callable[[], bool],
) -> _BrokerInferenceAdapter:
    """Create the only accepted broker adapter; bare callbacks are rejected."""
    if not all(callable(value) for value in (invoke, cancel, is_quiescent)):
        raise ValueError("broker inference adapter requires cancellation and quiescence")
    if not is_quiescent():
        raise ValueError("broker inference adapter is not initially quiescent")
    return _BrokerInferenceAdapter(invoke, cancel, is_quiescent, seal=_ADAPTER_SEAL)


def _remember_lease(authorization: "ReviewIsolationAuthorization") -> None:
    key = id(authorization)

    def discard(reference: weakref.ReferenceType[ReviewIsolationAuthorization]) -> None:
        with _LEASES_LOCK:
            current = _REVIEW_LEASES.get(key)
            if current is not None and current[0] is reference:
                _REVIEW_LEASES.pop(key, None)

    with _LEASES_LOCK:
        _REVIEW_LEASES[key] = (weakref.ref(authorization, discard), _ReviewInvocationLease(authorization))


def _lease_for(authorization: "ReviewIsolationAuthorization") -> _ReviewInvocationLease:
    with _LEASES_LOCK:
        current = _REVIEW_LEASES.get(id(authorization))
        if current is None or current[0]() is not authorization:
            raise ValueError("missing HARDEN review invocation lease")
        return current[1]


def _remember_leg_claim(authorization: ReviewLegAuthorization, lease: _ReviewInvocationLease | None = None) -> None:
    key = id(authorization)

    def discard(reference: weakref.ReferenceType[ReviewLegAuthorization]) -> None:
        with _LEASES_LOCK:
            current = _LEG_CLAIMS.get(key)
            if current is not None and current[0] is reference:
                _LEG_CLAIMS.pop(key, None)

    with _LEASES_LOCK:
        _LEG_CLAIMS[key] = (weakref.ref(authorization, discard), _ReviewLegClaim(authorization, lease))


def _claim_leg_authorization(authorization: ReviewLegAuthorization) -> None:
    with _LEASES_LOCK:
        current = _LEG_CLAIMS.get(id(authorization))
        if current is None or current[0]() is not authorization:
            raise ValueError("missing HARDEN review leg claim")
        claim = current[1]
    with claim.lock:
        if authorization.monitoring_policy != claim.monitoring_policy:
            raise ValueError("review_monitoring_policy_mismatch")
        if claim.claimed:
            raise ValueError("HARDEN review leg capability already consumed")
        claim.claimed = True


def _leg_operation_active(authorization: ReviewLegAuthorization) -> bool:
    with _LEASES_LOCK:
        entry = _LEG_CLAIMS.get(id(authorization))
        if entry is None or entry[0]() is not authorization:
            return False
        claim = entry[1]
    if claim.monitoring_policy != authorization.monitoring_policy:
        return False
    lease = claim.lease
    if lease is None:
        return authorization.monitoring_policy == "bounded"
    with lease.lock:
        return lease.active and not lease.closed and not lease.cancel_event.is_set()


def _recv_frame(sock: socket.socket, maximum: int, *, admission_check: Callable[[], float] | None = None) -> bytes:
    """Read one length-delimited AF_UNIX message; streams have no message edges."""
    def exact(size: int) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        while remaining:
            if admission_check is not None:
                sock.settimeout(admission_check())
            chunk = sock.recv(remaining)
            if not chunk:
                raise ValueError("truncated broker frame")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    size = struct.unpack("!I", exact(4))[0]
    if size > maximum:
        raise ValueError("broker frame too large")
    return exact(size)


def _send_frame(sock: socket.socket, payload: bytes) -> None:
    sock.sendall(struct.pack("!I", len(payload)) + payload)


def _poll_socket(sock: socket.socket, mask: int, timeout_s: float) -> None:
    """Wait up to ``timeout_s`` for ``sock`` readiness using poll() (supports fd >= 1024)."""
    poller = select.poll()
    poller.register(sock, mask)
    poller.poll(max(0, int(math.ceil(timeout_s * 1000))))


def start_context_carrying_thread(
    target: "Callable[[], None]", *, daemon: bool
) -> threading.Thread:
    """Start a thread that INHERITS the caller's context, and return it.

    This exists as a named function so the property can be tested by EXECUTION. The
    previous guard asserted that the literal ``copy_context()`` appeared on the line that
    built the thread, and a reviewer defeated it in one line while fully restoring the
    defect::

        threading.Thread(target=(lambda _ctx=copy_context(): serve()), ...)

    ``copy_context()`` is present, its result is discarded, the serve thread gets a fresh
    context, and all four tests passed. That is the same instrument class this branch has
    now been caught by twice: a source-text check proves a mechanism is MENTIONED, never
    that it WORKS. A helper you can call is the difference.

    Why it matters here: ``serve`` launches the provider, and every ContextVar the parent
    set -- ``_EGRESS_LAUNCH_PREFIX`` above all -- reads back as its default on a plain
    thread, so the seat launches outside its network namespace while the parent records
    that it was filtered (agent-harness#890 board rounds 5 and 6).
    """
    thread = threading.Thread(target=copy_context().run, args=(target,), daemon=daemon)
    thread.start()
    return thread


class _BrokerCancelledError(ValueError):
    """Internal broker cancellation sentinel; subclasses ValueError for callers."""


class _BrokerShutdownStop(Exception):
    """Internal sentinel when a deliberate typed broker shutdown stops frame I/O."""


class CredentiallessAdapterFailure(ValueError):
    """The credentialless client failed only because the adapter it served raised, while every
    independent broker check held (agent-harness#1823). The adapter's exception is its
    ``__cause__``, and it is the one wrapper that ``panel_invoker._exception_failure`` looks
    through; its message is the plain wrapper's."""


def _credentialless_client_failure(
    error: "list[BaseException]", *, adapter_failure: BaseException | None, timed_out: bool,
    cancelled: bool, serving: bool, adapter_quiescent: bool, client_exit_expected: bool,
    returncode: int | None,
) -> ValueError:
    """The exception a failed credentialless client raises (agent-harness#1823).

    ``adapter_failure`` is the exception the adapter's own invocation raised, tracked apart
    from ``error``, the shared list every serve, cancellation, termination, read and
    pipe-closing failure lands in. It is the cause only when it is the SOLE failure: it is
    the one entry in ``error``, there was no deadline and no cancellation, the serve thread
    finished, the adapter is quiescent, and the client's exit is the expected consequence of
    the adapter failure (`_client_exit_expected`). Anything else -- including an abnormal or
    unknown client exit -- is the broker's own failure and is never chained, so a nested
    refusal cannot stand in for it. The deadline is no second failure when a provider
    compatibility check failed: a check ends by the leg's own deadline, which comes first, so
    only its cleanup outlasted the broker."""
    from ..seat_provider_compatibility import CompatibilityUnavailable

    late_check = timed_out and isinstance(adapter_failure, CompatibilityUnavailable)
    message = (f"credentialless broker client failed: "
               f"{error[0] if error else 'deadline' if timed_out else returncode}")
    sole = (adapter_failure is not None and len(error) == 1 and error[0] is adapter_failure
            and client_exit_expected
            and not (timed_out and not late_check or cancelled or serving
                     or not adapter_quiescent))
    if sole:
        failure = CredentiallessAdapterFailure(message)
        failure.__cause__ = adapter_failure
        return failure
    return ValueError(message)


def _past_deadline(elapsed_s: float, deadline_s: float | None) -> bool:
    return deadline_s is not None and elapsed_s >= max(1.0, deadline_s) + 2.0


def _client_wait_decision(*, cancelled: bool, failed: bool, elapsed_s: float,
                          deadline_s: float | None) -> str | None:
    """What ends the credentialless client's wait now: a cancellation, then the deadline,
    then a serve failure; ``None`` keeps waiting. The clock is read BEFORE a serve failure
    ends the wait, so a failure first seen past the deadline still counts as the deadline."""
    if cancelled:
        return "cancelled"
    if _past_deadline(elapsed_s, deadline_s):
        return "deadline"
    return "failed" if failed else None


#: The client's exit status when the broker closes its connection without a response: its
#: ``exact()`` read raises an uncaught ``RuntimeError`` (see the client program below).
_CLIENT_TRUNCATED_EXIT = 1
#: How long a serve failure waits for the client's own exit before cleanup may signal it.
_CLIENT_EXIT_GRACE_S = 1.0


@dataclass
class _ClientWait:
    """What the client's wait saw, up to the point where cleanup may signal the client."""

    stdout: bytes = b""
    stderr: bytes = b""
    completed: bool = False
    timed_out: bool = False
    cancelled: bool = False
    #: The client's OWN exit status and when it was observed, before any cleanup signal;
    #: ``None`` when it had not exited (its exit is then unknown).
    exit_status: int | None = None
    exit_ns: int | None = None


def _await_client(
    proc: "subprocess.Popen[bytes]", payload: bytes | None, *,
    failed: Callable[[], bool], cancelled: Callable[[], bool], started: float,
    deadline_s: float | None, clock: Callable[[], float] | None = None,
    clock_ns: Callable[[], int] | None = None,
) -> _ClientWait:
    """The credentialless client's wait (agent-harness#1823), up to the point where the
    broker's cleanup may signal the client. The deadline is read before a serve failure ends
    the wait AND whenever the client's read completes, so a completion past the deadline is
    a timeout. After a serve failure the client is given :data:`_CLIENT_EXIT_GRACE_S` to exit
    on its own (its truncated read), and its own exit status is observed before cleanup.
    The clocks default to this module's ``time`` as it is at the call."""
    clock = clock or time.monotonic
    clock_ns = clock_ns or time.monotonic_ns
    wait = _ClientWait()
    while True:
        decision = _client_wait_decision(cancelled=cancelled(), failed=failed(),
                                         elapsed_s=clock() - started, deadline_s=deadline_s)
        if decision == "cancelled":
            wait.cancelled = True
            rc = proc.poll()
            if rc is not None:
                wait.exit_status, wait.exit_ns = rc, clock_ns()
            return wait
        if decision == "deadline":
            wait.timed_out = True
            rc = proc.poll()
            if rc is not None:
                wait.exit_status, wait.exit_ns = rc, clock_ns()
            return wait
        if decision == "failed" and payload is not None:
            return wait  # the client never had its request: its exit cannot follow from it
        try:
            wait.stdout, wait.stderr = proc.communicate(
                payload, timeout=_CLIENT_EXIT_GRACE_S if decision == "failed" else 0.1)
        except subprocess.TimeoutExpired:
            if decision == "failed":
                return wait  # still running after the grace: an unknown exit
            payload = None
            continue
        wait.exit_status, wait.exit_ns = proc.returncode, clock_ns()
        wait.completed = proc.returncode == 0
        wait.timed_out = _past_deadline(clock() - started, deadline_s)
        return wait


def _client_exit_expected(wait: "_ClientWait | None", adapter_failure_ns: int | None) -> bool:
    """Whether the client's exit is the expected consequence of an adapter-only failure: its
    OWN exit, observed before any cleanup signal, with the truncated-response status, after
    the adapter failed. A signal death or any other status, an exit before the adapter
    failed, or no observation at all is an abnormal or unknown exit, which keeps the
    broker's failure. A client still waiting at the deadline has not exited at all."""
    if wait is not None and wait.timed_out and wait.exit_status is None:
        return adapter_failure_ns is not None
    return (wait is not None and wait.exit_status == _CLIENT_TRUNCATED_EXIT
            and wait.exit_ns is not None and adapter_failure_ns is not None
            and wait.exit_ns >= adapter_failure_ns)


#: The longest AF_UNIX socket path Linux binds: ``sun_path`` is 108 bytes with its NUL.
AF_UNIX_PATH_MAX = 107
#: The typed refusal when no candidate base keeps the broker socket within that limit.
BROKER_SOCKET_PATH_TOO_LONG = "seat_broker_socket_path_too_long"
_BROKER_ROOT_PREFIX = "phase-loop-broker-"
_BROKER_ROOT_RANDOM_HEX = 8
_BROKER_SOCKET_NAME = "intended-inference.sock"


def trusted_directory(path: str, *, private: bool = False) -> str | None:
    """``path`` when it is an absolute, normalized directory that no other account can
    replace or redirect, else ``None``. Every component is a real directory (no link)
    owned by root or this account, and writable by no one else unless it is a root-owned
    sticky directory (``/tmp``), where only an entry's owner can rename it. ``private``
    also requires the leaf to be this account's own, mode 0700."""
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") \
            or os.path.normpath(path) != path:
        return None
    current = "/"
    for part in ("", *path.split("/")[1:]):
        current = os.path.join(current, part) if part else current
        try:
            info = os.lstat(current)
        except OSError:
            return None
        if not trusted_component(info):
            return None
    if private and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        return None
    return path


def trusted_component(info: os.stat_result) -> bool:
    """A real directory owned by root or this account that no one else can write to,
    except a root-owned sticky directory, where only an entry's owner can rename it."""
    mode = stat.S_IMODE(info.st_mode)
    return (stat.S_ISDIR(info.st_mode) and info.st_uid in {0, os.getuid()}
            and (not mode & 0o022 or (info.st_uid == 0 and bool(mode & stat.S_ISVTX))))


def spelled_without_parent_steps(raw: str | None) -> str | None:
    """``raw`` normalized, or ``None`` when it is not absolute or has a ``..`` component:
    the kernel follows a link before applying ``..``, so collapsing it lexically could
    name a different directory than the one the variable reaches."""
    if not raw or not raw.startswith("/") or ".." in raw.split("/"):
        return None
    return os.path.normpath(raw)


def _temp_dir_spelling() -> str | None:
    """The temp dir as its variable spells it, refused like any base with a ``..``."""
    chosen = tempfile.gettempdir()
    for name in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(name)
        if value and os.path.abspath(value) == chosen:
            return spelled_without_parent_steps(value)
    return spelled_without_parent_steps(chosen)


def _broker_socket_path(base: str, name: str) -> str:
    """The exact pathname the broker binds for a root named ``name`` under ``base``."""
    return os.path.join(base, name, _BROKER_SOCKET_NAME)


def _fits(base: str) -> bool:
    name = _BROKER_ROOT_PREFIX + "0" * _BROKER_ROOT_RANDOM_HEX
    return len(os.fsencode(_broker_socket_path(base, name))) <= AF_UNIX_PATH_MAX


def _socket_base_candidates() -> tuple[str | None, ...]:
    runtime = spelled_without_parent_steps(os.environ.get("XDG_RUNTIME_DIR"))
    temp = _temp_dir_spelling()
    return (
        trusted_directory(runtime, private=True) if runtime is not None else None,
        trusted_directory(temp) if temp is not None else None,
        _sticky_tmp(),
    )


def _sticky_tmp() -> str | None:
    """``/tmp`` when it is an unlinked root-owned sticky directory; otherwise ``None``."""
    try:
        info = os.lstat("/tmp")
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_mode & stat.S_ISVTX:
        return "/tmp"
    return None


def broker_socket_base() -> str:
    """The directory the broker's private socket root is created in, independent of how
    long ``TMPDIR`` is: a private ``$XDG_RUNTIME_DIR``, else the temp dir, else ``/tmp``,
    the first that :func:`trusted_directory` admits and whose socket pathname, spelled
    exactly as it is bound, fits :data:`AF_UNIX_PATH_MAX`. Raises
    ``ValueError(BROKER_SOCKET_PATH_TOO_LONG)`` when none does."""
    for base in _socket_base_candidates():
        if base is not None and _fits(base):
            return base
    raise ValueError(BROKER_SOCKET_PATH_TOO_LONG)


def _admitted_socket_base(base: str | None) -> str:
    """``base`` re-checked at construction (or a fresh choice when none was carried)."""
    if base is None:
        return broker_socket_base()
    if base in _socket_base_candidates() and _fits(base):
        return base
    raise ValueError(BROKER_SOCKET_PATH_TOO_LONG)


def _make_broker_root(base: str) -> Path:
    """A fresh 0700 root under ``base``, created with that mode and spelled exactly as
    ``base`` joined with its name, so the checked and the bound pathname are one string."""
    for _ in range(16):
        root = os.path.join(base, _BROKER_ROOT_PREFIX + secrets.token_hex(_BROKER_ROOT_RANDOM_HEX // 2))
        try:
            os.mkdir(root, 0o700)
        except FileExistsError:
            continue
        return Path(root)
    raise FileExistsError("no unused broker root name")


def _teardown_failure_first(run):
    """A provider teardown failure the broker collected ends its client call as that, whatever
    else then failed: its cancellation, its evidence or its own cleanup."""
    @functools.wraps(run)
    def client(self, *args, **kwargs):
        self._client_errors: list[BaseException] = []
        try:
            return run(self, *args, **kwargs)
        except Exception as exc:
            from ..panel_invoker import unproven_teardown

            for failure in (exc, *self._client_errors):
                fatal = unproven_teardown(failure)
                if fatal is not None:
                    raise fatal
            raise

    return client


class ParentUnixBroker:
    """One-request parent-owned AF_UNIX broker; child selects no provider action."""
    def __init__(
        self,
        authorization: ReviewLegAuthorization,
        *,
        harness: str,
        model: str,
        staged_dir: Path,
        canonical_repo: Path,
        socket_base: str | None = None,
    ) -> None:
        # Retention state first: a root is removed only when no client ever launched or
        # the client, server and adapter were all proven quiescent.
        self._client_launched = False
        self._quiescence_proven = False
        self._adapter: _BrokerInferenceAdapter | None = None
        if (
            not isinstance(authorization, ReviewLegAuthorization)
            or authorization._seal is not _AUTHORIZATION_SEAL
            or authorization.broker_contract != PARENT_UNIX_BROKER_V1
            or (harness, model) != (authorization.harness, authorization.model)
            or time.monotonic_ns() >= authorization.expires_monotonic_ns
        ):
            raise ValueError("broker route is not authorized")
        _claim_leg_authorization(authorization)
        bundle = staged_dir / "review-bundle.md"
        instructions = staged_dir / "review-instructions.md"
        if (
            not bundle.is_file()
            or not instructions.is_file()
            or bundle.stat().st_mode & 0o222
            or instructions.stat().st_mode & 0o222
            or sha256(bundle.read_bytes()).hexdigest() != authorization.input_sha256
            or sha256(instructions.read_bytes()).hexdigest() != authorization.instructions_sha256
        ):
            raise ValueError("broker stage is not immutable and bound")
        self.authorization, self.harness, self.model = authorization, harness, model
        self.staged_dir = staged_dir.resolve()
        self.canonical_repo = canonical_repo.resolve()
        if (
            not self.canonical_repo.is_dir()
            or _canonical_repo_digest(self.canonical_repo)
            != authorization.canonical_repo_sha256
        ):
            raise ValueError("broker canonical repository authority is not probeable")
        try:
            from ..review_stage import host_git

            listed = host_git(
                self.canonical_repo, "ls-files", "-z", check=True,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=3,
                offline=True,
            ).stdout.split("\0")
            probe_file = next(
                (
                    self.canonical_repo / relative
                    for relative in listed
                    if relative
                    and (self.canonical_repo / relative).is_file()
                ),
                None,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            probe_file = None
        if probe_file is None:
            raise ValueError("broker canonical repository authority is not probeable")
        self._canonical_probe_file = probe_file
        self._instruction_sha256 = sha256(instructions.read_bytes()).hexdigest()
        self.nonce = secrets.token_hex(32)
        self.evidence: dict[str, object] = {
            "schema": PARENT_UNIX_BROKER_V1,
            "stage_bundle_sha256": authorization.input_sha256,
            "stage_instructions_sha256": self._instruction_sha256,
            "leg_authorization_instructions_sha256": authorization.instructions_sha256,
            "leg_authorization_issued_monotonic_ns": authorization.issued_monotonic_ns,
            "leg_authorization_expires_monotonic_ns": authorization.expires_monotonic_ns,
            "canonical_repo_sha256": authorization.canonical_repo_sha256,
            "canonical_repo_probe_file_sha256": sha256(str(probe_file).encode()).hexdigest(),
            "cleanup_root_removed": False,
            "child_quiescent": False,
        }
        self._sock: socket.socket | None = None
        self._host_secret_probe: Path | None = None
        # The root is made with mode 0700 and spelled exactly as it is bound; everything
        # after its creation runs under the cleanup below.
        self.root = _make_broker_root(_admitted_socket_base(socket_base))
        self.path = self.root / _BROKER_SOCKET_NAME; self._used = False
        secret_fd = None
        try:
            info = os.lstat(self.root)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077):
                raise ValueError("broker socket root is not private")
            secret_fd, secret_path = tempfile.mkstemp(prefix="phase-loop-host-probe-")
            self._host_secret_probe = Path(secret_path)
            os.fchmod(secret_fd, 0o600)
            os.write(secret_fd, secrets.token_bytes(32))
            os.close(secret_fd)
            secret_fd = None
            if len(os.fsencode(str(self.path))) > AF_UNIX_PATH_MAX:
                raise ValueError(BROKER_SOCKET_PATH_TOO_LONG)
            self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._sock.bind(str(self.path))
            self._sock.listen(1)
            self._sock.settimeout(10)
            self.path.chmod(0o600)
        except BaseException:
            if secret_fd is not None:
                os.close(secret_fd)
            try:
                self.close()
            except OSError:
                self.evidence["cleanup_failed"] = True
            raise
        self._connection: socket.socket | None = None
        self._conn_lock = threading.Lock()
        self._shutdown_connection: socket.socket | None = None
        self._shutdown_disposition: str | None = None
        self._cancel_event = threading.Event()
        self._stopping = False

    def _admission_remaining(self) -> float:
        remaining = (self.authorization.expires_monotonic_ns - time.monotonic_ns()) / 1e9
        if remaining <= 0:
            raise ValueError("broker authorization expired")
        if self._stopping or self._cancel_event.is_set() or not _leg_operation_active(self.authorization):
            raise _BrokerCancelledError("broker operation cancelled or closed")
        return remaining

    def _wake_server(self, *, disposition: str | None = None) -> None:
        with self._conn_lock:
            self._stopping = True
            if disposition in {"deadline_exceeded", "operation_cancelled"}:
                self._shutdown_disposition = disposition
                if self._connection is not None:
                    self._shutdown_connection = self._connection
            conn = self._connection
            if conn is not None:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _prelaunch_admission_remaining(self) -> float:
        try:
            return self._admission_remaining()
        except _BrokerCancelledError:
            self.evidence["broker_failure_disposition"] = "operation_cancelled"
            raise ValueError("broker operation cancelled or closed") from None

    def _accept_connection(self) -> socket.socket:
        """Accept one client connection without blocking past deliberate shutdown or 10s."""
        self._sock.setblocking(False)
        accept_deadline_ns = time.monotonic_ns() + 10_000_000_000
        while True:
            with self._conn_lock:
                if self._stopping:
                    if self._shutdown_disposition in {"deadline_exceeded", "operation_cancelled"}:
                        raise _BrokerShutdownStop()
                    raise OSError("broker stopping during accept")
                now_ns = time.monotonic_ns()
                admission_remaining = (self.authorization.expires_monotonic_ns - now_ns) / 1e9
                if admission_remaining <= 0:
                    raise ValueError("broker authorization expired")
                if self._cancel_event.is_set() or not _leg_operation_active(self.authorization):
                    raise _BrokerCancelledError("broker operation cancelled or closed")
                accept_remaining = (accept_deadline_ns - now_ns) / 1e9
                if accept_remaining <= 0:
                    raise TimeoutError("timed out")
                timeout = min(accept_remaining, admission_remaining)
                try:
                    conn, _ = self._sock.accept()
                except (BlockingIOError, InterruptedError):
                    conn = None
                if conn is not None:
                    self._connection = conn
                    return conn
            _poll_socket(self._sock, select.POLLIN, min(0.05, timeout))

    def _recv_request_frame(self, conn: socket.socket, maximum: int) -> bytes:
        """Read one length-delimited AF_UNIX request atomically with respect to shutdown."""
        conn.setblocking(False)

        def exact(size: int) -> bytes:
            chunks: list[bytes] = []
            remaining = size
            while remaining:
                with self._conn_lock:
                    if self._shutdown_connection is conn:
                        raise _BrokerShutdownStop()
                    if self._stopping:
                        raise OSError("broker stopping during request read")
                    timeout = (self.authorization.expires_monotonic_ns - time.monotonic_ns()) / 1e9
                    if timeout <= 0:
                        raise ValueError("broker authorization expired")
                    if self._cancel_event.is_set() or not _leg_operation_active(self.authorization):
                        raise _BrokerCancelledError("broker operation cancelled or closed")
                    try:
                        chunk = conn.recv(remaining)
                    except (BlockingIOError, InterruptedError):
                        chunk = None
                if chunk is None:
                    _poll_socket(conn, select.POLLIN, min(0.05, timeout))
                    continue
                if not chunk:
                    raise ValueError("truncated broker frame")
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)

        size = struct.unpack("!I", exact(4))[0]
        if size > maximum:
            raise ValueError("broker frame too large")
        return exact(size)

    def _send_response_frame(self, conn: socket.socket, payload: bytes) -> None:
        """Write one broker response frame atomically with respect to deliberate shutdown."""
        frame = struct.pack("!I", len(payload)) + payload
        view = memoryview(frame)
        sent = 0
        conn.setblocking(False)
        while sent < len(frame):
            with self._conn_lock:
                if self._shutdown_connection is conn:
                    return
                if self._stopping:
                    raise OSError("broker stopping during response send")
                try:
                    written = conn.send(view[sent:])
                except (BlockingIOError, InterruptedError):
                    written = None
            if written is None:
                _poll_socket(conn, select.POLLOUT, 0.05)
                continue
            if written == 0:
                raise ConnectionResetError("broker response send returned 0 bytes")
            sent += written

    def _adapter_quiescent(self) -> bool:
        """The launched client's inference adapter reports its provider cleanup proven."""
        adapter = self._adapter
        if adapter is None:
            return False
        try:
            return adapter.is_quiescent() is True
        except Exception:
            return False

    def close(self, *, adapter_quiescent: bool | None = None) -> None:
        """Close the listener; remove the root only when no client launched, or when the
        client, server and adapter cleanup were all proven (``adapter_quiescent`` defaults
        to the launched adapter's own quiescence report, and to retention without one)."""
        sock = getattr(self, "_sock", None)
        if sock is not None:
            sock.close()
        if adapter_quiescent is None:
            adapter_quiescent = self._adapter_quiescent()
        if not self._client_launched or (self._quiescence_proven and adapter_quiescent):
            try: self.path.unlink()
            except FileNotFoundError: pass
            try: self.root.rmdir()
            except OSError: pass
        probe = self._host_secret_probe
        if probe is not None:
            try: probe.unlink()
            except FileNotFoundError: pass
        self.evidence["cleanup_root_removed"] = not self.root.exists()
        self.evidence["host_secret_probe_removed"] = probe is None or not probe.exists()
    @staticmethod
    def _proc_stat(pid: int) -> tuple[int, int]:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        end = raw.rfind(")")
        fields = raw[end + 2:].split()
        if end < 1 or len(fields) < 20 or not all(x.lstrip("-").isdigit() for x in (fields[1], fields[19])):
            raise ValueError("unverifiable broker proc stat")
        return int(fields[1]), int(fields[19])  # ppid, start-time ticks

    @classmethod
    def _descends_from(cls, peer_pid: int, root_pid: int, root_start: int) -> bool:
        seen: set[int] = set(); current = peer_pid
        for _ in range(32):
            if current in seen or current <= 1: return False
            seen.add(current)
            ppid, started = cls._proc_stat(current)
            if current == root_pid: return started == root_start
            current = ppid
        return False

    @contextlib.contextmanager
    def _active_connection(self, conn: socket.socket):
        try:
            with conn:
                yield conn
        finally:
            with self._conn_lock:
                if self._connection is conn:
                    self._connection = None

    def serve_once(
        self,
        adapter: _BrokerInferenceAdapter,
        *,
        expected_pid: int,
        expected_start: int,
    ) -> None:
        try:
            conn = self._accept_connection()
        except _BrokerShutdownStop:
            return
        with self._active_connection(conn):
            if not hasattr(socket, "SO_PEERCRED"): raise ValueError("peer credentials unavailable")
            peer = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            pid, uid, gid = struct.unpack("3i", peer)
            if uid != os.getuid() or gid != os.getgid() or not self._descends_from(pid, expected_pid, expected_start): raise ValueError("broker peer ancestry mismatch")
            self.evidence.update({"peer_pid": pid, "peer_uid": uid, "peer_gid": gid, "peer_ancestry_verified": True})
            if time.monotonic_ns() >= self.authorization.expires_monotonic_ns: raise ValueError("broker authorization expired")
            try:
                raw = self._recv_request_frame(conn, _BROKER_MAX_BYTES)
            except _BrokerShutdownStop:
                return
            data = _loads_strict(raw)
            if not isinstance(data, dict) or set(data) != {"schema","operation","nonce","harness","model","purpose","input_sha256"}: raise ValueError("broker request grammar")
            if self._used or data != {"schema":PARENT_UNIX_BROKER_V1,"operation":self.authorization.operation,"nonce":self.nonce,"harness":self.harness,"model":self.model,"purpose":self.authorization.purpose,"input_sha256":self.authorization.input_sha256}: raise ValueError("broker request binding")
            with self._conn_lock:
                if self._shutdown_connection is conn:
                    return
            self._admission_remaining()
            self._used = True
            conn.settimeout(None)
            try:
                status, text = adapter.invoke()
            except BaseException as exc:
                # The adapter's own outcome, apart from every transport and cleanup error
                # (agent-harness#1823): recorded before the connection closes on the way out.
                self._adapter_failure = (exc, time.monotonic_ns())
                raise
            if (
                status not in _BROKER_RESPONSE_STATUSES
                or not isinstance(text, str)
                or len(text.encode()) > _BROKER_RESPONSE_MAX_BYTES
            ):
                raise ValueError("broker response grammar")
            # The response schema has no control channel: text is opaque inference
            # prose, while redirect/auth/session/provider/tool/command metadata has
            # no representable field and is rejected by the exact-key check below.
            self._send_response_frame(
                conn,
                json.dumps({"schema":PARENT_UNIX_BROKER_V1,"status":status,"text":text}, separators=(",", ":"), allow_nan=False).encode(),
            )

    @_teardown_failure_first
    def run_credentialless_client(
        self, adapter: _BrokerInferenceAdapter, *, deadline_s: float | None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        """Run the sole child operation: a fixed broker request in a no-net namespace."""
        if (
            not isinstance(adapter, _BrokerInferenceAdapter)
            or adapter._seal is not _ADAPTER_SEAL
            or not adapter.is_quiescent()
        ):
            raise ValueError("broker requires a quiescent cancellable inference adapter")
        heartbeat_only = self.authorization.monitoring_policy == "heartbeat_only"
        if (heartbeat_only and deadline_s is not None) or (not heartbeat_only and (
            deadline_s is None or not math.isfinite(deadline_s) or deadline_s <= 0
        )):
            raise ValueError("review_monitoring_policy_mismatch")
        self._quiescence_proven = False
        self._adapter = adapter
        if cancel_event is not None:
            self._cancel_event = cancel_event
        self._prelaunch_admission_remaining()
        bwrap = Path("/usr/bin/bwrap")
        python = Path("/usr/bin/python3")
        if platform.system() != "Linux" or not bwrap.is_file() or not os.access(bwrap, os.X_OK) or not python.is_file():
            raise ValueError("HARDEN broker requires canonical bwrap and python3")
        request = {"schema":PARENT_UNIX_BROKER_V1,"operation":self.authorization.operation,"nonce":self.nonce,"harness":self.harness,"model":self.model,"purpose":self.authorization.purpose,"input_sha256":self.authorization.input_sha256}
        host_netns_inode = os.stat("/proc/self/ns/net").st_ino
        # This program is generated only from parent-owned constants.  It has no
        # command, provider, prompt, credential, or route parameter: it proves the
        # mount/env/socket posture before making the one fixed broker request.
        code = "\n".join((
            "import hashlib, json, os, socket, sys",
            "from pathlib import Path",
            "root = Path('/run/phase-loop-review')",
            f"assert hashlib.sha256((root / 'review-bundle.md').read_bytes()).hexdigest() == {self.authorization.input_sha256!r}",
            f"assert hashlib.sha256((root / 'review-instructions.md').read_bytes()).hexdigest() == {self._instruction_sha256!r}",
            "assert not any(name in os.environ for name in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','GEMINI_API_KEY','GOOGLE_API_KEY','HOME','XDG_CONFIG_HOME'))",
            "assert not ((root / 'review-bundle.md').stat().st_mode & 0o222)",
            "assert not ((root / 'review-instructions.md').stat().st_mode & 0o222)",
            "try:\n    (root / 'review-bundle.md').write_bytes(b'x')\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('stage writable')",
            f"try:\n    Path({str(self.staged_dir / 'review-bundle.md')!r}).read_bytes()\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('live bundle exposed')",
            f"try:\n    Path({str(self.staged_dir / 'review-instructions.md')!r}).read_bytes()\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('live instructions exposed')",
            f"try:\n    Path({str(self._host_secret_probe)!r}).read_bytes()\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('host secret exposed')",
            f"try:\n    Path({str(self._canonical_probe_file)!r}).read_bytes()\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('canonical repo file exposed')",
            f"try:\n    Path({str(self.canonical_repo)!r}).stat()\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('canonical repo directory exposed')",
            "try:\n    os.fstat(3)\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('inherited fd')",
            "probe = socket.socket(socket.AF_UNIX)\ntry:\n    probe.connect('/run/phase-loop-broker/not-the-broker.sock')\nexcept OSError:\n    pass\nelse:\n    raise RuntimeError('alternate socket')\nfinally:\n    probe.close()",
            f"if os.stat('/proc/self/ns/net').st_ino == {host_netns_inode}:\n    raise RuntimeError('network namespace shared')",
            "sock = socket.socket(socket.AF_UNIX)",
            "sock.connect('/run/phase-loop-broker/intended-inference.sock')",
            "request = sys.stdin.buffer.read()",
            "sock.sendall(len(request).to_bytes(4, 'big') + request)",
            "def exact(size):\n    parts=[]\n    while size:\n        part=sock.recv(size)\n        if not part: raise RuntimeError('truncated response')\n        parts.append(part); size -= len(part)\n    return b''.join(parts)",
            "response_size = int.from_bytes(exact(4), 'big')",
            "assert response_size <= 65536",
            "response = json.loads(exact(response_size))",
            "assert set(response) == {'schema','status','text'} and response['schema'] == 'parent_unix_broker_v1'",
            "assert response['status'] in {'OK','EMPTY','TIMEOUT','ERROR','DEGRADED','UNAVAILABLE'} and isinstance(response['text'], str)",
            "print(json.dumps(response, separators=(',', ':')))",
        ))
        runtime_binds: list[str] = ["--ro-bind", "/usr", "/usr"]
        for runtime in ("/lib", "/lib64"):
            if Path(runtime).exists(): runtime_binds.extend(("--ro-bind", runtime, runtime))
        argv = [str(bwrap),"--info-fd","{info_fd}","--block-fd","{block_fd}","--unshare-all","--die-with-parent","--new-session","--clearenv",*runtime_binds,"--dir","/run","--dir","/run/phase-loop-broker","--ro-bind",str(self.path),"/run/phase-loop-broker/intended-inference.sock","--ro-bind",str(self.staged_dir),"/run/phase-loop-review","--tmpfs","/tmp","--proc","/proc","--dev","/dev","--setenv","PATH","/usr/bin","--setenv","PYTHONNOUSERSITE","1","--setenv","PYTHONDONTWRITEBYTECODE","1",str(python),"-I","-S","-c",code]
        error = self._client_errors
        child: list[tuple[subprocess.Popen[bytes], int]] = []
        self._adapter_failure: tuple[BaseException, int] | None = None
        client_wait: _ClientWait | None = None

        def serve() -> None:
            try:
                self.serve_once(
                    adapter, expected_pid=child[0][0].pid, expected_start=child[0][1]
                )
            except BaseException as exc: error.append(exc)
        thread = None
        proc = None
        start = None
        stdout = b""; stderr = b""; timed_out = False; provider_cancelled = False
        completed = False
        terminated = False
        started = time.monotonic()
        from .. import panel_invoker as _panel
        from .. import provider_tree_proof as _tree_proof

        try:
            pin_timeout = min(_tree_proof.PIN_TIMEOUT_S, self._prelaunch_admission_remaining())
            witness = _tree_proof.BwrapLaunch()
            launch = [str(witness.info_fd) if item == "{info_fd}" else str(witness.block_fd)
                      if item == "{block_fd}" else item for item in argv]
            try:
                proc=subprocess.Popen(launch,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env={"PATH":"/usr/bin","PYTHONNOUSERSITE":"1","PYTHONDONTWRITEBYTECODE":"1"},close_fds=True,start_new_session=True,pass_fds=(witness.info_fd, witness.block_fd))
            except BaseException:
                witness.abandon()
                raise
            self._client_launched = True
            try:
                witness.complete(
                    proc, timeout=pin_timeout, on_spawn=_panel._anchor_process_group,
                    before_gate=_panel._require_launch_proof,
                )
            except _tree_proof.WitnessUnavailable as exc:
                raise ValueError("credentialless broker client could not be witnessed") from exc
            _ppid, start = self._proc_stat(proc.pid)
            child.append((proc, start))
            thread = start_context_carrying_thread(serve, daemon=False)
            payload = json.dumps(request,separators=(",",":"),allow_nan=False).encode()
            client_wait = _await_client(
                proc, payload, failed=lambda: bool(error),
                cancelled=lambda: (self._cancel_event.is_set()
                                   or not _leg_operation_active(self.authorization)),
                started=started, deadline_s=deadline_s,
            )
            stdout, stderr = client_wait.stdout, client_wait.stderr
            completed, timed_out = client_wait.completed, client_wait.timed_out
            if client_wait.cancelled:
                error.append(_BrokerCancelledError("broker operation cancelled or closed"))
        finally:
            cleanup_cancelled = bool(
                (client_wait is not None and client_wait.cancelled)
                or self._cancel_event.is_set()
                or not _leg_operation_active(self.authorization)
            )
            if not completed or cleanup_cancelled:
                shutdown_disposition = (
                    "operation_cancelled" if cleanup_cancelled
                    else "deadline_exceeded" if timed_out
                    else None
                )
                self._wake_server(disposition=shutdown_disposition)
                try:
                    provider_cancelled = True
                    adapter.cancel()
                except BaseException as exc:
                    error.append(exc)
                finally:
                    if proc is not None:
                        terminated = True
                        try:
                            _panel._terminate_process_group(proc)
                        except BaseException as exc:
                            error.append(exc)
                        try:
                            stdout, stderr = proc.communicate(timeout=2)
                        except BaseException as exc:
                            error.append(exc)
            if proc is not None and not terminated:
                try:
                    _panel._terminate_process_group(proc)
                except BaseException as exc:
                    error.append(exc)
            if thread is not None:
                thread.join(timeout=_BROKER_TRANSPORT_ALLOWANCE_NS / 1_000_000_000)
            if proc is not None:
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        try: pipe.close()
                        except BaseException as exc: error.append(exc)
            try:
                provider_quiescent = adapter.is_quiescent()
            except BaseException as exc:
                error.append(exc)
                provider_quiescent = False
            client_proven = proc is None or (proc.poll() is not None and _panel._tree_quiescent(proc))
            self.evidence.update({
                "child_quiescent": client_proven,
                "broker_thread_quiescent": (thread is None or not thread.is_alive()),
                "provider_adapter_quiescent": provider_quiescent,
                "provider_cancel_requested": provider_cancelled,
            })
            if not provider_quiescent or (thread is not None and thread.is_alive()) or not client_proven:
                from ..panel_invoker import ProviderProcessGroupQuiescenceError
                failure = ProviderProcessGroupQuiescenceError("broker provider or server quiescence unproven")
                proof = _tree_proof.proof_of(proc) if proc is not None else None
                if proof is not None:
                    failure.add_note(f"client_proof={proof.describe()}")
                raise failure
            if proc is None and error:
                self.evidence.pop("broker_failure_disposition", None)
        self._quiescence_proven = True
        adapter_quiescent = adapter.is_quiescent()
        self.evidence.update({
            "bwrap": str(bwrap), "outer_bwrap_pid": proc.pid, "outer_bwrap_start": start,
            "network_unshared": "--unshare-all" in argv and "--share-net" not in argv,
            "close_fds_requested": True,
            "socket": "/run/phase-loop-broker/intended-inference.sock",
            "stage": "/run/phase-loop-review", "argv_sha256": sha256("\0".join(argv).encode()).hexdigest(),
            "socket_present_before_launch": self.path.is_socket(),
            "stage_bundle_mode": (self.staged_dir / "review-bundle.md").stat().st_mode & 0o777,
            "stage_instructions_mode": (self.staged_dir / "review-instructions.md").stat().st_mode & 0o777,
            "client_probe_program_sha256": sha256(code.encode()).hexdigest(),
            "client_probe_assertions": ("credentialless_env", "readonly_stage", "no_live_bundle", "no_live_instructions", "no_host_secret", "no_live_tree", "no_inherited_fd", "fixed_socket_only", "no_af_inet"),
            "canonical_repo_file_denied": proc.returncode == 0,
            "canonical_repo_directory_denied": proc.returncode == 0,
            "host_stage_path_denied": proc.returncode == 0,
            "child_returncode": proc.returncode, "child_quiescent": client_proven,
            "no_inherited_fd_observed": proc.returncode == 0,
            "child_stderr_sha256": sha256(stderr).hexdigest(),
            "operation_deadline_s": float(deadline_s) if deadline_s is not None else None,
            "child_timeout": timed_out,
            "broker_thread_quiescent": (thread is None or not thread.is_alive()),
            "provider_adapter_quiescent": adapter_quiescent,
            "provider_cancel_requested": provider_cancelled,
        })
        if heartbeat_only:
            self.evidence["monitoring"] = {
                "schema": "review_monitoring.v1", "requested_policy": "heartbeat_only",
                "effective_policy": "heartbeat_only", "operation_deadline_s": None,
                "authorization_expiry_scope": "admission_only",
                "admission_expires_monotonic_ns": self.authorization.expires_monotonic_ns,
            }
        cancelled = bool(
            (client_wait is not None and client_wait.cancelled)
            or self._cancel_event.is_set()
            or not _leg_operation_active(self.authorization)
        )
        if cancelled:
            error.append(_BrokerCancelledError("broker operation cancelled or closed"))
        serving = thread is not None and thread.is_alive()
        if timed_out or error or serving or not adapter_quiescent or proc.returncode != 0:
            adapter_failure, adapter_failure_ns = self._adapter_failure or (None, None)
            independent_errors = [
                exc for exc in error
                if not (cancelled and isinstance(exc, _BrokerCancelledError))
            ]
            client_exit_abnormal = (
                client_wait is None
                or (client_wait.exit_status is not None and client_wait.exit_status != 0)
            )
            if (
                not serving
                and adapter_quiescent
                and adapter_failure is None
                and not independent_errors
                and not client_exit_abnormal
            ):
                if cancelled:
                    self.evidence["broker_failure_disposition"] = "operation_cancelled"
                elif timed_out:
                    self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise _credentialless_client_failure(
                error, adapter_failure=adapter_failure, timed_out=timed_out,
                cancelled=cancelled, serving=serving, adapter_quiescent=adapter_quiescent,
                client_exit_expected=_client_exit_expected(client_wait, adapter_failure_ns),
                returncode=proc.returncode,
            )
        result = _loads_strict(stdout)
        if not isinstance(result, dict) or set(result) != {"schema", "status", "text"} or result.get("schema") != PARENT_UNIX_BROKER_V1:
            raise ValueError("broker child response grammar")
        return result, self.evidence


@dataclass(frozen=True)
class ReviewIsolationAuthorization:
    """Unforgeable-in-normal-use capability for one brokered review operation.

    It deliberately contains only metadata and input digests: no child
    credentials, provider method, host command, live-tree path, or mutable
    cleanup handle can cross this boundary.  ``_seal`` is identity-checked by
    this module and is never serialized or accepted from external JSON.

    ``live_tree_exposed`` means the LIVE working tree is neither reachable nor
    mutable from the sandbox. It does NOT mean the reviewed contents are withheld:
    an attested read-only COPY may cross, bound by ``staged_tree_sha256``. The
    distinction is deliberate, because the older reading of this field ("the seat
    cannot see repo contents") is no longer what it guarantees (agent-harness#890).
    """

    operation: str
    purpose: str
    input_sha256: str
    instructions_sha256: str | None
    broker_contract: str
    routes: tuple[tuple[str, str], ...]
    readonly_tools: tuple[str, ...]
    child_credentialless: bool
    child_network_egress: bool
    live_tree_exposed: bool
    api_fallback: bool
    canonical_repo_sha256: str
    issued_monotonic_ns: int
    _seal: object
    monitoring_policy: str = "bounded"
    # Digest of the reviewed TREE a seat is allowed to read, or None when no tree
    # is staged (the historical shape, byte-for-byte). `canonical_repo_sha256`
    # binds repository IDENTITY and cannot stand in for this: it does not move when
    # the reviewed bytes change. Without this field a tree placed in the staged dir
    # would be unattested -- nothing would record which bytes the seat actually
    # read -- so a tree swapped between authorization and launch would be reviewed
    # silently. Bound here, that swap fails closed (agent-harness#848).
    staged_tree_sha256: str | None = None


@dataclass(frozen=True)
class FalsifierIsolationAuthorization:
    """Single-use authority to run one attached test against a reviewed commit."""

    operation: str
    reviewed_sha: str
    canonical_repo_sha256: str
    child_credentialless: bool
    child_network_egress: bool
    live_tree_exposed: bool
    issued_monotonic_ns: int
    _seal: object
    routes: tuple[tuple[str, str], ...] = ()
    monitoring_policy: str = "bounded"


def _staged_tree_digest(canonical_repo_authority: Path | str | None) -> str | None:
    """Digest of the reviewed tree a seat will be allowed to read.

    Imported lazily and locally: ``review_stage`` sits below this package so that
    ``launcher`` (which imports ``advisor_board``) can share it without a cycle.
    Returns ``None`` when the tree cannot be read, so the caller mints an
    authorization that permits NO staged tree rather than one asserting a digest
    it could not compute.
    """
    from ..review_stage import host_git, review_tree_manifest_sha256

    # Normalize to the SAME git toplevel `_canonical_review_repo_authority` resolves
    # at spawn. Digesting an unnormalized path would bind a different tree than the
    # one actually staged, and the mismatch would only surface as a refusal at launch.
    candidate = Path(canonical_repo_authority) if canonical_repo_authority is not None else Path.cwd()
    try:
        root = os.fsdecode(host_git(
            candidate, "rev-parse", "--show-toplevel", check=True,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
            offline=True,
        ).stdout.removesuffix(b"\n"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not root:
        return None
    try:
        return review_tree_manifest_sha256(Path(root).resolve())
    except (OSError, ValueError) as exc:
        # Fail closed, but never silently: the caller asked for a staged tree and is
        # about to get an authorization that permits none. The revalidation mirror of
        # this raises; the mint side would otherwise drop the opt-in with no signal.
        warnings.warn(
            f"review staging requested but the reviewed tree could not be digested"
            f" ({type(exc).__name__}); authorizing NO staged tree",
            RuntimeWarning, stacklevel=2,
        )
        return None


def _canonical_repo_digest(canonical_repo_authority: Path | str | None) -> str:
    from ..review_stage import host_git

    candidate = Path(canonical_repo_authority) if canonical_repo_authority is not None else Path.cwd()
    try:
        root = os.fsdecode(host_git(
            candidate, "rev-parse", "--show-toplevel", check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            offline=True,
        ).stdout.removesuffix(b"\n"))
        name = str(Path(root).resolve()).encode("utf-8")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("HARDEN review has no canonical repository authority") from None
    if not root:
        raise ValueError("HARDEN review has no canonical repository authority")
    return sha256(name).hexdigest()


def set_review_instruction_digest(instructions: str):
    """Bind resolved immutable instructions to the current public operation.

    The context is process-local authority only.  It is never retained in the
    authorization's serialized evidence and lets existing injectable factory
    seams keep their frozen call signature.
    """
    return _REVIEW_INSTRUCTIONS_SHA256.set(
        sha256(instructions.encode("utf-8", errors="strict")).hexdigest()
    )


def reset_review_instruction_digest(token: object) -> None:
    _REVIEW_INSTRUCTIONS_SHA256.reset(token)  # type: ignore[arg-type]


def prepare_review_composition_authorization() -> ReviewCompositionAuthorization:
    """Mint pre-effect authority used only while resolving a live review board."""
    if platform.system() != "Linux":
        raise ValueError("HARDEN review composition requires Linux")
    authorization = ReviewCompositionAuthorization(
        operation="public_board_review_composition.v1",
        issued_monotonic_ns=time.monotonic_ns(),
        _seal=_AUTHORIZATION_SEAL,
    )
    _COMPOSITION_AUTHORIZATION.set(authorization)
    return authorization


def current_review_composition_authorization() -> ReviewCompositionAuthorization | None:
    return _COMPOSITION_AUTHORIZATION.get()


def clear_review_composition_authorization() -> None:
    _COMPOSITION_AUTHORIZATION.set(None)


def revalidate_review_composition_authorization(
    authorization: ReviewCompositionAuthorization | None,
) -> None:
    if (
        not isinstance(authorization, ReviewCompositionAuthorization)
        or authorization._seal is not _AUTHORIZATION_SEAL
        or authorization.operation != "public_board_review_composition.v1"
        or time.monotonic_ns() - authorization.issued_monotonic_ns
        > _PRE_ACTIVATION_FRESHNESS_NS
    ):
        raise ValueError("missing, forged, or expired HARDEN composition authorization")


def prepare_review_isolation_authorization(
    board: object,
    artifact: str,
    *,
    mode: str,
    canonical_repo_authority: Path | str | None = None,
    stage_review_tree: bool | None = None,
    monitoring_policy: str = "bounded",
) -> ReviewIsolationAuthorization:
    """Authorize a review before composition or any provider/session effect.

    The caller must provide the final immutable artifact bytes.  Unsupported or
    non-subscription seats are rejected rather than silently downgraded.
    """
    resolve_review_monitoring_policy(monitoring_policy, board, mode=mode)
    if platform.system() != "Linux" or mode != "review":
        raise ValueError("HARDEN review isolation requires a Linux review operation")
    seats = getattr(board, "seats", ())
    routes: list[tuple[str, str]] = []
    for seat in seats:
        harness = str(getattr(seat, "harness", "") or "").lower()
        model = str(getattr(seat, "model", ""))
        effort = getattr(seat, "effort", None)
        if not harness:
            continue
        if getattr(seat, "auth", None) != AUTH_SUBSCRIPTION or getattr(seat, "backing", None) != BACKING_HOMEBREW:
            continue
        try:
            routes.append((harness, harden_subscription_model(harness, model, effort)))
        except ValueError:
            # A non-policy Claude seat under Claude Code is a typed native-host
            # deferral, never a brokered provider route.  Retain its no-effect
            # authorization shape; invoke_board independently rejects it unless
            # the actual native-host deferral predicate holds.
            if harness != "claude":
                raise
    canonical_repo_sha256 = _canonical_repo_digest(canonical_repo_authority)
    instructions_sha256 = _REVIEW_INSTRUCTIONS_SHA256.get()
    # ``None`` means "ask the policy", which is what every production caller passes.
    # This defaulted to a bare ``False`` with no caller anywhere overriding it, so the
    # whole sandbox was built, tested, and UNREACHABLE: no seat could ever be granted
    # one short of editing this line. An explicit False still disables it.
    if stage_review_tree is None:
        from ..sandbox_policy import sandbox_enabled

        stage_review_tree = sandbox_enabled()
    staged_tree_sha256 = _staged_tree_digest(canonical_repo_authority) if stage_review_tree else None
    issued = time.monotonic_ns()
    authorization = ReviewIsolationAuthorization(
        operation="public_board_review.v1", purpose=str(getattr(board, "purpose", "")),
        input_sha256=sha256(artifact.encode("utf-8")).hexdigest(),
        instructions_sha256=instructions_sha256,
        broker_contract=PARENT_UNIX_BROKER_V1, routes=tuple(routes),
        readonly_tools=_REVIEW_READONLY_TOOLS, child_credentialless=True,
        child_network_egress=False, live_tree_exposed=False, api_fallback=False,
        canonical_repo_sha256=canonical_repo_sha256,
        issued_monotonic_ns=issued,
        _seal=_AUTHORIZATION_SEAL,
        staged_tree_sha256=staged_tree_sha256,
        monitoring_policy=monitoring_policy,
    )
    _remember_lease(authorization)
    return authorization


def _expected_review_fields(
    board: object,
    artifact: str,
    *,
    mode: str,
    canonical_repo_authority: Path | str | None = None,
) -> dict[str, object]:
    """Pure structural expectation; unlike prepare it does not mint a lease."""
    if platform.system() != "Linux" or mode != "review":
        raise ValueError("HARDEN review isolation requires a Linux review operation")
    routes: list[tuple[str, str]] = []
    for seat in getattr(board, "seats", ()):
        harness = str(getattr(seat, "harness", "") or "").lower()
        model = str(getattr(seat, "model", ""))
        effort = getattr(seat, "effort", None)
        if not harness:
            continue
        if getattr(seat, "auth", None) != AUTH_SUBSCRIPTION or getattr(seat, "backing", None) != BACKING_HOMEBREW:
            continue
        try:
            routes.append((harness, harden_subscription_model(harness, model, effort)))
        except ValueError:
            if harness != "claude":
                raise
    return {
        "operation": "public_board_review.v1",
        "purpose": str(getattr(board, "purpose", "")),
        "input_sha256": sha256(artifact.encode("utf-8")).hexdigest(),
        "instructions_sha256": _REVIEW_INSTRUCTIONS_SHA256.get(),
        "broker_contract": PARENT_UNIX_BROKER_V1,
        "routes": tuple(routes),
        "readonly_tools": _REVIEW_READONLY_TOOLS,
        "child_credentialless": True,
        "child_network_egress": False,
        "live_tree_exposed": False,
        "api_fallback": False,
        "canonical_repo_sha256": _canonical_repo_digest(canonical_repo_authority),
    }


def _revalidate_staged_tree(
    authorization: ReviewIsolationAuthorization, staged_dir: Path,
) -> None:
    """Bind the tree the seat can read to the tree the authorization approved.

    Fails closed in both directions:

    * an authorization that permits no tree, but a tree is present in the staged
      dir -- an unattested tree must never be reviewable; and
    * an authorization that names a tree whose staged bytes do not hash to the
      approved digest -- the swap this field exists to catch.
    """
    from ..review_stage import REVIEW_STAGE_TREE_DIRNAME, review_tree_manifest_sha256

    tree = staged_dir / REVIEW_STAGE_TREE_DIRNAME
    approved = authorization.staged_tree_sha256
    if approved is None:
        if tree.exists():
            raise ValueError(
                "HARDEN review staged tree present without authorization"
            )
        return
    if not tree.is_dir():
        raise ValueError("HARDEN review staged tree is missing")
    try:
        observed = review_tree_manifest_sha256(tree)
    except (OSError, ValueError) as exc:
        raise ValueError("HARDEN review staged tree is unreadable") from exc
    if observed != approved:
        raise ValueError("HARDEN review staged tree does not match authorization")


def revalidate_review_isolation_authorization(
    authorization: ReviewIsolationAuthorization | None, board: object | None, artifact: str, *, mode: str,
    staged_dir: Path | None = None,
    canonical_repo_authority: Path | str | None = None,
    monitoring_policy: str | None = None,
) -> None:
    """Independently revalidate the operation capability immediately before use."""
    if not isinstance(authorization, ReviewIsolationAuthorization) or authorization._seal is not _AUTHORIZATION_SEAL:
        raise ValueError("missing or forged HARDEN review authorization")
    # Lifecycle first: a closed lease is dead on every path, and a lease that was
    # never activated must still be fresh.  Checking this here -- not only at
    # activation -- means no pre-activation effect (matrix probe, sink event,
    # staging) runs behind an authorization that can no longer be activated.
    lease = _lease_for(authorization)
    with lease.lock:
        if (authorization.monitoring_policy != lease.monitoring_policy
            or (monitoring_policy is not None and monitoring_policy != lease.monitoring_policy)):
            raise ValueError("review_monitoring_policy_mismatch")
        if lease.closed:
            raise ValueError("HARDEN review authorization is closed")
        if (
            not lease.active
            and time.monotonic_ns() - lease.prepared_monotonic_ns > _PRE_ACTIVATION_FRESHNESS_NS
        ):
            raise ValueError("HARDEN review authorization expired before activation")
    if board is not None:
        expected = _expected_review_fields(
            board,
            artifact,
            mode=mode,
            canonical_repo_authority=canonical_repo_authority,
        )
        for field, value in expected.items():
            if getattr(authorization, field) != value:
                raise ValueError(f"stale or mismatched HARDEN review authorization: {field}")
    elif (platform.system() != "Linux" or mode != "review" or
          authorization.operation != "public_board_review.v1" or
          authorization.broker_contract != PARENT_UNIX_BROKER_V1 or
          authorization.readonly_tools != _REVIEW_READONLY_TOOLS or not authorization.child_credentialless or
          authorization.child_network_egress or authorization.live_tree_exposed or authorization.api_fallback or
          authorization.input_sha256 != sha256(artifact.encode("utf-8")).hexdigest()):
        raise ValueError("invalid HARDEN review launch authorization")
    if canonical_repo_authority is not None and (
        _canonical_repo_digest(canonical_repo_authority)
        != authorization.canonical_repo_sha256
    ):
        raise ValueError("HARDEN review canonical repository authority mismatch")
    if staged_dir is not None:
        bundle = staged_dir / "review-bundle.md"
        instructions = staged_dir / "review-instructions.md"
        if (
            not bundle.is_file()
            or not instructions.is_file()
            or sha256(bundle.read_bytes()).hexdigest() != authorization.input_sha256
            or authorization.instructions_sha256 is None
            or sha256(instructions.read_bytes()).hexdigest() != authorization.instructions_sha256
        ):
            raise ValueError("HARDEN review staged input does not match authorization")
        _revalidate_staged_tree(authorization, staged_dir)
        if bundle.stat().st_mode & 0o222 or instructions.stat().st_mode & 0o222:
            raise ValueError("HARDEN review staged input is writable")


def activate_review_isolation_authorization(
    authorization: ReviewIsolationAuthorization | None,
    board: object,
    artifact: str,
    *,
    mode: str,
    canonical_repo_authority: Path | str | None = None,
) -> None:
    """Claim one prepared board's single-use lease before its first host effect.

    The board invoker calls this right after independent revalidation and
    before any live availability probe, gateway catalog fetch, research
    materialization, or provider staging; the same invoker closes the lease
    on every later exit.  A second activation, a closed lease, or a lease that
    aged past the pre-activation freshness window is refused here.
    """
    revalidate_review_isolation_authorization(
        authorization,
        board,
        artifact,
        mode=mode,
        canonical_repo_authority=canonical_repo_authority,
    )
    assert authorization is not None
    lease = _lease_for(authorization)
    with lease.lock:
        now = time.monotonic_ns()
        if lease.closed or lease.active:
            raise ValueError("HARDEN review authorization is not available for activation")
        if now - lease.prepared_monotonic_ns > _PRE_ACTIVATION_FRESHNESS_NS:
            raise ValueError("HARDEN review authorization expired before activation")
        lease.active = True


def close_review_isolation_authorization(
    authorization: ReviewIsolationAuthorization | None,
) -> None:
    """Close a board lease on every path; closed leases can never be revived."""
    if not isinstance(authorization, ReviewIsolationAuthorization):
        return
    try:
        lease = _lease_for(authorization)
    except ValueError:
        return
    with lease.lock:
        lease.active = False
        lease.closed = True
        lease.cancel_event.set()


def prepare_falsifier_isolation_authorization(
    *, repo: Path, reviewed_sha: str,
) -> FalsifierIsolationAuthorization:
    """Mint one credentialless, no-egress staged-test operation."""
    if platform.system() != "Linux" or len(reviewed_sha) != 40 or any(
        character not in "0123456789abcdef" for character in reviewed_sha
    ):
        raise ValueError("invalid falsifier repository or reviewed SHA")
    authorization = FalsifierIsolationAuthorization(
        operation="public_board_falsifier.v1",
        reviewed_sha=reviewed_sha,
        canonical_repo_sha256=_canonical_repo_digest(repo),
        child_credentialless=True,
        child_network_egress=False,
        live_tree_exposed=False,
        issued_monotonic_ns=time.monotonic_ns(),
        _seal=_AUTHORIZATION_SEAL,
    )
    _remember_lease(authorization)  # type: ignore[arg-type]
    return authorization


def _falsifier_authorization_lease(
    authorization: FalsifierIsolationAuthorization | None,
) -> _ReviewInvocationLease:
    if (
        not isinstance(authorization, FalsifierIsolationAuthorization)
        or authorization._seal is not _AUTHORIZATION_SEAL
        or authorization.operation != "public_board_falsifier.v1"
        or not authorization.child_credentialless
        or authorization.child_network_egress
        or authorization.live_tree_exposed
    ):
        raise ValueError("missing, forged, or mismatched falsifier authorization")
    return _lease_for(authorization)  # type: ignore[arg-type]


def revalidate_falsifier_isolation_authorization(
    authorization: FalsifierIsolationAuthorization | None, *, repo: Path,
) -> None:
    lease = _falsifier_authorization_lease(authorization)
    if authorization.canonical_repo_sha256 != _canonical_repo_digest(repo):
        raise ValueError("falsifier authorization repository drifted")
    with lease.lock:
        if lease.closed or (
            not lease.active
            and time.monotonic_ns() - lease.prepared_monotonic_ns > _PRE_ACTIVATION_FRESHNESS_NS
        ):
            raise ValueError("falsifier authorization is closed or expired")


def activate_falsifier_isolation_authorization(
    authorization: FalsifierIsolationAuthorization, *, repo: Path,
) -> None:
    revalidate_falsifier_isolation_authorization(authorization, repo=repo)
    lease = _lease_for(authorization)  # type: ignore[arg-type]
    with lease.lock:
        if lease.closed or lease.active:
            raise ValueError("falsifier authorization already consumed")
        lease.active = True


def close_falsifier_isolation_authorization(
    authorization: FalsifierIsolationAuthorization | None,
) -> None:
    if not isinstance(authorization, FalsifierIsolationAuthorization):
        return
    try:
        lease = _lease_for(authorization)  # type: ignore[arg-type]
    except ValueError:
        return
    with lease.lock:
        lease.active = False
        lease.closed = True
        lease.cancel_event.set()


def derive_review_leg_authorization(
    authorization: ReviewIsolationAuthorization | None,
    artifact: str,
    *, harness: str, model: str, deadline_s: float | None, mode: str,
    canonical_repo_authority: Path | str | None,
) -> ReviewLegAuthorization:
    """Mint the short-lived, single-route capability immediately before launch."""
    revalidate_review_isolation_authorization(
        authorization,
        None,
        artifact,
        mode=mode,
        canonical_repo_authority=canonical_repo_authority,
    )
    if (
        not isinstance(authorization, ReviewIsolationAuthorization)
        or (harness, model) not in authorization.routes
        or (authorization.monitoring_policy == "bounded" and (
            deadline_s is None or not math.isfinite(deadline_s) or deadline_s <= 0))
        or (authorization.monitoring_policy == "heartbeat_only" and deadline_s is not None)
    ):
        raise ValueError("invalid HARDEN review leg authority")
    lease = _lease_for(authorization)
    route = (harness, model)
    with lease.lock:
        if lease.closed or not lease.active:
            raise ValueError("HARDEN review authorization is not active")
        if lease.route_counts[route] <= 0:
            raise ValueError("HARDEN review route occurrence already consumed")
        lease.route_counts[route] -= 1
    issued = time.monotonic_ns()
    leg = ReviewLegAuthorization(
        operation=authorization.operation, purpose=authorization.purpose,
        input_sha256=authorization.input_sha256,
        instructions_sha256=authorization.instructions_sha256 or "",
        canonical_repo_sha256=authorization.canonical_repo_sha256,
        broker_contract=PARENT_UNIX_BROKER_V1, harness=harness, model=model,
        issued_monotonic_ns=issued,
        expires_monotonic_ns=issued + (
            10_000_000_000 if authorization.monitoring_policy == "heartbeat_only"
            else int(float(deadline_s) * 1_000_000_000) + _BROKER_TRANSPORT_ALLOWANCE_NS
        ),
        _seal=_AUTHORIZATION_SEAL,
        monitoring_policy=authorization.monitoring_policy,
    )
    _remember_leg_claim(leg, lease)
    return leg

# Credentials and routing selectors that can move a Claude Code process away
# from the first-party Claude.ai subscription lane.  This is deliberately
# broader than ``VENDOR_API_KEY_VARS``: the latter remains the frozen cross-
# vendor API-key map, while this set also covers helpers, gateways, and cloud
# providers that Claude Code gives precedence over subscription OAuth.
CLAUDE_SUBSCRIPTION_BLOCKED_ENV_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
    "ANTHROPIC_VERTEX_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID",
    "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_FOUNDRY_BASE_URL",
    "ANTHROPIC_FOUNDRY_RESOURCE",
    "ANTHROPIC_AWS_BASE_URL",
    "ANTHROPIC_AWS_WORKSPACE_ID",
    "AWS_BEARER_TOKEN_BEDROCK",
    "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH",
    "CLAUDE_CODE_SKIP_FOUNDRY_AUTH",
    "CLAUDE_CODE_SKIP_MANTLE_AUTH",
    "CLAUDE_CODE_SKIP_VERTEX_AUTH",
)


# API-key variables of a SUBSCRIPTION-ONLY harness (agent-harness#864). They are removed
# from every subscription child environment but are deliberately NOT in
# ``VENDOR_API_KEY_VARS``: that map is also the api-key INJECTION map, and grok has no
# api-key lane (``registries``), so no opt-in may ever inject one. Names from the grok
# CLI's own documentation: ``XAI_API_KEY`` (Bearer API key) and ``GROK_CODE_XAI_API_KEY``
# (its backward-compatible alias).
SUBSCRIPTION_SCRUB_ONLY_VARS: tuple[str, ...] = ("XAI_API_KEY", "GROK_CODE_XAI_API_KEY")

# Endpoint selectors that redirect a grok child's inference traffic away from the
# subscription service -- the grok counterpart of ``ANTHROPIC_BASE_URL`` in
# ``CLAUDE_SUBSCRIPTION_BLOCKED_ENV_VARS``. Documented by the grok CLI (1.0.41):
# ``GROK_CLI_CHAT_PROXY_BASE_URL`` (override the cli-chat-proxy URL),
# ``GROK_XAI_API_BASE_URL`` (public xAI API base) and ``GROK_MODELS_BASE_URL`` (custom
# inference base URL). ``XAI_API_BASE_URL`` is NOT shown to be read by the CLI; it is
# removed defensively (an xAI SDK-style endpoint name; removing it is harmless).
# Not exhaustive: other grok configuration (e.g. its config-file endpoints) is out of
# an environment scrub's reach.
GROK_SUBSCRIPTION_BLOCKED_ENV_VARS: tuple[str, ...] = (
    "GROK_CLI_CHAT_PROXY_BASE_URL",
    "GROK_XAI_API_BASE_URL",
    "GROK_MODELS_BASE_URL",
    "XAI_API_BASE_URL",
)


def all_vendor_key_vars() -> tuple[str, ...]:
    """Every INJECTABLE vendor API-key var (``VENDOR_API_KEY_VARS``).

    A subset of what a subscription seat loses: ``scrub_subscription_env`` also removes
    ``SUBSCRIPTION_SCRUB_ONLY_VARS`` and the per-harness blocked selectors. Filter with
    ``scrub_subscription_env``, never with this alone.
    """
    seen: list[str] = []
    for vars_ in VENDOR_API_KEY_VARS.values():
        for var in vars_:
            if var not in seen:
                seen.append(var)
    return tuple(seen)


def scrub_subscription_env(base_env: Mapping[str, str]) -> dict[str, str]:
    """Return a subscription-only child environment.

    All vendor API keys are removed -- including the api-key variables of the
    subscription-only grok harness (``SUBSCRIPTION_SCRUB_ONLY_VARS``) and grok's
    endpoint redirects (``GROK_SUBSCRIPTION_BLOCKED_ENV_VARS``). Claude-specific credential helpers,
    custom request headers, alternate endpoints, and cloud-provider selectors
    are removed as well so a Claude seat cannot silently escape the first-party
    subscription lane.
    """
    blocked = (
        set(all_vendor_key_vars())
        | set(SUBSCRIPTION_SCRUB_ONLY_VARS)
        | set(CLAUDE_SUBSCRIPTION_BLOCKED_ENV_VARS)
        | set(GROK_SUBSCRIPTION_BLOCKED_ENV_VARS)
    )
    return {key: value for key, value in base_env.items() if key not in blocked}


# --- backing selector -------------------------------------------------------


@dataclass(frozen=True)
class BackingDecision:
    """Which transport a seat resolves to, and why. Fail-closed: an ``omnigent``
    seat whose gateway is unavailable degrades to ``skip`` (never a silent
    homebrew fallback for a breadth harness — hand-writing breadth defeats the
    Omnigent maintenance-offload, per ABDHOME non-goals)."""

    backing: str
    skip: bool = False
    reason: str = ""


def select_backing(seat: Seat, *, gateway_available: bool = True) -> BackingDecision:
    """Freeze the selector contract: honor ``seat.backing``; an ``omnigent`` seat
    with no gateway degrades skip-with-warning. ABDHOME/ABDOMNI supply the real
    availability probes; this fixes the DECISION SHAPE they return."""
    if seat.backing not in PROVIDER_BACKINGS:
        raise ValueError(f"seat.backing {seat.backing!r} not in {PROVIDER_BACKINGS}")
    if seat.backing == BACKING_OMNIGENT and not gateway_available:
        return BackingDecision(BACKING_OMNIGENT, skip=True, reason="omnigent gateway unavailable")
    return BackingDecision(seat.backing)


# --- auth enforcement (active env scrubbing) --------------------------------


def resolve_seat_env(
    seat: Seat,
    base_env: Mapping[str, str],
    *,
    allow_api_key_fallback: bool = False,
) -> dict[str, str]:
    """Reference implementation of the frozen no-silent-key env contract.

    * Always scrub EVERY vendor API-key var from a copy of ``base_env`` (the
      ``_subscription_env`` behavior — a subscription seat ends here).
    * For an ``api_key`` seat, and ONLY when the board opts in
      (``allow_api_key_fallback``), re-inject ONLY the seat vendor's key var(s)
      from ``base_env``. Any other lane / a disallowed board leaves the env
      scrubbed (fail-closed).

    Raises when a seat requests the api-key lane without the board opt-in, so a
    silent key can never slip through. Pure and side-effect-free; ABDHOME wires
    it into the subprocess/gateway env.
    """
    env = scrub_subscription_env(base_env)
    if seat.auth == AUTH_SUBSCRIPTION:
        return env
    if seat.auth == AUTH_API_KEY:
        vendor = seat_vendor_family(seat)
        if vendor == "claude" and seat.model.lower().startswith(("claude-fable-", "claude-opus-")):
            raise ValueError(
                f"seat {seat.seat_key} requires Claude Code TUI subscription auth; "
                "api_key fallback is forbidden"
            )
        if not allow_api_key_fallback:
            raise ValueError(
                f"seat {seat.seat_key} requests the api_key lane but the board did not "
                "opt in (allow_api_key_fallback=False) — never-silent-key"
            )
        for var in VENDOR_API_KEY_VARS.get(vendor, ()):  # ONLY this vendor's key(s)
            if var in base_env:
                env[var] = base_env[var]
        return env
    raise ValueError(f"unknown seat.auth {seat.auth!r}")


# --- PRESROUTE (v10 Phase 14): the president operation's authorization ---------------
#
# ADDITIVE beside ``public_board_review.v1``; the review authorization above is not
# touched. The president operation rules on a board's findings; it never reads a
# tree, so no tree is staged and none is exposed. Minted like review isolation (the
# same seal, subscription routes and repository-identity digest) and revalidated
# immediately before a rung launches, exactly as ``spawn`` revalidates the review
# authorization before it launches.

PRESIDENT_OPERATION_V1 = "public_board_president.v1"


@dataclass(frozen=True)
class PresidentIsolationAuthorization:
    """Capability for one brokered president operation over one brief.

    Metadata and digests only, like :class:`ReviewIsolationAuthorization`: no child
    credential, provider method, host command or live-tree path crosses it, and
    ``_seal`` is identity-checked here and never serialized.
    """

    operation: str
    purpose: str
    brief_sha256: str
    broker_contract: str
    routes: tuple[tuple[str, str], ...]
    child_credentialless: bool
    child_network_egress: bool
    live_tree_exposed: bool
    api_fallback: bool
    canonical_repo_sha256: str
    issued_monotonic_ns: int
    _seal: object
    # agent-harness#1001: the policy every rung launch of this operation runs under.
    # ``heartbeat_only`` = no model-thinking deadline and no silence kill; the leg's
    # admission window is the only clock. Bound to the operation's lease.
    monitoring_policy: str = "bounded"


def _president_repo_digest(canonical_repo_authority: Path | str | None) -> str:
    """Repository identity when there is one, else ``""``.

    Unlike review isolation, the president operation reads no tree -- only the findings
    text in its brief -- so a missing repository is not a reason to refuse it. Where a
    repository exists its identity is still bound, and revalidation recomputes the same
    value, so an authorization carried to a different repository is refused.
    """
    try:
        return _canonical_repo_digest(canonical_repo_authority)
    except ValueError:
        return ""


def _president_routes(board: object) -> tuple[tuple[str, str], ...]:
    routes: list[tuple[str, str]] = []
    for seat in getattr(board, "seats", ()):
        harness = str(getattr(seat, "harness", "") or "").lower()
        model = str(getattr(seat, "model", ""))
        if not harness:
            continue
        if getattr(seat, "auth", None) != AUTH_SUBSCRIPTION or getattr(seat, "backing", None) != BACKING_HOMEBREW:
            continue
        try:
            routes.append((harness, harden_subscription_model(harness, model, getattr(seat, "effort", None))))
        except ValueError:
            # Same rule as review isolation: a non-policy Claude seat is a native-host
            # fill, never a brokered provider route.
            if harness != "claude":
                raise
    return tuple(routes)


def prepare_president_isolation_authorization(
    board: object,
    brief: str,
    *,
    canonical_repo_authority: Path | str | None = None,
    monitoring_policy: str = "bounded",
) -> PresidentIsolationAuthorization:
    """Authorize one president operation over ``brief`` before any provider effect.

    Registers the operation's single-use lease (as review isolation does): a brokered
    rung launch activates it, derives one leg capability per launch from it, and closes it.
    """
    if platform.system() != "Linux":
        raise ValueError("HARDEN president isolation requires Linux")
    if monitoring_policy not in ("bounded", "heartbeat_only"):
        raise ValueError("review_monitoring_policy_invalid")
    authorization = PresidentIsolationAuthorization(
        operation=PRESIDENT_OPERATION_V1,
        purpose=str(getattr(board, "purpose", "")),
        brief_sha256=sha256(brief.encode("utf-8")).hexdigest(),
        broker_contract=PARENT_UNIX_BROKER_V1,
        routes=_president_routes(board),
        child_credentialless=True,
        child_network_egress=False,
        live_tree_exposed=False,
        api_fallback=False,
        canonical_repo_sha256=_president_repo_digest(canonical_repo_authority),
        issued_monotonic_ns=time.monotonic_ns(),
        _seal=_AUTHORIZATION_SEAL,
        monitoring_policy=monitoring_policy,
    )
    _remember_lease(authorization)  # type: ignore[arg-type]
    return authorization


def revalidate_president_isolation_authorization(
    authorization: PresidentIsolationAuthorization | None,
    board: object,
    brief: str,
    *,
    canonical_repo_authority: Path | str | None = None,
) -> None:
    """Independently revalidate a president authorization immediately before use.

    Refuses a missing, forged or foreign authorization, one minted for another
    brief or board, and one whose isolation posture was altered.
    """
    if (
        not isinstance(authorization, PresidentIsolationAuthorization)
        or authorization._seal is not _AUTHORIZATION_SEAL
    ):
        raise ValueError("missing or forged HARDEN president authorization")
    if (
        authorization.operation != PRESIDENT_OPERATION_V1
        or authorization.brief_sha256 != sha256(brief.encode("utf-8")).hexdigest()
        or authorization.broker_contract != PARENT_UNIX_BROKER_V1
        or authorization.routes != _president_routes(board)
        or not authorization.child_credentialless
        or authorization.child_network_egress
        or authorization.live_tree_exposed
        or authorization.api_fallback
        or authorization.canonical_repo_sha256 != _president_repo_digest(canonical_repo_authority)
    ):
        raise ValueError("HARDEN president authorization does not match this operation")
    try:
        lease = _lease_for(authorization)  # type: ignore[arg-type]
    except ValueError:
        lease = None
    if lease is not None and lease.monitoring_policy != authorization.monitoring_policy:
        raise ValueError("review_monitoring_policy_mismatch")


def activate_president_isolation_authorization(
    authorization: PresidentIsolationAuthorization | None,
    board: object,
    brief: str,
    *,
    canonical_repo_authority: Path | str | None = None,
) -> None:
    """Claim the operation's single-use lease before its first host effect (agent-harness#1001)."""
    revalidate_president_isolation_authorization(
        authorization, board, brief, canonical_repo_authority=canonical_repo_authority
    )
    assert authorization is not None
    lease = _lease_for(authorization)  # type: ignore[arg-type]
    with lease.lock:
        if lease.closed or lease.active:
            raise ValueError("HARDEN president authorization is not available for activation")
        if time.monotonic_ns() - lease.prepared_monotonic_ns > _PRE_ACTIVATION_FRESHNESS_NS:
            raise ValueError("HARDEN president authorization expired before activation")
        lease.active = True


def close_president_isolation_authorization(
    authorization: PresidentIsolationAuthorization | None,
) -> None:
    """Close the operation's lease on every path; a closed lease can never be revived."""
    if not isinstance(authorization, PresidentIsolationAuthorization):
        return
    try:
        lease = _lease_for(authorization)  # type: ignore[arg-type]
    except ValueError:
        return
    with lease.lock:
        lease.active = False
        lease.closed = True
        lease.cancel_event.set()


def derive_president_leg_authorization(
    authorization: PresidentIsolationAuthorization | None,
    board: object,
    brief: str,
    *,
    harness: str,
    model: str,
    deadline_s: float | None,
    instructions_sha256: str,
    canonical_repo_authority: Path | str | None,
) -> ReviewLegAuthorization:
    """Mint the single-route broker capability for ONE president rung launch.

    The capability carries the PRESIDENT operation identity (never the review one),
    the brief as its bound input, and the operation's monitoring policy. A brokered
    launch needs a probeable canonical repository; without one it is refused here,
    before any host effect, with that reason.
    """
    revalidate_president_isolation_authorization(
        authorization, board, brief, canonical_repo_authority=canonical_repo_authority
    )
    assert authorization is not None
    if not authorization.canonical_repo_sha256:
        raise ValueError("president broker isolation requires a canonical repository")
    policy = authorization.monitoring_policy
    if (
        (harness, model) not in authorization.routes
        or (policy == "bounded" and (
            deadline_s is None or not math.isfinite(deadline_s) or deadline_s <= 0))
        or (policy == "heartbeat_only" and deadline_s is not None)
    ):
        raise ValueError("invalid HARDEN president leg authority")
    lease = _lease_for(authorization)  # type: ignore[arg-type]
    route = (harness, model)
    with lease.lock:
        if lease.closed or not lease.active:
            raise ValueError("HARDEN president authorization is not active")
        if lease.route_counts[route] <= 0:
            raise ValueError("HARDEN president route occurrence already consumed")
        lease.route_counts[route] -= 1
    issued = time.monotonic_ns()
    leg = ReviewLegAuthorization(
        operation=authorization.operation, purpose=authorization.purpose,
        input_sha256=authorization.brief_sha256,
        instructions_sha256=instructions_sha256,
        canonical_repo_sha256=authorization.canonical_repo_sha256,
        broker_contract=PARENT_UNIX_BROKER_V1, harness=harness, model=model,
        issued_monotonic_ns=issued,
        expires_monotonic_ns=issued + (
            10_000_000_000 if policy == "heartbeat_only"
            else int(float(deadline_s) * 1_000_000_000) + _BROKER_TRANSPORT_ALLOWANCE_NS  # type: ignore[arg-type]
        ),
        _seal=_AUTHORIZATION_SEAL,
        monitoring_policy=policy,
    )
    _remember_leg_claim(leg, lease)
    return leg


__all__ = [
    "PARENT_UNIX_BROKER_V1",
    "HARDEN_SUPPORTED_SUBSCRIPTION_ROUTES",
    "harden_subscription_model",
    "harden_subscription_review_board",
    "ReviewIsolationAuthorization",
    "FalsifierIsolationAuthorization",
    "ReviewCompositionAuthorization",
    "ReviewLegAuthorization",
    "ParentUnixBroker",
    "prepare_review_isolation_authorization",
    "prepare_falsifier_isolation_authorization",
    "revalidate_falsifier_isolation_authorization",
    "activate_falsifier_isolation_authorization",
    "close_falsifier_isolation_authorization",
    "prepare_review_composition_authorization",
    "current_review_composition_authorization",
    "clear_review_composition_authorization",
    "activate_review_isolation_authorization",
    "close_review_isolation_authorization",
    "derive_review_leg_authorization",
    "revalidate_review_isolation_authorization",
    "revalidate_review_composition_authorization",
    "PRESIDENT_OPERATION_V1",
    "PresidentIsolationAuthorization",
    "activate_president_isolation_authorization",
    "close_president_isolation_authorization",
    "derive_president_leg_authorization",
    "prepare_president_isolation_authorization",
    "revalidate_president_isolation_authorization",
    "GROK_SUBSCRIPTION_BLOCKED_ENV_VARS",
    "SUBSCRIPTION_SCRUB_ONLY_VARS",
    "VENDOR_API_KEY_VARS",
    "CLAUDE_SUBSCRIPTION_BLOCKED_ENV_VARS",
    "all_vendor_key_vars",
    "scrub_subscription_env",
    "BackingDecision",
    "select_backing",
    "resolve_seat_env",
    "AUTH_SUBSCRIPTION",
    "AUTH_API_KEY",
    "BACKING_HOMEBREW",
    "BACKING_OMNIGENT",
]
