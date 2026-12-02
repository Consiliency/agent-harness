"""Fleet-wide durable qualification spend ledger, cross-midnight partial-progress
resume, and durable sign-in expiry deduplication (Option A Stage 3B).

Implements §§2 & 3 of the Codex-approved Option A automated self-qualification plan:
- **Single durable spend authority** (``qualification_spend_ledger.v1``): exclusive-locked,
  ``fsync`` + parent-directory-``fsync`` durable JSON store with write-all loop and
  ``O_NOFOLLOW`` enforcement.
- **Spend keys**:
  - Per-version cap (``<=4`` Grok requests: 3 planned probes ``pilot``, ``planted``,
    ``confirm`` + at most 1 proxy-proven ``connection_failure`` retry): keyed by
    ``(vendor, canonical_release_version)`` — NEVER reset at UTC midnight and NEVER
    reset by repackaging, digest churn, or runtime wheel bumps.
  - Daily cap (``<=15`` Grok requests): keyed by ``(vendor, utc_date)`` (``YYYY-MM-DD``).
- **Atomic pre-forward reservation & conservative crash accounting**:
  - Each planned probe reserves 1 unit BEFORE HTTP forwarding.
  - Crashed / ambiguous outcomes stay conservatively charged (never refunded).
  - The 4th unit (single allowed retry) is permitted ONLY when the egress proxy records
    a typed ``connection_failure`` (never on tool-surface mismatch, refusal, HTTP 4xx/5xx,
    or sign-in expiry).
- **Cross-midnight deferral, resume & terminal refusal**:
  - Fresh-version shortage (``remaining_daily < 3``): defer immediately as
    ``daily_cap_deferred`` without starting a doomed partial run.
  - Mid-version shortage: preserve completed step transcripts/observations and retry
    eligibility keyed by exact qualification identity across UTC midnight; resume ONLY
    when exact qualification identity, active binary, revocation freshness, sign-in
    validity, and standing grant are ALL still valid and unchanged.
  - Emit a deduplicated owner notice whenever the daily cap blocks ANY next permitted
    step (fresh version OR deferred retry/remaining probe), naming version, blocked step,
    actual spend (``used_today/15``, ``version_charges/4``), and exact next UTC reset.
  - Mark terminally refused (``version_budget_exhausted``) whenever
    ``max_per_version - version_charges < remaining_required_probes`` and emit one
    deduplicated owner notice without spending additional requests.
- **Sign-in expiry deduplication (§3)**:
  - Persists sign-in expiry notices keyed by ``(vendor, credential_principal_id, expiry_key)``,
    where ``expiry_key`` is ``epoch:<expires_at>`` for valid expiries or
    ``malformed:<auth_inode>:<auth_mtime_ns>`` for missing/unreadable/malformed expiries.
  - Fail-closed pre-staging / pre-forward / pre-retry expiry margin recheck that NEVER
    consumes the 4th retry on expired or malformed credentials.

Zero live/credentialed vendor requests are performed by this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import rfc8785

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows import compatibility
    fcntl = None  # type: ignore[assignment]

SPEND_LEDGER_SCHEMA = "qualification_spend_ledger.v1"
SIGNIN_NOTICE_STORE_SCHEMA = "qualification_signin_expiry_notices.v1"
_MAX_LEDGER_BYTES = 16 * 1024 * 1024


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value!r}")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out

PLANNED_PROBE_STEPS: tuple[str, ...] = ("pilot", "planted", "confirm")
GROK_MAX_REQUESTS_PER_VERSION = 4
GROK_MAX_REQUESTS_PER_UTC_DAY = 15
DEFAULT_EXPIRY_MARGIN_S = 300

_SUPPORTED_VENDORS: frozenset[str] = frozenset({"grok", "codex", "agy", "claude"})
_SEMVER_RE = re.compile(r"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z", re.ASCII)
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_NON_RETRYABLE_OUTCOMES: frozenset[str] = frozenset(
    {
        "tool_surface_mismatch",
        "refusal",
        "http_4xx",
        "http_5xx",
        "sign_in_expired",
        "credential_refused",
        "ambiguous_crash",
    }
)


class SpendLedgerError(ValueError):
    """Typed fail-closed error raised by the durable spend ledger."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class QualificationRunIdentity:
    vendor: str
    release_version: str
    binary_sha256: str
    policy_version: str
    policy_context_digest: str
    launch_digest: str
    argv_digest: str
    compatibility_digest: str

    def validate(self) -> None:
        if self.vendor not in _SUPPORTED_VENDORS:
            raise SpendLedgerError("identity_invalid", f"unsupported vendor {self.vendor!r}")
        if not isinstance(self.release_version, str) or _SEMVER_RE.fullmatch(self.release_version) is None:
            raise SpendLedgerError("identity_invalid", f"non-canonical release_version {self.release_version!r}")
        if not isinstance(self.binary_sha256, str) or _HEX64_RE.fullmatch(self.binary_sha256) is None:
            raise SpendLedgerError("identity_invalid", "binary_sha256 must be 64 lowercase hex")
        for name in ("policy_version", "policy_context_digest", "launch_digest", "argv_digest", "compatibility_digest"):
            val = getattr(self, name)
            if not isinstance(val, str) or not val.strip():
                raise SpendLedgerError("identity_invalid", f"{name} must be nonempty")

    def digest(self) -> str:
        self.validate()
        payload = {
            "vendor": self.vendor,
            "release_version": self.release_version,
            "binary_sha256": self.binary_sha256,
            "policy_version": self.policy_version,
            "policy_context_digest": self.policy_context_digest,
            "launch_digest": self.launch_digest,
            "argv_digest": self.argv_digest,
            "compatibility_digest": self.compatibility_digest,
        }
        return hashlib.sha256(bytes(rfc8785.dumps(payload))).hexdigest()


@dataclass(frozen=True)
class ReservationDecision:
    admitted: bool
    state: str
    reason: str
    step: str | None
    reservation_id: str | None
    used_today: int
    daily_cap: int
    version_charges: int
    version_cap: int
    next_utc_reset_at: str | None = None
    owner_notice: dict[str, Any] | None = None


@dataclass(frozen=True)
class SignInExpiryDecision:
    valid: bool
    code: str
    expiry_key: str
    emit_owner_notice: bool
    owner_notice: dict[str, Any] | None = None


def _utc_date_and_next_reset(now_epoch: int) -> tuple[str, str]:
    dt = datetime.fromtimestamp(now_epoch, tz=timezone.utc)
    utc_date = dt.strftime("%Y-%m-%d")
    next_midnight = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc) + timedelta(days=1)
    return utc_date, next_midnight.strftime("%Y-%m-%dT%H:%M:%SZ")


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":
        return
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    dir_fd = os.open(os.fspath(directory), dir_flags)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _ensure_private_dir_durable(directory: Path) -> None:
    """Create ``directory`` (and any missing ancestors) with mode 0700 and durably fsync
    ``directory`` plus every user-owned ancestor's parent directory entry.

    Walking user-owned ancestors unconditionally ensures that if a prior attempt succeeded
    at ``mkdir()`` and failed at ``_fsync_dir()``, a subsequent retry still completes all
    ancestor durability barriers rather than treating directory existence as persistence.
    """
    resolved = Path(os.path.abspath(os.fspath(directory)))
    missing: list[Path] = []
    cur = resolved
    while not cur.exists():
        missing.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for path in reversed(missing):
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        os.chmod(path, 0o700)
    if not missing:
        os.chmod(resolved, 0o700)

    if os.name == "nt":
        return

    _fsync_dir(resolved)
    euid = os.geteuid()
    cur = resolved
    while cur != cur.parent:
        st = os.lstat(cur)
        if st.st_uid != euid:
            break
        _fsync_dir(cur.parent)
        cur = cur.parent


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    total = len(view)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write: zero bytes written")
        written += n


def _atomic_write_private_json(path: Path, payload: Mapping[str, Any]) -> None:
    _ensure_private_dir_durable(path.parent)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{os.urandom(6).hex()}.tmp"
    encoded = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(
        os.fspath(tmp_path),
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        try:
            _write_all(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)


def _read_private_json_no_follow(path: Path, *, error_code: str = "ledger_corrupt") -> dict[str, Any]:
    try:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(os.fspath(path), flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError("JSON store is not a regular file")
            if st.st_size > _MAX_LEDGER_BYTES:
                raise OSError(f"JSON store exceeds {_MAX_LEDGER_BYTES} bytes")
            chunks: list[bytes] = []
            remaining = _MAX_LEDGER_BYTES + 1
            while remaining > 0:
                chunk = os.read(fd, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
        finally:
            os.close(fd)
        if len(raw) > _MAX_LEDGER_BYTES:
            raise OSError(f"JSON store exceeds {_MAX_LEDGER_BYTES} bytes")
        data = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise SpendLedgerError(error_code, f"unreadable or corrupt JSON store: {exc}") from None
    if not isinstance(data, dict):
        raise SpendLedgerError(error_code, "expected JSON object")
    return data


class QualificationSpendLedger:
    """Exclusive-locked durable fleet-wide spend ledger & cross-midnight resume store."""

    def __init__(
        self,
        ledger_path: Path,
        *,
        max_per_version: int = GROK_MAX_REQUESTS_PER_VERSION,
        max_per_utc_day: int = GROK_MAX_REQUESTS_PER_UTC_DAY,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        if type(max_per_version) is not int or max_per_version < len(PLANNED_PROBE_STEPS):
            raise SpendLedgerError("cap_invalid", "max_per_version must be an integer >= 3")
        if type(max_per_utc_day) is not int or max_per_utc_day < 1:
            raise SpendLedgerError("cap_invalid", "max_per_utc_day must be an integer >= 1")
        self.ledger_path = ledger_path
        self.max_per_version = max_per_version
        self.max_per_utc_day = max_per_utc_day
        self._now = now_fn or (lambda: int(time.time()))
        _ensure_private_dir_durable(self.ledger_path.parent)

    def _acquire_lock(self) -> int:
        if fcntl is None:
            raise SpendLedgerError("ledger_lock_unavailable", "POSIX fcntl required")
        lock_path = self.ledger_path.parent / f".{self.ledger_path.name}.lock"
        fd = os.open(
            os.fspath(lock_path),
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def _release_lock(self, fd: int) -> None:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.ledger_path.exists() and not self.ledger_path.is_symlink():
            return {
                "schema": SPEND_LEDGER_SCHEMA,
                "version_charges": {},
                "version_state": {},
                "daily_charges": {},
                "progress": {},
                "reservations": {},
                "emitted_notices": [],
            }
        data = _read_private_json_no_follow(self.ledger_path)
        if data.get("schema") != SPEND_LEDGER_SCHEMA:
            raise SpendLedgerError("ledger_corrupt", "unexpected spend ledger schema")
        data.setdefault("version_state", {})
        return data

    def _save_unlocked(self, data: Mapping[str, Any]) -> None:
        _atomic_write_private_json(self.ledger_path, data)

    def _maybe_emit_notice(
        self,
        data: dict[str, Any],
        *,
        notice_key: str,
        kind: str,
        vendor: str,
        release_version: str,
        blocked_step: str | None,
        used_today: int,
        version_charges: int,
        next_utc_reset_at: str | None,
    ) -> dict[str, Any] | None:
        emitted = list(data.get("emitted_notices", []))
        if notice_key in emitted:
            return None
        emitted.append(notice_key)
        data["emitted_notices"] = emitted[-512:]
        return {
            "notice_key": notice_key,
            "kind": kind,
            "vendor": vendor,
            "release_version": release_version,
            "blocked_step": blocked_step,
            "used_today": used_today,
            "daily_cap": self.max_per_utc_day,
            "version_charges": version_charges,
            "version_cap": self.max_per_version,
            "next_utc_reset_at": next_utc_reset_at,
        }

    def reserve_next_step(
        self,
        identity: QualificationRunIdentity,
        *,
        is_retry: bool = False,
        active_binary_matches: bool = True,
        revocation_fresh: bool = True,
        sign_in_valid: bool = True,
        standing_grant_active: bool = True,
    ) -> ReservationDecision:
        """Atomically evaluate caps, resume eligibility, and reserve 1 request BEFORE forwarding."""
        identity.validate()
        version_key = f"{identity.vendor}:{identity.release_version}"
        ident_digest = identity.digest()

        lock_fd = self._acquire_lock()
        try:
            now = self._now()
            utc_date, next_reset = _utc_date_and_next_reset(now)
            daily_key = f"{identity.vendor}:{utc_date}"

            data = self._load_unlocked()
            version_charges = int(data["version_charges"].get(version_key, 0))
            vstate_raw = data.setdefault("version_state", {}).get(version_key)
            if isinstance(vstate_raw, dict):
                vstate = vstate_raw
            else:
                vstate = {
                    "planned_charges": version_charges,
                    "retries_used": 0,
                    "non_retryable_failures": [],
                }
            version_planned_charges = int(vstate.get("planned_charges", version_charges))
            version_retries_used = int(vstate.get("retries_used", 0))
            version_non_retryable_failures = list(vstate.get("non_retryable_failures", []))
            planned_limit = len(PLANNED_PROBE_STEPS)
            retry_limit = self.max_per_version - planned_limit
            remaining_planned = max(0, planned_limit - version_planned_charges)
            remaining_retries = max(0, retry_limit - version_retries_used)

            used_today = int(data["daily_charges"].get(daily_key, 0))
            remaining_daily = max(0, self.max_per_utc_day - used_today)
            remaining_version = max(0, self.max_per_version - version_charges)

            # Check for in-flight reservations BEFORE discarding or mutating partial progress
            # so a concurrent/changed-identity request can never orphan an active probe.
            in_flight = [
                r
                for r in data["reservations"].values()
                if isinstance(r, Mapping)
                and r.get("version_key") == version_key
                and r.get("outcome") == "reserved_in_flight"
            ]
            if in_flight:
                return ReservationDecision(
                    admitted=False,
                    state="in_flight_active",
                    reason="reservation_already_in_flight",
                    step=str(in_flight[0].get("step")),
                    reservation_id=str(in_flight[0].get("reservation_id")),
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                )

            progress = data["progress"].get(version_key)
            # Validate launch/resume preconditions BEFORE mutating or discarding any existing
            # partial progress so a refused request for an inactive binary or stale credentials
            # can never destroy a valid resumable run.
            if not (active_binary_matches and revocation_fresh and sign_in_valid and standing_grant_active):
                is_same_progress = progress is not None and progress.get("identity_digest") == ident_digest
                return ReservationDecision(
                    admitted=False,
                    state="resume_precondition_failed" if is_same_progress else "precondition_refused",
                    reason="resume_preconditions_not_met" if is_same_progress else "launch_preconditions_not_met",
                    step=None,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                    next_utc_reset_at=next_reset,
                )

            # Cross-midnight / drift validation: if any prior partial progress exists for a
            # DIFFERENT exact qualification identity (now that the incoming request's preconditions
            # are verified), discard stale partial progress (while RETAINING all version-level
            # charges, planned-probe counts, retries, and non-retryable failures!).
            if progress is not None and progress.get("identity_digest") != ident_digest:
                data["progress"].pop(version_key, None)
                progress = None
                self._save_unlocked(data)

            completed_steps: list[str] = list(progress.get("completed_steps", [])) if progress else []
            attempted_steps: list[str] = list(progress.get("attempted_steps", [])) if progress else []
            retry_eligible_step: str | None = progress.get("retry_eligible_step") if progress else None
            retries_used: int = max(version_retries_used, int(progress.get("retries_used", 0)) if progress else 0)

            remaining_steps = [s for s in PLANNED_PROBE_STEPS if s not in completed_steps]
            if not remaining_steps:
                return ReservationDecision(
                    admitted=False,
                    state="already_completed",
                    reason="all_planned_probes_completed",
                    step=None,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                )

            next_step = remaining_steps[0]

            # Retry validation: the 4th unit is permitted ONLY for a proxy-proven
            # connection_failure on this step. Already-attempted uncompleted steps and
            # versions with prior non-retryable failures may NEVER bypass retry rules
            # (including across identity changes for the same canonical release_version).
            if next_step in attempted_steps and not is_retry:
                return ReservationDecision(
                    admitted=False,
                    state="retry_refused",
                    reason=(
                        "retry_flag_required"
                        if retry_eligible_step == next_step and remaining_retries >= 1
                        else "non_retryable_step_failure"
                    ),
                    step=next_step,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                )
            if is_retry:
                if retry_eligible_step != next_step or remaining_retries < 1 or retries_used >= retry_limit:
                    return ReservationDecision(
                        admitted=False,
                        state="retry_refused",
                        reason="retry_not_eligible",
                        step=next_step,
                        reservation_id=None,
                        used_today=used_today,
                        daily_cap=self.max_per_utc_day,
                        version_charges=version_charges,
                        version_cap=self.max_per_version,
                    )
            elif version_non_retryable_failures:
                return ReservationDecision(
                    admitted=False,
                    state="retry_refused",
                    reason="non_retryable_version_failure",
                    step=next_step,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                )

            # Terminal refusal whenever remaining total OR planned-probe version budget
            # cannot complete remaining required probes (preventing the 4th connection-failure
            # retry unit from ever being spent on planned probes after an identity change).
            planned_needed = len(remaining_steps) - 1 if is_retry else len(remaining_steps)
            if remaining_version < len(remaining_steps) or remaining_planned < planned_needed:
                notice = self._maybe_emit_notice(
                    data,
                    notice_key=f"version_budget_exhausted:{version_key}",
                    kind="version_budget_exhausted",
                    vendor=identity.vendor,
                    release_version=identity.release_version,
                    blocked_step=next_step,
                    used_today=used_today,
                    version_charges=version_charges,
                    next_utc_reset_at=None,
                )
                self._save_unlocked(data)
                return ReservationDecision(
                    admitted=False,
                    state="version_budget_exhausted",
                    reason="version_budget_exhausted",
                    step=next_step,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                    owner_notice=notice,
                )

            # Fresh-attempt daily shortage: never start a doomed partial run when remaining_daily < 3.
            is_fresh_attempt = len(completed_steps) == 0 and next_step not in attempted_steps and not is_retry
            if is_fresh_attempt and remaining_daily < len(PLANNED_PROBE_STEPS):
                notice = self._maybe_emit_notice(
                    data,
                    notice_key=f"daily_cap_deferred:{version_key}:{utc_date}:fresh:{next_step}",
                    kind="daily_cap_deferred",
                    vendor=identity.vendor,
                    release_version=identity.release_version,
                    blocked_step=next_step,
                    used_today=used_today,
                    version_charges=version_charges,
                    next_utc_reset_at=next_reset,
                )
                self._save_unlocked(data)
                return ReservationDecision(
                    admitted=False,
                    state="daily_cap_deferred",
                    reason="fresh_version_daily_cap_shortage",
                    step=next_step,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                    next_utc_reset_at=next_reset,
                    owner_notice=notice,
                )

            # Mid-version or retry daily shortage: preserve partial progress and defer until UTC reset.
            if remaining_daily < 1:
                notice = self._maybe_emit_notice(
                    data,
                    notice_key=f"daily_cap_deferred:{version_key}:{utc_date}:step:{next_step}:retry={int(is_retry)}",
                    kind="daily_cap_deferred",
                    vendor=identity.vendor,
                    release_version=identity.release_version,
                    blocked_step=next_step,
                    used_today=used_today,
                    version_charges=version_charges,
                    next_utc_reset_at=next_reset,
                )
                self._save_unlocked(data)
                return ReservationDecision(
                    admitted=False,
                    state="daily_cap_deferred",
                    reason="daily_cap_exhausted",
                    step=next_step,
                    reservation_id=None,
                    used_today=used_today,
                    daily_cap=self.max_per_utc_day,
                    version_charges=version_charges,
                    version_cap=self.max_per_version,
                    next_utc_reset_at=next_reset,
                    owner_notice=notice,
                )

            # Charge 1 unit durably BEFORE forwarding (never refunded on crash/ambiguous outcome).
            new_version_charges = version_charges + 1
            new_used_today = used_today + 1
            data["version_charges"][version_key] = new_version_charges
            data["daily_charges"][daily_key] = new_used_today
            vstate["planned_charges"] = version_planned_charges + (0 if is_retry else 1)
            vstate["retries_used"] = version_retries_used + (1 if is_retry else 0)
            vstate["non_retryable_failures"] = version_non_retryable_failures
            data["version_state"][version_key] = vstate

            if progress is None:
                progress = {
                    "identity_digest": ident_digest,
                    "completed_steps": [],
                    "attempted_steps": [],
                    "step_records": {},
                    "retry_eligible_step": None,
                    "retries_used": version_retries_used,
                }
            if next_step not in progress.setdefault("attempted_steps", []):
                progress["attempted_steps"].append(next_step)
            if is_retry:
                progress["retries_used"] = vstate["retries_used"]
                progress["retry_eligible_step"] = None
            data["progress"][version_key] = progress

            reservation_id = hashlib.sha256(
                f"{version_key}:{daily_key}:{new_version_charges}:{new_used_today}:{next_step}:{now}".encode("utf-8")
            ).hexdigest()[:24]
            data["reservations"][reservation_id] = {
                "reservation_id": reservation_id,
                "version_key": version_key,
                "daily_key": daily_key,
                "identity_digest": ident_digest,
                "step": next_step,
                "is_retry": is_retry,
                "reserved_at": now,
                "outcome": "reserved_in_flight",
            }
            self._save_unlocked(data)
            return ReservationDecision(
                admitted=True,
                state="reserved",
                reason="ok",
                step=next_step,
                reservation_id=reservation_id,
                used_today=new_used_today,
                daily_cap=self.max_per_utc_day,
                version_charges=new_version_charges,
                version_cap=self.max_per_version,
                next_utc_reset_at=next_reset,
            )
        finally:
            self._release_lock(lock_fd)

    def record_step_outcome(
        self,
        reservation_id: str,
        *,
        outcome: str,
        step_transcript_digest: str | None = None,
        observed_tools: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Record probe outcome against an in-flight reservation (never refunding charges).

        - ``outcome == "passed"``: persists completed step progress for cross-midnight resume.
        - ``outcome == "connection_failure"``: grants single retry eligibility on this step
          if retries have not yet been used.
        - Any other outcome (``tool_surface_mismatch``, ``refusal``, ``http_4xx``, ``http_5xx``,
          ``sign_in_expired``, ``ambiguous_crash``): clears retry eligibility and retains the charge.
        """
        lock_fd = self._acquire_lock()
        try:
            data = self._load_unlocked()
            res = data["reservations"].get(reservation_id)
            if not isinstance(res, dict):
                raise SpendLedgerError("reservation_unknown", f"unknown reservation {reservation_id!r}")
            if res.get("outcome") != "reserved_in_flight":
                raise SpendLedgerError("reservation_already_settled", f"reservation {reservation_id!r} already settled")

            version_key = res["version_key"]
            step = res["step"]
            progress = data["progress"].get(version_key)
            if not isinstance(progress, dict) or progress.get("identity_digest") != res["identity_digest"]:
                raise SpendLedgerError("progress_identity_mismatch", "partial progress identity changed")

            res["outcome"] = outcome
            res["settled_at"] = self._now()

            if outcome == "passed":
                completed = list(progress.get("completed_steps", []))
                if step not in completed:
                    completed.append(step)
                progress["completed_steps"] = completed
                progress["retry_eligible_step"] = None
                progress.setdefault("step_records", {})[step] = {
                    "transcript_digest": step_transcript_digest,
                    "observed_tools": sorted(set(observed_tools or ())),
                    "completed_at": res["settled_at"],
                }
            elif outcome == "connection_failure":
                vstate = data.setdefault("version_state", {}).setdefault(
                    version_key,
                    {
                        "planned_charges": int(data["version_charges"].get(version_key, 0)),
                        "retries_used": int(progress.get("retries_used", 0)),
                        "non_retryable_failures": [],
                    },
                )
                retry_limit = self.max_per_version - len(PLANNED_PROBE_STEPS)
                if int(vstate.get("retries_used", 0)) < retry_limit:
                    progress["retry_eligible_step"] = step
                else:
                    progress["retry_eligible_step"] = None
            elif outcome in _NON_RETRYABLE_OUTCOMES:
                progress["retry_eligible_step"] = None
                vstate = data.setdefault("version_state", {}).setdefault(
                    version_key,
                    {
                        "planned_charges": int(data["version_charges"].get(version_key, 0)),
                        "retries_used": int(progress.get("retries_used", 0)),
                        "non_retryable_failures": [],
                    },
                )
                failures = list(vstate.get("non_retryable_failures", []))
                failures.append({"step": step, "outcome": outcome, "settled_at": res["settled_at"]})
                vstate["non_retryable_failures"] = failures
            else:
                raise SpendLedgerError("outcome_invalid", f"unsupported probe outcome {outcome!r}")

            data["progress"][version_key] = progress
            self._save_unlocked(data)
            return dict(res)
        finally:
            self._release_lock(lock_fd)

    def snapshot(self) -> dict[str, Any]:
        lock_fd = self._acquire_lock()
        try:
            return self._load_unlocked()
        finally:
            self._release_lock(lock_fd)


class SignInExpiryDeduplicator:
    """§3 durable sign-in expiry margin recheck & owner notice deduplicator."""

    def __init__(
        self,
        store_path: Path,
        *,
        margin_s: int = DEFAULT_EXPIRY_MARGIN_S,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        if type(margin_s) is not int or margin_s < 0:
            raise SpendLedgerError("margin_invalid", "margin_s must be an integer >= 0")
        self.store_path = store_path
        self.margin_s = margin_s
        self._now = now_fn or (lambda: int(time.time()))
        _ensure_private_dir_durable(self.store_path.parent)

    def _acquire_lock(self) -> int:
        if fcntl is None:
            raise SpendLedgerError("notice_lock_unavailable", "POSIX fcntl required")
        lock_path = self.store_path.parent / f".{self.store_path.name}.lock"
        fd = os.open(
            os.fspath(lock_path),
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def _release_lock(self, fd: int) -> None:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)

    @staticmethod
    def build_expiry_key(
        *,
        expires_at: int | None,
        auth_inode: int | None,
        auth_mtime_ns: int | None,
    ) -> tuple[bool, str]:
        if type(expires_at) is int and expires_at > 0:
            return True, f"epoch:{expires_at}"
        inode_part = str(auth_inode) if type(auth_inode) is int and auth_inode >= 0 else "missing"
        mtime_part = str(auth_mtime_ns) if type(auth_mtime_ns) is int and auth_mtime_ns >= 0 else "missing"
        return False, f"malformed:{inode_part}:{mtime_part}"

    def check_and_record(
        self,
        *,
        vendor: str,
        credential_principal_id: str,
        expires_at: int | None,
        auth_inode: int | None,
        auth_mtime_ns: int | None,
        boundary: str = "pre_forward",
    ) -> SignInExpiryDecision:
        """Fail-closed expiry check at pre-staging / pre-forward / pre-retry boundaries.

        Emits an owner sign-in/repair notice if and only if
        ``(vendor, credential_principal_id, expiry_key)`` has not already been notified.
        """
        if vendor not in _SUPPORTED_VENDORS:
            raise SpendLedgerError("vendor_invalid", f"unsupported vendor {vendor!r}")
        if not isinstance(credential_principal_id, str) or not credential_principal_id.strip():
            raise SpendLedgerError("principal_invalid", "credential_principal_id must be nonempty")

        now = self._now()
        valid_expiry, expiry_key = self.build_expiry_key(
            expires_at=expires_at,
            auth_inode=auth_inode,
            auth_mtime_ns=auth_mtime_ns,
        )
        if valid_expiry and expires_at is not None and (expires_at - now) > self.margin_s:
            return SignInExpiryDecision(
                valid=True,
                code="ok",
                expiry_key=expiry_key,
                emit_owner_notice=False,
            )

        code = "grok_seat_token_expired" if valid_expiry else "grok_seat_credential_refused"
        dedupe_key = f"{vendor}|{credential_principal_id}|{expiry_key}"

        lock_fd = self._acquire_lock()
        try:
            if self.store_path.exists() or self.store_path.is_symlink():
                data = _read_private_json_no_follow(self.store_path, error_code="notice_store_corrupt")
                if data.get("schema") != SIGNIN_NOTICE_STORE_SCHEMA:
                    raise SpendLedgerError("notice_store_corrupt", "unexpected notice store schema")
            else:
                data = {"schema": SIGNIN_NOTICE_STORE_SCHEMA, "notified": {}}
            notified: dict[str, Any] = data.setdefault("notified", {})
            if dedupe_key in notified:
                return SignInExpiryDecision(
                    valid=False,
                    code=code,
                    expiry_key=expiry_key,
                    emit_owner_notice=False,
                )
            notice = {
                "vendor": vendor,
                "credential_principal_id": credential_principal_id,
                "expiry_key": expiry_key,
                "code": code,
                "boundary": boundary,
                "notified_at": now,
            }
            notified[dedupe_key] = notice
            _atomic_write_private_json(self.store_path, data)
            return SignInExpiryDecision(
                valid=False,
                code=code,
                expiry_key=expiry_key,
                emit_owner_notice=True,
                owner_notice=notice,
            )
        finally:
            self._release_lock(lock_fd)
