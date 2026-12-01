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
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import time
from typing import Callable, Iterator, Mapping, Protocol

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

SCHEMA = "qualification_alarm_state.v1"
ALARM_THRESHOLD_S = 4 * 3600  # 14,400 seconds (4 hours)
DEFAULT_REPOSITORY = "Consiliency/agent-harness"
STATE_FILENAME = "qualification-alarms.json"
LOCK_FILENAME = ".qualification-alarms.lock"
MAX_STATE_BYTES = 1024 * 1024

VENDORS = frozenset({"grok", "codex", "gemini", "claude"})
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

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HOST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_NUMERIC_VERSION = re.compile(
    r"^v?(?P<core>\d+(?:\.\d+)*)(?:-(?P<pre>[A-Za-z0-9.-]+))?(?:\+[A-Za-z0-9.-]+)?$"
)


def _parse_comparable_version(
    version: str,
) -> tuple[tuple[int, ...], int, tuple[tuple[int, int | str], ...]] | None:
    """Parse a comparable dotted release version; return ``None`` when ordering cannot be proven."""
    match = _NUMERIC_VERSION.fullmatch(version.strip())
    if not match:
        return None
    core = tuple(int(part) for part in match.group("core").split("."))
    pre = match.group("pre")
    if pre is None:
        return (core, 1, ())
    pre_parts: list[tuple[int, int | str]] = []
    for token in pre.split("."):
        if token.isdigit():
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


@dataclass(frozen=True)
class AlarmSubject:
    host_identity: str
    vendor: str
    release_version: str
    binary_sha256: str | None = None

    def __post_init__(self) -> None:
        if not _HOST_ID.fullmatch(self.host_identity):
            raise AlarmStateError("invalid host_identity")
        if self.vendor not in VENDORS:
            raise AlarmStateError("invalid vendor")
        if not _VERSION.fullmatch(self.release_version):
            raise AlarmStateError("invalid release_version")
        if self.binary_sha256 is not None and not _HEX64.fullmatch(self.binary_sha256):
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


def _open_private_dir(state_dir: Path, *, create: bool) -> int:
    if _O_DIR is None:
        raise AlarmStateError("POSIX private directory checks are unavailable on this platform")
    path = Path(os.path.abspath(state_dir))
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        dir_fd = os.open(path, _O_DIR)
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
    return {"schema": SCHEMA, "alarms": {}, "pending_closures": []}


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
    if not state_dir.exists():
        return _empty_state()
    dir_fd = _open_private_dir(state_dir, create=False)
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
            raw = os.read(fd, MAX_STATE_BYTES + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    if len(raw) > MAX_STATE_BYTES:
        raise AlarmStateError("alarm state file exceeds size limit")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AlarmStateError("corrupt alarm state JSON") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("alarms"), dict):
        raise AlarmStateError("invalid alarm state schema")
    pending = doc.get("pending_closures")
    if pending is None:
        doc["pending_closures"] = []
    elif not isinstance(pending, list):
        raise AlarmStateError("invalid alarm pending_closures schema")
    return doc


def save_state(state_dir: Path, doc: Mapping[str, object]) -> None:
    """Atomically write durable alarm state (mode 0600, fsynced, O_NOFOLLOW)."""
    if doc.get("schema") != SCHEMA or not isinstance(doc.get("alarms"), dict):
        raise AlarmStateError("invalid alarm state document")
    payload = (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode("utf-8")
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
    ts = time.time() if now is None else float(now)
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
                    float(existing["first_observed_at"]),
                    float(unresolved["first_observed_at"]),
                )
                sources = list(dict.fromkeys([*unresolved.get("sources", []), *sources]))
                existing["notified_causes"] = list(
                    dict.fromkeys([*unresolved.get("notified_causes", []), *existing.get("notified_causes", [])])
                )
                if existing.get("issue_ref") is None and unresolved.get("issue_ref") is not None:
                    existing["issue_ref"] = unresolved.get("issue_ref")
                    existing["last_issue_cause"] = unresolved.get("last_issue_cause")
                    if unresolved.get("status") == "triggered":
                        existing["status"] = "triggered"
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


def _issue_body(entry: Mapping[str, object], *, elapsed_s: int, now: float) -> str:
    digest = entry["binary_sha256"] or "unresolved"
    return "\n".join([
        f"<!-- qualification-alarm:v1 key={entry['alarm_key']} -->",
        "Automated 4-hour unqualified vendor-harness alarm (Owner Decision 4(c)).",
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


def evaluate_alarms(
    state_dir: Path,
    *,
    now: float | None = None,
    threshold_s: float = ALARM_THRESHOLD_S,
    repository: str = DEFAULT_REPOSITORY,
    issue_transport: IssueTransport | None = None,
    notice_sink: NoticeSink | None = None,
) -> dict[str, object]:
    """Evaluate pending observations and emit deduplicated GitHub issues and owner notices past threshold."""
    if threshold_s <= 0:
        raise AlarmStateError("threshold_s must be positive")
    ts = time.time() if now is None else float(now)
    with _state_lock(state_dir):
        doc = load_state(state_dir)
        alarms = doc["alarms"]
        assert isinstance(alarms, dict)

        opened_issues: list[str] = []
        updated_issues: list[str] = []
        closed_issues: list[str] = []
        emitted_notices: list[OwnerNotice] = []
        active_overdue: list[str] = []

        if issue_transport is not None:
            closed_issues.extend(
                _flush_pending_closures(
                    state_dir, doc, repository=repository, issue_transport=issue_transport, ts=ts
                )
            )

        for key in sorted(alarms):
            entry = alarms[key]
            if not isinstance(entry, dict):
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
                    closed_issues.append(str(entry["issue_ref"]))
                continue
            elapsed = ts - float(entry["first_observed_at"])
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
    ts = time.time() if now is None else float(now)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m phase_loop_runtime.qualification_alarm",
        description="Track and evaluate 4-hour unqualified vendor-harness alarms (Owner Decision 4(c)).",
    )
    parser.add_argument("--state-dir", required=True, type=Path)
    sub = parser.add_subparsers(dest="cmd", required=True)

    obs = sub.add_parser("observe", help="Record an unqualified vendor-release observation.")
    obs.add_argument("--host", required=True)
    obs.add_argument("--vendor", required=True, choices=sorted(VENDORS))
    obs.add_argument("--version", required=True)
    obs.add_argument("--binary-sha256", default=None)
    obs.add_argument("--source", required=True, choices=sorted(OBSERVATION_SOURCES))
    obs.add_argument("--cause", required=True, choices=sorted(TYPED_CAUSES))
    obs.add_argument("--now", type=float, default=None)

    chk = sub.add_parser("check", help="Evaluate pending alarms offline (no external issue creation).")
    chk.add_argument("--threshold-s", type=float, default=ALARM_THRESHOLD_S)
    chk.add_argument("--now", type=float, default=None)

    res = sub.add_parser("resolve", help="Mark open alarms for (host, vendor) resolved.")
    res.add_argument("--host", required=True)
    res.add_argument("--vendor", required=True, choices=sorted(VENDORS))
    res.add_argument("--version", required=True)
    res.add_argument("--binary-sha256", required=True)
    res.add_argument("--now", type=float, default=None)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "observe":
            subject = AlarmSubject(
                host_identity=args.host,
                vendor=args.vendor,
                release_version=args.version,
                binary_sha256=args.binary_sha256,
            )
            result = record_observation(
                args.state_dir, subject, source=args.source, cause=args.cause, now=args.now
            )
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.cmd == "check":
            report = evaluate_alarms(args.state_dir, now=args.now, threshold_s=args.threshold_s)
            print(json.dumps(report, sort_keys=True))
            return 1 if report["overdue_keys"] else 0
        resolved = resolve_alarms(
            args.state_dir,
            host_identity=args.host,
            vendor=args.vendor,
            qualified_release_version=args.version,
            qualified_binary_sha256=args.binary_sha256,
            now=args.now,
        )
        print(json.dumps({"resolved_keys": resolved}, sort_keys=True))
        return 0
    except AlarmStateError as exc:
        print(f"qualification_alarm error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
