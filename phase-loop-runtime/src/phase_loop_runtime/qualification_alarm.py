"""Owner Decision 4(c): 4-hour unqualified vendor-harness alarm.

Tracks the first verified observation of every newly released vendor harness build
(from either the release watcher or a Dotfiles selector event) in durable private
state (`0700` directory, `0600` regular files opened with `O_NOFOLLOW`) and emits:

1. One deduplicated GitHub issue in `Consiliency/agent-harness` keyed by
   `(host_identity, vendor, release_version, binary_sha256)`, updating that issue on
   cause changes and auto-closing it when qualified or superseded by a newer qualified
   release; and
2. One deduplicated owner notice keyed by `(alarm_key, cause)` so the owner is alerted
   once per cause transition rather than spammed every tick.

No live network call runs unless an explicit authenticated issue/notice transport is
supplied by the caller.
"""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass
import datetime as dt
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import sys
import time
from typing import Callable, Iterable, Iterator, Mapping, Protocol
import urllib.parse

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

SCHEMA = "qualification_alarm_state.v1"
ALARM_THRESHOLD_S = 4 * 3600  # 14,400 seconds (4 hours)
HEARTBEAT_STALE_THRESHOLD_S = 15 * 60  # 900 seconds (15 minutes)
DEFAULT_REPOSITORY = "Consiliency/agent-harness"
STATE_FILENAME = "qualification-alarms.json"
LOCK_FILENAME = ".qualification-alarms.lock"
NOTICE_SPOOL_FILENAME = "owner-notices.jsonl"
GITHUB_TOKEN_ENV = "PHASE_LOOP_ALARM_GITHUB_TOKEN"
GITHUB_API_HOST = "api.github.com"
MAX_STATE_BYTES = 1024 * 1024
MAX_RETAINED_RESOLVED_ALARMS = 128
MAX_TOKEN_BYTES = 4096
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

VENDORS = frozenset({"grok", "codex", "gemini", "claude"})
_VENDOR_ALIASES: Mapping[str, str] = {"agy": "gemini"}
OBSERVATION_SOURCES = frozenset({"release_watcher", "dotfiles_selector_event"})
TYPED_CAUSES = frozenset({
    "install_or_import_blocked",
    "standing_grant_disabled",
    "daily_cap_deferred",
    "version_budget_exhausted",
    "sign_in_expired",
    "offline_preflight_failed",
    "tool_surface_refused",
    "revocation_freshness_unavailable",
    "worker_unavailable",
})

_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_HOST_ID = re.compile(r"\A[A-Za-z0-9._-]{1,128}\Z", re.ASCII)
_REPO_RE = re.compile(r"\A[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\Z", re.ASCII)
_VERSION = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._+-]{0,63}\Z", re.ASCII)


def normalize_vendor(vendor: str) -> str:
    """Normalize vendor names (mapping ``agy`` -> ``gemini``) and fail closed on unknown vendors."""
    if not isinstance(vendor, str):
        raise AlarmStateError(f"invalid vendor: {vendor!r}")
    raw = vendor.strip().lower()
    mapped = _VENDOR_ALIASES.get(raw, raw)
    if mapped not in VENDORS:
        raise AlarmStateError(f"invalid vendor: {vendor!r}")
    return mapped


_NUMERIC_VERSION = re.compile(
    r"\Av?(?P<core>\d+(?:\.\d+)*)(?:-(?P<pre>[A-Za-z0-9.-]+))?(?:\+[A-Za-z0-9.-]+)?\Z",
    re.ASCII,
)


def _parse_comparable_version(
    version: str,
) -> tuple[tuple[int, ...], int, tuple[tuple[int, int | str], ...]] | None:
    """Parse a comparable dotted release version; return ``None`` when ordering cannot be proven."""
    if not isinstance(version, str):
        return None
    match = _NUMERIC_VERSION.fullmatch(version.strip())
    if not match:
        return None
    core = tuple(int(part) for part in match.group("core").split("."))
    pre = match.group("pre")
    if pre is None:
        return (core, 1, ())
    pre_parts: list[tuple[int, int | str]] = []
    for token in pre.split("."):
        if token.isascii() and token.isdigit():
            pre_parts.append((0, int(token)))
        else:
            pre_parts.append((1, token))
    return (core, 0, tuple(pre_parts))


def _is_strictly_newer_version(candidate: str, existing: str) -> bool:
    """Return True iff ``candidate`` is demonstrably newer than ``existing`` (fail closed)."""
    parsed_candidate = _parse_comparable_version(candidate)
    parsed_existing = _parse_comparable_version(existing)
    if parsed_candidate is None or parsed_existing is None:
        return False
    cand_core, cand_final, cand_pre = parsed_candidate
    exist_core, exist_final, exist_pre = parsed_existing
    width = max(len(cand_core), len(exist_core))
    cand_padded = cand_core + (0,) * (width - len(cand_core))
    exist_padded = exist_core + (0,) * (width - len(exist_core))
    return (cand_padded, cand_final, cand_pre) > (exist_padded, exist_final, exist_pre)

if os.name != "nt":
    _O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    _O_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
else:
    _O_DIR = None
    _O_READ = None


class AlarmStateError(ValueError):
    """Raised when alarm inputs or state files fail closed validation."""


def _require_finite_epoch(value: object, *, name: str = "now") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AlarmStateError(f"invalid {name}: expected finite number")
    result = float(value)
    if not math.isfinite(result):
        raise AlarmStateError(f"invalid {name}: must be finite")
    return result


def _require_positive_finite(value: object, *, name: str) -> float:
    result = _require_finite_epoch(value, name=name)
    if result <= 0:
        raise AlarmStateError(f"{name} must be positive")
    return result


def _read_fd_bounded(fd: int, max_bytes: int, label: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        chunk = os.read(fd, min(65536, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise AlarmStateError(f"{label} exceeds size limit")
    return b"".join(chunks)


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, val in pairs:
        if key in out:
            raise AlarmStateError(f"duplicate JSON key in alarm state: {key!r}")
        out[key] = val
    return out


def _reject_json_constant(token: str) -> object:
    raise AlarmStateError(f"non-finite JSON constant in alarm state: {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise AlarmStateError(f"non-finite JSON float in alarm state: {token!r}")
    return value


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
                raise AlarmStateError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _loads_strict_json(raw: bytes, label: str) -> object:
    try:
        text = raw.decode("utf-8")
        _check_json_depth(text)
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except AlarmStateError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise AlarmStateError(f"corrupt {label} JSON") from exc


@dataclass(frozen=True)
class AlarmSubject:
    host_identity: str
    vendor: str
    release_version: str
    binary_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.host_identity, str) or not _HOST_ID.fullmatch(self.host_identity):
            raise AlarmStateError("invalid host_identity")
        if not isinstance(self.vendor, str) or self.vendor not in VENDORS:
            raise AlarmStateError("invalid vendor")
        if not isinstance(self.release_version, str) or not _VERSION.fullmatch(self.release_version):
            raise AlarmStateError("invalid release_version")
        if self.binary_sha256 is not None and (
            not isinstance(self.binary_sha256, str) or not _HEX64.fullmatch(self.binary_sha256)
        ):
            raise AlarmStateError("invalid binary_sha256")

    def alarm_key(self) -> str:
        payload = json.dumps(
            {
                "host_identity": self.host_identity,
                "vendor": self.vendor,
                "release_version": self.release_version,
                "binary_sha256": self.binary_sha256 or "",
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        return hashlib.sha256(payload).hexdigest()[:16]


@dataclass(frozen=True)
class OwnerNotice:
    alarm_key: str
    host_identity: str
    vendor: str
    release_version: str
    binary_sha256: str | None
    cause: str
    elapsed_s: int
    issue_ref: str | None
    message: str


class IssueTransport(Protocol):
    """Minimal authenticated GitHub issue transport (injectable for offline tests)."""

    def open_issue(self, *, repository: str, title: str, body: str, alarm_key: str) -> str:
        """Open a new issue and return its repository-qualified reference (e.g. Consiliency/agent-harness#9999)."""

    def comment_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
        """Add an update comment to an existing open issue."""

    def close_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
        """Post a resolution comment and close the open issue."""


NoticeSink = Callable[[OwnerNotice], None]


def _iso_utc(epoch_s: float) -> str:
    return dt.datetime.fromtimestamp(epoch_s, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _open_private_dir(state_dir: Path, *, create: bool, allow_missing: bool = False) -> int | None:
    if _O_DIR is None:
        raise AlarmStateError("POSIX private directory checks are unavailable on this platform")
    path = Path(os.path.abspath(state_dir))
    if create:
        _mkdir_private_tree(path)
    try:
        dir_fd = os.open(path, _O_DIR)
    except FileNotFoundError:
        if allow_missing and not create:
            return None
        raise AlarmStateError(f"cannot open private alarm state directory: {path}") from None
    except OSError as exc:
        raise AlarmStateError(f"cannot open private alarm state directory: {path}") from exc
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise AlarmStateError("alarm state directory must be owned by caller with mode 0700")
        return dir_fd
    except BaseException:
        os.close(dir_fd)
        raise


def _empty_state() -> dict[str, object]:
    return {"schema": SCHEMA, "alarms": {}, "pending_closures": [], "watchers": {}}


@contextlib.contextmanager
def _state_lock(state_dir: Path) -> Iterator[None]:
    """Acquire an exclusive flock inside ``state_dir`` to serialize load/mutate/transport/save."""
    if fcntl is None or _O_DIR is None:
        raise AlarmStateError("POSIX advisory file locking is unavailable on this platform")
    dir_fd = _open_private_dir(state_dir, create=True)
    lock_fd: int | None = None
    try:
        try:
            lock_fd = os.open(
                LOCK_FILENAME,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            info = os.fstat(lock_fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise AlarmStateError("alarm lock file fails ownership or mode check")
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
        except AlarmStateError:
            raise
        except OSError as exc:
            raise AlarmStateError("cannot acquire alarm state lock") from exc
        yield
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
        os.close(dir_fd)


def load_state(state_dir: Path) -> dict[str, object]:
    """Read durable alarm state from a private 0700/0600 store, failing closed on corruption or symlinks."""
    dir_fd = _open_private_dir(state_dir, create=False, allow_missing=True)
    if dir_fd is None:
        return _empty_state()
    try:
        try:
            fd = os.open(STATE_FILENAME, _O_READ, dir_fd=dir_fd)
        except FileNotFoundError:
            return _empty_state()
        except OSError as exc:
            raise AlarmStateError("cannot open alarm state file without following links") from exc
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size > MAX_STATE_BYTES
            ):
                raise AlarmStateError("alarm state file fails ownership, mode, or size check")
            raw = _read_fd_bounded(fd, MAX_STATE_BYTES, "alarm state file")
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    doc = _loads_strict_json(raw, "alarm state")
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("alarms"), dict):
        raise AlarmStateError("invalid alarm state schema")
    pending = doc.get("pending_closures")
    if pending is None:
        doc["pending_closures"] = []
    elif not isinstance(pending, list):
        raise AlarmStateError("invalid alarm pending_closures schema")
    watchers = doc.get("watchers")
    if watchers is None:
        doc["watchers"] = {}
    elif not isinstance(watchers, dict):
        raise AlarmStateError("invalid alarm watchers schema")
    return doc


def _prune_completed_resolved_alarms(doc: dict[str, object]) -> None:
    """Keep all active/alarmed entries and pending closures, bounding completed resolved history."""
    alarms = doc.get("alarms")
    if not isinstance(alarms, dict):
        return
    completed: list[tuple[float, str]] = []
    for key, entry in alarms.items():
        if (
            isinstance(entry, dict)
            and entry.get("status") == "resolved"
            and entry.get("pending_issue_closure") is not True
        ):
            resolved_at = entry.get("resolved_at")
            ts_val = (
                float(resolved_at)
                if (
                    not isinstance(resolved_at, bool)
                    and isinstance(resolved_at, (int, float))
                    and math.isfinite(resolved_at)
                )
                else 0.0
            )
            completed.append((ts_val, str(key)))
    if len(completed) <= MAX_RETAINED_RESOLVED_ALARMS:
        return
    completed.sort(key=lambda item: (item[0], item[1]))
    excess = len(completed) - MAX_RETAINED_RESOLVED_ALARMS
    for _ts_val, key in completed[:excess]:
        alarms.pop(key, None)


def save_state(state_dir: Path, doc: Mapping[str, object]) -> None:
    """Atomically write durable alarm state (mode 0600, fsynced, O_NOFOLLOW)."""
    if doc.get("schema") != SCHEMA or not isinstance(doc.get("alarms"), dict):
        raise AlarmStateError("invalid alarm state document")
    if isinstance(doc, dict):
        _prune_completed_resolved_alarms(doc)
    try:
        payload = (json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise AlarmStateError("alarm state is not finite JSON") from exc
    if len(payload) > MAX_STATE_BYTES:
        raise AlarmStateError("alarm state exceeds size limit")
    dir_fd = _open_private_dir(state_dir, create=True)
    tmp_name = f".{STATE_FILENAME}.{secrets.token_hex(12)}.tmp"
    try:
        fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=dir_fd,
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, STATE_FILENAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.fsync(dir_fd)
        except BaseException:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
            raise
    finally:
        os.close(dir_fd)


def record_observation(
    state_dir: Path,
    subject: AlarmSubject,
    *,
    source: str,
    cause: str,
    now: float | None = None,
) -> dict[str, object]:
    """Record or update an unqualified vendor-release observation without resetting ``first_observed_at``."""
    if source not in OBSERVATION_SOURCES:
        raise AlarmStateError(f"invalid observation source: {source!r}")
    if cause not in TYPED_CAUSES:
        raise AlarmStateError(f"invalid typed cause: {cause!r}")
    ts = time.time() if now is None else _require_finite_epoch(now, name="now")
    with _state_lock(state_dir):
        doc = load_state(state_dir)
        alarms = doc["alarms"]
        pending_closures = doc["pending_closures"]
        assert isinstance(alarms, dict) and isinstance(pending_closures, list)
        key = subject.alarm_key()
        existing = alarms.get(key)
        unresolved_key = AlarmSubject(
            subject.host_identity, subject.vendor, subject.release_version, None
        ).alarm_key()

        def _queue_pending_closure(resolved_entry: Mapping[str, object], resolved_key: str) -> None:
            if (
                resolved_entry.get("pending_issue_closure") is True
                and resolved_entry.get("issue_ref") is not None
            ):
                pending_closures.append({
                    "alarm_key": resolved_key,
                    "host_identity": resolved_entry.get("host_identity"),
                    "vendor": resolved_entry.get("vendor"),
                    "release_version": resolved_entry.get("release_version"),
                    "binary_sha256": resolved_entry.get("binary_sha256"),
                    "issue_ref": resolved_entry.get("issue_ref"),
                    "resolution": resolved_entry.get("resolution"),
                    "resolved_by_version": resolved_entry.get("resolved_by_version"),
                    "resolved_by_binary_sha256": resolved_entry.get("resolved_by_binary_sha256"),
                })

        # If a release watcher re-observes a release without a digest after a
        # digest-bearing alarm for the same (host, vendor, release_version) is already
        # active, update that active alarm instead of spawning a duplicate unresolved one.
        if subject.binary_sha256 is None:
            active_digest_entry = next(
                (
                    candidate
                    for candidate in alarms.values()
                    if isinstance(candidate, dict)
                    and candidate.get("status") != "resolved"
                    and candidate.get("host_identity") == subject.host_identity
                    and candidate.get("vendor") == subject.vendor
                    and candidate.get("release_version") == subject.release_version
                    and candidate.get("binary_sha256") is not None
                ),
                None,
            )
            if active_digest_entry is not None:
                active_digest_entry["last_observed_at"] = ts
                if cause != "install_or_import_blocked":
                    active_digest_entry["cause"] = cause
                active_digest_entry["sources"] = list(
                    dict.fromkeys([*active_digest_entry.get("sources", []), source])
                )
                save_state(state_dir, doc)
                return dict(active_digest_entry)

        unresolved = (
            alarms.get(unresolved_key)
            if subject.binary_sha256 is not None and unresolved_key != key
            else None
        )
        unresolved_active = isinstance(unresolved, dict) and unresolved.get("status") != "resolved"

        if isinstance(existing, dict) and existing.get("status") != "resolved":
            existing["last_observed_at"] = ts
            existing["cause"] = cause
            sources = list(dict.fromkeys([*existing.get("sources", []), source]))
            if unresolved_active:
                assert isinstance(unresolved, dict)
                existing["first_observed_at"] = min(
                    _require_finite_epoch(existing.get("first_observed_at"), name="first_observed_at"),
                    _require_finite_epoch(unresolved.get("first_observed_at"), name="first_observed_at"),
                )
                sources = list(dict.fromkeys([*unresolved.get("sources", []), *sources]))
                existing["notified_causes"] = list(
                    dict.fromkeys([*unresolved.get("notified_causes", []), *existing.get("notified_causes", [])])
                )
                if existing.get("issue_ref") is None and unresolved.get("issue_ref") is not None:
                    existing["issue_ref"] = unresolved.get("issue_ref")
                    existing["last_issue_cause"] = unresolved.get("last_issue_cause")
                    if unresolved.get("status") in ("alarmed", "triggered"):
                        existing["status"] = "alarmed"
                elif (
                    unresolved.get("issue_ref") is not None
                    and unresolved.get("issue_ref") != existing.get("issue_ref")
                ):
                    pending_closures.append({
                        "alarm_key": unresolved_key,
                        "host_identity": unresolved.get("host_identity"),
                        "vendor": unresolved.get("vendor"),
                        "release_version": unresolved.get("release_version"),
                        "binary_sha256": unresolved.get("binary_sha256"),
                        "issue_ref": unresolved.get("issue_ref"),
                        "resolution": "superseded",
                        "resolved_by_version": subject.release_version,
                        "resolved_by_binary_sha256": subject.binary_sha256,
                    })
                alarms.pop(unresolved_key, None)
            existing["sources"] = sources
            entry = existing
        elif unresolved_active:
            assert isinstance(unresolved, dict)
            if isinstance(existing, dict):
                _queue_pending_closure(existing, key)
            alarms.pop(unresolved_key, None)
            unresolved["alarm_key"] = key
            unresolved["binary_sha256"] = subject.binary_sha256
            unresolved["last_observed_at"] = ts
            unresolved["cause"] = cause
            unresolved["sources"] = list(dict.fromkeys([*unresolved.get("sources", []), source]))
            alarms[key] = unresolved
            entry = unresolved
        else:
            if isinstance(existing, dict):
                _queue_pending_closure(existing, key)
            entry = {
                "alarm_key": key,
                "host_identity": subject.host_identity,
                "vendor": subject.vendor,
                "release_version": subject.release_version,
                "binary_sha256": subject.binary_sha256,
                "first_observed_at": ts,
                "last_observed_at": ts,
                "sources": [source],
                "cause": cause,
                "status": "pending",
                "issue_ref": None,
                "last_issue_cause": None,
                "notified_causes": [],
                "resolved_at": None,
                "resolution": None,
                "pending_issue_closure": False,
            }
            alarms[key] = entry
        save_state(state_dir, doc)
        return dict(entry)


def _issue_title(entry: Mapping[str, object]) -> str:
    return (
        f"Alarm: {entry['vendor']} {entry['release_version']} unqualified >4h on "
        f"{entry['host_identity']} ({entry['cause']})"
    )


DEFAULT_OWNER_MENTION = "@ViperJuice"


def _issue_body(
    entry: Mapping[str, object],
    *,
    elapsed_s: int,
    now: float,
    owner_mention: str = DEFAULT_OWNER_MENTION,
) -> str:
    digest = entry["binary_sha256"] or "unresolved"
    return "\n".join([
        f"<!-- qualification-alarm:v1 key={entry['alarm_key']} -->",
        f"Automated 4-hour unqualified vendor-harness alarm (Owner Decision 4(c)) — cc {owner_mention}.",
        "",
        f"- **Host**: `{entry['host_identity']}`",
        f"- **Vendor**: `{entry['vendor']}`",
        f"- **Release version**: `{entry['release_version']}`",
        f"- **Binary SHA-256**: `{digest}`",
        f"- **First observed (UTC)**: `{_iso_utc(float(entry['first_observed_at']))}`",
        f"- **Elapsed unqualified**: `{elapsed_s}s` ({elapsed_s / 3600:.2f}h) as of `{_iso_utc(now)}`",
        f"- **Typed cause**: `{entry['cause']}`",
        f"- **Observation sources**: `{', '.join(entry.get('sources', []))}`",
    ])


def _flush_pending_closures(
    state_dir: Path,
    doc: dict[str, object],
    *,
    repository: str,
    issue_transport: IssueTransport,
    ts: float,
    host_identity: str | None = None,
    vendor: str | None = None,
) -> list[str]:
    pending = doc.get("pending_closures")
    if not isinstance(pending, list) or not pending:
        return []
    closed: list[str] = []
    remaining: list[object] = []
    for idx, item in enumerate(pending):
        if not isinstance(item, dict) or item.get("issue_ref") is None:
            continue
        if (host_identity is not None and item.get("host_identity") != host_identity) or (
            vendor is not None and item.get("vendor") != vendor
        ):
            remaining.append(item)
            continue
        issue_ref = str(item["issue_ref"])
        key = str(item.get("alarm_key") or "")
        resolution = str(item.get("resolution") or "resolved")
        resolved_ver = str(item.get("resolved_by_version") or item.get("release_version") or "")
        resolved_sha = str(item.get("resolved_by_binary_sha256") or item.get("binary_sha256") or "")
        issue_transport.close_issue(
            repository=repository,
            issue_ref=issue_ref,
            body=(
                f"<!-- qualification-alarm:v1 key={key} -->\n"
                f"Resolved at `{_iso_utc(ts)}` (`{resolution}`): "
                f"`{item.get('vendor')}` `{resolved_ver}` (`{resolved_sha}`) "
                f"is qualified on `{item.get('host_identity')}`."
            ),
        )
        closed.append(issue_ref)
        # Checkpoint remaining closures immediately after each successful external close.
        doc["pending_closures"] = [*remaining, *pending[idx + 1 :]]
        save_state(state_dir, doc)
    doc["pending_closures"] = remaining
    return closed


def _validate_repository(repository: str) -> str:
    if not isinstance(repository, str) or not _REPO_RE.fullmatch(repository):
        raise AlarmStateError(f"invalid repository: {repository!r}")
    return repository


def _parse_issue_number(repository: str, issue_ref: str) -> int:
    expected_prefix = f"{_validate_repository(repository)}#"
    if not isinstance(issue_ref, str) or not issue_ref.startswith(expected_prefix):
        raise AlarmStateError(f"issue_ref {issue_ref!r} does not match repository {repository!r}")
    num_str = issue_ref[len(expected_prefix) :]
    if not num_str.isascii() or not num_str.isdigit() or int(num_str) <= 0:
        raise AlarmStateError(f"invalid issue number in {issue_ref!r}")
    return int(num_str)


def _validate_github_token(raw_token: object, *, empty_msg: str) -> str:
    if not isinstance(raw_token, str):
        raise AlarmStateError("invalid GitHub token type")
    cleaned = raw_token.strip()
    if not cleaned:
        raise AlarmStateError(empty_msg)
    if len(cleaned.encode("utf-8")) > MAX_TOKEN_BYTES:
        raise AlarmStateError("GitHub token exceeds size limit")
    if any(ord(ch) < 0x20 or ord(ch) >= 0x7F for ch in cleaned):
        raise AlarmStateError("GitHub token contains invalid control or non-ASCII characters")
    return cleaned


def load_github_token(
    *,
    token: str | None = None,
    token_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Load an authenticated GitHub token from an explicit value, private 0600 file, or env var."""
    if token is not None:
        return _validate_github_token(token, empty_msg="empty GitHub token")
    if token_file is not None:
        if _O_READ is None or _O_DIR is None:
            raise AlarmStateError("POSIX private token file checks are unavailable on this platform")
        resolved = Path(os.path.abspath(token_file))
        dir_fd = _open_private_dir(resolved.parent, create=False)
        try:
            try:
                fd = os.open(resolved.name, _O_READ, dir_fd=dir_fd)
            except OSError as exc:
                raise AlarmStateError(f"cannot open GitHub token file: {resolved}") from exc
            try:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o077
                    or info.st_size > MAX_TOKEN_BYTES
                ):
                    raise AlarmStateError("GitHub token file fails ownership, mode 0600, or size check")
                raw = _read_fd_bounded(fd, MAX_TOKEN_BYTES, "GitHub token file")
            finally:
                os.close(fd)
        finally:
            os.close(dir_fd)
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AlarmStateError("GitHub token file is not valid UTF-8") from exc
        return _validate_github_token(decoded, empty_msg="GitHub token file is empty")
    environ = os.environ if env is None else env
    raw_env = environ.get(GITHUB_TOKEN_ENV, "")
    return _validate_github_token(
        raw_env,
        empty_msg=f"missing GitHub token (supply --github-token-file or {GITHUB_TOKEN_ENV})",
    )


class GitHubIssueTransport:
    """Concrete GitHub REST API ``IssueTransport`` (pinned ``api.github.com``, TLS verified).

    Idempotently scans open issues for ``<!-- qualification-alarm:v1 key=<alarm_key> -->``
    before opening a new issue so state loss or partial outages never create duplicate issues.
    """

    def __init__(
        self,
        *,
        token: str | None = None,
        token_file: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 15.0,
        max_lookup_pages: int = 10,
        request_fn: Callable[[str, str, dict[str, object] | None], tuple[int, object]] | None = None,
    ) -> None:
        self._token = load_github_token(token=token, token_file=token_file, env=env)
        self._timeout_s = _require_positive_finite(timeout_s, name="timeout_s")
        if type(max_lookup_pages) is not int or max_lookup_pages < 1:
            raise AlarmStateError("max_lookup_pages must be a positive integer")
        self._max_lookup_pages = max_lookup_pages
        self._request_fn = request_fn

    def _request(
        self, method: str, path: str, payload: dict[str, object] | None = None
    ) -> tuple[int, object]:
        if self._request_fn is not None:
            return self._request_fn(method, path, payload)
        body_bytes = json.dumps(payload, sort_keys=True, allow_nan=False).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "consiliency-qualification-alarm/1",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPSConnection(
            GITHUB_API_HOST,
            443,
            timeout=self._timeout_s,
            context=ssl.create_default_context(),
        )
        try:
            conn.request(method, path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            status = int(resp.status)
        except (OSError, http.client.HTTPException) as exc:
            raise AlarmStateError(f"GitHub API request failed ({method} {path}): {exc}") from exc
        finally:
            conn.close()
        if len(raw) > MAX_RESPONSE_BYTES:
            raise AlarmStateError(f"GitHub API response exceeds size limit (HTTP {status})")
        parsed: object = None
        if raw:
            try:
                parsed = _loads_strict_json(raw, f"GitHub API (HTTP {status})")
            except AlarmStateError as exc:
                raise AlarmStateError(f"GitHub API returned non-JSON response (HTTP {status})") from exc
        return status, parsed

    def _find_open_issue(self, repository: str, alarm_key: str) -> str | None:
        marker = f"<!-- qualification-alarm:v1 key={alarm_key} -->"
        owner_repo = urllib.parse.quote(repository, safe="/")
        for page in range(1, self._max_lookup_pages + 1):
            status, data = self._request(
                "GET",
                f"/repos/{owner_repo}/issues?state=open&per_page=100&page={page}",
                None,
            )
            if status != 200 or not isinstance(data, list):
                raise AlarmStateError(f"GitHub issue lookup failed for {repository} (HTTP {status})")
            for item in data:
                if not isinstance(item, dict) or "pull_request" in item:
                    continue
                if marker in str(item.get("body") or ""):
                    num = item.get("number")
                    if type(num) is int and num > 0:
                        return f"{repository}#{num}"
            if len(data) < 100:
                return None
        raise AlarmStateError(
            f"GitHub issue lookup exceeded page budget ({self._max_lookup_pages} pages) "
            f"for {repository}; refusing to create potentially duplicate alarm issue"
        )

    def open_issue(self, *, repository: str, title: str, body: str, alarm_key: str) -> str:
        repo = _validate_repository(repository)
        existing = self._find_open_issue(repo, alarm_key)
        if existing is not None:
            return existing
        owner_repo = urllib.parse.quote(repo, safe="/")
        status, data = self._request(
            "POST",
            f"/repos/{owner_repo}/issues",
            {"title": title, "body": body},
        )
        if status != 201 or not isinstance(data, dict) or type(data.get("number")) is not int:
            raise AlarmStateError(f"GitHub issue creation failed for {repo} (HTTP {status})")
        return f"{repo}#{data['number']}"

    def comment_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
        repo = _validate_repository(repository)
        number = _parse_issue_number(repo, issue_ref)
        owner_repo = urllib.parse.quote(repo, safe="/")
        status, _ = self._request(
            "POST",
            f"/repos/{owner_repo}/issues/{number}/comments",
            {"body": body},
        )
        if status not in (200, 201):
            raise AlarmStateError(f"GitHub issue comment failed for {issue_ref} (HTTP {status})")

    def close_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
        repo = _validate_repository(repository)
        number = _parse_issue_number(repo, issue_ref)
        self.comment_issue(repository=repo, issue_ref=issue_ref, body=body)
        owner_repo = urllib.parse.quote(repo, safe="/")
        status, _ = self._request(
            "PATCH",
            f"/repos/{owner_repo}/issues/{number}",
            {"state": "closed"},
        )
        if status != 200:
            raise AlarmStateError(f"GitHub issue close failed for {issue_ref} (HTTP {status})")


class FileOwnerNoticeSink:
    """Durable private ``0700``/``0600`` JSONL owner-notice spool implementing ``NoticeSink``.

    NOTE: Writing a local JSONL file does NOT independently notify or page the owner.
    In the current implementation, only ``GitHubIssueTransport`` (creating/updating an
    issue in ``Consiliency/agent-harness`` mentioning ``DEFAULT_OWNER_MENTION``) reaches
    the owner directly via GitHub notifications/email. ``FileOwnerNoticeSink`` provides a
    durable local audit trail and handoff queue for an external host/T3 delivery bridge
    (or optional ``on_notice`` callback).
    """

    def __init__(
        self,
        spool_path: Path,
        *,
        on_notice: NoticeSink | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.spool_path = Path(os.path.abspath(spool_path))
        self._on_notice = on_notice
        self._now = now_fn or time.time

    def __call__(self, notice: OwnerNotice) -> None:
        if _O_DIR is None:
            raise AlarmStateError("POSIX private notice spool is unavailable on this platform")
        recorded_epoch = _require_finite_epoch(self._now(), name="now")
        dir_fd = _open_private_dir(self.spool_path.parent, create=True)
        record = {
            "recorded_at": _iso_utc(recorded_epoch),
            "alarm_key": notice.alarm_key,
            "host_identity": notice.host_identity,
            "vendor": notice.vendor,
            "release_version": notice.release_version,
            "binary_sha256": notice.binary_sha256,
            "cause": notice.cause,
            "elapsed_s": notice.elapsed_s,
            "issue_ref": notice.issue_ref,
            "message": notice.message,
        }
        line = (json.dumps(record, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        try:
            fd = os.open(
                self.spool_path.name,
                os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            try:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o077
                ):
                    raise AlarmStateError("owner notice spool file fails ownership or mode 0600 check")
                os.fchmod(fd, 0o600)
                view = memoryview(line)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise AlarmStateError("short write to owner notice spool")
                    written += n
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(dir_fd)
        except AlarmStateError:
            raise
        except OSError as exc:
            raise AlarmStateError(f"cannot append owner notice spool: {self.spool_path}") from exc
        finally:
            os.close(dir_fd)
        if self._on_notice is not None:
            self._on_notice(notice)


def _watcher_issue_title(host_identity: str) -> str:
    return f"[4(c) Watcher Alarm] release watcher heartbeat stale on {host_identity}"


def _watcher_issue_body(
    host_identity: str,
    entry: Mapping[str, object],
    *,
    elapsed_s: int,
    now: float,
    owner_mention: str = DEFAULT_OWNER_MENTION,
) -> str:
    key = f"watcher-{host_identity}"
    last_hb = entry.get("last_heartbeat_at")
    last_hb_text = _iso_utc(float(last_hb)) if last_hb is not None else "never"
    return (
        f"<!-- qualification-alarm:v1 key={key} -->\n"
        f"Release watcher heartbeat on `{host_identity}` has been stale/missing for "
        f"`{elapsed_s}s` (`{elapsed_s / 60:.1f}m`) as of `{_iso_utc(now)}` — cc {owner_mention}.\n\n"
        f"- **Host**: `{host_identity}`\n"
        f"- **Last watcher heartbeat**: `{last_hb_text}`\n"
        f"- **Cause**: `worker_unavailable`\n\n"
        f"A stopped or stalled release watcher cannot observe new vendor CLI releases and "
        f"would otherwise silently suppress 4-hour unqualified-version alarms. This issue "
        f"auto-closes when a fresh watcher heartbeat is recorded on `{host_identity}`.\n"
    )


def record_watcher_heartbeat(
    state_dir: Path,
    *,
    host_identity: str,
    now: float | None = None,
    repository: str = DEFAULT_REPOSITORY,
    issue_transport: IssueTransport | None = None,
) -> dict[str, object]:
    """Durably record a release-watcher liveness heartbeat; auto-close any open stale-watcher issue."""
    if not isinstance(host_identity, str) or not _HOST_ID.fullmatch(host_identity):
        raise AlarmStateError("invalid host_identity")
    ts = time.time() if now is None else _require_finite_epoch(now, name="now")
    with _state_lock(state_dir):
        doc = load_state(state_dir)
        watchers = doc["watchers"]
        assert isinstance(watchers, dict)
        existing = watchers.get(host_identity)
        if isinstance(existing, dict) and existing.get("issue_ref") is not None:
            pending = doc.setdefault("pending_closures", [])
            assert isinstance(pending, list)
            pending.append(
                {
                    "alarm_key": f"watcher-{host_identity}",
                    "issue_ref": existing["issue_ref"],
                    "host_identity": host_identity,
                    "vendor": "all",
                    "release_version": "watcher-heartbeat",
                    "binary_sha256": None,
                    "resolution": "watcher_heartbeat_restored",
                    "resolved_by_version": "watcher-heartbeat",
                    "resolved_by_binary_sha256": "live",
                }
            )
        watchers[host_identity] = {
            "host_identity": host_identity,
            "last_heartbeat_at": ts,
            "first_missing_at": None,
            "issue_ref": None,
            "notified_stale": False,
        }
        save_state(state_dir, doc)
        closed_issues: list[str] = []
        if issue_transport is not None:
            closed_issues = _flush_pending_closures(
                state_dir,
                doc,
                repository=repository,
                issue_transport=issue_transport,
                ts=ts,
                host_identity=host_identity,
                vendor="all",
            )
        return {
            "host_identity": host_identity,
            "last_heartbeat_at": ts,
            "closed_issues": closed_issues,
        }


def evaluate_alarms(
    state_dir: Path,
    *,
    now: float | None = None,
    threshold_s: float = ALARM_THRESHOLD_S,
    heartbeat_stale_s: float = HEARTBEAT_STALE_THRESHOLD_S,
    expected_watcher_hosts: Iterable[str] = (),
    repository: str = DEFAULT_REPOSITORY,
    issue_transport: IssueTransport | None = None,
    notice_sink: NoticeSink | None = None,
) -> dict[str, object]:
    """Evaluate pending observations & watcher heartbeats; emit deduplicated GitHub issues and owner notices."""
    threshold_s = _require_positive_finite(threshold_s, name="threshold_s")
    heartbeat_stale_s = _require_positive_finite(heartbeat_stale_s, name="heartbeat_stale_s")
    expected_hosts: list[str] = []
    for h in expected_watcher_hosts:
        if not isinstance(h, str) or not _HOST_ID.fullmatch(h):
            raise AlarmStateError(f"invalid expected watcher host_identity: {h!r}")
        if h not in expected_hosts:
            expected_hosts.append(h)
    ts = time.time() if now is None else _require_finite_epoch(now, name="now")
    with _state_lock(state_dir):
        doc = load_state(state_dir)
        alarms = doc["alarms"]
        watchers = doc["watchers"]
        assert isinstance(alarms, dict)
        assert isinstance(watchers, dict)

        opened_issues: list[str] = []
        updated_issues: list[str] = []
        closed_issues: list[str] = []
        emitted_notices: list[OwnerNotice] = []
        active_overdue: list[str] = []
        stale_watcher_keys: list[str] = []

        if issue_transport is not None:
            closed_issues.extend(
                _flush_pending_closures(
                    state_dir, doc, repository=repository, issue_transport=issue_transport, ts=ts
                )
            )

        # Register any expected watcher host that has never emitted a heartbeat yet so
        # a watcher that never started still starts its staleness clock durably.
        watchers_changed = False
        for host in expected_hosts:
            if host not in watchers:
                watchers[host] = {
                    "host_identity": host,
                    "last_heartbeat_at": None,
                    "first_missing_at": ts,
                    "issue_ref": None,
                    "notified_stale": False,
                }
                watchers_changed = True
        if watchers_changed:
            save_state(state_dir, doc)

        for host in sorted(watchers):
            w = watchers[host]
            if not isinstance(w, dict):
                continue
            ref_ts_raw = w.get("last_heartbeat_at")
            if ref_ts_raw is None:
                ref_ts_raw = w.get("first_missing_at")
                if ref_ts_raw is None:
                    w["first_missing_at"] = ts
                    save_state(state_dir, doc)
                    ref_ts_raw = ts
            elapsed = ts - _require_finite_epoch(ref_ts_raw, name="watcher_timestamp")
            if elapsed < heartbeat_stale_s:
                continue
            elapsed_s = int(elapsed)
            wkey = f"watcher-{host}"
            stale_watcher_keys.append(wkey)
            w_issue_ref = w.get("issue_ref")
            if issue_transport is not None and w_issue_ref is None:
                w_issue_ref = issue_transport.open_issue(
                    repository=repository,
                    title=_watcher_issue_title(host),
                    body=_watcher_issue_body(host, w, elapsed_s=elapsed_s, now=ts),
                    alarm_key=wkey,
                )
                w["issue_ref"] = w_issue_ref
                opened_issues.append(w_issue_ref)
                save_state(state_dir, doc)
            if w.get("notified_stale") is not True:
                notice = OwnerNotice(
                    alarm_key=wkey,
                    host_identity=host,
                    vendor="all",
                    release_version="watcher-heartbeat",
                    binary_sha256=None,
                    cause="worker_unavailable",
                    elapsed_s=elapsed_s,
                    issue_ref=str(w_issue_ref) if w_issue_ref is not None else None,
                    message=(
                        f"[Watcher Alarm] release watcher heartbeat stale on {host} "
                        f"for {elapsed_s / 60:.1f}m (cause=worker_unavailable"
                        + (f", issue={w_issue_ref}" if w_issue_ref else "")
                        + ")."
                    ),
                )
                if notice_sink is not None:
                    notice_sink(notice)
                    w["notified_stale"] = True
                    save_state(state_dir, doc)
                emitted_notices.append(notice)

        # Pass 1: Flush all pending issue closures from resolved alarms BEFORE opening or
        # looking up any active alarms (so a re-observed release cannot reuse an old issue
        # that is about to be closed in the same tick).
        if issue_transport is not None:
            for key in sorted(alarms):
                entry = alarms.get(key)
                if not isinstance(entry, dict):
                    continue
                if (
                    entry.get("status") == "resolved"
                    and entry.get("pending_issue_closure") is True
                    and entry.get("issue_ref") is not None
                ):
                    _close_issue_for_entry(
                        state_dir,
                        doc,
                        key,
                        entry,
                        repository=repository,
                        issue_transport=issue_transport,
                        ts=ts,
                    )
                    closed_issues.append(str(entry["issue_ref"]))

        # Pass 2: Evaluate active overdue alarms.
        for key in sorted(alarms):
            entry = alarms.get(key)
            if not isinstance(entry, dict) or entry.get("status") == "resolved":
                continue
            elapsed = ts - _require_finite_epoch(entry.get("first_observed_at"), name="first_observed_at")
            if elapsed < threshold_s:
                continue
            elapsed_s = int(elapsed)
            active_overdue.append(key)
            cause = str(entry["cause"])
            if cause not in TYPED_CAUSES:
                raise AlarmStateError(f"invalid persisted cause for {key}: {cause!r}")

            issue_ref = entry.get("issue_ref")
            if issue_transport is not None:
                if issue_ref is None:
                    issue_ref = issue_transport.open_issue(
                        repository=repository,
                        title=_issue_title(entry),
                        body=_issue_body(entry, elapsed_s=elapsed_s, now=ts),
                        alarm_key=key,
                    )
                    entry["issue_ref"] = issue_ref
                    entry["last_issue_cause"] = cause
                    entry["status"] = "alarmed"
                    opened_issues.append(issue_ref)
                    # Checkpoint immediately so a subsequent notice_sink failure cannot drop issue_ref.
                    save_state(state_dir, doc)
                elif entry.get("last_issue_cause") != cause:
                    issue_transport.comment_issue(
                        repository=repository,
                        issue_ref=str(issue_ref),
                        body=(
                            f"<!-- qualification-alarm:v1 key={key} -->\n"
                            f"Cause updated at `{_iso_utc(ts)}` (`elapsed={elapsed_s}s`): "
                            f"`{entry.get('last_issue_cause')}` -> `{cause}`."
                        ),
                    )
                    entry["last_issue_cause"] = cause
                    updated_issues.append(str(issue_ref))
                    save_state(state_dir, doc)
            elif entry.get("status") != "alarmed":
                entry["status"] = "alarmed"
                save_state(state_dir, doc)

            notified = list(entry.get("notified_causes", []))
            if cause not in notified:
                notice = OwnerNotice(
                    alarm_key=key,
                    host_identity=str(entry["host_identity"]),
                    vendor=str(entry["vendor"]),
                    release_version=str(entry["release_version"]),
                    binary_sha256=entry.get("binary_sha256"),
                    cause=cause,
                    elapsed_s=elapsed_s,
                    issue_ref=str(issue_ref) if issue_ref is not None else None,
                    message=(
                        f"[4h Alarm] {entry['vendor']} {entry['release_version']} on {entry['host_identity']} "
                        f"unqualified for {elapsed_s / 3600:.2f}h (cause={cause}"
                        + (f", issue={issue_ref}" if issue_ref else "")
                        + ")."
                    ),
                )
                if notice_sink is not None:
                    notice_sink(notice)
                    notified.append(cause)
                    entry["notified_causes"] = notified
                    save_state(state_dir, doc)
                emitted_notices.append(notice)

        return {
            "schema": SCHEMA,
            "evaluated_at": _iso_utc(ts),
            "overdue_keys": active_overdue,
            "stale_watcher_keys": stale_watcher_keys,
            "opened_issues": opened_issues,
            "updated_issues": updated_issues,
            "closed_issues": closed_issues,
            "emitted_notices": [
                {
                    "alarm_key": n.alarm_key,
                    "vendor": n.vendor,
                    "release_version": n.release_version,
                    "cause": n.cause,
                    "elapsed_s": n.elapsed_s,
                    "issue_ref": n.issue_ref,
                    "message": n.message,
                }
                for n in emitted_notices
            ],
        }


def _close_issue_for_entry(
    state_dir: Path,
    doc: Mapping[str, object],
    key: str,
    entry: dict[str, object],
    *,
    repository: str,
    issue_transport: IssueTransport,
    ts: float,
) -> None:
    issue_ref = entry.get("issue_ref")
    if issue_ref is None:
        entry["pending_issue_closure"] = False
        save_state(state_dir, doc)
        return
    resolution = str(entry.get("resolution") or "resolved")
    resolved_ver = str(entry.get("resolved_by_version") or entry.get("release_version") or "")
    resolved_sha = str(entry.get("resolved_by_binary_sha256") or entry.get("binary_sha256") or "")
    issue_transport.close_issue(
        repository=repository,
        issue_ref=str(issue_ref),
        body=(
            f"<!-- qualification-alarm:v1 key={key} -->\n"
            f"Resolved at `{_iso_utc(ts)}` (`{resolution}`): "
            f"`{entry.get('vendor')}` `{resolved_ver}` (`{resolved_sha}`) "
            f"is qualified on `{entry.get('host_identity')}`."
        ),
    )
    entry["pending_issue_closure"] = False
    save_state(state_dir, doc)


def resolve_alarms(
    state_dir: Path,
    *,
    host_identity: str,
    vendor: str,
    qualified_release_version: str,
    qualified_binary_sha256: str,
    now: float | None = None,
    repository: str = DEFAULT_REPOSITORY,
    issue_transport: IssueTransport | None = None,
) -> list[str]:
    """Resolve matching or demonstrably older superseded alarms for ``(host_identity, vendor)``."""
    # Validate inputs via AlarmSubject.
    subject = AlarmSubject(
        host_identity=host_identity,
        vendor=vendor,
        release_version=qualified_release_version,
        binary_sha256=qualified_binary_sha256,
    )
    ts = time.time() if now is None else _require_finite_epoch(now, name="now")
    with _state_lock(state_dir):
        doc = load_state(state_dir)
        alarms = doc["alarms"]
        assert isinstance(alarms, dict)

        if issue_transport is not None:
            _flush_pending_closures(
                state_dir,
                doc,
                repository=repository,
                issue_transport=issue_transport,
                ts=ts,
                host_identity=subject.host_identity,
                vendor=subject.vendor,
            )

        resolved_keys: list[str] = []
        for key, entry in sorted(alarms.items()):
            if not isinstance(entry, dict):
                continue
            if entry.get("host_identity") != subject.host_identity or entry.get("vendor") != subject.vendor:
                continue
            if entry.get("status") == "resolved":
                if (
                    issue_transport is not None
                    and entry.get("pending_issue_closure") is True
                    and entry.get("issue_ref") is not None
                ):
                    _close_issue_for_entry(
                        state_dir,
                        doc,
                        key,
                        entry,
                        repository=repository,
                        issue_transport=issue_transport,
                        ts=ts,
                    )
                continue

            entry_version = str(entry.get("release_version") or "")
            exact_match = (
                entry_version == subject.release_version
                and entry.get("binary_sha256") in (None, subject.binary_sha256)
            )
            if exact_match:
                resolution = "qualified"
            elif entry_version != subject.release_version and _is_strictly_newer_version(
                subject.release_version, entry_version
            ):
                resolution = f"superseded_by:{subject.release_version}"
            else:
                # Never let an older release or a different digest of the same version clear an open alarm.
                continue

            entry["status"] = "resolved"
            entry["resolved_at"] = ts
            entry["resolution"] = resolution
            entry["resolved_by_version"] = subject.release_version
            entry["resolved_by_binary_sha256"] = subject.binary_sha256
            issue_ref = entry.get("issue_ref")
            if issue_ref is not None:
                entry["pending_issue_closure"] = True
                save_state(state_dir, doc)
                if issue_transport is not None:
                    _close_issue_for_entry(
                        state_dir,
                        doc,
                        key,
                        entry,
                        repository=repository,
                        issue_transport=issue_transport,
                        ts=ts,
                    )
            else:
                entry["pending_issue_closure"] = False
                save_state(state_dir, doc)
            resolved_keys.append(key)

        return resolved_keys


def run_scheduled_tick(
    state_dir: Path,
    *,
    repository: str = DEFAULT_REPOSITORY,
    issue_transport: IssueTransport | None = None,
    notice_sink: NoticeSink | None = None,
    threshold_s: float = ALARM_THRESHOLD_S,
    heartbeat_stale_s: float = HEARTBEAT_STALE_THRESHOLD_S,
    expected_watcher_hosts: Iterable[str] = (),
    now: float | None = None,
) -> dict[str, object]:
    """Single scheduled-caller tick: flush pending closures, check watcher heartbeats, and evaluate 4h alarms."""
    return evaluate_alarms(
        state_dir,
        now=now,
        threshold_s=threshold_s,
        heartbeat_stale_s=heartbeat_stale_s,
        expected_watcher_hosts=expected_watcher_hosts,
        repository=repository,
        issue_transport=issue_transport,
        notice_sink=notice_sink,
    )


def _add_live_transport_args(parser: argparse.ArgumentParser, *, include_notice_spool: bool) -> None:
    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable live GitHubIssueTransport and FileOwnerNoticeSink delivery (off by default).",
    )
    parser.add_argument("--repo", default=DEFAULT_REPOSITORY)
    parser.add_argument("--github-token-file", type=Path, default=None)
    if include_notice_spool:
        parser.add_argument(
            "--notice-spool",
            type=Path,
            default=None,
            help=f"Private 0600 JSONL notice spool path (default: <state-dir>/{NOTICE_SPOOL_FILENAME}).",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m phase_loop_runtime.qualification_alarm",
        description="Track and evaluate 4-hour unqualified vendor-harness alarms (Owner Decision 4(c)).",
    )
    parser.add_argument("--state-dir", required=True, type=Path)
    sub = parser.add_subparsers(dest="cmd", required=True)

    obs = sub.add_parser("observe", help="Record an unqualified vendor-release observation.")
    obs.add_argument("--host", required=True)
    obs.add_argument("--vendor", required=True, choices=sorted(VENDORS | set(_VENDOR_ALIASES)))
    obs.add_argument("--version", required=True)
    obs.add_argument("--binary-sha256", default=None)
    obs.add_argument("--source", required=True, choices=sorted(OBSERVATION_SOURCES))
    obs.add_argument("--cause", required=True, choices=sorted(TYPED_CAUSES))
    obs.add_argument("--now", type=float, default=None)

    hb = sub.add_parser("heartbeat", help="Record a release-watcher liveness heartbeat.")
    hb.add_argument("--host", required=True)
    hb.add_argument("--now", type=float, default=None)
    _add_live_transport_args(hb, include_notice_spool=False)

    for cmd_name, cmd_help in (
        ("check", "Evaluate pending alarms and watcher heartbeats (offline unless --live)."),
        ("run-tick", "Scheduled caller entrypoint: check watcher heartbeats and overdue 4h alarms."),
    ):
        chk = sub.add_parser(cmd_name, help=cmd_help)
        chk.add_argument("--threshold-s", type=float, default=ALARM_THRESHOLD_S)
        chk.add_argument("--heartbeat-stale-s", type=float, default=HEARTBEAT_STALE_THRESHOLD_S)
        chk.add_argument(
            "--expected-watcher-host",
            action="append",
            default=[],
            dest="expected_watcher_hosts",
            help="Host identity expected to emit periodic watcher heartbeats (repeatable).",
        )
        chk.add_argument("--now", type=float, default=None)
        _add_live_transport_args(chk, include_notice_spool=True)

    res = sub.add_parser("resolve", help="Mark open alarms for (host, vendor) resolved.")
    res.add_argument("--host", required=True)
    res.add_argument("--vendor", required=True, choices=sorted(VENDORS | set(_VENDOR_ALIASES)))
    res.add_argument("--version", required=True)
    res.add_argument("--binary-sha256", required=True)
    res.add_argument("--now", type=float, default=None)
    _add_live_transport_args(res, include_notice_spool=False)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "observe":
            subject = AlarmSubject(
                host_identity=args.host,
                vendor=normalize_vendor(args.vendor),
                release_version=args.version,
                binary_sha256=args.binary_sha256,
            )
            result = record_observation(
                args.state_dir, subject, source=args.source, cause=args.cause, now=args.now
            )
            print(json.dumps(result, sort_keys=True, allow_nan=False))
            return 0
        if args.cmd == "heartbeat":
            transport = (
                GitHubIssueTransport(token_file=args.github_token_file) if args.live else None
            )
            result = record_watcher_heartbeat(
                args.state_dir,
                host_identity=args.host,
                now=args.now,
                repository=args.repo,
                issue_transport=transport,
            )
            print(json.dumps(result, sort_keys=True, allow_nan=False))
            return 0
        if args.cmd in ("check", "run-tick"):
            transport = (
                GitHubIssueTransport(token_file=args.github_token_file) if args.live else None
            )
            sink = (
                FileOwnerNoticeSink(args.notice_spool or (args.state_dir / NOTICE_SPOOL_FILENAME))
                if args.live
                else None
            )
            report = run_scheduled_tick(
                args.state_dir,
                repository=args.repo,
                issue_transport=transport,
                notice_sink=sink,
                threshold_s=args.threshold_s,
                heartbeat_stale_s=args.heartbeat_stale_s,
                expected_watcher_hosts=args.expected_watcher_hosts,
                now=args.now,
            )
            print(json.dumps(report, sort_keys=True, allow_nan=False))
            return 1 if (report["overdue_keys"] or report["stale_watcher_keys"]) else 0
        transport = GitHubIssueTransport(token_file=args.github_token_file) if args.live else None
        resolved = resolve_alarms(
            args.state_dir,
            host_identity=args.host,
            vendor=normalize_vendor(args.vendor),
            qualified_release_version=args.version,
            qualified_binary_sha256=args.binary_sha256,
            now=args.now,
            repository=args.repo,
            issue_transport=transport,
        )
        print(json.dumps({"resolved_keys": resolved}, sort_keys=True, allow_nan=False))
        return 0
    except AlarmStateError as exc:
        print(f"qualification_alarm error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
