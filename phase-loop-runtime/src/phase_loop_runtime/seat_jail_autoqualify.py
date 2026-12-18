"""First-use jail qualification (agent-harness#1132, plan amendment A2).

When a registered seat would take the jailed route and no EC-EXECFIND-2 pass is recorded for
this host and its qualification key (including profile, runtime projection and
falsifier layout bindings), the harness runs the
host's jail qualification itself, once, before launching. It is the same procedure as
``phase-loop seat-sandbox qualify``, and on a pass it records the pass in the per-host
store. This folds in agent-harness#1186's first-use self-check (option C).

- **One run per host (per-user state dir):** an exclusive host-level lock
  serializes qualification runs across keys. Concurrent seats or boards wait
  for it, then re-read the store.
- **On a failure** (the falsifiers failed, or the run could not happen): the seat is
  degraded and not run with ``seat_jail_qualification_failed`` and a typed reason (plan
  amendment A3b: never a sealed substitute). The rest of the board runs.
- **The failure cache:** a failure is cached for the resolved qualification digest and is
  retried after ``RETRY_ENV`` seconds or as soon as the digest or layout changes.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Mapping

from . import seat_jail

QUALIFIED = "qualified"            # a pass was already recorded
QUALIFIED_NOW = "qualified_now"    # this process (or one it waited for) recorded it now
FAILED = "failed"

_PRIVATE_DIR_REFUSAL_MESSAGES = frozenset({
    "private directory owner or mode",
    "writable private directory ancestor",
    "private directory component",
    "private directory creation",
    "private directory walk",
    "private directory must be absolute",
    "invalid private directory path",
})
# Closed allowlist of static literal SeatSandboxRefused messages safe to persist in
# failure records, display on the seat mode line, and echo from the CLI (agent-harness#1287).
# Any other SeatSandboxRefused message (which may wrap OSError text or host paths) is
# omitted and represented solely by its closed refusal code.
_APPROVED_REFUSAL_MESSAGES = _PRIVATE_DIR_REFUSAL_MESSAGES
_EXCEPTION_CLASS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")

#: Typed reasons; each has a literal fix.
REASON_FIXES: Mapping[str, str] = {
    "prerequisite_missing": (
        "install the seat prerequisites (bwrap, slirp4netns, uidmap and subordinate ids), "
        "then run `phase-loop seat-sandbox qualify`"),
    "store_unsafe": (
        "make $XDG_STATE_HOME, its phase-loop directory and seat-jail-passes private "
        "(chmod go-w; group-writable is accepted only for your user-private group), then "
        "run `phase-loop seat-sandbox qualify`"),
    "private_dir_unsafe": (
        "ensure the operator's private runtime directory (typically /tmp/phase-loop-<uid>) "
        "and its subdirectories are owned by you with mode 0700 "
        "(chmod 700 /tmp/phase-loop-<uid>), then run `phase-loop seat-sandbox qualify`"),
    "sandbox_refused": (
        "the seat sandbox refused a host invariant during qualification; inspect the refusal "
        "detail or run `phase-loop seat-sandbox qualify`"),
    "uid_switch_denied": (
        "the host denied the seat's uid switch inside bwrap. On Ubuntu 24.04 and later the cause "
        "is usually the AppArmor profile that confines bwrap's children (`unpriv_bwrap`, from "
        "`bwrap-userns-restrict`), which denies capability setuid and setgid; "
        "`journalctl -k | grep unpriv_bwrap` shows the denial. A host administrator installs the "
        "narrow override that only the jail's `setpriv` step uses: `python3 -m "
        "phase_loop_runtime.seat_jail_apparmor` prints the root script (`--revert` removes it). "
        "Then run `phase-loop seat-sandbox qualify`. Until then the seat does not run"),
    "falsifiers_failed": (
        "run `phase-loop seat-sandbox qualify` to see which check failed, and report a defect"),
    "timeout": "another qualification is still running or hung; retry, or run "
               "`phase-loop seat-sandbox qualify`",
    "retry_exhausted": "check host capacity and retry after the qualification backoff",
    "error": "run `phase-loop seat-sandbox qualify` to see the error",
}

RETRY_ENV = "PHASE_LOOP_SEAT_JAIL_QUALIFY_RETRY_S"
DEFAULT_RETRY_S = 3600.0
LOCK_WAIT_S = 1800.0
_FAILURE_CAP = 4096
_TRANSIENT_LIMIT = 3
_EXHAUSTED_BACKOFF_CAP_S = 1800
_SCHEMA = "seat_jail_qualify_failure.v1"


@dataclass(frozen=True)
class Outcome:
    state: str
    reason: str | None = None
    exception_class: str | None = field(default=None, compare=False)
    refusal_code: str | None = field(default=None, compare=False)
    refusal_message: str | None = field(default=None, compare=False)
    transient_failures: int = field(default=0, compare=False)
    cached: bool = field(default=False, compare=False)

    @property
    def qualified(self) -> bool:
        return self.state in (QUALIFIED, QUALIFIED_NOW)


_RECENT: dict[str, Outcome] = {}
_RECENT_LOCK = threading.Lock()


def recent_outcome(digest: str, *, store: Path | None = None) -> Outcome | None:
    """This process's latest outcome for ``digest`` (the mode line reads it)."""
    with _RECENT_LOCK:
        return _RECENT.get(digest if store is None else str(store / digest))


def _remember(digest: str, outcome: Outcome) -> Outcome:
    with _RECENT_LOCK:
        _RECENT[digest] = outcome
    return outcome


def _state_dir() -> Path:
    return seat_jail.state_home() / "phase-loop"


def failure_dir() -> Path:
    return _state_dir() / "seat-jail-qualify-failures"


def lock_path() -> Path:
    return _state_dir() / "seat-jail-qualify.lock"


def retry_s(env: Mapping[str, str] | None = None) -> float:
    env = os.environ if env is None else env
    try:
        value = float(env.get(RETRY_ENV, ""))
    except ValueError:
        return DEFAULT_RETRY_S
    return value if value >= 0 else DEFAULT_RETRY_S


def _private_dirs(*paths: Path) -> None:
    for path in paths:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass


def _valid_exception_class(value: object) -> str | None:
    if isinstance(value, str) and _EXCEPTION_CLASS_RE.fullmatch(value):
        return value
    return None


def safe_refusal_message(value: object) -> str | None:
    """Return an approved static refusal message, or None for arbitrary/unapproved text."""
    text = str(value) if isinstance(value, seat_jail.SeatSandboxRefused) else value
    if isinstance(text, str) and text in _APPROVED_REFUSAL_MESSAGES:
        return text
    return None


def _failure_diagnostic(exc: BaseException | None) -> tuple[str | None, str | None, str | None]:
    """Extract safe, bounded diagnostic metadata from a qualification failure."""
    if exc is None:
        return None, None, None
    exc_class = _valid_exception_class(type(exc).__name__)
    if isinstance(exc, seat_jail.SeatSandboxRefused):
        code = exc.code if exc.code in seat_jail.NOTICES else None
        message = safe_refusal_message(exc) if code is not None else None
        return exc_class, code, message
    return exc_class, None, None


def format_reason(outcome: Outcome | None) -> str:
    """Render a failed qualification outcome for the seat mode line (agent-harness#1287)."""
    reason = outcome.reason if outcome is not None and outcome.reason else "error"
    if outcome is None:
        return reason
    if outcome.refusal_code is not None:
        exc_name = outcome.exception_class or "SeatSandboxRefused"
        detail = outcome.refusal_message or outcome.refusal_code
        return f"{reason} ({exc_name}: {detail})"
    if reason == "error" and outcome.exception_class is not None:
        return f"{reason} ({outcome.exception_class})"
    return reason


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


def _loads_strict(raw: bytes) -> object:
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


def _read_fd_bounded(fd: int, limit: int) -> bytes | None:
    if limit < 0:
        return None
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, limit + 1 - total)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)


def _failure_fingerprint(path: Path) -> str | None:
    raw = seat_jail._read_private_file(path.parent, path.name, _FAILURE_CAP)
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _reset_boundary_failure(store: Path, digest: str) -> None:
    failure = store / f"{digest}.failure.json"
    try:
        failure.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        # Keep the successful reset when the old file cannot be removed. The
        # fingerprint only supersedes the failure that preceded this pass.
        from .seat_qualification_ledger import _atomic_write_private_json

        if fingerprint := _failure_fingerprint(failure):
            with contextlib.suppress(OSError):
                _atomic_write_private_json(
                    store / f"{digest}.failure-reset.json", {"fingerprint": fingerprint},
                )


def _read_cached_failure(
    digest: str, *, now: float, retry_after_s: float, store: Path | None = None,
    include_expired: bool = False,
) -> Outcome | None:
    if store is not None:
        retry_after_s = min(max(retry_after_s, 1), 300)
    if not math.isfinite(now) or not math.isfinite(retry_after_s):
        return None
    path = (failure_dir() / f"{digest}.json" if store is None
            else store / f"{digest}.failure.json")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _FAILURE_CAP:
            return None
        if store is not None and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
            return None
        raw = _read_fd_bounded(fd, _FAILURE_CAP)
        if raw is None:
            return None
        if store is not None:
            reset = seat_jail._read_private_file(store, f"{digest}.failure-reset.json", _FAILURE_CAP)
            if seat_jail._parse_json(reset) == {"fingerprint": hashlib.sha256(raw).hexdigest()}:
                return None
        record = _loads_strict(raw)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    finally:
        os.close(fd)
    if not isinstance(record, dict):
        return None
    reason = record.get("reason")
    failed_at = record.get("failed_at")
    count = record.get("transient_failures", 0)
    if type(count) is not int or not 0 <= count <= _TRANSIENT_LIMIT:
        return None
    if count == _TRANSIENT_LIMIT and store is not None:
        retry_after_s = min(retry_after_s * 6, _EXHAUSTED_BACKOFF_CAP_S)
    if (record.get("schema") != _SCHEMA
            or not isinstance(reason, str) or reason not in REASON_FIXES
            or (store is not None and record.get("boundary_digest") != digest)
            or record.get("host_identity") != seat_jail.host_identity()
            or record.get("falsifier_layout") != seat_jail.falsifier_layout_identity()
            or isinstance(failed_at, bool) or not isinstance(failed_at, (int, float))
            or not math.isfinite(failed_at)
            or (not include_expired and now - failed_at >= retry_after_s
                and (store is None or reason in {"error", "retry_exhausted", "prerequisite_missing"}))):
        return None
    exc_class = _valid_exception_class(record.get("exception_class"))
    raw_code = record.get("refusal_code")
    refusal_code = raw_code if isinstance(raw_code, str) and raw_code in seat_jail.NOTICES else None
    refusal_message = (
        safe_refusal_message(record.get("refusal_message"))
        if refusal_code is not None
        else None
    )
    return Outcome(
        FAILED,
        reason,
        exception_class=exc_class,
        refusal_code=refusal_code,
        refusal_message=refusal_message,
        transient_failures=count,
        cached=True,
    )


def cached_failure(digest: str, *, now: float, retry_after_s: float,
                   store: Path | None = None) -> str | None:
    """The cached failure reason for this host, digest and layout, while it is fresh."""
    outcome = _read_cached_failure(digest, now=now, retry_after_s=retry_after_s, store=store)
    return outcome.reason if outcome is not None else None


def _record_failure(
    digest: str,
    reason: str,
    now: float,
    *,
    exception_class: str | None = None,
    refusal_code: str | None = None,
    refusal_message: str | None = None,
    store: Path | None = None,
    transient_failures: int = 0,
) -> None:
    try:
        if store is None:
            _private_dirs(seat_jail.state_home(), _state_dir(), failure_dir())
        record: dict[str, object] = {
            "schema": _SCHEMA,
            ("profile_digest" if store is None else "boundary_digest"): digest,
            "reason": reason,
            "failed_at": now,
            "host_identity": seat_jail.host_identity(),
            "falsifier_layout": seat_jail.falsifier_layout_identity(),
        }
        if store is not None:
            record["generation"] = secrets.token_hex(16)
        if transient_failures:
            record["transient_failures"] = transient_failures
        if exception_class is not None:
            record["exception_class"] = exception_class
        if refusal_code is not None:
            record["refusal_code"] = refusal_code
            if refusal_message is not None:
                record["refusal_message"] = refusal_message
        rendered = json.dumps(record, sort_keys=True, allow_nan=False)
        target = (failure_dir() / f"{digest}.json" if store is None
                  else store / f"{digest}.failure.json")
        staged = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0), 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(rendered)
            os.replace(staged, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(staged)
            raise
    except (OSError, ValueError):
        return   # an uncached failure is retried next time; never fatal


@contextlib.contextmanager
def qualification_lock(wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """The host-level lock every qualification run holds (first use and the CLI alike).
    Raises ``TimeoutError`` after ``wait_s``."""
    fd = _acquire_lock(wait_s)
    try:
        yield
    finally:
        os.close(fd)


def _acquire_lock(wait_s: float, *, path: Path | None = None,
                  check_active: Callable[[], None] | None = None) -> int:
    import fcntl

    scoped = path is not None
    if path is None:
        _private_dirs(seat_jail.state_home(), _state_dir())
        path = lock_path()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_CLOEXEC", 0), 0o600)
    if scoped:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            os.close(fd)
            raise PermissionError("boundary qualification lock is unsafe")
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            try:
                if check_active is not None:
                    check_active()
                if time.monotonic() >= deadline:
                    raise TimeoutError("jail qualification lock") from None
                time.sleep(min(0.2, max(0, deadline - time.monotonic())))
            except BaseException:
                os.close(fd)
                raise


def fix_for(reason: str) -> str:
    """The literal fix for a typed ``reason``. For ``prerequisite_missing`` it names what is
    missing NOW (a cached reason can be stale once the operator has fixed it), so the pytest
    case gets its own command instead of the generic host-prerequisite text."""
    fix = REASON_FIXES[reason]
    if reason != "prerequisite_missing":
        return fix
    from . import seat_jail_prerequisites

    try:
        missing = [
            row for row in seat_jail_prerequisites.check() if row["status"] == "missing"
        ]
    except Exception:  # noqa: BLE001 - advice must never raise
        return fix
    return missing[0].get("fix", fix) if missing else fix


def classify_failure(exc: BaseException) -> str:
    """A qualification exception's typed reason (arbitrary exception messages are never shown)."""
    from . import seat_jail_qualification, seat_uid

    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, seat_jail.SeatSandboxRefused):
        if exc.code == seat_jail.refused("pass_store_unsafe"):
            return "store_unsafe"
        if exc.code == seat_jail.refused("identity") and str(exc) in _PRIVATE_DIR_REFUSAL_MESSAGES:
            return "private_dir_unsafe"
        return "sandbox_refused"
    if isinstance(exc, seat_jail_qualification.QualificationError):
        text = str(exc)
        if (text == seat_uid.PREREQUISITE or text == "egress isolation unavailable"
                or text.startswith("no /etc/machine-id")
                or text in (
                    seat_jail_qualification.PYTEST_MISSING,
                    seat_jail_qualification.PYTEST_SYMLINK_LINKED,
                )):
            return "prerequisite_missing"
        if "no pass recorded" in text:
            return "store_unsafe"
        # The probe's own `setpriv` could not switch to the seat uid: a host security policy
        # (not a defect in a falsifier) is denying the capability. agent-harness#1276.
        if "setresuid failed" in text or "setresgid failed" in text:
            return "uid_switch_denied"
        return "falsifiers_failed"
    return "error"


def _default_qualify(leg: str, qualification_key=None) -> Mapping[str, object]:
    from . import seat_jail_qualification

    return seat_jail_qualification.qualify(leg, qualification_key=qualification_key)


def ensure_qualified(
    leg: str, *,
    qualification_key=None,
    verdict: Callable[[object], tuple[bool, str]] | None = None,
    qualify: Callable[[str], Mapping[str, object]] | None = None,
    now: Callable[[], float] | None = None,
    retry_after_s: float | None = None,
    lock_wait_s: float = LOCK_WAIT_S,
    lock_deadline_at: float | None = None,
    before_lock: Callable[[], None] | None = None,
    lock_check: Callable[[], None] | None = None,
    boundary_digest: str | None = None,
    store: Path | None = None,
    force: bool = False,
) -> Outcome:
    """Qualify this host's jail for ``leg`` on first use. Never raises."""
    verdict = verdict or seat_jail.pass_record_verdict
    qualify = qualify or _default_qualify
    now = now or time.time
    retry_after = retry_s() if retry_after_s is None else retry_after_s
    from .seat_route_contract import key_digest

    digest = boundary_digest or (
        key_digest(qualification_key) if qualification_key is not None
        else seat_jail.jail_profile_digest(leg)
    )
    recent_key = digest if store is None else str(store / digest)
    verdict_input = qualification_key if qualification_key is not None else digest
    passed, why = verdict(verdict_input)
    if passed:
        return _remember(recent_key, Outcome(QUALIFIED))
    if why.startswith(("store_unsafe:", "error:")):
        # A run cannot fix these: an unsafe store refuses the pass it would write. They are
        # cheap to re-detect, so they are not cached (the chmod takes effect at once).
        if why.startswith("store_unsafe:"):
            return _remember(recent_key, Outcome(FAILED, "store_unsafe"))
        exc_class = _valid_exception_class(why.split(":", 1)[1].strip())
        return _remember(recent_key, Outcome(FAILED, "error", exception_class=exc_class))
    cached = None if force else _read_cached_failure(
        digest, now=now(), retry_after_s=retry_after, store=store,
    )
    if cached is not None:
        return _remember(recent_key, cached)
    if before_lock is not None:
        before_lock()
    if lock_deadline_at is not None:
        lock_wait_s = min(lock_wait_s, max(0, lock_deadline_at - time.monotonic()))
    try:
        fd = (_acquire_lock(lock_wait_s) if store is None else
              _acquire_lock(lock_wait_s, path=store / f"{digest}.lock",
                            **({"check_active": lock_check} if lock_check is not None else {})))
    except TimeoutError:
        return _remember(recent_key, Outcome(FAILED, "timeout"))   # not cached: someone is running
    except (OSError, ImportError) as exc:
        return _remember(
            recent_key,
            Outcome(FAILED, "error", exception_class=_valid_exception_class(type(exc).__name__)),
        )
    try:
        # Another process may have finished while this one waited.
        if verdict(verdict_input)[0]:
            return _remember(recent_key, Outcome(QUALIFIED_NOW))
        cached = None if force else _read_cached_failure(
            digest, now=now(), retry_after_s=retry_after, store=store,
        )
        if cached is not None:
            return _remember(recent_key, cached)
        exc_class: str | None = None
        refusal_code: str | None = None
        refusal_message: str | None = None
        try:
            evidence = (_default_qualify(leg, qualification_key)
                        if qualify is _default_qualify else qualify(leg))
            reason = None if evidence.get("result") == "pass" else "falsifiers_failed"
        except Exception as exc:  # every failure is typed; the seat is degraded, not run
            from .seat_isolation_pass import BoundaryUnavailable
            from .seat_uid import SeatIdsExhausted

            if store is not None and isinstance(exc, BoundaryUnavailable):
                return _remember(recent_key, Outcome(FAILED, exc.reason))
            reason = classify_failure(exc)
            if store is not None and isinstance(
                exc, (TimeoutError, subprocess.TimeoutExpired, SeatIdsExhausted),
            ):
                reason = "retry_exhausted"
            exc_class, refusal_code, refusal_message = _failure_diagnostic(exc)
        if reason is None and verdict(verdict_input)[0]:
            if store is not None:
                _reset_boundary_failure(store, digest)
            return _remember(recent_key, Outcome(QUALIFIED_NOW))
        reason = reason or "error"
        transient_failures = 0
        if store is not None and reason in {"error", "retry_exhausted"}:
            prior = _read_cached_failure(
                digest, now=now(), retry_after_s=retry_after, store=store, include_expired=True,
            )
            transient_failures = min((prior.transient_failures if prior else 0) + 1, _TRANSIENT_LIMIT)
            if transient_failures == _TRANSIENT_LIMIT:
                reason = "retry_exhausted"
        _record_failure(
            digest,
            reason,
            now(),
            exception_class=exc_class,
            refusal_code=refusal_code,
            refusal_message=refusal_message,
            store=store,
            transient_failures=transient_failures,
        )
        return _remember(
            recent_key,
            Outcome(
                FAILED,
                reason,
                exception_class=exc_class,
                refusal_code=refusal_code,
                refusal_message=refusal_message,
            ),
        )
    finally:
        os.close(fd)
