"""Option A Stage 2D: Passive read-only Grok sign-in token-lifetime metadata telemetry.

Implements Section 7.1 (Pre-Activation Measurement #1) of the approved Option A
Automated Harness Self-Qualification Plan (Rev 5):

- Reads ``~/.grok/auth.json`` and ``~/.grok/agent_id`` read-only via ``O_NOFOLLOW`` +
  ``fstat`` checks (refusing symlinks, foreign-owned stores, group/world-readable auth
  files, and oversized files).
- Extracts ONLY non-secret metadata: ``{schema, observed_at, expires_at, auth_mtime_ns,
  auth_inode, principal_id_sha256, status}``. **Zero bearer or agent_id bytes are ever
  written or returned.**
- Appends deduplicated observations to ``grok_token_observations.jsonl`` (mode ``0600``,
  directory ``0700``, exclusive ``flock``, ``O_NOFOLLOW``).
- :func:`summarize_token_lifetime_observations` computes true issuance-to-expiry lifetime
  ONLY from observed refresh transitions (where ``expires_at`` advances between samples,
  or an explicit operator-recorded refresh timestamp is provided); a single sample's
  remaining time (``expires_at - observed_at``) is NEVER misreported as token lifetime.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
try:
    import fcntl
except ImportError:  # native Windows has no POSIX flock; record_token_observation fails closed
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any, Mapping, Sequence

from . import seat_grok_credential as cred

GROK_TOKEN_OBSERVATION_SCHEMA = "grok_token_observation.v1"
GROK_TOKEN_LIFETIME_SUMMARY_SCHEMA = "grok_token_lifetime_summary.v1"

_ALLOWED_STATUSES = frozenset({"valid", "expired", "malformed", "missing", "unsafe"})
_FORBIDDEN_SECRET_KEYS = frozenset({"token", "access_token", "bearer", "authorization", "agent_id", "api_key"})
_MAX_OBSERVATIONS_LOG_BYTES = 16 * 1024 * 1024


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value!r}")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _read_private_observation_log(path: Path, *, cap: int | None = None) -> bytes | None:
    """Open ``path`` without following symlinks, verify regular/0600/owner/cap, and read bytes.

    Returns ``None`` when ``path`` does not exist. Raises ``OSError`` on symlink,
    non-regular file, excessive permissions, foreign ownership, or size over ``cap``.
    """
    limit = _MAX_OBSERVATIONS_LOG_BYTES if cap is None else cap
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise OSError("observation log must be a regular non-symlink file") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("observation log must be a regular non-symlink file")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise OSError("observation log must be mode 0600")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise OSError("observation log must be owned by current user")
        if info.st_size > limit:
            raise OSError(f"observation log exceeds {limit} bytes")
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    if len(raw) > limit:
        raise OSError(f"observation log exceeds {limit} bytes")
    return raw


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write to observation log")
        written += n


@dataclass(frozen=True)
class GrokTokenObservation:
    """Non-secret metadata snapshot of the operator's Grok sign-in store."""

    schema: str
    observed_at: str
    observed_epoch_s: int
    expires_at: int | None
    auth_mtime_ns: int | None
    auth_inode: int | None
    principal_id_sha256: str | None
    status: str
    remaining_s: int | None

    def to_record(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "observed_at": self.observed_at,
            "expires_at": self.expires_at,
            "auth_mtime_ns": self.auth_mtime_ns,
            "auth_inode": self.auth_inode,
            "principal_id_sha256": self.principal_id_sha256,
            "status": self.status,
        }


@dataclass(frozen=True)
class TokenLifetimeSummary:
    """Summary of passive token-lifetime observations.

    ``measured`` is ``True`` ONLY when at least one observed sign-in/refresh transition
    advanced ``expires_at`` AND carried a valid ``auth_mtime_ns`` bounded inside
    ``[prev_observed_epoch_s, observed_epoch_s]`` so issuance-to-expiry lifetime is
    actually established (``expires_at - mtime_s``). Refresh transitions without a
    bounded issuance timestamp are kept separately in ``unbounded_refresh_transitions``
    and ``unbounded_remaining_times_s`` rather than corrupting ``measured_lifetimes_s``.
    """

    schema: str
    measured: bool
    reason: str
    observation_count: int
    refresh_transitions: int
    measured_lifetimes_s: tuple[int, ...]
    min_lifetime_s: int | None
    max_lifetime_s: int | None
    latest_expires_at: int | None
    latest_observed_at: str | None
    latest_status: str | None
    unbounded_refresh_transitions: int = 0
    unbounded_remaining_times_s: tuple[int, ...] = ()


def default_observations_log_path() -> Path:
    return (
        Path.home()
        / ".local"
        / "state"
        / "consiliency"
        / "qualification"
        / "grok_token_observations.jsonl"
    )


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _parse_iso_epoch(raw: object) -> int | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return int(dt.astimezone(timezone.utc).timestamp())


def _read_regular_file_with_stat(
    dir_fd: int,
    name: str,
    cap: int,
    forbidden_mode: int,
) -> tuple[bytes, os.stat_result]:
    if cred._O_READ is None:
        raise cred.GrokCredentialRefused(cred.STORE_UNSAFE, "unsupported platform")
    try:
        fd = os.open(name, cred._O_READ, dir_fd=dir_fd)
    except FileNotFoundError as exc:
        raise cred.GrokCredentialRefused(cred.CREDENTIAL_MISSING) from exc
    except OSError as exc:
        raise cred.GrokCredentialRefused(cred.STORE_UNSAFE) from exc
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != cred._owner_uid()
            or (stat.S_IMODE(info.st_mode) & forbidden_mode)
            or info.st_size > cap
        ):
            raise cred.GrokCredentialRefused(cred.STORE_UNSAFE)
        chunks: list[bytes] = []
        remaining = cap + 1
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > cap:
        raise cred.GrokCredentialRefused(cred.STORE_UNSAFE)
    return data, info


def _dedup_key(record: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        record.get("auth_inode"),
        record.get("auth_mtime_ns"),
        record.get("expires_at"),
        record.get("principal_id_sha256"),
        record.get("status"),
    )


def _append_observation_dedup(log_path: Path, record: Mapping[str, Any]) -> bool:
    """Append ``record`` to private ``0600`` JSONL ``log_path`` under exclusive ``flock``.

    Returns ``True`` if appended, ``False`` if identical to the last recorded state.
    Refuses symlinks, non-regular files, or group/world-accessible log files.
    """
    if fcntl is None:
        raise OSError("POSIX fcntl.flock is required for durable observation logging")
    if log_path.parent.is_symlink():
        raise OSError("observation log parent must not be a symlink")
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(log_path.parent, 0o700)
    lock_path = log_path.parent / f".{log_path.name}.lock"
    flags = os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
    lock_fd = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        last_key: tuple[Any, ...] | None = None
        existing = _read_private_observation_log(log_path)
        if existing is not None:
            raw = existing.decode("utf-8", errors="replace")
            for line in reversed(raw.splitlines()):
                line = line.strip()
                if not line:
                    continue
                try:
                    prev = json.loads(
                        line,
                        parse_constant=_reject_json_constant,
                        object_pairs_hook=_no_duplicate_keys,
                    )
                except (ValueError, RecursionError):
                    break
                if isinstance(prev, dict):
                    last_key = _dedup_key(prev)
                break
        if last_key == _dedup_key(record):
            return False
        encoded = (
            json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        out_fd = os.open(
            log_path,
            os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            out_info = os.fstat(out_fd)
            if (
                not stat.S_ISREG(out_info.st_mode)
                or (stat.S_IMODE(out_info.st_mode) & 0o077)
                or (hasattr(os, "getuid") and out_info.st_uid != os.getuid())
            ):
                raise OSError("observation log failed post-open safety verification")
            _write_all(out_fd, encoded)
            os.fsync(out_fd)
        finally:
            os.close(out_fd)
        return True
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def observe_grok_token_metadata(
    *,
    store_dir: Path | None = None,
    log_path: Path | None = None,
    write_log: bool = True,
    now: datetime | None = None,
) -> GrokTokenObservation:
    """Passively observe Grok sign-in metadata without retaining any secret bytes.

    Never modifies ``~/.grok/`` and never triggers any network or login flow.
    """
    ref_now = _resolve_now(now)
    observed_epoch = int(ref_now.timestamp())
    observed_iso = ref_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    target_store = (
        Path(store_dir)
        if store_dir is not None
        else cred._operator_home() / cred.STORE_DIRNAME
    )

    expires_at: int | None = None
    auth_mtime_ns: int | None = None
    auth_inode: int | None = None
    principal_hash: str | None = None
    status = "malformed"

    if cred._O_DIR is None:
        status = "unsafe"
    else:
        dir_fd: int | None = None
        try:
            dir_fd = os.open(target_store, cred._O_DIR)
            d_info = os.fstat(dir_fd)
            if (
                not stat.S_ISDIR(d_info.st_mode)
                or d_info.st_uid != cred._owner_uid()
                or (stat.S_IMODE(d_info.st_mode) & 0o022)
            ):
                status = "unsafe"
            else:
                auth_bytes, auth_stat = _read_regular_file_with_stat(
                    dir_fd, cred.AUTH_FILE_NAME, cred.AUTH_CAP_BYTES, 0o077
                )
                auth_mtime_ns = int(auth_stat.st_mtime_ns)
                auth_inode = int(auth_stat.st_ino)
                try:
                    agent_bytes, _agent_stat = _read_regular_file_with_stat(
                        dir_fd, cred.AGENT_ID_FILE_NAME, cred.AGENT_ID_CAP_BYTES, 0o022
                    )
                    if agent_bytes:
                        principal_hash = hashlib.sha256(agent_bytes).hexdigest()
                except cred.GrokCredentialRefused:
                    principal_hash = None

                parsed = cred._sign_in_entry(auth_bytes)
                if parsed is None:
                    status = "malformed"
                else:
                    _doc, entry = parsed
                    exp = cred._expiry(entry.get("expires_at"))
                    if exp is None:
                        status = "malformed"
                    else:
                        expires_at = int(exp)
                        status = "valid" if expires_at > observed_epoch else "expired"
        except FileNotFoundError:
            status = "missing"
        except cred.GrokCredentialRefused as exc:
            status = "missing" if exc.code == cred.CREDENTIAL_MISSING else "unsafe"
        except OSError:
            status = "unsafe"
        finally:
            if dir_fd is not None:
                os.close(dir_fd)

    remaining_s = (expires_at - observed_epoch) if expires_at is not None else None
    obs = GrokTokenObservation(
        schema=GROK_TOKEN_OBSERVATION_SCHEMA,
        observed_at=observed_iso,
        observed_epoch_s=observed_epoch,
        expires_at=expires_at,
        auth_mtime_ns=auth_mtime_ns,
        auth_inode=auth_inode,
        principal_id_sha256=principal_hash,
        status=status,
        remaining_s=remaining_s,
    )
    if write_log:
        target_log = log_path if log_path is not None else default_observations_log_path()
        _append_observation_dedup(target_log, obs.to_record())
    return obs


def load_token_observations(log_path: Path | None = None) -> list[dict[str, Any]]:
    """Read validated metadata-only observations from ``grok_token_observations.jsonl``."""
    target = log_path if log_path is not None else default_observations_log_path()
    try:
        raw_bytes = _read_private_observation_log(target)
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    if raw_bytes is None:
        return []
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("observation log is not valid UTF-8") from exc
    records: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            item = json.loads(
                line,
                parse_constant=_reject_json_constant,
                object_pairs_hook=_no_duplicate_keys,
            )
        except (ValueError, RecursionError) as exc:
            raise ValueError("corrupt observation record") from exc
        if not isinstance(item, dict) or item.get("schema") != GROK_TOKEN_OBSERVATION_SCHEMA:
            raise ValueError("invalid observation record schema")
        if any(str(k).lower() in _FORBIDDEN_SECRET_KEYS for k in item):
            raise ValueError("observation record must not contain secret fields")
        if item.get("status") not in _ALLOWED_STATUSES:
            raise ValueError("invalid observation status")
        for int_field in ("expires_at", "auth_mtime_ns", "auth_inode"):
            val = item.get(int_field)
            if val is not None and type(val) is not int:
                raise ValueError(f"invalid observation {int_field}")
        records.append(item)
    return records


def summarize_token_lifetime_observations(
    records: Sequence[Mapping[str, Any]],
) -> TokenLifetimeSummary:
    """Measure issuance-to-expiry Grok token lifetime from passive refresh transitions.

    A single observation yields only remaining time (``expires_at - observed_at``), NEVER
    full token lifetime. ``measured`` is ``True`` only when at least one transition shows
    a strictly newer ``expires_at`` (indicating an owner sign-in or refresh event) with
    a valid ``observed_at`` timestamp bounding issuance (preferring ``auth_mtime_ns`` when
    it falls between the previous observation and the new observation).
    """
    if not records:
        return TokenLifetimeSummary(
            schema=GROK_TOKEN_LIFETIME_SUMMARY_SCHEMA,
            measured=False,
            reason="no_observations",
            observation_count=0,
            refresh_transitions=0,
            measured_lifetimes_s=(),
            min_lifetime_s=None,
            max_lifetime_s=None,
            latest_expires_at=None,
            latest_observed_at=None,
            latest_status=None,
        )

    lifetimes: list[int] = []
    unbounded_remaining: list[int] = []
    prev_exp: int | None = None
    prev_obs_epoch: int | None = None
    latest_exp: int | None = None
    latest_obs_at: str | None = None
    latest_status: str | None = None

    for item in records:
        if not isinstance(item, Mapping):
            raise ValueError("observation record must be a mapping")
        obs_epoch = _parse_iso_epoch(item.get("observed_at"))
        exp = item.get("expires_at")
        mtime_ns = item.get("auth_mtime_ns")
        status = item.get("status")
        if isinstance(item.get("observed_at"), str):
            latest_obs_at = item["observed_at"]
        if isinstance(status, str):
            latest_status = status
        if type(exp) is int and exp > 0:
            latest_exp = exp
            if prev_exp is not None and exp > prev_exp and obs_epoch is not None:
                # Require an established issuance timestamp bounded inside [prev_obs, obs_epoch];
                # never fall back to obs_epoch (which is only remaining time, not token lifetime).
                bounded_issuance: int | None = None
                if type(mtime_ns) is int and mtime_ns > 0 and prev_obs_epoch is not None:
                    mtime_s = mtime_ns // 1_000_000_000
                    if prev_obs_epoch <= mtime_s <= obs_epoch:
                        bounded_issuance = mtime_s
                if bounded_issuance is not None:
                    delta = exp - bounded_issuance
                    if delta > 0:
                        lifetimes.append(delta)
                else:
                    rem = exp - obs_epoch
                    if rem > 0:
                        unbounded_remaining.append(rem)
            prev_exp = exp
        if obs_epoch is not None:
            prev_obs_epoch = obs_epoch

    if not lifetimes:
        if unbounded_remaining:
            reason = "unbounded_refresh_transition_only"
        elif latest_exp is not None:
            reason = "single_sample_remaining_time_only"
        else:
            reason = "no_valid_expiry_observed"
        return TokenLifetimeSummary(
            schema=GROK_TOKEN_LIFETIME_SUMMARY_SCHEMA,
            measured=False,
            reason=reason,
            observation_count=len(records),
            refresh_transitions=0,
            measured_lifetimes_s=(),
            min_lifetime_s=None,
            max_lifetime_s=None,
            latest_expires_at=latest_exp,
            latest_observed_at=latest_obs_at,
            latest_status=latest_status,
            unbounded_refresh_transitions=len(unbounded_remaining),
            unbounded_remaining_times_s=tuple(unbounded_remaining),
        )

    return TokenLifetimeSummary(
        schema=GROK_TOKEN_LIFETIME_SUMMARY_SCHEMA,
        measured=True,
        reason="refresh_transition_measured",
        observation_count=len(records),
        refresh_transitions=len(lifetimes),
        measured_lifetimes_s=tuple(lifetimes),
        min_lifetime_s=min(lifetimes),
        max_lifetime_s=max(lifetimes),
        latest_expires_at=latest_exp,
        latest_observed_at=latest_obs_at,
        latest_status=latest_status,
        unbounded_refresh_transitions=len(unbounded_remaining),
        unbounded_remaining_times_s=tuple(unbounded_remaining),
    )
