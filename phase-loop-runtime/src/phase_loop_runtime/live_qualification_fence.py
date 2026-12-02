"""Option A Stage 2: Universal fail-closed live qualification authority fence.

Implements Section 1 and Section 6 of the approved Option A Automated Harness
Self-Qualification Plan (Rev 5):

- **Authoritatively disabled by default**: Grok standing qualification grants
  (``grok_standing_grant.v1``) are disabled (``enabled=False``) until the owner
  signs an explicit activation record after code review and mandatory pre-activation
  measurements.
- **Explicit host exclusions**: ``display`` (managed Display Grok) and ``ai``
  (unapproved qualification host) are unconditionally refused for live qualification.
- **Cap, TTL, and durable usage bounds**: Grok standing grants are strictly bounded to
  ``dev0``, ``<=4`` requests per canonical version, ``<=15`` requests per UTC day,
  ``<=30``-day TTL, auto-void on any sandbox-rule digest drift, and durably reserve
  per-version and UTC-day request counts under an exclusive ``flock`` before admission.
- **Non-Grok vendor caps unapproved**: Codex, ``agy``, and Claude live standing caps
  require separate vendor-specific owner approval records before live activation.
- **Isolated offline bootstrap mode**: ``mode="offline_preflight"`` requires explicit
  isolation assertions (``allow_offline_preflight=True``, ``external_egress_disabled=True``,
  ``uses_operator_credentials=False``) and zero standing grant.
- **Single-use board cost measurement**: ``mode="board_cost_measurement"`` requires a
  cryptographically verified (HMAC-SHA256 against a private ``0600`` owner signing key),
  single-use token durably consumed before launch, bound to exact host, board
  composition, subject digests, approved jail policy, expiry, and start/POST ceilings.
  It emits cost telemetry only and never mints qualification or admission.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
try:
    import fcntl
except ImportError:  # pragma: no cover - Windows import compatibility
    fcntl = None  # type: ignore[assignment]
import errno
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
from typing import Any, Iterator, Mapping

GROK_STANDING_GRANT_SCHEMA = "grok_standing_grant.v1"
BOARD_COST_MEASUREMENT_TOKEN_SCHEMA = "board_cost_measurement_token.v1"
BOARD_COST_MEASUREMENT_SIGNATURE_ALG = "hmac-sha256"
OWNER_TRUST_BUNDLE_SCHEMA = "qualification_owner_trust.v1"
STANDING_USAGE_LEDGER_SCHEMA = "standing_qualification_usage_ledger.v1"

GROK_AUTHORIZED_HOSTS = frozenset({"dev0"})
EXPLICITLY_REFUSED_QUALIFICATION_HOSTS = frozenset({"display", "ai"})

GROK_MAX_REQUESTS_PER_VERSION = 4
GROK_MAX_REQUESTS_PER_UTC_DAY = 15
GROK_MAX_GRANT_TTL = timedelta(days=30)
_MAX_PRIVATE_JSON_BYTES = 1024 * 1024
_READ_CHUNK_BYTES = 65_536

_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_SHA256_OR_HEX64 = re.compile(r"\A(?:sha256:)?[0-9a-f]{64}\Z", re.ASCII)
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z", re.ASCII)
_VERSION_KEY_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}\Z", re.ASCII)

_CREDENTIAL_SENTINELS = (
    "sk-ant-",
    "sk-proj-",
    "sk-live-",
    "xai-",
    "ghp_",
    "gho_",
    "github_pat_",
    "bearer ",
    "authorization:",
    "-----begin ",
    "x-api-key",
    "anthropic_api_key=",
    "openai_api_key=",
    "gemini_api_key=",
    "xai_api_key=",
    "cookie:",
    "set-cookie:",
    "private_key",
)

_ACTIVE_QUALIFICATION_WINDOW: ContextVar[str | None] = ContextVar(
    "phase_loop_runtime_qualification_window_vendor",
    default=None,
)


@contextmanager
def qualification_window_context(vendor: str) -> Iterator[None]:
    """Mark the current execution context as a row-window qualification run."""
    token = _ACTIVE_QUALIFICATION_WINDOW.set(str(vendor).strip().lower())
    try:
        yield
    finally:
        _ACTIVE_QUALIFICATION_WINDOW.reset(token)


def in_qualification_window() -> bool:
    """Return True when executing inside a row-window qualification run.

    Checks both the direct ``qualification_window_context`` and
    ``seat_window_supply.active_ledger()``, which ``panel_invoker._window_worker_scope()``
    restores inside board worker threads launched by ``window_board_launch()``.
    """
    if _ACTIVE_QUALIFICATION_WINDOW.get() is not None:
        return True
    from . import seat_window_supply

    return seat_window_supply.active_ledger() is not None


class LiveQualificationFenceError(RuntimeError):
    """Fail-closed refusal raised before credential staging, spawn, or proxy forwarding."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class QualificationAuthorityDecision:
    allowed: bool
    vendor: str
    host: str
    kind: str
    mode: str
    authority_id: str | None
    grant_schema: str | None
    reason: str
    emits_cost_evidence_only: bool = False
    version_key: str | None = None
    version_used: int | None = None
    daily_used: int | None = None


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _contains_credential_sentinel(value: Any) -> bool:
    if isinstance(value, str):
        lowered = value.lower()
        return any(token in lowered for token in _CREDENTIAL_SENTINELS)
    if isinstance(value, Mapping):
        return any(
            _contains_credential_sentinel(k) or _contains_credential_sentinel(v)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_credential_sentinel(item) for item in value)
    return False


def _resolve_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _is_strict_bool(value: object) -> bool:
    return type(value) is bool


def _is_strict_int(value: object) -> bool:
    return type(value) is int


def _normalize_host(host: str | None) -> str:
    raw = host if isinstance(host, str) and host.strip() else socket.gethostname()
    return raw.strip().lower().split(".", 1)[0]


def _is_refused_host(host: str) -> bool:
    norm = _normalize_host(host)
    return norm in EXPLICITLY_REFUSED_QUALIFICATION_HOSTS or norm.startswith("display")


def _default_standing_grant_path(vendor: str) -> Path:
    return Path.home() / ".config" / "consiliency" / "qualification" / f"{vendor}_standing_grant.v1.json"


def _default_usage_ledger_path(vendor: str) -> Path:
    return Path.home() / ".local" / "state" / "consiliency" / "qualification" / f"{vendor}_usage_ledger.v1.json"


def _default_owner_signing_keys_path() -> Path:
    return Path.home() / ".config" / "consiliency" / "qualification" / "owner_signing_keys.v1.json"


def current_grok_sandbox_rule_digests() -> dict[str, str]:
    """Compute current runtime sandbox-rule digests for Grok standing-grant auto-void checks."""
    from . import grok_jail_surface, seat_egress_proxy, seat_jail, seat_profile_grok

    return {
        "staged_config_sha256": hashlib.sha256(grok_jail_surface.staged_config_bytes()).hexdigest(),
        "production_launch_digest": grok_jail_surface.production_launch_digest(seat_jail.host_arch()),
        "egress_allowlist_digest": seat_egress_proxy.allowlist_ref(
            seat_profile_grok.GROK_PROFILE.allowlist_id
        ).content_digest,
    }


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _mkdir_private_tree(target: Path) -> None:
    """Create ``target`` and any missing parents at mode 0700 (never ``0777 & ~umask``)."""
    missing: list[Path] = []
    current = target
    while not current.exists() and not current.is_symlink():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            continue
        os.chmod(directory, 0o700)


def _verify_private_lock_fd(lock_fd: int, *, error_code: str) -> None:
    info = os.fstat(lock_fd)
    if not stat.S_ISREG(info.st_mode):
        raise LiveQualificationFenceError(error_code, "lock file must be a regular file")
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise LiveQualificationFenceError(error_code, "lock file must be owned by current user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise LiveQualificationFenceError(error_code, "lock file permissions must be 0600")


def _read_private_regular_json(
    path: Path,
    *,
    error_code: str,
    check_uid: bool = False,
    allow_missing: bool = False,
) -> dict[str, Any] | None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if allow_missing:
            return None
        raise LiveQualificationFenceError(error_code, f"missing private file {path.name}") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LiveQualificationFenceError(error_code, "must be regular non-symlink file") from None
        raise LiveQualificationFenceError(error_code, str(exc)) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise LiveQualificationFenceError(error_code, "must be regular non-symlink file")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise LiveQualificationFenceError(error_code, "file permissions must be 0600")
        if check_uid and hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            raise LiveQualificationFenceError(error_code, "file must be owned by current user")
        if info.st_size > _MAX_PRIVATE_JSON_BYTES:
            raise LiveQualificationFenceError(error_code, "private JSON file exceeds size limit")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, _MAX_PRIVATE_JSON_BYTES - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_PRIVATE_JSON_BYTES:
                raise LiveQualificationFenceError(error_code, "private JSON file exceeds size limit")
            chunks.append(chunk)
        raw = b"".join(chunks)
    except LiveQualificationFenceError:
        raise
    except OSError as exc:
        raise LiveQualificationFenceError(error_code, str(exc)) from None
    finally:
        os.close(fd)
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise LiveQualificationFenceError(error_code, str(exc)) from None
    if not isinstance(data, dict):
        raise LiveQualificationFenceError(error_code, "file must contain JSON object")
    return data


def load_active_standing_grant(
    vendor: str,
    *,
    grant_path: Path | None = None,
) -> dict[str, Any] | None:
    """Load an owner-signed standing grant from a private regular non-symlink ``0600`` file.

    Returns ``None`` when the file is absent (disabled by default). Raises
    :class:`LiveQualificationFenceError` if the file exists but is symlinked, non-regular,
    group/world-accessible, unreadable, or malformed JSON.
    """
    norm_vendor = vendor.strip().lower()
    path = grant_path if grant_path is not None else _default_standing_grant_path(norm_vendor)
    return _read_private_regular_json(
        path,
        error_code="live_qualification_grant_invalid",
        allow_missing=True,
    )


class _suppress_oserror:
    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type, exc, tb) -> bool:
        return exc_type is not None and issubclass(exc_type, OSError)


def _atomic_write_private_json(target: Path, data: Mapping[str, Any]) -> None:
    payload = (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
    tmp_fd = os.open(tmp_path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(tmp_fd, 0o600)
        view = memoryview(payload)
        written = 0
        while written < len(view):
            n = os.write(tmp_fd, view[written:])
            if n <= 0:
                raise OSError("short write: zero bytes written")
            written += n
        os.fsync(tmp_fd)
    except BaseException:
        os.close(tmp_fd)
        with _suppress_oserror():
            tmp_path.unlink()
        raise
    os.close(tmp_fd)
    os.replace(tmp_path, target)


def _canonical_token_payload_bytes(token: Mapping[str, Any]) -> bytes:
    """Deterministic UTF-8 JSON representation of all signed token fields."""
    signed_fields = {k: v for k, v in token.items() if k != "owner_signature"}
    return json.dumps(
        signed_fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def sign_board_cost_measurement_token(
    token_payload: Mapping[str, Any],
    *,
    owner_key: bytes,
    key_id: str,
) -> dict[str, Any]:
    """Return a copy of ``token_payload`` signed with HMAC-SHA256 under ``owner_key``."""
    if not isinstance(owner_key, (bytes, bytearray)) or len(owner_key) < 32:
        raise ValueError("owner_key must be at least 32 bytes")
    if not isinstance(key_id, str) or not _ID_RE.fullmatch(key_id):
        raise ValueError("key_id must be a valid identifier")
    signed = dict(token_payload)
    signed["signature_alg"] = BOARD_COST_MEASUREMENT_SIGNATURE_ALG
    signed["owner_key_id"] = key_id
    signed.pop("owner_signature", None)
    sig = hmac.new(bytes(owner_key), _canonical_token_payload_bytes(signed), hashlib.sha256).hexdigest()
    signed["owner_signature"] = sig
    return signed


def _load_trusted_owner_keys(
    *,
    trusted_owner_key_path: Path | None,
    trusted_owner_keys: Mapping[str, bytes] | None,
) -> dict[str, bytes]:
    if trusted_owner_keys is not None:
        resolved: dict[str, bytes] = {}
        for key_id, raw_key in trusted_owner_keys.items():
            if (
                isinstance(key_id, str)
                and _ID_RE.fullmatch(key_id)
                and isinstance(raw_key, (bytes, bytearray))
                and len(raw_key) >= 32
            ):
                resolved[key_id] = bytes(raw_key)
        if not resolved:
            raise LiveQualificationFenceError(
                "board_cost_measurement_signature_invalid",
                "no valid trusted owner signing keys configured",
            )
        return resolved

    key_path = (
        trusted_owner_key_path
        if trusted_owner_key_path is not None
        else _default_owner_signing_keys_path()
    )
    doc = _read_private_regular_json(
        key_path,
        error_code="board_cost_measurement_signature_invalid",
        check_uid=True,
    )
    if doc.get("schema") != OWNER_TRUST_BUNDLE_SCHEMA:
        raise LiveQualificationFenceError(
            "board_cost_measurement_signature_invalid",
            "invalid owner signing keys schema",
        )
    keys_map = doc.get("keys")
    if not isinstance(keys_map, Mapping) or not keys_map:
        raise LiveQualificationFenceError(
            "board_cost_measurement_signature_invalid",
            "empty owner signing keys",
        )
    resolved = {}
    for key_id, hex_secret in keys_map.items():
        if not (isinstance(key_id, str) and _ID_RE.fullmatch(key_id) and isinstance(hex_secret, str)):
            raise LiveQualificationFenceError(
                "board_cost_measurement_signature_invalid",
                "malformed owner signing key entry",
            )
        try:
            key_bytes = bytes.fromhex(hex_secret.strip())
        except ValueError:
            raise LiveQualificationFenceError(
                "board_cost_measurement_signature_invalid",
                "owner signing key must be hex-encoded bytes",
            ) from None
        if len(key_bytes) < 32:
            raise LiveQualificationFenceError(
                "board_cost_measurement_signature_invalid",
                "owner signing key must be at least 32 bytes",
            )
        resolved[key_id] = key_bytes
    return resolved


def _verify_board_measurement_signature(
    token: Mapping[str, Any],
    *,
    trusted_owner_key_path: Path | None,
    trusted_owner_keys: Mapping[str, bytes] | None,
) -> None:
    if token.get("signature_alg") != BOARD_COST_MEASUREMENT_SIGNATURE_ALG:
        raise LiveQualificationFenceError(
            "board_cost_measurement_signature_invalid",
            "unsupported or missing signature_alg",
        )
    key_id = token.get("owner_key_id")
    owner_sig = token.get("owner_signature")
    if not (
        isinstance(key_id, str)
        and _ID_RE.fullmatch(key_id)
        and isinstance(owner_sig, str)
        and _HEX64.fullmatch(owner_sig)
    ):
        raise LiveQualificationFenceError(
            "board_cost_measurement_signature_invalid",
            "missing or malformed owner_key_id/owner_signature",
        )
    keys = _load_trusted_owner_keys(
        trusted_owner_key_path=trusted_owner_key_path,
        trusted_owner_keys=trusted_owner_keys,
    )
    key_bytes = keys.get(key_id)
    if key_bytes is None:
        raise LiveQualificationFenceError(
            "board_cost_measurement_signature_invalid",
            f"untrusted owner_key_id {key_id!r}",
        )
    expected_sig = hmac.new(
        key_bytes,
        _canonical_token_payload_bytes(token),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_sig, owner_sig):
        raise LiveQualificationFenceError(
            "board_cost_measurement_signature_invalid",
            "owner_signature cryptographic verification failed",
        )


def _consume_single_use_token(token_store: Path, token_id: str, token_digest: str, consumed_at: str) -> None:
    """Atomically record single-use token consumption under an exclusive flock (0600, O_NOFOLLOW)."""
    if fcntl is None:
        raise LiveQualificationFenceError(
            "board_cost_measurement_token_invalid",
            "exclusive flock unavailable on this platform",
        )
    lock_fd: int | None = None
    try:
        _mkdir_private_tree(token_store.parent)
        lock_path = token_store.parent / f".{token_store.name}.lock"
        flags = os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
        lock_fd = os.open(lock_path, flags, 0o600)
        _verify_private_lock_fd(lock_fd, error_code="board_cost_measurement_token_invalid")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        existing: dict[str, Any] = {"schema": "board_cost_measurement_consumed.v1", "consumed": {}}
        loaded = _read_private_regular_json(
            token_store,
            error_code="board_cost_measurement_token_invalid",
            allow_missing=True,
        )
        if loaded is not None:
            if not isinstance(loaded.get("consumed"), dict):
                raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "corrupt token store")
            existing = loaded
        consumed = existing["consumed"]
        if token_id in consumed or any(
            isinstance(entry, dict) and entry.get("token_digest") == token_digest for entry in consumed.values()
        ):
            raise LiveQualificationFenceError(
                "board_cost_measurement_token_reused",
                f"token {token_id} already consumed",
            )
        consumed[token_id] = {"token_digest": token_digest, "consumed_at": consumed_at}
        _atomic_write_private_json(token_store, existing)
    except LiveQualificationFenceError:
        raise
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", str(exc)) from None
    finally:
        if lock_fd is not None:
            with _suppress_oserror():
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            with _suppress_oserror():
                os.close(lock_fd)


def _check_and_reserve_standing_usage(
    *,
    ledger_path: Path,
    vendor: str,
    version_key: str | None,
    utc_day: str,
    max_per_version: int,
    max_per_utc_day: int,
    requested_count: int,
    reserve_usage: bool,
) -> tuple[int | None, int]:
    """Check and (when ``reserve_usage=True``) durably reserve request usage under exclusive flock."""
    if fcntl is None:
        raise LiveQualificationFenceError(
            "live_qualification_usage_ledger_invalid",
            "exclusive flock unavailable on this platform",
        )
    lock_fd: int | None = None
    try:
        _mkdir_private_tree(ledger_path.parent)
        lock_path = ledger_path.parent / f".{ledger_path.name}.lock"
        flags = os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
        lock_fd = os.open(lock_path, flags, 0o600)
        _verify_private_lock_fd(lock_fd, error_code="live_qualification_usage_ledger_invalid")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        ledger: dict[str, Any] = {
            "schema": STANDING_USAGE_LEDGER_SCHEMA,
            "vendor": vendor,
            "by_version": {},
            "by_utc_day": {},
        }
        loaded = _read_private_regular_json(
            ledger_path,
            error_code="live_qualification_usage_ledger_invalid",
            allow_missing=True,
        )
        if loaded is not None:
            if (
                loaded.get("schema") != STANDING_USAGE_LEDGER_SCHEMA
                or loaded.get("vendor") != vendor
                or not isinstance(loaded.get("by_version"), dict)
                or not isinstance(loaded.get("by_utc_day"), dict)
            ):
                raise LiveQualificationFenceError(
                    "live_qualification_usage_ledger_invalid",
                    "corrupt standing usage ledger",
                )
            ledger = loaded

        by_version: dict[str, Any] = ledger["by_version"]
        by_utc_day: dict[str, Any] = ledger["by_utc_day"]
        used_day = by_utc_day.get(utc_day, 0)
        if not (_is_strict_int(used_day) and used_day >= 0):
            raise LiveQualificationFenceError(
                "live_qualification_usage_ledger_invalid",
                "invalid daily usage counter in ledger",
            )

        used_version: int | None = None
        if version_key is not None:
            raw_ver = by_version.get(version_key, 0)
            if not (_is_strict_int(raw_ver) and raw_ver >= 0):
                raise LiveQualificationFenceError(
                    "live_qualification_usage_ledger_invalid",
                    "invalid version usage counter in ledger",
                )
            used_version = raw_ver
            if used_version + requested_count > max_per_version:
                raise LiveQualificationFenceError(
                    "live_qualification_version_cap_exhausted",
                    f"version {version_key!r} usage {used_version}+{requested_count} exceeds cap {max_per_version}",
                )
        if used_day + requested_count > max_per_utc_day:
            raise LiveQualificationFenceError(
                "live_qualification_daily_cap_exhausted",
                f"UTC day {utc_day} usage {used_day}+{requested_count} exceeds cap {max_per_utc_day}",
            )

        if reserve_usage:
            if version_key is None or used_version is None:
                raise LiveQualificationFenceError(
                    "live_qualification_version_required",
                    "canonical version_key is required to reserve per-version standing caps",
                )
            used_version += requested_count
            used_day += requested_count
            by_version[version_key] = used_version
            by_utc_day[utc_day] = used_day
            _atomic_write_private_json(ledger_path, ledger)
        return used_version, used_day
    except LiveQualificationFenceError:
        raise
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise LiveQualificationFenceError("live_qualification_usage_ledger_invalid", str(exc)) from None
    finally:
        if lock_fd is not None:
            with _suppress_oserror():
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            with _suppress_oserror():
                os.close(lock_fd)


def _validate_board_cost_measurement(
    *,
    vendor: str,
    host: str,
    kind: str,
    token: Mapping[str, Any] | None,
    board_context: Mapping[str, Any] | None,
    consumed_token_store: Path | None,
    trusted_owner_key_path: Path | None,
    trusted_owner_keys: Mapping[str, bytes] | None,
    ref_now: datetime,
) -> QualificationAuthorityDecision:
    if _is_refused_host(host):
        raise LiveQualificationFenceError(
            "live_qualification_host_unauthorized",
            f"host {host!r} is explicitly unauthorized for qualification/measurement",
        )
    if not isinstance(token, Mapping) or not isinstance(board_context, Mapping):
        raise LiveQualificationFenceError(
            "board_cost_measurement_token_invalid",
            "owner-signed single-use board_cost_measurement token and board_context required",
        )
    if _contains_credential_sentinel(token) or _contains_credential_sentinel(board_context):
        raise LiveQualificationFenceError("live_qualification_credential_sentinel", "secret material refused")
    if token.get("schema") != BOARD_COST_MEASUREMENT_TOKEN_SCHEMA:
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "invalid schema")
    if not _is_strict_bool(token.get("single_use")) or token.get("single_use") is not True:
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "token must be single_use=True")
    if not _is_strict_bool(token.get("cost_evidence_only")) or token.get("cost_evidence_only") is not True:
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "token must be cost_evidence_only=True")

    token_id = token.get("token_id")
    run_id = token.get("run_id")
    if not (
        isinstance(token_id, str)
        and _ID_RE.fullmatch(token_id)
        and isinstance(run_id, str)
        and _ID_RE.fullmatch(run_id)
    ):
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "missing token_id or run_id")

    exp = _parse_iso_utc(token.get("expires_at"))
    if exp is None or exp <= ref_now:
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "token expired or invalid expiry")

    max_starts = token.get("max_process_starts")
    max_posts = token.get("max_http_posts")
    if not (_is_strict_int(max_starts) and max_starts > 0 and _is_strict_int(max_posts) and max_posts > 0):
        raise LiveQualificationFenceError("board_cost_measurement_token_invalid", "invalid spend ceilings")

    if token.get("host_identity") != host or board_context.get("host_identity") != host:
        raise LiveQualificationFenceError("board_cost_measurement_scope_mismatch", "host_identity mismatch")

    for field_name in ("run_id", "policy_version", "policy_context_digest", "launch_digest"):
        t_val = token.get(field_name)
        c_val = board_context.get(field_name)
        if not isinstance(t_val, str) or not t_val.strip() or t_val != c_val:
            raise LiveQualificationFenceError("board_cost_measurement_scope_mismatch", f"{field_name} mismatch")

    t_comp = token.get("board_composition")
    c_comp = board_context.get("board_composition")
    if (
        not isinstance(t_comp, (list, tuple))
        or not t_comp
        or not isinstance(c_comp, (list, tuple))
        or list(t_comp) != list(c_comp)
    ):
        raise LiveQualificationFenceError("board_cost_measurement_scope_mismatch", "board_composition mismatch")

    t_digests = token.get("subject_digests")
    c_digests = board_context.get("subject_digests")
    if (
        not isinstance(t_digests, Mapping)
        or not isinstance(c_digests, Mapping)
        or not t_digests
        or dict(t_digests) != dict(c_digests)
        or not all(isinstance(v, str) and _SHA256_OR_HEX64.fullmatch(v) for v in t_digests.values())
    ):
        raise LiveQualificationFenceError("board_cost_measurement_scope_mismatch", "subject_digests mismatch")

    # Cryptographically verify owner signature against trusted owner authority BEFORE consuming.
    _verify_board_measurement_signature(
        token,
        trusted_owner_key_path=trusted_owner_key_path,
        trusted_owner_keys=trusted_owner_keys,
    )

    if consumed_token_store is None:
        raise LiveQualificationFenceError(
            "board_cost_measurement_token_invalid",
            "durable consumed_token_store required before single-use launch",
        )
    token_digest = hashlib.sha256(_canonical_token_payload_bytes(token)).hexdigest()
    _consume_single_use_token(
        consumed_token_store,
        token_id,
        token_digest,
        ref_now.isoformat().replace("+00:00", "Z"),
    )
    return QualificationAuthorityDecision(
        allowed=True,
        vendor=vendor,
        host=host,
        kind=kind,
        mode="board_cost_measurement",
        authority_id=token_id,
        grant_schema=BOARD_COST_MEASUREMENT_TOKEN_SCHEMA,
        reason="single_use_board_cost_measurement_admitted",
        emits_cost_evidence_only=True,
    )


def require_live_qualification_authority(
    vendor: str,
    host: str | None = None,
    kind: str = "tool_surface_measurement",
    *,
    mode: str = "live_qualification",
    version_key: str | None = None,
    requested_count: int = 1,
    reserve_usage: bool = True,
    usage_ledger_path: Path | None = None,
    standing_grant: Mapping[str, Any] | None = None,
    grant_path: Path | None = None,
    current_sandbox_rule_digests: Mapping[str, str] | None = None,
    board_measurement_token: Mapping[str, Any] | None = None,
    board_context: Mapping[str, Any] | None = None,
    consumed_token_store: Path | None = None,
    trusted_owner_key_path: Path | None = None,
    trusted_owner_keys: Mapping[str, bytes] | None = None,
    allow_offline_preflight: bool = False,
    external_egress_disabled: bool = False,
    uses_operator_credentials: bool = True,
    now: datetime | None = None,
) -> QualificationAuthorityDecision:
    """Universal fail-closed qualification authority guard.

    Must be called BEFORE credential staging, process spawn, or egress-proxy forwarding
    on every automated or manual qualification launch (standing-grant probes, retries,
    rehearsals, ``seat-window measure-tools``, legacy ``grok_jail_surface.py`` measurement
    launches, and policy-triggered or co-seated row-window board runs).
    """
    if not isinstance(vendor, str) or not vendor.strip():
        raise LiveQualificationFenceError("live_qualification_vendor_invalid", "vendor must be non-empty")
    norm_vendor = vendor.strip().lower()
    resolved_host = _normalize_host(host)
    ref_now = _resolve_now(now)

    # 1. Separately authorized isolated offline loopback preflight (0 vendor reqs, 0 operator creds).
    if mode == "offline_preflight":
        if (
            not _is_strict_bool(allow_offline_preflight)
            or allow_offline_preflight is not True
            or not _is_strict_bool(external_egress_disabled)
            or external_egress_disabled is not True
            or not _is_strict_bool(uses_operator_credentials)
            or uses_operator_credentials is not False
        ):
            raise LiveQualificationFenceError(
                "offline_preflight_isolation_unmet",
                "offline_preflight requires allow_offline_preflight=True, "
                "external_egress_disabled=True, and uses_operator_credentials=False",
            )
        return QualificationAuthorityDecision(
            allowed=True,
            vendor=norm_vendor,
            host=resolved_host,
            kind=kind,
            mode="offline_preflight",
            authority_id="offline_preflight",
            grant_schema=None,
            reason="isolated_offline_preflight",
        )

    # 2. Single-use pre-activation board cost measurement (emits cost telemetry only, never admits).
    if mode == "board_cost_measurement":
        return _validate_board_cost_measurement(
            vendor=norm_vendor,
            host=resolved_host,
            kind=kind,
            token=board_measurement_token,
            board_context=board_context,
            consumed_token_store=consumed_token_store,
            trusted_owner_key_path=trusted_owner_key_path,
            trusted_owner_keys=trusted_owner_keys,
            ref_now=ref_now,
        )

    if mode != "live_qualification":
        raise LiveQualificationFenceError("live_qualification_mode_invalid", f"unknown mode {mode!r}")

    # 3. Live qualification authority check: explicitly refuse display* and ai hosts unconditionally.
    if _is_refused_host(resolved_host):
        raise LiveQualificationFenceError(
            "live_qualification_host_unauthorized",
            f"host {resolved_host!r} is explicitly unauthorized for live qualification",
        )

    grant = (
        standing_grant
        if standing_grant is not None
        else load_active_standing_grant(norm_vendor, grant_path=grant_path)
    )
    if grant is None:
        raise LiveQualificationFenceError(
            "live_qualification_grant_disabled",
            f"no active standing qualification grant for vendor {norm_vendor!r} (disabled by default)",
        )
    if not isinstance(grant, Mapping):
        raise LiveQualificationFenceError("live_qualification_grant_invalid", "standing grant must be a mapping")
    if _contains_credential_sentinel(grant):
        raise LiveQualificationFenceError("live_qualification_credential_sentinel", "secret material refused")

    expected_schema = GROK_STANDING_GRANT_SCHEMA if norm_vendor == "grok" else f"{norm_vendor}_standing_grant.v1"
    if grant.get("schema") != expected_schema or grant.get("vendor") != norm_vendor:
        if norm_vendor != "grok":
            raise LiveQualificationFenceError(
                "live_qualification_vendor_unapproved",
                f"live standing grant for {norm_vendor!r} requires separate owner approval",
            )
        raise LiveQualificationFenceError("live_qualification_grant_invalid", "grant schema or vendor mismatch")

    enabled = grant.get("enabled")
    if not _is_strict_bool(enabled) or enabled is not True:
        raise LiveQualificationFenceError(
            "live_qualification_grant_disabled",
            f"standing qualification grant for {norm_vendor!r} is disabled (enabled={enabled!r})",
        )

    approval_id = grant.get("owner_approval_id")
    if not isinstance(approval_id, str) or not _ID_RE.fullmatch(approval_id):
        raise LiveQualificationFenceError("live_qualification_grant_invalid", "missing owner_approval_id")

    # Host authorization check.
    raw_hosts = grant.get("authorized_hosts")
    if not isinstance(raw_hosts, (list, tuple, set, frozenset)) or not raw_hosts:
        raise LiveQualificationFenceError("live_qualification_host_unauthorized", "empty authorized_hosts")
    grant_hosts: set[str] = set()
    for raw_h in raw_hosts:
        if not isinstance(raw_h, str) or not raw_h.strip():
            raise LiveQualificationFenceError(
                "live_qualification_host_unauthorized",
                "authorized_hosts entries must be non-empty strings",
            )
        norm_h = _normalize_host(raw_h)
        if _is_refused_host(norm_h):
            raise LiveQualificationFenceError(
                "live_qualification_host_unauthorized",
                "grant cannot authorize explicitly refused hosts (display*, ai)",
            )
        grant_hosts.add(norm_h)
    if norm_vendor == "grok" and not grant_hosts.issubset(GROK_AUTHORIZED_HOSTS):
        raise LiveQualificationFenceError(
            "live_qualification_host_unauthorized",
            "Grok standing qualification grant is restricted to dev0 only",
        )
    if resolved_host not in grant_hosts:
        raise LiveQualificationFenceError(
            "live_qualification_host_unauthorized",
            f"host {resolved_host!r} not in authorized_hosts {sorted(grant_hosts)!r}",
        )

    # Activation & TTL bounds (30-day max TTL for Grok standing grant).
    activated_at = _parse_iso_utc(grant.get("activated_at"))
    expires_at = _parse_iso_utc(grant.get("expires_at"))
    if activated_at is None or expires_at is None:
        raise LiveQualificationFenceError("live_qualification_grant_expired", "invalid activated_at/expires_at")
    if expires_at <= activated_at or ref_now < activated_at or ref_now >= expires_at:
        raise LiveQualificationFenceError("live_qualification_grant_expired", "standing grant not currently active")
    if norm_vendor == "grok" and (expires_at - activated_at) > GROK_MAX_GRANT_TTL:
        raise LiveQualificationFenceError(
            "live_qualification_grant_expired",
            "Grok standing grant TTL exceeds 30-day owner limit",
        )

    # Spend cap bounds.
    per_ver = grant.get("max_requests_per_version")
    per_day = grant.get("max_requests_per_utc_day")
    if norm_vendor == "grok":
        if not (
            _is_strict_int(per_ver)
            and 1 <= per_ver <= GROK_MAX_REQUESTS_PER_VERSION
            and _is_strict_int(per_day)
            and 1 <= per_day <= GROK_MAX_REQUESTS_PER_UTC_DAY
        ):
            raise LiveQualificationFenceError(
                "live_qualification_caps_exceeded",
                "Grok caps must satisfy 1<=per_version<=4 and 1<=per_utc_day<=15",
            )
    elif not (_is_strict_int(per_ver) and per_ver >= 1 and _is_strict_int(per_day) and per_day >= 1):
        raise LiveQualificationFenceError(
            "live_qualification_caps_exceeded",
            "standing grant must declare positive integer per-version and per-UTC-day caps",
        )

    # Auto-void on sandbox-rule digest drift.
    pinned_rules = grant.get("sandbox_rule_digests")
    if (
        not isinstance(pinned_rules, Mapping)
        or not pinned_rules
        or not all(
            isinstance(k, str) and k.strip() and isinstance(v, str) and _HEX64.fullmatch(v)
            for k, v in pinned_rules.items()
        )
    ):
        raise LiveQualificationFenceError(
            "live_qualification_sandbox_rule_drift",
            "standing grant must pin non-empty 64-hex sandbox_rule_digests",
        )
    effective_rules = current_sandbox_rule_digests
    if effective_rules is None and norm_vendor == "grok":
        try:
            effective_rules = current_grok_sandbox_rule_digests()
        except Exception as exc:
            raise LiveQualificationFenceError(
                "live_qualification_sandbox_rule_drift",
                f"unable to compute current Grok sandbox rule digests: {exc}",
            ) from None
    if effective_rules is not None:
        if (
            not isinstance(effective_rules, Mapping)
            or dict(effective_rules) != dict(pinned_rules)
        ):
            raise LiveQualificationFenceError(
                "live_qualification_sandbox_rule_drift",
                "sandbox rule digests changed; standing grant auto-voided",
            )

    # Durable per-version and UTC-day request usage enforcement.
    if not (_is_strict_int(requested_count) and requested_count >= 1):
        raise LiveQualificationFenceError(
            "live_qualification_caps_exceeded",
            "requested_count must be a positive integer",
        )
    norm_version_key: str | None = None
    if version_key is not None:
        if not isinstance(version_key, str) or not _VERSION_KEY_RE.fullmatch(version_key.strip()):
            raise LiveQualificationFenceError(
                "live_qualification_version_required",
                "canonical version_key is required to enforce per-version standing caps",
            )
        norm_version_key = version_key.strip()
    elif reserve_usage:
        raise LiveQualificationFenceError(
            "live_qualification_version_required",
            "canonical version_key is required to enforce per-version standing caps",
        )
    ledger_target = (
        usage_ledger_path
        if usage_ledger_path is not None
        else _default_usage_ledger_path(norm_vendor)
    )
    version_used, daily_used = _check_and_reserve_standing_usage(
        ledger_path=ledger_target,
        vendor=norm_vendor,
        version_key=norm_version_key,
        utc_day=ref_now.strftime("%Y-%m-%d"),
        max_per_version=per_ver,
        max_per_utc_day=per_day,
        requested_count=requested_count,
        reserve_usage=bool(reserve_usage),
    )

    return QualificationAuthorityDecision(
        allowed=True,
        vendor=norm_vendor,
        host=resolved_host,
        kind=kind,
        mode="live_qualification",
        authority_id=approval_id,
        grant_schema=expected_schema,
        reason="standing_grant_admitted",
        version_key=norm_version_key,
        version_used=version_used,
        daily_used=daily_used,
    )
