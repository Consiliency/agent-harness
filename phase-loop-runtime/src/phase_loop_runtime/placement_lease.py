"""The lease journal and the reaper for non-local placement (agent-harness#896, C6).

Every rung of a placement walk that is asked gets a lease: an id allocated here, written to
one file under ``<state home>/phase-loop/placement-leases/`` and fsynced with its directory
BEFORE the first call with a remote effect, then held under ``flock`` by the owning process
until the rung is left or the leg ends. A backend tags whatever it creates or reserves for a
request with the owner id and the lease id, so a sandbox whose owner died is found by its
lease, never by a pid, an age or whether a reference was recorded.

* A lease whose lock is HELD is live. No reaper touches it, this process's own included.
* A lease whose lock is FREE is the reaper's: its owner died, or gave it up at once
  (:meth:`Lease.abandon`) because a release could not be confirmed.
* The reaper clears an entry only when a kill by that lease id was acknowledged
  and the backend lists nothing for it. The owning placement walk can also clear
  entries for rungs left before remote effects or after confirmed release.

An entry records the lease id, the backend name, the sanitized root, the ``sandbox_ref``
once known, ``created_at``, ``confirmed_killed_at`` and whether it was abandoned. It never
records request or result bytes.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import errno
import json
import logging
import math
import os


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
from pathlib import Path
import re
import secrets
import threading
import time
from uuid import UUID
import warnings
from typing import Callable

from . import sandbox_placement, sandbox_policy, seat_jail

__all__ = ["Lease", "open_lease", "owner_id", "reap"]

log = logging.getLogger(__name__)

_LEASE_DIRNAME = "placement-leases"
_OWNER_FILENAME = "placement-owner-id"
_ID = re.compile(r"[0-9a-f]{32}")
_ENTRY = re.compile(r"([0-9a-f]{32})\.json")
# An entry is written and locked under this name and only then renamed into place, so a
# name matching `_ENTRY` is always a complete entry whose lock its owner already held.
_PENDING = re.compile(r"\.([0-9a-f]{32})\.pending")
_ENTRY_MAX = 65536
#: The owner id is created once and never changes, so it is read once per state home.
_OWNER: dict[Path, str] = {}


def _fsync(fd: int) -> None:
    """A seam: the tests order the journal's syncs against the backend's calls."""
    os.fsync(fd)


def _state_dir(inventory: Path | None = None) -> Path:
    """The legacy per-user journal, or a placement client's own inventory directory."""
    return Path(inventory) if inventory is not None else seat_jail.state_home() / "phase-loop"


def _lease_dir(inventory: Path | None = None) -> Path:
    return _state_dir(inventory) / _LEASE_DIRNAME


def _private_dir(path: Path, *, create: bool = True) -> int | None:
    """Open the lease directory (0700, created if absent when ``create`` is true)
    and return its descriptor. A link, or a directory that is not this user's, is
    refused. When ``create`` is false and ``path`` does not exist, returns ``None``."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if not create:
            return None
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid():
            raise PermissionError(errno.EPERM, "the placement lease directory is not this user's")
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_owner(path: Path) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid():
            raise PermissionError(errno.EPERM, "the placement owner id is not this user's")
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
        text = os.read(fd, 64).decode("ascii", "replace").strip()
    finally:
        os.close(fd)
    if not _ID.fullmatch(text):
        raise ValueError("the placement owner id file is malformed")
    return text


def owner_id(inventory: Path | None = None) -> str:
    """This user's placement owner id: random, created once, kept 0600 under the state home.

    A backend tags what it creates with it and lists by it. It names no user and no host,
    and it lives beside the lease journal, so an id and its leases are always found
    together. A placement client's ``inventory`` has its own owner id, so one client's
    listing never names the other's leases."""
    path = _state_dir(inventory) / _OWNER_FILENAME
    cached = _OWNER.get(path)
    if cached is not None:
        return cached
    found = _read_owner(path)
    if found is not None:
        _OWNER[path] = found
        return found
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f".{_OWNER_FILENAME}.{secrets.token_hex(8)}")
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, (secrets.token_hex(16) + "\n").encode("ascii"))
        _fsync(fd)
    finally:
        os.close(fd)
    try:
        # Create-if-absent: of two first users, one id wins and both read it.
        os.link(pending, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(pending)
    found = _read_owner(path)
    if found is None:
        raise FileNotFoundError(errno.ENOENT, "the placement owner id could not be created")
    _OWNER[path] = found
    return found


def _sanitized(root: object) -> str:
    """A root as the journal records it: rebuilt from parsed parts, so userinfo, a query
    and a fragment never reach the file."""
    if isinstance(root, (str, os.PathLike)):
        root = sandbox_policy.parse_location(root)
    return sandbox_placement._root_text(root)


def _write_entry(fd: int, entry: dict[str, object]) -> None:
    # One line, written in one call from offset 0: a reader takes the first line only, so a
    # crash between the write and the truncate still leaves a complete entry.
    data = (json.dumps(entry, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    if os.pwrite(fd, data, 0) != len(data):
        raise OSError(errno.EIO, "short placement journal write")
    os.ftruncate(fd, len(data))
    _fsync(fd)


def _read_entry(fd: int) -> dict[str, object] | None:
    try:
        entry = _loads_strict(os.pread(fd, _ENTRY_MAX, 0).split(b"\n", 1)[0])
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def _valid_entry(entry: dict[str, object] | None, lease_id: str) -> bool:
    """Accept the legacy schema and optional dispatch markers, never unknown obligations."""
    required = {"lease_id", "backend", "root", "sandbox_ref", "created_at",
                "confirmed_killed_at", "abandoned"}
    markers = {"reserve_sent_at", "create_sent_at", "execute_sent_at"}
    coordinator = {"coordinator_lease_id", "coordinator_sandbox_id", "reserve_collision", "coordinator_evidence",
                   "journal_format"}
    if entry is not None:
        if 'journal_format' in entry and entry['journal_format'] != 'placement-v2':
            return False
        for key in ("coordinator_lease_id", "coordinator_sandbox_id"):
            value = entry.get(key)
            if value is not None:
                try:
                    if type(value) is not str or str(UUID(value)) != value or not UUID(value).int:
                        return False
                except (ValueError, AttributeError):
                    return False
        if "reserve_collision" in entry and entry["reserve_collision"] is not True:
            return False
        if "coordinator_evidence" in entry:
            from .openshell_transport import TransportError, validate_wire
            try:
                validate_wire('LeaseStatus', entry['coordinator_evidence'])
            except TransportError:
                return False
    if (entry is None or not required <= entry.keys() or entry.keys() - required - markers - coordinator
            or entry["lease_id"] != lease_id or type(entry["abandoned"]) is not bool
            or any(type(entry[key]) is not str for key in ("backend", "root"))
            or entry["sandbox_ref"] is not None and not isinstance(entry["sandbox_ref"], str)):
        return False
    return all(value is None and key != "created_at"
               or type(value) in (int, float) and 0 <= value < float("inf")
               for key in ("created_at", "confirmed_killed_at", *markers)
               for value in (entry.get(key),))


def _canonical_coordinator_id(value):
    try:
        return str(UUID(value)) == value and bool(UUID(value).int)
    except (ValueError, AttributeError):
        return False


def openshell_journal_kind(entry, lease_id):
    """Positive fork evidence is distinct from a pre-reserve crash or corruption."""
    if not isinstance(entry, dict):
        return 'corrupt'
    openshell = (str(entry.get('backend', '')).startswith('openshell')
                 or str(entry.get('root', '')).startswith('openshell:'))
    # Current sessions mirror their coordinator UUID into sandbox_ref. Any other
    # reference is a separate generation whose cleanup the coordinator cannot prove.
    reference = entry.get('sandbox_ref')
    identity = entry.get('coordinator_lease_id')
    current_reference = (type(identity) is str and reference == identity
                         and _canonical_coordinator_id(identity))
    if openshell and (
            reference is not None and not current_reference
            or entry.get('reserve_sent_at') is None
            and any(entry.get(key) is not None for key in (
                'create_sent_at', 'execute_sent_at'))
            or not identity and entry.get('confirmed_killed_at') is not None):
        return 'fork'
    if not _valid_entry(entry, lease_id):
        return 'corrupt'
    if openshell and not entry.get('coordinator_lease_id'):
        if any(entry.get(key) is not None for key in (
                'reserve_sent_at', 'create_sent_at', 'execute_sent_at', 'sandbox_ref', 'confirmed_killed_at')):
            return 'corrupt'
        return 'incomplete'
    return 'current' if openshell else 'other'


class JournalEntryRefusal(UserWarning):
    """A single unreadable or incomplete journal remains for deliberate resolution."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _journal_refusal(code, on_refusal):
    if on_refusal is None:
        warnings.warn(JournalEntryRefusal(code), stacklevel=3)
    else:
        on_refusal(code)


class ReaperContextRefusal(UserWarning):
    """A scheme could not be reaped in this calling context; its debt remains."""
    code = "sandbox_placement_reaper_context_refused"

    def __str__(self):
        return self.code


class LiveLeaseBackend(ABC):
    """Nominal opt-in to the driver's original live journal, before admission."""

    @abstractmethod
    def bind_live_lease(self, lease: Lease) -> object:
        """Attach once, without remote effects, and return the attached adapter.

        Admission and live kill must use this handle, never recover a second one.
        Commit must return the generation already accepted by that adapter.
        """


class JournalReapingBackend(ABC):
    """Explicit opt-in to cleanup using a locked journal snapshot."""

    @abstractmethod
    def validate_reaper_context(self) -> None:
        """Reject invalid calling contexts before the reaper starts worker waits."""

    @abstractmethod
    def kill_journaled(self, owner_id, lease_id, entry, bound):
        """Return the immutable reference after a validated destruction barrier."""


class Lease:
    """One rung's lease, held under ``flock`` by this process until it is cleared or
    abandoned."""

    def __init__(
        self, *, lease_id: str, owner: str, path: Path, fd: int, entry: dict[str, object],
        newly_opened: bool = False,
    ) -> None:
        self.lease_id = lease_id
        self.owner_id = owner
        self.path = path
        #: The driver's side of the fence: once set, `execute` is never sent for this lease.
        self.fenced = False
        self._fd: int | None = fd
        self._entry = entry
        self._lock = threading.Lock()
        self._pid = os.getpid()
        self._newly_opened = newly_opened
        self._adapter = None

    @property
    def held(self) -> bool:
        """Does this process still hold the lease lock?"""
        return self._fd is not None and self._pid == os.getpid()

    @property
    def reserve_attempted(self) -> bool:
        """Durable evidence available even if an admission caller loses its reply."""
        return self._entry.get('reserve_sent_at') is not None

    def attach_transport(self, adapter: object) -> tuple[bool, str | None]:
        if self._pid != os.getpid():
            raise ValueError("lease transport already attached or not owned")
        with self._lock:
            if not self.held or self._adapter is not None:
                raise ValueError("lease transport already attached or not owned")
            self._adapter = adapter
            fresh = (self._newly_opened and not self.fenced and not self._entry["abandoned"]
                     and all(self._entry.get(k) is None for k in
                             ("reserve_sent_at", "create_sent_at", "execute_sent_at", "sandbox_ref", "confirmed_killed_at")))
            return fresh, self._entry["sandbox_ref"]

    def mark_dispatch(self, adapter: object, operation: str) -> None:
        if self._pid != os.getpid():
            raise ValueError("lease dispatch forbidden")
        with self._lock:
            key = {"reserve": "reserve_sent_at", "create": "create_sent_at", "execute": "execute_sent_at"}[operation]
            if (not self.held or self.fenced or not self._newly_opened
                    or self._adapter is not adapter or self._entry.get(key) is not None):
                raise ValueError("lease dispatch forbidden")
            if operation == "execute" and (self._entry.get("create_sent_at") is None
                                            or self._entry["sandbox_ref"] is None):
                raise ValueError("lease create not recorded")
            self._entry[key] = time.time()
            try:
                _write_entry(self._fd, self._entry)
            except BaseException:
                self.fenced = True
                raise

    def record_coordinator(self, adapter: object, **fields: object) -> None:
        """Persist coordinator metadata only while this exact attachment owns the fd."""
        if self._pid != os.getpid():
            raise ValueError("lease transport not owned")
        with self._lock:
            if not self.held or self._adapter is not adapter:
                raise ValueError("lease transport not owned")
            self._entry.update(fields)
            try:
                _write_entry(self._fd, self._entry)
            except BaseException:
                self.fenced = True
                raise

    def record_transport_ref(self, adapter: object, sandbox_ref: str) -> None:
        if self._pid != os.getpid():
            raise ValueError("lease transport not owned")
        with self._lock:
            if not self.held or self._adapter is not adapter:
                raise ValueError("lease transport not owned")
            previous = self._entry["sandbox_ref"]
            if previous is not None and previous != sandbox_ref:
                self.fenced = True
                raise ValueError("lease generation changed")
            self._entry["sandbox_ref"] = sandbox_ref
            try:
                _write_entry(self._fd, self._entry)
            except BaseException:
                self.fenced = True
                raise

    def fence(self) -> None:
        self.fenced = True

    def validate_live_binding(self, adapter: object) -> None:
        if self._pid != os.getpid():
            raise ValueError("live lease not owned")
        with self._lock:
            self._require_live_binding(adapter)

    def _require_live_binding(self, adapter: object) -> None:
        if (not self.held or self.fenced or not self._newly_opened
                or adapter is None or self._adapter is not adapter):
            self.fenced = True
            raise ValueError("live lease not owned")

    def confirm_commit_ref(self, adapter: object, sandbox_ref: str) -> None:
        """Compare and fsync the accepted generation; never install a commit's ref."""
        if self._pid != os.getpid():
            raise ValueError("live lease not owned")
        with self._lock:
            self._require_live_binding(adapter)
            if (not sandbox_ref or self._entry["sandbox_ref"] != sandbox_ref
                    or self._entry.get("create_sent_at") is None):
                self.fenced = True
                raise ValueError("lease generation changed")
            try:
                _write_entry(self._fd, self._entry)
            except BaseException:
                self.fenced = True
                raise

    def _update(self, **fields: object) -> None:
        if self._pid != os.getpid():
            return  # inherited: never write or wait on a mutex held at fork
        with self._lock:
            if not self.held:
                return
            self._entry.update(fields)
            _write_entry(self._fd, self._entry)

    def record_sandbox_ref(self, sandbox_ref: str) -> None:
        self._update(sandbox_ref=str(sandbox_ref))

    def note_killed(self) -> None:
        """The backend acknowledged a kill by this lease id."""
        self._update(confirmed_killed_at=time.time())

    def _unlock(self) -> None:
        if self._pid != os.getpid():
            # A mutex held at fork may never unlock in the child.
            fd, self._fd = self._fd, None
        else:
            with self._lock:
                fd, self._fd = self._fd, None
        if fd is not None:
            # Never LOCK_UN: an inherited fd shares the parent's flock. Close only
            # this copy; the lock lasts until the last copy is closed.
            os.close(fd)

    def detach(self) -> None:
        """Hand a reserved rung's lease to a durable owner record (the placement lifecycle's
        reservation journal): keep the entry unmarked and give the lock up. The owner record,
        not the lock, then keeps it from every caller-scoped reap."""
        self._unlock()

    def abandon(self) -> None:
        """Leave a rung without a confirmed release: mark the entry, KEEP it, and give the
        lock up at once so that any reaper, this process's own included, may act on it. An
        abandoned lease is fenced for good."""
        self.fenced = True
        if self._pid != os.getpid():
            self._unlock()
            return
        with self._lock:
            if self._fd is None:
                return
            fd, self._fd = self._fd, None
            try:
                self._entry["abandoned"] = True
                _write_entry(fd, self._entry)
            except OSError:
                pass
            finally:
                os.close(fd)

    def clear(self) -> None:
        """Remove an owned entry, serialized with abandonment and lock release."""
        if self._pid != os.getpid():
            self._unlock()
            return
        with self._lock:
            if self._fd is None:
                return
            fd, self._fd = self._fd, None
            try:
                os.unlink(self.path)
                dir_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                try:
                    _fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            finally:
                os.close(fd)

    def heartbeat(self, renew: Callable[[], object], interval_s: float) -> Callable[[], None]:
        """Renew on an interval for as long as this process holds the lease lock, and stop
        with the leg: the returned function ends it.

        ``renew`` is one renewal, bounded by its caller. A renewal that times out ends the
        heartbeat, since a far end that does not answer within the bound is not kept alive
        by asking again; any other failure is tried again at the next interval. The leg
        never waits for a renewal."""
        stop = threading.Event()

        def beat() -> None:
            consecutive_failures = 0
            while not stop.wait(max(0.0, interval_s)):
                if not self.held:
                    return
                try:
                    renew()
                    consecutive_failures = 0
                except sandbox_placement.PlacementUnavailable as exc:
                    if exc.code == sandbox_placement._TIMEOUT:
                        return
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        detail = (
                            exc.code
                            if exc.code in sandbox_placement.PLACEMENT_CODES
                            else type(exc).__name__
                        )
                        log.warning(
                            "placement lease %s: renewal failed (%d consecutive): %s",
                            self.lease_id, consecutive_failures, detail,
                        )
                except Exception as exc:
                    consecutive_failures += 1
                    if consecutive_failures >= 2:
                        log.warning(
                            "placement lease %s: renewal failed (%d consecutive): %s",
                            self.lease_id, consecutive_failures, type(exc).__name__,
                        )
                    continue

        threading.Thread(target=beat, name="placement-renew", daemon=True).start()
        return stop.set


def open_lease(backend_name: str | None, root: object, *, inventory: Path | None = None) -> Lease:
    """Allocate a lease for one rung and make its entry durable.

    The entry is written and locked under a pending name, fsynced, renamed into place, and
    its directory fsynced, all before this returns -- so before ``admit``. From the moment
    the entry has its name, its lock is held by this process. ``inventory`` selects a
    placement client's own journal; the default is the legacy per-user journal."""
    import fcntl  # POSIX-only; imported lazily so the package imports elsewhere

    owner = owner_id(inventory)
    lease_id = secrets.token_hex(16)
    directory = _lease_dir(inventory)
    dir_fd = _private_dir(directory)
    pending, final = f".{lease_id}.pending", f"{lease_id}.json"
    try:
        fd = os.open(
            pending, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
            dir_fd=dir_fd,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            entry: dict[str, object] = {
                "lease_id": lease_id,
                "backend": str(backend_name or ""),
                "root": _sanitized(root),
                "sandbox_ref": None,
                "created_at": time.time(),
                "confirmed_killed_at": None,
                "create_sent_at": None,
                "execute_sent_at": None,
                "abandoned": False,
            }
            if entry['root'].startswith('openshell:') or str(backend_name or '').startswith('openshell'):
                entry['journal_format'] = 'placement-v2'
            _write_entry(fd, entry)
            os.rename(pending, final, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            _fsync(dir_fd)
        except BaseException:
            os.close(fd)
            for name in (pending, final):
                try:
                    os.unlink(name, dir_fd=dir_fd)
                except OSError:
                    pass
            raise
    finally:
        os.close(dir_fd)
    return Lease(lease_id=lease_id, owner=owner, path=directory / final, fd=fd, entry=entry,
                 newly_opened=True)


def recover_lease(lease_id: str, *, inventory: Path | None = None) -> Lease:
    """Lock an existing entry for observation/cancellation only, even without markers."""
    import fcntl

    if not _ID.fullmatch(lease_id):
        raise ValueError("invalid lease id")
    path = _lease_dir(inventory) / f"{lease_id}.json"
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked, named = os.fstat(fd), os.stat(path, follow_symlinks=False)
        if locked.st_nlink == 0 or (locked.st_dev, locked.st_ino) != (named.st_dev, named.st_ino):
            raise FileNotFoundError(errno.ENOENT, "lease entry was removed before it was locked")
        entry = _read_entry(fd)
        if not _valid_entry(entry, lease_id):
            raise ValueError("invalid lease journal")
        return Lease(lease_id=lease_id, owner=owner_id(inventory), path=path, fd=fd, entry=entry)
    except BaseException:
        os.close(fd)
        raise


def reap(
    backends: Callable[[str], object],
    bound: "sandbox_placement.OperationBound",
    *, on_refusal=None, inventory: Path | None = None,
) -> dict[str, tuple[str, ...]]:
    """Kill what dead or abandoned leases left behind, driven by the journal.

    ``backends(scheme)`` returns the backend for a root's scheme, or ``None``. It is called
    only for an entry whose lock is free: with no such entry no backend is contacted and
    no plugin is loaded. For a contacted backend every free entry naming it is killed by
    lease id, listed or not (the kill is also the fence); nothing else is ever killed. Then
    the listing is read, and an entry is cleared only when its kill was acknowledged and
    nothing is listed for it. Anything else, an entry that cannot be opened included, is
    kept for the next run. Liveness is never decided by a pid or an age.

    Returns the lease ids ``cleared`` and ``kept``. ``inventory`` confines the run to one
    placement client's journal; nothing outside it is listed or touched.
    """
    import fcntl

    directory = _lease_dir(inventory)
    dir_fd = _private_dir(directory, create=False)
    if dir_fd is None:
        return {"cleared": (), "kept": ()}
    cleared: list[str] = []
    kept: list[str] = []
    free: list[tuple[str, int, Path, dict[str, object] | None]] = []
    try:
        try:
            names = sorted(os.listdir(dir_fd))
        except OSError:
            names = []
        for name in names:
            match = _ENTRY.fullmatch(name) or _PENDING.fullmatch(name)
            if match is None:
                continue
            try:
                fd = os.open(
                    name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd,
                )
            except FileNotFoundError:
                continue  # cleared since the listing
            except OSError:
                kept.append(match.group(1))  # unreadable: never acted on, never forgotten
                _journal_refusal('corrupt_journal_entry', on_refusal)
                continue
            owned = False
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue  # held: a live lease
                try:
                    locked, named = os.fstat(fd), os.stat(
                        name, dir_fd=dir_fd, follow_symlinks=False,
                    )
                    if (locked.st_nlink == 0
                            or (locked.st_dev, locked.st_ino) != (named.st_dev, named.st_ino)):
                        raise FileNotFoundError(errno.ENOENT, "lease entry changed before locking")
                except OSError:
                    kept.append(match.group(1))
                    continue
                if name.startswith("."):
                    # Never renamed into place, so nothing was ever sent for it.
                    try:
                        os.unlink(name, dir_fd=dir_fd)
                    except OSError:
                        pass
                    continue
                free.append((match.group(1), fd, directory / name, _read_entry(fd)))
                owned = True
            finally:
                if not owned:
                    os.close(fd)
        by_scheme: dict[str, list[tuple[str, int, Path, dict[str, object]]]] = {}
        for lease_id, fd, path, entry in free:
            kind = openshell_journal_kind(entry, lease_id)
            if kind in ('fork', 'corrupt', 'incomplete'):
                kept.append(lease_id)
                _journal_refusal('sandbox_placement_fork_journal_refused' if kind == 'fork'
                                 else kind + '_journal_entry', on_refusal)
                continue
            scheme = sandbox_policy.parse_location(str((entry or {}).get("root", ""))).scheme
            if not _valid_entry(entry, lease_id) or not sandbox_placement._SCHEME.fullmatch(scheme):
                kept.append(lease_id)  # unreadable: never guessed at
                continue
            by_scheme.setdefault(scheme, []).append((lease_id, fd, path, entry))
        for scheme, group in by_scheme.items():
            try:
                backend = backends(scheme)
            except Exception:
                backend = None
            if backend is None or bound.cancelled.is_set():
                kept.extend(lease_id for lease_id, _fd, _path, _entry in group)
                continue
            if isinstance(backend, JournalReapingBackend):
                try:
                    backend.validate_reaper_context()
                except ValueError:
                    refusal = ReaperContextRefusal()
                    if on_refusal is None:
                        warnings.warn(refusal, stacklevel=2)
                    else:
                        on_refusal(refusal.code)
                    kept.extend(lease_id for lease_id, _fd, _path, _entry in group)
                    continue
            done = _reap_backend(backend, group, bound, inventory, dir_fd=dir_fd)
            cleared.extend(done)
            kept.extend(lease_id for lease_id, _fd, _path, _entry in group if lease_id not in done)
    finally:
        for _lease_id, fd, _path, _entry in free:
            os.close(fd)
        os.close(dir_fd)
    return {"cleared": tuple(cleared), "kept": tuple(kept)}


def _reap_backend(
    backend: object, group: list[tuple[str, int, Path, dict[str, object]]],
    bound: "sandbox_placement.OperationBound", inventory: Path | None = None,
    *, dir_fd: int | None = None,
) -> set[str]:
    """One backend: kill this journal's free entries by lease id, list, confirm, clear.
    Returns the lease ids cleared."""
    calls = sandbox_placement._Calls()
    owner = owner_id(inventory)

    def listed() -> tuple[set[str], set[str]] | None:
        try:
            pairs = calls.run(
                # Read to the end inside the bound: a listing may arrive in pages.
                lambda: [tuple(pair) for pair in backend.list_owned(owner, bound)],  # type: ignore[attr-defined]
                bound.timeout_s, bound.cancelled,
            )
            return ({str(pair[0]) for pair in pairs}, {str(pair[1]) for pair in pairs})  # type: ignore[union-attr]
        except Exception:
            return None

    try:
        killed: set[str] = set()
        for lease_id, fd, _path, entry in group:
            try:
                journaled = (backend.kill_journaled
                             if isinstance(backend, JournalReapingBackend) else None)
                reference = calls.run(
                    lambda lease_id=lease_id, entry=dict(entry), journaled=journaled: (
                        journaled(owner, lease_id, entry, bound) if journaled is not None
                        else backend.kill(lease_id, bound)),  # type: ignore[attr-defined]
                    bound.timeout_s, bound.cancelled,
                )
                if journaled is not None:
                    if not isinstance(reference, str) or not reference:
                        raise ValueError("missing journal kill reference")
                    lease = Lease(lease_id=lease_id, owner=owner, path=_path, fd=fd, entry=entry)
                    lease.attach_transport(backend)
                    lease.record_transport_ref(backend, reference)
                killed.add(lease_id)
            except Exception:
                continue
        still = listed()
        done: set[str] = set()
        for lease_id, fd, path, entry in group:
            coord_id = entry.get("coordinator_lease_id")
            still_present = (
                still is None
                or lease_id in still[1]
                or (isinstance(coord_id, str) and coord_id in still[0])
            )
            if lease_id in killed and not still_present:
                try:
                    if dir_fd is not None:
                        os.unlink(path.name, dir_fd=dir_fd)
                    else:
                        os.unlink(path)
                    done.add(lease_id)
                except OSError:
                    pass
                continue
            if lease_id in killed:
                entry["confirmed_killed_at"] = time.time()
            entry["abandoned"] = True
            try:
                _write_entry(fd, entry)
            except OSError:
                pass
        return done
    finally:
        calls.close()
