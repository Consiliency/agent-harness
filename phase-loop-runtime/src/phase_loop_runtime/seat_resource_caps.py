"""Fail-closed per-seat cgroup limits for local provider launches."""

from __future__ import annotations

import ctypes
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from enum import Enum, StrEnum
import errno
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import select
import shlex
import stat
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Literal, Sequence

if TYPE_CHECKING:
    from . import provider_tree_proof as _tree_proof


SCHEMA = "seat_resource_caps.v1"
CODE = "seat_resource_caps_unavailable"
REQUIRED_CONTROLLERS = frozenset({"cpu", "io", "memory", "pids"})
MANAGED_RECORD = Path("/etc/consiliency/tooling/seat-resource-caps.json")

_OPERATOR_RECORD = "seat-resource-caps.json"
_RECORD_CAP = 64 * 1024
_CPU_PERIOD = 100000
_ATTEST_TIMEOUT_S = 15.0
_ENV_PAYLOAD_CAP = 60 * 1024  # below the default pipe capacity, so the write never blocks
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_SYS_DEV_BLOCK = Path("/sys/dev/block")
_MOUNTINFO = Path("/proc/self/mountinfo")
_PROC_MEMINFO = Path("/proc/meminfo")
_PROC_CGROUP = Path("/proc/self/cgroup")
_SYSTEMD_RUN = Path("/usr/bin/systemd-run")
_SYSTEMCTL = Path("/usr/bin/systemctl")
_DEV_BLOCK = Path("/dev/block")
_TMPFS_MAGIC = 0x01021994
_DIAGNOSTIC_CAP = 4096
_MAX_COLLECT_TIMEOUT_S = 86400.0
_STATE_CAP = 4096
_CURSOR_CAP = 4096
_HOLD_RECLAIM_LIMIT = 64
_POST_SPAWN_DRAIN_BUDGET_S = 5.0
_GEN_ID_RE = re.compile(r"[0-9a-f]{32}")
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")


class CappedSpawnPhase(StrEnum):
    """Whether ``capped_popen`` failed before or after the helper process started."""

    BEFORE_HELPER_START = "before_helper_start"
    AFTER_HELPER_START = "after_helper_start"


@dataclass(frozen=True)
class CappedSpawnEvidence:
    """Structured spawn-phase evidence attached to ``capped_popen`` refusals."""

    phase: CappedSpawnPhase
    helper_started: bool
    seat_key: str | None
    caps_sha256: str | None
    parent_unit: str | None


def spawn_evidence_of(exc: BaseException) -> CappedSpawnEvidence | None:
    """Return attached spawn-phase evidence from a ``capped_popen`` refusal, if any."""
    evidence = getattr(exc, "spawn_evidence", None)
    return evidence if isinstance(evidence, CappedSpawnEvidence) else None


@dataclass(frozen=True)
class ParentCollectionResult:
    """Outcome of killing and collecting a deterministic non-scoped parent slice."""

    seat_key: str
    unit: str
    existed: bool
    killed: bool
    collected: bool


def capped_parent_unit(seat_key: str) -> str:
    """Return the deterministic non-scoped parent slice unit for ``seat_key``."""
    if not isinstance(seat_key, str) or not seat_key:
        raise ValueError("a live seat key is required")
    return f"phase-loop-seat-{_unit_key(seat_key)}.slice"


@dataclass(frozen=True)
class IoMax:
    rbps: int
    wbps: int
    riops: int
    wiops: int


@dataclass(frozen=True)
class SeatResourceCaps:
    schema: Literal["seat_resource_caps.v1"]
    memory_max_bytes: int
    cpu_weight: int
    cpu_max_percent: int
    io_weight: int
    io_max: IoMax
    io_paths: tuple[str, ...]
    pids_max: int


DEFAULT_CAPS = SeatResourceCaps(
    schema=SCHEMA,
    memory_max_bytes=4294967296,
    cpu_weight=50,
    cpu_max_percent=200,
    io_weight=50,
    io_max=IoMax(rbps=104857600, wbps=52428800, riops=2000, wiops=1000),
    io_paths=(),
    pids_max=512,
)


class CapsUnavailable(RuntimeError):
    """Private cause for the single public caps refusal code."""


class _LaunchClass(Enum):
    BOARD = "board"
    QUALIFICATION = "qualification"
    TEST = "test"


_CLASS_TAGS = dict(zip(_LaunchClass, ("01", "02", "03"), strict=True))
_ISOLATED_UNIT = re.compile(r"phase-loop-seat-(01|02|03)[0-9a-f]{32}\.slice")
_OWNER_TEMP = re.compile(rf"\.{_ISOLATED_UNIT.pattern}\.[0-9a-f]{{16}}")
_OWNER_TEMP_MIN_AGE_S = 60
_LEGACY_UNIT = re.compile(r"phase-loop-seat-[0-9a-f]{24}\.slice")


@dataclass
class _SeatScope:
    seat_key: str
    launch_class: _LaunchClass
    unit: str
    parent: _Parent | None = None


_CURRENT_SEAT_SCOPE: ContextVar[_SeatScope | None] = ContextVar(
    "seat_resource_caps_current_seat_scope", default=None
)
_UNCAPPED_NONSEAT_PROBE: ContextVar[bool] = ContextVar(
    "seat_resource_caps_uncapped_nonseat_probe", default=False
)


@contextmanager
def _seat_scope(seat_key: str, launch_class: _LaunchClass | None = None):
    """Retain one private parent per attempt. In-process callers default to board."""
    if not isinstance(seat_key, str) or not seat_key:
        _refuse("a live seat key is required")
    if launch_class is not None and not isinstance(launch_class, _LaunchClass):
        _refuse("the seat launch class is invalid")
    existing = _CURRENT_SEAT_SCOPE.get()
    if existing is not None:
        if existing.seat_key != seat_key:
            _refuse("one launch context cannot carry two seat keys")
        if launch_class is not None and existing.launch_class is not launch_class:
            _refuse("one launch context cannot carry two launch classes")
        yield
        return
    launch_class = launch_class or _LaunchClass.BOARD
    leaf = _CLASS_TAGS[launch_class] + hashlib.sha256(
        os.urandom(16) + seat_key.encode(),
    ).hexdigest()[:32]
    scope = _SeatScope(seat_key, launch_class, f"phase-loop-seat-{leaf}.slice")
    token = _CURRENT_SEAT_SCOPE.set(scope)
    try:
        yield
    finally:
        _CURRENT_SEAT_SCOPE.reset(token)
        if scope.parent is not None:
            _release_parent(scope.parent)


def live_seat_key() -> str:
    """The seat key of the attempt running in this context, or empty outside one."""
    scope = _CURRENT_SEAT_SCOPE.get()
    return "" if scope is None else scope.seat_key


@contextmanager
def _uncapped_nonseat_probe():
    """Select the §4 Exempt path for a fixed measurement that is not a seat attempt."""
    token = _UNCAPPED_NONSEAT_PROBE.set(True)
    try:
        yield
    finally:
        _UNCAPPED_NONSEAT_PROBE.reset(token)


def nonseat_probe_active() -> bool:
    return _UNCAPPED_NONSEAT_PROBE.get()


def _refuse(reason: str, exc: BaseException | None = None):
    error = CapsUnavailable(reason)
    if exc is not None:
        raise error from exc
    raise error


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    return json.loads(
        text,
        object_pairs_hook=_pairs,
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


def _pread_fd_bounded(fd: int, limit: int, offset: int = 0) -> bytes | None:
    if limit < 0:
        return None
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.pread(fd, limit + 1 - total, offset + total)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)


def _read_regular(path: Path, *, owner: int) -> bytes:
    if not hasattr(os, "O_NOFOLLOW"):
        _refuse("no-follow caps record open is unavailable")
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or stat.S_IMODE(info.st_mode) & 0o022 or info.st_size > _RECORD_CAP):
            _refuse("caps record is unsafe")
        data = _read_fd_bounded(fd, _RECORD_CAP)
        if data is None:
            _refuse("caps record is too large")
        return data
    finally:
        os.close(fd)


def _mem_total() -> int:
    for line in _PROC_MEMINFO.read_text(encoding="ascii").splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    _refuse("MemTotal is unavailable")


def _integer(value: object, *, low: int, high: int | None = None) -> int:
    if type(value) is not int or value < low or (high is not None and value > high):
        _refuse("caps record value is outside its bound")
    return value


def _decode_record(raw: bytes) -> SeatResourceCaps:
    try:
        value = _loads_strict(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        _refuse("caps record is malformed", exc)
    allowed = {"schema", "memory_max_bytes", "cpu_weight", "cpu_max_percent", "io_weight",
               "io_max", "io_paths", "pids_max"}
    if not isinstance(value, dict) or set(value) - allowed or value.get("schema", SCHEMA) != SCHEMA:
        _refuse("caps record shape is invalid")
    io_raw = value.get("io_max", {})
    if not isinstance(io_raw, dict) or set(io_raw) - {"rbps", "wbps", "riops", "wiops"}:
        _refuse("caps io_max shape is invalid")
    paths = value.get("io_paths", DEFAULT_CAPS.io_paths)
    if (not isinstance(paths, list) and not isinstance(paths, tuple)) or any(
            not isinstance(item, str) or not item or not Path(item).is_absolute()
            for item in paths):
        _refuse("caps io_paths are invalid")
    cpus = os.cpu_count() or 1
    base_io = DEFAULT_CAPS.io_max
    return SeatResourceCaps(
        schema=SCHEMA,
        memory_max_bytes=_integer(value.get("memory_max_bytes", DEFAULT_CAPS.memory_max_bytes),
                                  low=268435456, high=_mem_total()),
        cpu_weight=_integer(value.get("cpu_weight", DEFAULT_CAPS.cpu_weight), low=1, high=10000),
        cpu_max_percent=_integer(value.get("cpu_max_percent", DEFAULT_CAPS.cpu_max_percent),
                                 low=10, high=100 * cpus),
        io_weight=_integer(value.get("io_weight", DEFAULT_CAPS.io_weight), low=1, high=10000),
        io_max=IoMax(*(
            _integer(io_raw.get(name, getattr(base_io, name)), low=1)
            for name in ("rbps", "wbps", "riops", "wiops")
        )),
        io_paths=tuple(paths),
        pids_max=_integer(value.get("pids_max", DEFAULT_CAPS.pids_max), low=16),
    )


def _operator_record() -> Path:
    from . import seat_jail
    return seat_jail.state_home() / "phase-loop" / _OPERATOR_RECORD


def load_caps() -> SeatResourceCaps:
    """Load the first applicable strict record, or the finite packaged defaults."""
    try:
        if os.path.lexists(MANAGED_RECORD):
            return _decode_record(_read_regular(MANAGED_RECORD, owner=0))
        operator = _operator_record()
        if os.path.lexists(operator):
            from . import seat_jail
            for directory in (seat_jail.state_home(), operator.parent):
                if seat_jail.pass_store_dir_problem(directory) is not None:
                    _refuse("caps record directory is unsafe")
            return _decode_record(_read_regular(operator, owner=os.geteuid()))
        # Validate the defaults against this host too; a two-CPU quota cannot silently
        # exceed a one-CPU host's explicit upper bound.
        return _decode_record(json.dumps(asdict(DEFAULT_CAPS), separators=(",", ":"),
                                         allow_nan=False).encode())
    except CapsUnavailable:
        raise
    except (OSError, ValueError, TypeError) as exc:
        _refuse("caps record could not be read", exc)


def caps_sha256(caps: SeatResourceCaps) -> str:
    document = json.dumps(asdict(caps), sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode()
    return hashlib.sha256(document).hexdigest()


def _automatic_paths() -> tuple[Path, Path]:
    from . import sandbox_policy
    return (Path(sandbox_policy.staging_root()), Path(sandbox_policy._child_tmp_dir().path))


def _mount_type(device: tuple[int, int]) -> str | None:
    marker = f"{device[0]}:{device[1]}"
    best: str | None = None
    try:
        for line in _MOUNTINFO.read_text(encoding="utf-8").splitlines():
            before, separator, after = line.partition(" - ")
            fields = before.split()
            if separator and len(fields) >= 3 and fields[2] == marker:
                fstype = after.split()[0] if after.split() else ""
                best = fstype or best
    except OSError:
        return None
    return best


def _fstatfs_magic(fd: int) -> int:
    class _StatFs(ctypes.Structure):
        _fields_ = [("f_type", ctypes.c_long), ("rest", ctypes.c_byte * 248)]
    result = _StatFs()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.fstatfs(fd, ctypes.byref(result)) != 0:
        raise OSError(ctypes.get_errno(), "fstatfs")
    return int(result.f_type)


def _tmpfs_carveout(path: Path, device: tuple[int, int]) -> bool:
    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")):
        _refuse("no-follow caps directory open is unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        actual = (os.major(info.st_dev), os.minor(info.st_dev))
        return actual == device and _mount_type(device) == "tmpfs" and _fstatfs_magic(fd) == _TMPFS_MAGIC
    finally:
        os.close(fd)


def _dev_number(path: Path) -> tuple[int, int]:
    info = os.stat(path)
    return os.major(info.st_dev), os.minor(info.st_dev)


def _read_dev(path: Path) -> tuple[int, int]:
    major, minor = path.read_text(encoding="ascii").strip().split(":", 1)
    return int(major), int(minor)


def _whole_device(device: tuple[int, int], seen: frozenset[tuple[int, int]] = frozenset()) -> tuple[int, int]:
    if device in seen:
        _refuse("block-device cycle")
    node = _SYS_DEV_BLOCK / f"{device[0]}:{device[1]}"
    try:
        resolved = node.resolve(strict=True)
    except OSError as exc:
        _refuse("block device is unresolvable", exc)
    next_seen = seen | {device}
    if (resolved / "partition").exists():
        try:
            return _whole_device(_read_dev(resolved.parent / "dev"), next_seen)
        except OSError as exc:
            _refuse("partition parent is unresolvable", exc)
    if (resolved / "dm").exists() or resolved.name.startswith("dm-"):
        try:
            slaves = tuple((resolved / "slaves").iterdir())
        except OSError as exc:
            _refuse("device-mapper slaves are unavailable", exc)
        if len(slaves) != 1:
            _refuse("device-mapper node does not have one slave")
        try:
            slave = _read_dev(slaves[0].resolve(strict=True) / "dev")
        except OSError as exc:
            _refuse("device-mapper slave is unresolvable", exc)
        return _whole_device(slave, next_seen)
    return device


def _device_plan(caps: SeatResourceCaps) -> tuple[tuple[str, ...], tuple[Path, ...]]:
    devices: list[str] = []
    carved: list[Path] = []
    automatic = _automatic_paths()
    for path, is_automatic in (*((item, True) for item in automatic),
                               *((Path(item), False) for item in caps.io_paths)):
        try:
            device = _dev_number(path)
            if device[0] == 0:
                if is_automatic and _tmpfs_carveout(path, device):
                    _refuse("tmpfs carve-out cleanup is not wired")
                _refuse("anonymous filesystem cannot carry io.max")
            whole = _whole_device(device)
        except CapsUnavailable:
            raise
        except OSError as exc:
            _refuse("caps path is unavailable", exc)
        rendered = f"{whole[0]}:{whole[1]}"
        if rendered not in devices:
            devices.append(rendered)
    return tuple(devices), tuple(carved)


def io_devices(caps: SeatResourceCaps) -> tuple[str, ...]:
    return _device_plan(caps)[0]


def _runtime_dir() -> Path:
    value = os.environ.get("XDG_RUNTIME_DIR")
    return Path(value) if value and Path(value).is_absolute() else Path(f"/run/user/{os.getuid()}")


def _systemd_run_ready() -> bool:
    info = os.stat(_SYSTEMD_RUN, follow_symlinks=False)
    return (stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and bool(stat.S_IMODE(info.st_mode) & 0o111))


def missing_delegated_controllers() -> frozenset[str] | None:
    """Report missing required controllers for the notice, or None without cgroup v2."""
    if not (_CGROUP_ROOT / "cgroup.controllers").is_file():
        return None
    controllers = (_manager_cgroup() / "cgroup.controllers").read_text(encoding="ascii").split()
    return REQUIRED_CONTROLLERS.difference(controllers)


def readiness_code(*, inventory_only: bool = False) -> str | None:
    try:
        if not (_CGROUP_ROOT / "cgroup.controllers").is_file():
            return CODE
        manager = _manager_cgroup()
        controllers = set((manager / "cgroup.controllers").read_text(encoding="ascii").split())
        if not REQUIRED_CONTROLLERS <= controllers:
            return CODE
        if not _systemd_run_ready():
            return CODE
        if not (_runtime_dir() / "bus").exists():
            return CODE
        caps = load_caps()
        if not inventory_only:
            io_devices(caps)
        return None
    except (CapsUnavailable, OSError, ValueError):
        return CODE


def _expected(caps: SeatResourceCaps, devices: Sequence[str], carved: Sequence[Path]) -> dict[str, object]:
    io_rows = {
        device: {"rbps": str(caps.io_max.rbps), "wbps": str(caps.io_max.wbps),
                 "riops": str(caps.io_max.riops), "wiops": str(caps.io_max.wiops)}
        for device in devices
    }
    value: dict[str, object] = {
        "memory.max": str(caps.memory_max_bytes),
        "memory.swap.max": "0",
        "cpu.weight": str(caps.cpu_weight),
        "cpu.max": f"{caps.cpu_max_percent * 1000} {_CPU_PERIOD}",
        "io.weight": str(caps.io_weight),
        "io.max": io_rows,
        "pids.max": str(caps.pids_max),
    }
    return value


def _manager_cgroup() -> Path:
    return (_CGROUP_ROOT / "user.slice" / f"user-{os.getuid()}.slice"
            / f"user@{os.getuid()}.service")


def _seat_slice_chain(unit: str) -> tuple[Path, ...]:
    """Return the user-manager root through this generated seat slice."""
    if not (_ISOLATED_UNIT.fullmatch(unit) or _LEGACY_UNIT.fullmatch(unit)):
        _refuse("the capped parent unit is invalid")
    parts = unit.removesuffix(".slice").split("-")
    current = _manager_cgroup()
    chain = [current]
    for index in range(1, len(parts) + 1):
        current /= "-".join(parts[:index]) + ".slice"
        chain.append(current)
    return tuple(chain)


def _realized_parent_ready(unit: str, carved: Sequence[Path]) -> bool:
    """Check controller propagation and files after systemd realizes the empty parent."""
    try:
        chain = _seat_slice_chain(unit)
        for path in chain:
            controllers = set((path / "cgroup.controllers").read_text(encoding="ascii").split())
            if not REQUIRED_CONTROLLERS <= controllers:
                return False
        for path in chain[:-1]:
            enabled = set((path / "cgroup.subtree_control").read_text(encoding="ascii").split())
            if not REQUIRED_CONTROLLERS <= enabled:
                return False
        names = {
            "memory.max", "memory.swap.max", "cpu.weight", "cpu.max",
            "io.weight", "io.max", "pids.max",
        }
        return all((chain[-1] / name).is_file() for name in names)
    except (CapsUnavailable, OSError, ValueError):
        return False


@dataclass
class _Parent:
    unit: str
    digest: str
    refs: int = 0
    children: int = 0
    owner: object | None = None
    fresh: bool = False
    shared: threading.Event = field(default_factory=threading.Event)
    record: _SeatOwner | None = None
    generation: str | None = None
    hold_fd: int | None = None


_PARENTS: dict[str, _Parent] = {}
_PARENT_LOCK = threading.Lock()
_PARENT_UNIT_LOCKS: dict[str, tuple[threading.RLock, int]] = {}
_ACTIVE_NONSCOPED_UNITS = threading.local()


@contextmanager
def _parent_unit_lock(unit: str, *, deadline: float | None = None):
    # Count waiters as well as holders so a reacquisition always sees the same
    # lock until final collection completes. The registry stays bounded by use.
    with _PARENT_LOCK:
        entry = _PARENT_UNIT_LOCKS.get(unit)
        lock, users = entry if entry is not None else (threading.RLock(), 0)
        _PARENT_UNIT_LOCKS[unit] = (lock, users + 1)
    acquired = False
    try:
        if deadline is None:
            lock.acquire()
            acquired = True
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                _refuse("the capped parent lock timed out")
            acquired = lock.acquire(timeout=remaining)
            if not acquired:
                _refuse("the capped parent lock timed out")
        yield
    finally:
        if acquired:
            lock.release()
        with _PARENT_LOCK:
            lock, users = _PARENT_UNIT_LOCKS[unit]
            if users == 1:
                del _PARENT_UNIT_LOCKS[unit]
            else:
                _PARENT_UNIT_LOCKS[unit] = (lock, users - 1)


def _unit_key(seat_key: str) -> str:
    return hashlib.sha256(seat_key.encode()).hexdigest()[:24]


_MEMORY_READ_CAP = 4096
_MEMORY_COUNTER_MAX = (1 << 64) - 1
_MEMORY_SAMPLE_S = 1.0
_MEMORY_SAMPLER_JOIN_S = 1.0
SEAT_MEMORY_NOTICE_FULL_STALL_US = 1_000_000
SEAT_MEMORY_NOTICE = "seat_memory_max_reached"
_MEMORY_EVENTS = {"max": "max", "high": "high", "oom": "oom", "oom_kill": "oom_kill"}
_MEMORY_FILES = {
    "memory.events": _MEMORY_EVENTS,
    "memory.events.local": {"max": "local_max"},
    "memory.pressure": {"some": "some_stall_us", "full": "full_stall_us"},
}
_MEMORY_COLUMNS = tuple(field for fields in _MEMORY_FILES.values() for field in fields.values())
_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)


def _open_memory_parent(path: Path) -> int:
    """Pin the exact cgroup, rejecting symlinks anywhere in the absolute chain."""
    if not hasattr(os, "O_NOFOLLOW"):
        raise OSError("no no-follow support")
    flags = _DIRECTORY_FLAGS | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        return directory
    except OSError:
        os.close(directory)
        raise


def _memory_parent_absent(unit: str) -> bool:
    try:
        os.close(_open_memory_parent(_seat_slice_chain(unit)[-1]))
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def _memory_file(directory: int, name: str) -> str:
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                         dir_fd=directory)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("unexpected cgroup file type")
        body = _read_fd_bounded(descriptor, _MEMORY_READ_CAP)
        if body is None or not body.endswith(b"\n"):
            raise ValueError("invalid cgroup file length")
        return body.decode("ascii")
    finally:
        os.close(descriptor)


def _memory_integer(value: str) -> int:
    if not value.isdecimal() or len(value) > 20:
        raise ValueError("invalid cgroup number")
    number = int(value)
    if number > _MEMORY_COUNTER_MAX:
        raise ValueError("cgroup counter overflow")
    return number


def _memory_rows(body: str, *, pressure: bool = False) -> dict[str, int]:
    rows: dict[str, int] = {}
    for line in body.splitlines():
        key, *values = line.split()
        if key in rows:
            raise ValueError("duplicate cgroup row")
        if pressure:
            assignments = _pairs(value.split("=") for value in values)
            if assignments.keys() != {"avg10", "avg60", "avg300", "total"}:
                raise ValueError("invalid pressure row")
            for name in ("avg10", "avg60", "avg300"):
                whole, dot, fraction = assignments[name].partition(".")
                if not dot or len(fraction) != 2 or _memory_integer(whole) > 100:
                    raise ValueError("invalid pressure average")
                _memory_integer(fraction)
            value = assignments["total"]
        else:
            value, = values
        rows[key] = _memory_integer(value)
    return rows


def _unavailable_memory() -> dict[str, object]:
    return {
        "max_bytes": None, "peak_bytes": None, "peak_source": None,
        **dict.fromkeys(_MEMORY_COLUMNS), "state": "unavailable",
    }


class _SeatMemoryObserver:
    def __init__(self, path: Path, *, fresh: bool, maximum: int, shared: threading.Event,
                 unit: str | None = None, generation: str | None = None):
        self.path = path
        self.maximum = maximum
        self.max_bytes = None
        self.shared = shared
        self.unit = unit
        self.generation = generation
        self.directory = _open_memory_parent(path)
        self.baseline = self._counters()
        self.counters: dict[str, int] = {}
        self.regressed: set[str] = set()
        self.sampled_peak = self._number("memory.current")
        self.kernel_peak = self._number("memory.peak")
        self.attributable = fresh and self._empty() and self._owns_parent(())
        self._read_max()
        self.kernel = self.attributable and self.kernel_peak == 0

    def _number(self, name: str) -> int | None:
        try:
            return _memory_integer(_memory_file(self.directory, name).strip())
        except (OSError, ValueError):
            return None

    def _read_max(self) -> bool:
        if self._number("memory.max") != self.maximum:
            return False
        self.max_bytes = self.maximum
        return True

    def _rows(self, name: str) -> dict[str, int]:
        try:
            return _memory_rows(_memory_file(self.directory, name), pressure=name == "memory.pressure")
        except (OSError, ValueError):
            return {}

    def _empty(self) -> bool:
        return self._rows("cgroup.events").get("populated") == 0

    def _owns_parent(self, children) -> bool:
        if self.shared.is_set():
            return False
        if self.unit is not None and self.generation is not None:
            if _generation_was_shared(self.unit, self.generation):
                self.shared.set()
                return False
        try:
            live = _open_memory_parent(self.path)
            try:
                if not os.path.samestat(os.fstat(live), os.fstat(self.directory)):
                    return False
            finally:
                os.close(live)
            # Only the tracked scopes may be under the attempt's parent. The scan has
            # a hard bound even if a misconfigured or shared parent contains junk.
            with os.scandir(self.directory) as entries:
                return all(index < 256 and (not entry.is_dir(follow_symlinks=False)
                                             or entry.name in children)
                           for index, entry in enumerate(entries))
        except OSError:
            return False

    def _counters(self) -> dict[str, int]:
        counters = {}
        for file, fields in _MEMORY_FILES.items():
            rows = self._rows(file)
            counters.update({output: rows[key] for key, output in fields.items() if key in rows})
        return counters

    def sample(self, children, *, drained: bool = False) -> dict[str, object]:
        current = self._number("memory.current")
        if current is not None:
            self.sampled_peak = max(current, self.sampled_peak or 0)
        peak = self._number("memory.peak")
        if peak is None or peak < max(self.kernel_peak or 0, self.sampled_peak or 0):
            self.kernel = False
        self.kernel_peak = peak
        latest = self._counters()
        valid = 0
        for key, value in latest.items():
            if key not in self.baseline or key in self.regressed:
                continue
            if value < self.counters.get(key, self.baseline[key]):
                self.regressed.add(key)
                continue
            self.counters[key] = value
            valid += 1

        # Check after reading: a replaced parent or foreign scope cannot lend
        # attribution to the readings taken above.
        self.attributable = self.attributable and self._owns_parent(children)
        use_kernel = self.attributable and self.kernel and peak is not None
        peak_bytes = peak if use_kernel else self.sampled_peak
        deltas = {key: self.counters[key] - self.baseline[key] if key in self.counters else None
                  for key in _MEMORY_COLUMNS}
        valid_max = self._read_max()
        complete = (drained and self.attributable and self._empty() and
                    (use_kernel or current is not None) and valid == len(deltas)
                    and valid_max)
        usable = peak_bytes is not None or bool(self.counters)
        return {
            "max_bytes": self.max_bytes,
            "peak_bytes": peak_bytes,
            "peak_source": ("kernel" if use_kernel else "sampled") if peak_bytes is not None else None,
            **deltas,
            "state": "final" if complete else "partial" if usable else "unavailable",
        }

    def reached_memory_max(self, snapshot) -> bool:
        if not self.attributable or self.shared.is_set():
            return False
        # Use the last good cumulative readings. A bad or regressed input cannot
        # increase a delta, and a good OOM reading does not depend on PSI support.
        def delta(field: str) -> int:
            return 0 if field in self.regressed else snapshot[field] or 0

        return (delta("oom") > 0 or delta("oom_kill") > 0
                or (delta("local_max") > 0 and
                    delta("full_stall_us") > SEAT_MEMORY_NOTICE_FULL_STALL_US))


class _SeatMemoryAttempt:
    """Track capped launches until the memory observation is sealed."""
    def __init__(self):
        self.lock = threading.Lock()
        self.identity = object()
        self.stop = threading.Event()
        self.finished = False
        self.sampler_done = False
        self.closing = False
        self.parent = None
        self.seat_key = ""
        self.observer = None
        self.sampler = None
        self.children: dict[str, subprocess.Popen[bytes]] = {}
        self.expected_scopes: set[str] = set()
        self.result = (_unavailable_memory(), False)
        self.drained = False
        self.sealed = False

    def retain(self, seat_key: str, parent: _Parent, maximum: int):
        with self.lock:
            if self.sealed:
                return
            if self.parent is parent:
                return
            if self.parent is not None:
                # An unexpected second parent cannot be attributed to the first.
                self.parent.shared.set()
                return
            with _parent_unit_lock(parent.unit):
                parent.refs += 1
            self.parent, self.seat_key = parent, seat_key
            try:
                self.observer = _SeatMemoryObserver(
                    _seat_slice_chain(parent.unit)[-1],
                    fresh=parent.fresh, maximum=maximum, shared=parent.shared,
                    unit=parent.unit if parent.generation is not None else None,
                    generation=parent.generation,
                )
            except (OSError, ValueError):
                pass

    def reserve_scope(self, child_unit: str) -> bool:
        with self.lock:
            if self.sealed:
                # A later launch may overlap the terminal read on the same parent.
                if self.parent is not None:
                    self.parent.shared.set()
                return False
            self.expected_scopes.add(child_unit)
            return True

    def abandon_scope(self, child_unit: str) -> None:
        with self.lock:
            self.expected_scopes.discard(child_unit)

    def started(self, child_unit: str, process: subprocess.Popen[bytes]) -> None:
        with self.lock:
            if self.sealed:
                return
            self.children[child_unit] = process
            if self.observer is not None and self.sampler is None:
                sampler = threading.Thread(target=self._sample_live, daemon=True, name="seat-memory")
                try:
                    sampler.start()
                except RuntimeError:
                    return  # A terminal read still works.
                self.sampler = sampler

    def _sample(self, *, terminal: bool = False) -> None:
        snapshot = self.observer.sample(self.expected_scopes, drained=terminal and self.drained)
        with self.lock:
            # Discard a sample whose attribution was lost just after the read.
            if self.finished or (self.observer.attributable and self.observer.shared.is_set()):
                return
            already_noticed = self.result[1]
            notice = not already_noticed and self.observer.reached_memory_max(snapshot)
            self.result = (snapshot, already_noticed or notice)
        if notice:
            logging.getLogger(__name__).warning("%s for seat %s", SEAT_MEMORY_NOTICE, _unit_key(self.seat_key))

    def _sample_live(self) -> None:
        try:
            while not self.stop.wait(_MEMORY_SAMPLE_S):
                self._sample()
        finally:
            with self.lock:
                self.sampler_done = True
                if self.closing:
                    os.close(self.observer.directory)

    def finish(self) -> tuple[dict[str, object] | None, bool]:
        from . import provider_tree_proof
        with self.lock:
            self.sealed = True
            pending = self.expected_scopes - self.children.keys()
            children = tuple(self.children.values())
        self.stop.set()
        if not children:
            return None, False
        deadline = time.monotonic() + provider_tree_proof.TEARDOWN_BUDGET_S
        proofs = [provider_tree_proof.proof_of(process) for process in children]
        drained = all([
            proof is not None and proof.kind == provider_tree_proof.CGROUP and proof.observe(deadline)
            for proof in proofs
        ])
        self.drained = drained and not pending
        if self.sampler is not None:
            self.sampler.join(min(_MEMORY_SAMPLER_JOIN_S, max(0.0, deadline - time.monotonic())))
        # A live sampler may still own the observer's mutable counters. Otherwise the
        # finalizing thread can read directly, independent of sampler scheduling.
        if self.observer is not None and (self.sampler is None or self.sampler_done):
            self._sample(terminal=True)
        with self.lock:
            self.finished = True
            return self.result

    def close(self) -> None:
        self.stop.set()
        with self.lock:
            self.sealed = True
            self.closing = True
            if self.observer is not None and (self.sampler is None or self.sampler_done):
                os.close(self.observer.directory)
        if self.parent is not None:
            _release_parent(self.parent)


_CURRENT_MEMORY_ATTEMPT: ContextVar[_SeatMemoryAttempt | None] = ContextVar(
    "seat_resource_caps_memory_attempt", default=None,
)


@contextmanager
def _seat_memory_attempt():
    attempt = _SeatMemoryAttempt()
    token = _CURRENT_MEMORY_ATTEMPT.set(attempt)
    try:
        yield attempt
    finally:
        _CURRENT_MEMORY_ATTEMPT.reset(token)
        attempt.close()


def _systemctl(*args: str, timeout: float = 15.0, capture: bool = False,
               check: bool = True, guard: int | None = None):
    # Parent-slice management needs the same user-manager connection as the
    # later systemd-run launch, including when the caller uses a clean env.
    runtime = _runtime_dir()
    manager_env = {**os.environ, "XDG_RUNTIME_DIR": str(runtime),
                   "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime / 'bus'}"}
    result = subprocess.run([str(_SYSTEMCTL), "--user", *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=timeout, check=False,
                            env=manager_env, **({} if guard is None else {"pass_fds": (guard,)}))
    if check and result.returncode:
        _refuse("the capped parent could not be configured")
    return result


@dataclass(frozen=True)
class _SeatOwner:
    unit: str
    launch_class: str
    pid: int
    start_time: int
    boot_id: str
    pid_namespace_inode: int | None = None
    pid_namespace_device: int | None = None


def _boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def _pid_namespace_identity() -> tuple[int, int]:
    info = Path("/proc/self/ns/pid").stat()
    return info.st_dev, info.st_ino


def _owner_stat(pid: int) -> tuple[str, int]:
    # comm (field 2) may contain spaces and parentheses. Start time is field 22.
    fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
    return fields[0].decode("ascii"), int(fields[19])


def _owner_state(owner: _SeatOwner, boot_id: str) -> str:
    identity = (owner.pid_namespace_device, owner.pid_namespace_inode)
    # A legacy record does not identify the namespace in which its PID is valid.
    if owner.boot_id != boot_id or None in identity:
        return "unknown"
    try:
        if identity != _pid_namespace_identity():
            return "unknown"
    except OSError:
        return "unknown"
    try:
        state, start_time = _owner_stat(owner.pid)
    except FileNotFoundError:
        # A hidden proc entry is indistinguishable from an exited PID by path
        # alone. Ask the kernel whether the PID exists in this namespace.
        try:
            os.close(os.pidfd_open(owner.pid))
        except ProcessLookupError:
            return "dead"
        except (AttributeError, OSError, OverflowError):
            pass
        return "unknown"
    except (OSError, ValueError, IndexError):
        return "unknown"
    return "dead" if start_time != owner.start_time or state in {"Z", "X"} else "live"


@contextmanager
def _owner_directory(*, create: bool = False):
    runtime = _runtime_dir()
    base = _open_memory_parent(runtime)
    try:
        if os.fstat(base).st_uid != os.geteuid():
            _refuse("the user manager runtime directory has another owner")
        name = "phase-loop-seat-owners"
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=base)
            except FileExistsError:
                pass
        directory = os.open(name, _DIRECTORY_FLAGS | os.O_NOFOLLOW, dir_fd=base)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                _refuse("the seat owner directory is not private")
            yield directory
        finally:
            os.close(directory)
    finally:
        os.close(base)


@contextmanager
def _register_owner(directory: int, owner: _SeatOwner):
    # Import locking only on owner-record paths so jail identity reads stay fixed.
    from .file_lock import acquire_exclusive

    # Publish only a complete record, with its lock already held. No name is
    # replaced, and helper processes inherit the same open file description.
    temp = f".{owner.unit}.{os.urandom(8).hex()}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o600, dir_fd=directory)
    try:
        try:
            acquire_exclusive(fd)
            os.fchmod(fd, 0o600)
            body = json.dumps(asdict(owner), allow_nan=False).encode("ascii")
            if os.write(fd, body) != len(body):
                _refuse("the seat owner record could not be written")
            os.link(temp, owner.unit, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _open_owner(directory: int, unit: str):
    if not _ISOLATED_UNIT.fullmatch(unit):
        _refuse("the seat owner record name is invalid")
    try:
        fd = os.open(unit, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=directory)
    except FileNotFoundError:
        yield None
        return
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > _DIAGNOSTIC_CAP):
            _refuse("the seat owner record is not private")
        yield fd
    finally:
        os.close(fd)


def _read_owner(fd: int, unit: str) -> _SeatOwner:
    raw = _pread_fd_bounded(fd, _DIAGNOSTIC_CAP, 0)
    if raw is None:
        _refuse("the seat owner record is invalid")
    try:
        body = _loads_strict(raw)
        if not isinstance(body, dict):
            _refuse("the seat owner record is invalid")
        owner = _SeatOwner(**body)
        launch_class = _LaunchClass(owner.launch_class)
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        _refuse("the seat owner record is invalid", exc)
    if (owner.unit != unit or _ISOLATED_UNIT.fullmatch(unit)[1] != _CLASS_TAGS[launch_class]
            or type(owner.pid) is not int or owner.pid <= 0
            or type(owner.start_time) is not int or owner.start_time <= 0
            or not isinstance(owner.boot_id, str)
            or (owner.pid_namespace_inode is not None and
                (type(owner.pid_namespace_inode) is not int or owner.pid_namespace_inode <= 0))
            or (owner.pid_namespace_device is not None and
                (type(owner.pid_namespace_device) is not int or owner.pid_namespace_device < 0))):
        _refuse("the seat owner record is invalid")
    return owner


def _same_record(directory: int, fd: int, unit: str) -> bool:
    try:
        return os.path.samestat(os.fstat(fd), os.stat(unit, dir_fd=directory, follow_symlinks=False))
    except FileNotFoundError:
        return False


def _stale_owner_temp(info: os.stat_result, cutoff: float) -> bool:
    # A second link can be the published record, which has its own lock protocol.
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1 and info.st_mtime < cutoff)


def _remove_stale_owner_temp(directory: int, name: str, cutoff: float) -> None:
    from .file_lock import acquire_exclusive

    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not _stale_owner_temp(info, cutoff):
            return
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=directory)
        try:
            acquire_exclusive(fd, blocking=False)
            # The writer can update or unlink the file between stat and flock.
            if _stale_owner_temp(os.fstat(fd), cutoff) and _same_record(directory, fd, name):
                os.unlink(name, dir_fd=directory)
        finally:
            os.close(fd)
    except (FileNotFoundError, BlockingIOError):
        pass


@contextmanager
def _scope_setup_guard(parent: _Parent):
    if parent.record is None:
        yield None
        return
    import fcntl

    with _owner_directory() as directory, _open_owner(directory, parent.unit) as fd:
        if fd is None:
            _refuse("the live seat owner record is unavailable")
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if not _same_record(directory, fd, parent.unit) or _read_owner(fd, parent.unit) != parent.record:
            _refuse("the live seat owner record changed")
        yield fd


def _remaining_timeout(deadline: float, what: str) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        _refuse(f"{what} timed out")
    return remaining


def _unit_status(unit: str, *, deadline: float | None = None) -> dict[str, str]:
    kwargs: dict[str, object] = {"capture": True, "check": False}
    if deadline is not None:
        kwargs["timeout"] = _remaining_timeout(deadline, "the capped parent status check")
    result = _systemctl("show", "--property=LoadState,ActiveState,Job", unit, **kwargs)
    fields = dict(line.split("=", 1) for line in result.stdout.decode().splitlines() if "=" in line)
    if (not {"LoadState", "ActiveState", "Job"} <= fields.keys()
            or (result.returncode and fields["LoadState"] != "not-found")):
        _refuse("the capped parent status is unavailable")
    return fields


def _settled_unit(unit: str, *, deadline: float | None = None) -> dict[str, str]:
    effective = time.monotonic() + 5.0 if deadline is None else deadline
    while True:
        status = _unit_status(unit, deadline=deadline)
        if deadline is not None and time.monotonic() > deadline:
            _refuse("the capped parent collection timed out")
        if not status["Job"]:
            return status
        remaining = effective - time.monotonic()
        if remaining <= 0.0:
            _refuse("the capped parent still has a pending systemd job")
        time.sleep(min(0.05, remaining))


def _lstat_if_present(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _owned_dropins(unit: str, *, deadline: float | None = None) -> Path:
    """Revert only exact runtime control overrides from the cap setup."""
    kwargs: dict[str, object] = {"capture": True}
    if deadline is not None:
        kwargs["timeout"] = _remaining_timeout(deadline, "the user manager unit path lookup")
    result = _systemctl("show", "--property=UnitPath", "--value", **kwargs)
    paths = [Path(part) for part in shlex.split(result.stdout.decode())]
    runtime = _runtime_dir() / "systemd/user.control"
    if runtime not in paths or not all(path.is_absolute() for path in paths):
        _refuse("the user manager unit paths are unavailable")
    names = {f"50-{prop.partition('=')[0]}.conf"
             for prop in _parent_properties(DEFAULT_CAPS, (), ())}
    for path in paths:
        if _lstat_if_present(path / unit) is not None:
            _refuse("the capped parent has a unit fragment")
        dropins = path / (unit + ".d")
        info = _lstat_if_present(dropins)
        if info is None:
            continue
        if path != runtime or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            _refuse("the capped parent has overrides outside its owned caps")
        for entry in dropins.iterdir():
            info = entry.lstat()
            if entry.name not in names or not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                _refuse("the capped parent has overrides outside its owned caps")
    return runtime / (unit + ".d")


def _collect_owner(directory: int, fd: int, unit: str) -> None:
    if not _same_record(directory, fd, unit):
        return
    dropins = _owned_dropins(unit)
    status = _settled_unit(unit)
    if status["LoadState"] != "not-found":
        result = _systemctl("stop", unit, check=False, guard=fd)
        status = _settled_unit(unit)
        if result.returncode and status["LoadState"] != "not-found":
            _refuse("the capped parent could not be stopped")
    if status["ActiveState"] != "inactive":
        _refuse("the capped parent is still active")
    try:
        cg = _open_memory_parent(_seat_slice_chain(unit)[-1])
    except FileNotFoundError:
        pass
    else:
        try:
            if "populated 0" not in _memory_file(cg, "cgroup.events").splitlines():
                _refuse("the capped parent is still populated")
        finally:
            os.close(cg)
    if _lstat_if_present(dropins) is not None:
        _systemctl("--no-reload", "revert", unit, guard=fd)
        if _lstat_if_present(dropins) is not None:
            _refuse("the capped parent's runtime overrides remain")
    try:
        os.unlink(unit, dir_fd=directory)
    except FileNotFoundError:
        pass


_OWNER_ERRORS = (CapsUnavailable, OSError, ValueError, IndexError, subprocess.SubprocessError)


def _reap_dead_seats(launch_class: _LaunchClass | None = None, *, dry_run: bool = False
                     ) -> dict[str, int]:
    """Scan only exact records in this user manager. Failures are advisory."""
    counts = {"stale": 0, "unknown": 0}
    if sys.platform != "linux":
        return counts
    from .file_lock import acquire_exclusive

    log = logging.getLogger(__name__)
    try:
        with _owner_directory() as directory:
            boot_id = _boot_id()
            cutoff = time.time() - _OWNER_TEMP_MIN_AGE_S
            for unit in os.listdir(directory):
                temporary = _OWNER_TEMP.fullmatch(unit)
                match = temporary or _ISOLATED_UNIT.fullmatch(unit)
                if not match or (launch_class is not None and match[1] != _CLASS_TAGS[launch_class]):
                    continue
                try:
                    if temporary:
                        if not dry_run:
                            _remove_stale_owner_temp(directory, unit, cutoff)
                        continue
                    with _open_owner(directory, unit) as fd:
                        if fd is None:
                            continue
                        owner = _read_owner(fd, unit)
                        state = _owner_state(owner, boot_id)
                        if state == "dead":
                            if not dry_run:
                                # Skip in-flight setup and concurrent collectors.
                                # Never take an exclusive lock on a live owner.
                                acquire_exclusive(fd, blocking=False)
                                if (not _same_record(directory, fd, unit)
                                        or _read_owner(fd, unit) != owner):
                                    continue
                                _collect_owner(directory, fd, unit)
                            counts["stale"] += 1
                        elif state == "unknown":
                            counts["unknown"] += 1
                except BlockingIOError:
                    continue
                except _OWNER_ERRORS as exc:
                    counts["unknown"] += 1
                    log.warning("seat owner sweep could not inspect or collect %s: %s", unit, exc)
    except FileNotFoundError:
        pass
    except _OWNER_ERRORS as exc:
        counts["unknown"] += 1
        log.warning("seat owner sweep is unavailable: %s", exc)
    return counts


def _parent_properties(caps: SeatResourceCaps, devices: Sequence[str], carved: Sequence[Path]) -> list[str]:
    properties = [
        f"MemoryMax={caps.memory_max_bytes}", "MemorySwapMax=0",
        f"CPUWeight={caps.cpu_weight}",
        f"CPUQuota={caps.cpu_max_percent}%", f"IOWeight={caps.io_weight}",
        f"TasksMax={caps.pids_max}",
        # A stopped slice keeps its runtime drop-ins. Replace the previous I/O
        # device list in the same set-property call when the slice is reused.
        "IOReadBandwidthMax=", "IOWriteBandwidthMax=", "IOReadIOPSMax=", "IOWriteIOPSMax=",
    ]
    for device in devices:
        # systemd's resource-control properties take a device-node path.  The
        # kernel readback remains bound to the canonical MAJ:MIN.
        systemd_device = _DEV_BLOCK / device
        properties.extend((
            f"IOReadBandwidthMax={systemd_device} {caps.io_max.rbps}",
            f"IOWriteBandwidthMax={systemd_device} {caps.io_max.wbps}",
            f"IOReadIOPSMax={systemd_device} {caps.io_max.riops}",
            f"IOWriteIOPSMax={systemd_device} {caps.io_max.wiops}",
        ))
    return properties


def _helper_failure(process: "subprocess.Popen[bytes]", diagnostic_bytes: bytes) -> str:
    """Return only the helper's bounded, purpose-built failure diagnostic."""
    diagnostic = diagnostic_bytes.decode("utf-8", "replace").strip()
    _kind, _separator, diagnostic = diagnostic.partition("\n")
    stderr = ""
    if process.stderr is not None:
        captured = process.stderr.read(_DIAGNOSTIC_CAP)
        if isinstance(captured, bytes):
            captured = captured.decode("utf-8", "replace")
        if isinstance(captured, str) and captured.startswith("seat cap attestation failed:"):
            stderr = captured.strip()
    if stderr:
        return f"child stderr: {stderr}"
    if diagnostic:
        return f"child diagnostic: {diagnostic}"
    return ""


def _setup_lock_name(unit: str) -> str:
    return f"{unit}.setup.lock"


def _unit_state_name(unit: str) -> str:
    return f"{unit}.state.json"


def _hold_lock_name(unit: str, generation: str) -> str:
    return f"{unit}.{generation}.hold.lock"


def _reclaim_cursor_name(unit: str) -> str:
    return f"{unit}.reclaim.cursor"


def _is_hold_lock_for(unit: str, name: str) -> str | None:
    prefix = f"{unit}."
    suffix = ".hold.lock"
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    generation = name[len(prefix):-len(suffix)]
    return generation if _GEN_ID_RE.fullmatch(generation) else None


def _acquire_flock_with_deadline(fd: int, lock_op: int, deadline: float | None, *, what: str) -> None:
    import fcntl
    if deadline is None:
        fcntl.flock(fd, lock_op)
        return
    while True:
        try:
            fcntl.flock(fd, lock_op | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                _refuse(f"{what} timed out")
            time.sleep(min(0.02, remaining))


def _open_private_lock(directory: int, name: str) -> int:
    fd = os.open(
        name,
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0),
        0o600,
        dir_fd=directory,
    )
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            _refuse("the capped parent coordination file is not private")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _nonscoped_setup_lock(unit: str, *, mode: Literal["launch", "collect"] = "launch",
                          deadline: float | None = None):
    if not _LEGACY_UNIT.fullmatch(unit):
        _refuse("the capped parent unit is invalid")
    active: dict[str, tuple[str, int, int, int]] | None = getattr(_ACTIVE_NONSCOPED_UNITS, "units", None)
    if active is None:
        active = {}
        _ACTIVE_NONSCOPED_UNITS.units = active
    existing = active.get(unit)
    if existing is not None:
        existing_mode, depth, existing_dir, existing_fd = existing
        # Collection on the same thread/key must never reenter an in-flight setup lock;
        # nested same-key launches reuse the already-held flock without opening a second FD.
        if mode == "collect" or existing_mode == "collect":
            _refuse("reentrant non-scoped seat cap operation on the same seat key")
        active[unit] = (existing_mode, depth + 1, existing_dir, existing_fd)
        try:
            yield existing_dir, existing_fd
        finally:
            active[unit] = (existing_mode, depth, existing_dir, existing_fd)
        return
    if active:
        # Never acquire a second non-scoped unit's setup lock while holding another unit's
        # setup lock on the same thread; prevents ABBA deadlock across nested hooks.
        _refuse("nested non-scoped seat cap operation across seat keys is not allowed")
    import fcntl
    with _parent_unit_lock(unit, deadline=deadline):
        with _owner_directory(create=True) as directory:
            lock_name = _setup_lock_name(unit)
            while True:
                fd = _open_private_lock(directory, lock_name)
                try:
                    _acquire_flock_with_deadline(
                        fd, fcntl.LOCK_EX, deadline, what="the capped parent setup lock",
                    )
                    if _same_record(directory, fd, lock_name):
                        break
                except BaseException:
                    os.close(fd)
                    raise
                os.close(fd)
            active[unit] = (mode, 1, directory, fd)
            try:
                yield directory, fd
            finally:
                active.pop(unit, None)
                os.close(fd)


def _read_unit_state(directory: int, unit: str) -> dict[str, object] | None:
    name = _unit_state_name(unit)
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0),
            dir_fd=directory,
        )
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > _STATE_CAP):
            _refuse("the capped parent state file is unsafe")
        raw = _read_fd_bounded(fd, _STATE_CAP)
        if raw is None:
            _refuse("the capped parent state file is too large")
    finally:
        os.close(fd)
    try:
        data = _loads_strict(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        _refuse("the capped parent state file is malformed", exc)
    allowed = {"unit", "generation", "digest", "next_child", "settle_required", "shared"}
    if not isinstance(data, dict) or set(data) != allowed or data.get("unit") != unit:
        _refuse("the capped parent state file is invalid")
    generation = data["generation"]
    digest = data["digest"]
    next_child = data["next_child"]
    settle_required = data["settle_required"]
    shared = data["shared"]
    if (type(next_child) is not int or next_child < 1
            or type(settle_required) is not bool or type(shared) is not bool):
        _refuse("the capped parent state file is invalid")
    if generation is None and digest is None:
        return data
    if (isinstance(generation, str) and _GEN_ID_RE.fullmatch(generation)
            and isinstance(digest, str) and _SHA256_HEX_RE.fullmatch(digest)):
        return data
    _refuse("the capped parent state file is invalid")


def _generation_was_shared(unit: str, generation: str) -> bool:
    """Return True if another process/attempt joined or replaced ``generation`` (fail-closed)."""
    try:
        with _owner_directory() as directory:
            state = _read_unit_state(directory, unit)
    except _OWNER_ERRORS:
        return True
    if state is None or state["generation"] != generation:
        return True
    return bool(state["shared"])


def _write_unit_state(directory: int, unit: str, *, generation: str | None,
                      digest: str | None, next_child: int,
                      settle_required: bool, shared: bool = False) -> None:
    payload = json.dumps(
        {
            "unit": unit,
            "generation": generation,
            "digest": digest,
            "next_child": next_child,
            "settle_required": settle_required,
            "shared": shared,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")
    temp = f".{unit}.state.{os.urandom(8).hex()}"
    fd = os.open(
        temp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    replaced = False
    try:
        try:
            os.fchmod(fd, 0o600)
            written = 0
            while written < len(payload):
                chunk = os.write(fd, payload[written:])
                if chunk <= 0:
                    _refuse("the capped parent state file could not be written")
                written += chunk
        finally:
            os.close(fd)
        os.replace(temp, _unit_state_name(unit), src_dir_fd=directory, dst_dir_fd=directory)
        replaced = True
    finally:
        if not replaced:
            try:
                os.unlink(temp, dir_fd=directory)
            except OSError:
                pass


def _open_hold_lock_shared(directory: int, unit: str, generation: str) -> int:
    import fcntl
    name = _hold_lock_name(unit, generation)
    fd = _open_private_lock(directory, name)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if not _same_record(directory, fd, name):
            _refuse("the capped parent hold lock changed")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _hold_lock_is_live(directory: int, unit: str, generation: str) -> bool:
    import fcntl
    name = _hold_lock_name(unit, generation)
    try:
        fd = os.open(
            name,
            os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0),
            dir_fd=directory,
        )
    except FileNotFoundError:
        return False
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            _refuse("the capped parent hold lock is unsafe")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def _probe_and_unlink_hold_lock(directory: int, name: str) -> bool:
    import fcntl
    try:
        fd = os.open(
            name,
            os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0),
            dir_fd=directory,
        )
    except FileNotFoundError:
        return True
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            _refuse("the capped parent hold lock is unsafe")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        if _same_record(directory, fd, name):
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
        return True
    finally:
        os.close(fd)


def _read_reclaim_cursor(directory: int, unit: str) -> str | None:
    log = logging.getLogger(__name__)
    name = _reclaim_cursor_name(unit)
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0),
            dir_fd=directory,
        )
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning("seat resource-cap reclaim cursor read failed for %s (%s): %s", unit, name, exc)
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > _CURSOR_CAP):
            log.warning("seat resource-cap reclaim cursor is unsafe for %s (%s)", unit, name)
            return None
        raw = _read_fd_bounded(fd, _CURSOR_CAP)
        if raw is None:
            log.warning("seat resource-cap reclaim cursor is too large for %s (%s)", unit, name)
            return None
        value = raw.decode("utf-8").strip()
        if _is_hold_lock_for(unit, value) is None:
            log.warning("seat resource-cap reclaim cursor is invalid for %s (%s)", unit, name)
            return None
        return value
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        log.warning("seat resource-cap reclaim cursor read failed for %s (%s): %s", unit, name, exc)
        return None
    finally:
        os.close(fd)


def _write_reclaim_cursor(directory: int, unit: str, value: str | None) -> None:
    log = logging.getLogger(__name__)
    name = _reclaim_cursor_name(unit)
    if value is None:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("seat resource-cap reclaim cursor unlink failed for %s (%s): %s",
                        unit, name, exc)
        return
    temp = f".{unit}.cursor.{os.urandom(8).hex()}"
    replaced = False
    fd: int | None = None
    try:
        payload = (value + "\n").encode("ascii")
        fd = os.open(
            temp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )
        os.fchmod(fd, 0o600)
        written = 0
        while written < len(payload):
            chunk = os.write(fd, payload[written:])
            if chunk <= 0:
                raise OSError(errno.EIO, "short write updating reclaim cursor")
            written += chunk
        os.close(fd)
        fd = None
        os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        replaced = True
    except (OSError, ValueError) as exc:
        log.warning("seat resource-cap reclaim cursor update failed for %s (%s): %s",
                    unit, name, exc)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if not replaced:
            try:
                os.unlink(temp, dir_fd=directory)
            except OSError:
                pass


def _reclaim_stale_hold_locks(directory: int, unit: str, active_generation: str | None, *,
                              limit: int = _HOLD_RECLAIM_LIMIT,
                              deadline: float | None = None) -> None:
    """Bounded cross-process round-robin sweep of non-current hold lock files.

    Must be called under ``.setup.lock``. All cursor and sweep I/O failures are
    logged and contained so advisory bookkeeping never interrupts acquisition,
    release, or collection. Forward progress across short-lived processes holds
    whenever cursor persistence succeeds. When ``deadline`` is supplied, the
    sweep yields promptly once expired so advisory work cannot overrun callers.
    """
    if deadline is not None and time.monotonic() >= deadline:
        return
    log = logging.getLogger(__name__)
    try:
        candidates = sorted(
            entry for entry in os.listdir(directory)
            if (gen := _is_hold_lock_for(unit, entry)) is not None and gen != active_generation
        )
    except OSError as exc:
        log.warning("seat resource-cap hold-lock sweep failed for %s: %s", unit, exc)
        return
    if deadline is not None and time.monotonic() >= deadline:
        return
    if not candidates:
        _write_reclaim_cursor(directory, unit, None)
        return
    cursor = _read_reclaim_cursor(directory, unit)
    start = 0
    if cursor is not None:
        for index, candidate in enumerate(candidates):
            if candidate > cursor:
                start = index
                break
    order = candidates[start:] + candidates[:start]
    batch = order[:max(1, limit)]
    remaining = len(candidates) > len(batch)
    last_inspected: str | None = None
    for name in batch:
        if deadline is not None and time.monotonic() >= deadline:
            remaining = True
            break
        last_inspected = name
        try:
            if not _probe_and_unlink_hold_lock(directory, name):
                remaining = True
        except (CapsUnavailable, OSError) as exc:
            remaining = True
            log.warning("seat resource-cap hold-lock reclaim skipped %s: %s", name, exc)
    if deadline is not None and time.monotonic() >= deadline:
        return
    _write_reclaim_cursor(directory, unit, last_inspected if remaining else None)


def _verify_unit_quiescent(unit: str, *, deadline: float, require_empty_cgroup: bool) -> None:
    """Confirm no systemd job, active slice, or (when fenced) populated cgroup remains."""
    status = _settled_unit(unit, deadline=deadline)
    if status["ActiveState"] != "inactive":
        _refuse("the capped parent is still active")
    if require_empty_cgroup:
        has_cg, populated = _cgroup_presence(unit)
        if has_cg and populated:
            _refuse("the capped parent is still populated")


def _acquire_nonscoped_parent(unit: str, digest: str, owner: object | None,
                              caps: SeatResourceCaps, devices: Sequence[str],
                              carved: Sequence[Path], *, child: bool,
                              attempt: _SeatMemoryAttempt | None,
                              directory: int,
                              setup_lock_fd: int) -> tuple[_Parent, str | None]:
    state = _read_unit_state(directory, unit)
    next_child = 1 if state is None else int(state["next_child"])
    live_gen = None if state is None else state["generation"]
    live_digest = None if state is None else state["digest"]
    settle_required = False if state is None else bool(state["settle_required"])
    state_shared = False if state is None else bool(state["shared"])
    is_live = isinstance(live_gen, str) and _hold_lock_is_live(directory, unit, live_gen)

    cached = _PARENTS.get(unit)
    if cached is not None and (not is_live or cached.generation != live_gen):
        del _PARENTS[unit]
        cached = None

    if is_live:
        assert isinstance(live_gen, str) and isinstance(live_digest, str)
        if live_digest != digest:
            _refuse("a second independent capped parent was requested")
        if not _realized_parent_ready(unit, carved):
            _refuse("the host does not provide delegated seat controllers")
        if cached is None:
            # Foreign process joining an occupied generation: always persist shared=True
            # so any other process's memory observer invalidates exclusive attribution.
            hold_fd = _open_hold_lock_shared(directory, unit, live_gen)
            try:
                _write_unit_state(
                    directory, unit, generation=live_gen, digest=live_digest,
                    next_child=next_child + 1 if child else next_child,
                    settle_required=False, shared=True,
                )
            except BaseException:
                os.close(hold_fd)
                raise
            parent = _Parent(
                unit=unit, digest=digest, owner=owner, fresh=False,
                generation=live_gen, hold_fd=hold_fd,
            )
            parent.shared.set()
            _PARENTS[unit] = parent
        else:
            cross_owner = child and cached.owner is not owner
            new_shared = state_shared or cross_owner
            if child or new_shared != state_shared:
                _write_unit_state(
                    directory, unit, generation=live_gen, digest=live_digest,
                    next_child=next_child + 1 if child else next_child,
                    settle_required=False, shared=new_shared,
                )
            parent = cached
        parent.refs += 1
        if not child:
            return parent, None
        if parent.owner is not owner:
            parent.shared.set()
        parent.children = next_child
        return parent, f"{unit.removesuffix('.slice')}-{next_child}.scope"

    dead_generation = live_gen is not None
    if state is not None:
        _verify_unit_quiescent(
            unit,
            deadline=time.monotonic() + _ATTEST_TIMEOUT_S,
            require_empty_cgroup=(settle_required or dead_generation),
        )
    fresh = attempt is not None and _memory_parent_absent(unit)
    new_gen = os.urandom(16).hex()
    hold_fd = _open_hold_lock_shared(directory, unit, new_gen)
    unit_start_attempted = False
    properties = _parent_properties(caps, devices, carved)
    try:
        # Write-ahead recovery intent before submitting systemd property/start jobs.
        _write_unit_state(
            directory, unit, generation=None, digest=None,
            next_child=next_child, settle_required=True, shared=False,
        )
        _systemctl("set-property", "--runtime", unit, *properties, guard=setup_lock_fd)
        unit_start_attempted = True
        _systemctl("start", unit, guard=setup_lock_fd)
        if not _realized_parent_ready(unit, carved):
            _refuse("the host does not provide delegated seat controllers")
        _write_unit_state(
            directory, unit, generation=new_gen, digest=digest,
            next_child=next_child + 1 if child else next_child,
            settle_required=False, shared=False,
        )
    except BaseException:
        try:
            os.close(hold_fd)
        except OSError:
            pass
        try:
            _probe_and_unlink_hold_lock(directory, _hold_lock_name(unit, new_gen))
        except (CapsUnavailable, OSError):
            pass
        if unit_start_attempted:
            try:
                stop_result = _systemctl("stop", unit, check=False, guard=setup_lock_fd)
                if stop_result is not None and getattr(stop_result, "returncode", 0):
                    logging.getLogger(__name__).warning(
                        "unready seat resource-cap parent collection failed for %s (returncode=%s)",
                        unit, stop_result.returncode,
                    )
            except (CapsUnavailable, OSError, subprocess.SubprocessError) as stop_exc:
                logging.getLogger(__name__).warning(
                    "unready seat resource-cap parent collection failed for %s: %s",
                    unit, stop_exc,
                )
        # Keep settle_required=True on disk so the next launch verifies quiescence.
        _reclaim_stale_hold_locks(directory, unit, active_generation=None)
        raise

    parent = _Parent(
        unit=unit, digest=digest, owner=owner, fresh=fresh,
        generation=new_gen, hold_fd=hold_fd,
    )
    _PARENTS[unit] = parent
    _reclaim_stale_hold_locks(directory, unit, active_generation=new_gen)
    parent.refs += 1
    if not child:
        return parent, None
    parent.children = next_child
    return parent, f"{unit.removesuffix('.slice')}-{next_child}.scope"


def _acquire_parent(seat_key: str, caps: SeatResourceCaps, devices: Sequence[str],
                    carved: Sequence[Path], *, child: bool,
                    setup_directory: int | None = None,
                    setup_lock_fd: int | None = None) -> tuple[_Parent, str | None]:
    digest = caps_sha256(caps)
    attempt = _CURRENT_MEMORY_ATTEMPT.get()
    owner = None if attempt is None else attempt.identity
    scope = _CURRENT_SEAT_SCOPE.get()
    unit = scope.unit if scope is not None else f"phase-loop-seat-{_unit_key(seat_key)}.slice"
    if scope is None:
        if setup_directory is not None and setup_lock_fd is not None:
            return _acquire_nonscoped_parent(
                unit, digest, owner, caps, devices, carved,
                child=child, attempt=attempt, directory=setup_directory,
                setup_lock_fd=setup_lock_fd,
            )
        with _nonscoped_setup_lock(unit, mode="launch") as (directory, lock_fd):
            return _acquire_nonscoped_parent(
                unit, digest, owner, caps, devices, carved,
                child=child, attempt=attempt, directory=directory,
                setup_lock_fd=lock_fd,
            )
    with _parent_unit_lock(unit):
        parent = _PARENTS.get(unit)
        if parent is None:
            fresh = attempt is not None and _memory_parent_absent(unit)
            parent = _Parent(unit=unit, digest=digest, owner=owner, fresh=fresh)
            properties = _parent_properties(caps, devices, carved)
            pid = os.getpid()
            _state, start_time = _owner_stat(pid)
            device, inode = _pid_namespace_identity()
            parent.record = _SeatOwner(
                unit, scope.launch_class.value, pid, start_time, _boot_id(),
                pid_namespace_inode=inode, pid_namespace_device=device,
            )
            with _owner_directory(create=True) as directory, _register_owner(directory, parent.record) as fd:
                try:
                    _systemctl("set-property", "--runtime", unit, *properties, guard=fd)
                    _systemctl("start", unit, guard=fd)
                    if not _realized_parent_ready(unit, carved):
                        _refuse("the host does not provide delegated seat controllers")
                except BaseException:
                    _collect_with_warning(directory, fd, unit)
                    raise
            _PARENTS[unit] = parent
        elif parent.digest != digest:
            _refuse("a second independent capped parent was requested")
        elif not _realized_parent_ready(parent.unit, carved):
            _refuse("the host does not provide delegated seat controllers")
        parent.refs += 1
        if not child:
            return parent, None
        if parent.owner is not owner:
            parent.shared.set()
        parent.children += 1
        return parent, f"{parent.unit.removesuffix('.slice')}-{parent.children}.scope"


def _collect_with_warning(directory: int, fd: int, unit: str) -> None:
    try:
        _collect_owner(directory, fd, unit)
    except _OWNER_ERRORS as exc:
        logging.getLogger(__name__).warning("seat resource-cap parent collection failed for %s: %s",
                                            unit, exc)


def _close_parent_hold_fd(parent: _Parent) -> None:
    fd = parent.hold_fd
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
        finally:
            parent.hold_fd = None


def _release_nonscoped_parent(parent: _Parent, directory: int, setup_lock_fd: int) -> None:
    unit = parent.unit
    log = logging.getLogger(__name__)
    if parent.refs <= 0:
        return
    parent.refs -= 1
    if parent.refs > 0:
        return
    if _PARENTS.get(unit) is parent:
        del _PARENTS[unit]
    _close_parent_hold_fd(parent)
    generation = parent.generation
    active_gen: str | None = None
    try:
        state = _read_unit_state(directory, unit)
        active_gen = None if state is None else state["generation"]
        next_child = 1 if state is None else int(state["next_child"])
        settle_required = False if state is None else bool(state["settle_required"])
        if generation is not None and active_gen == generation:
            if not _hold_lock_is_live(directory, unit, generation):
                # Write-ahead recovery intent before submitting systemd stop.
                try:
                    _write_unit_state(
                        directory, unit, generation=None, digest=None,
                        next_child=next_child, settle_required=True, shared=False,
                    )
                except (CapsUnavailable, OSError) as exc:
                    log.warning("seat resource-cap state update failed for %s: %s", unit, exc)
                stop_failed = False
                try:
                    stop_result = _systemctl("stop", unit, check=False, guard=setup_lock_fd)
                    if stop_result is not None and getattr(stop_result, "returncode", 0):
                        stop_failed = True
                        log.warning(
                            "seat resource-cap parent collection failed for %s (returncode=%s)",
                            unit, stop_result.returncode,
                        )
                except (CapsUnavailable, OSError, subprocess.SubprocessError) as exc:
                    stop_failed = True
                    log.warning("seat resource-cap parent collection failed for %s: %s", unit, exc)
                if not stop_failed and not settle_required:
                    try:
                        _write_unit_state(
                            directory, unit, generation=None, digest=None,
                            next_child=next_child, settle_required=False, shared=False,
                        )
                    except (CapsUnavailable, OSError) as exc:
                        log.warning("seat resource-cap state update failed for %s: %s", unit, exc)
                _probe_and_unlink_hold_lock(directory, _hold_lock_name(unit, generation))
                active_gen = None
        elif generation is not None:
            _probe_and_unlink_hold_lock(directory, _hold_lock_name(unit, generation))
    except _OWNER_ERRORS as exc:
        log.warning("seat resource-cap parent collection failed for %s: %s", unit, exc)
    _reclaim_stale_hold_locks(directory, unit, active_generation=active_gen)


def _release_parent(parent: _Parent, *, holding_setup_lock: bool = False,
                    setup_directory: int | None = None,
                    setup_lock_fd: int | None = None) -> None:
    unit = parent.unit
    if parent.record is None and (parent.generation is not None or parent.hold_fd is not None):
        if holding_setup_lock and setup_directory is not None and setup_lock_fd is not None:
            _release_nonscoped_parent(parent, setup_directory, setup_lock_fd)
            return
        try:
            with _nonscoped_setup_lock(unit, mode="launch") as (directory, lock_fd):
                _release_nonscoped_parent(parent, directory, lock_fd)
        except _OWNER_ERRORS as exc:
            # Ensure the hold FD never leaks even if the runtime directory disappeared.
            with _parent_unit_lock(unit):
                if parent.refs > 0:
                    parent.refs -= 1
                if parent.refs <= 0:
                    if _PARENTS.get(unit) is parent:
                        del _PARENTS[unit]
                    _close_parent_hold_fd(parent)
            logging.getLogger(__name__).warning(
                "seat resource-cap parent collection failed for %s: %s", unit, exc,
            )
        return
    with _parent_unit_lock(unit):
        if _PARENTS.get(unit) is not parent:
            return
        parent.refs -= 1
        if parent.refs:
            return
        del _PARENTS[unit]
        if parent.record is not None:
            from .file_lock import acquire_exclusive

            # The per-unit lock protects local reacquisition through final stop.
            # The record lock also coordinates with other processes.
            if parent.record.pid == os.getpid():
                try:
                    with _owner_directory() as directory, _open_owner(directory, unit) as fd:
                        if fd is not None:
                            acquire_exclusive(fd, blocking=False)
                            if _read_owner(fd, unit) == parent.record:
                                _collect_with_warning(directory, fd, unit)
                except FileNotFoundError:
                    pass
                except _OWNER_ERRORS as exc:
                    logging.getLogger(__name__).warning(
                        "seat resource-cap parent collection failed for %s: %s", unit, exc,
                    )
            return
        try:
            _systemctl("stop", unit)
        except CapsUnavailable:
            logging.getLogger(__name__).warning(
                "seat resource-cap parent collection failed for %s", unit,
            )


def _kill_parent_cgroup_or_unit(unit: str, *, deadline: float,
                                guard: int | None = None) -> bool:
    """Kill processes under ``unit`` via ``cgroup.kill`` or ``systemctl kill``."""
    cg_path = _seat_slice_chain(unit)[-1]
    try:
        cg_fd = _open_memory_parent(cg_path)
    except FileNotFoundError:
        cg_fd = None
    if cg_fd is not None:
        try:
            kill_fd = os.open("cgroup.kill", os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cg_fd)
            try:
                if os.write(kill_fd, b"1") == 1:
                    return True
            finally:
                os.close(kill_fd)
        except OSError as exc:
            if exc.errno not in {errno.ENOENT, errno.EACCES, errno.EPERM,
                                 errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENODEV}:
                _refuse("the capped parent cgroup could not be killed", exc)
        finally:
            os.close(cg_fd)
    timeout = _remaining_timeout(deadline, "killing the capped parent")
    result = _systemctl(
        "kill", "--signal=SIGKILL", unit, timeout=timeout, check=False, guard=guard,
    )
    if result is None or getattr(result, "returncode", 0) == 0:
        return True
    status = _unit_status(unit, deadline=deadline)
    if status["LoadState"] == "not-found" or status["ActiveState"] == "inactive":
        return False
    _refuse("the capped parent could not be killed")


def _cgroup_presence(unit: str) -> tuple[bool, bool]:
    """Return ``(exists, populated)`` for ``unit``'s slice cgroup directory."""
    try:
        cg_fd = _open_memory_parent(_seat_slice_chain(unit)[-1])
    except FileNotFoundError:
        return False, False
    try:
        events = _memory_file(cg_fd, "cgroup.events").splitlines()
        return True, "populated 0" not in events
    finally:
        os.close(cg_fd)


def kill_and_collect_capped_parent(seat_key: str, *,
                                   timeout_s: float = 15.0) -> ParentCollectionResult:
    """Forcibly kill and collect the deterministic non-scoped parent slice for ``seat_key``."""
    unit = capped_parent_unit(seat_key)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        raise ValueError("timeout_s must be a finite number in (0, 86400]")
    try:
        timeout_value = float(timeout_s)
    except OverflowError as exc:
        raise ValueError("timeout_s must be a finite number in (0, 86400]") from exc
    if not math.isfinite(timeout_value) or timeout_value <= 0.0 or timeout_value > _MAX_COLLECT_TIMEOUT_S:
        raise ValueError("timeout_s must be a finite number in (0, 86400]")
    deadline = time.monotonic() + timeout_value
    try:
        with _nonscoped_setup_lock(unit, mode="collect", deadline=deadline) as (directory, lock_fd):
            state = _read_unit_state(directory, unit)
            next_child = 1 if state is None else int(state["next_child"])
            had_state_generation = state is not None and state["generation"] is not None
            dropins = _owned_dropins(unit, deadline=deadline)
            has_dropins = _lstat_if_present(dropins) is not None
            _PARENTS.pop(unit, None)
            _write_unit_state(
                directory, unit, generation=None, digest=None,
                next_child=next_child, settle_required=True, shared=False,
            )
            status = _settled_unit(unit, deadline=deadline)
            has_cgroup, cgroup_populated = _cgroup_presence(unit)
            unit_exists = status["LoadState"] != "not-found" or status["ActiveState"] != "inactive"
            existed = unit_exists or has_dropins or has_cgroup or had_state_generation
            killed = False
            if status["ActiveState"] != "inactive" or cgroup_populated:
                killed = _kill_parent_cgroup_or_unit(unit, deadline=deadline, guard=lock_fd)
            if status["LoadState"] != "not-found" or status["ActiveState"] != "inactive":
                stop_res = _systemctl(
                    "stop", unit,
                    timeout=_remaining_timeout(deadline, "stopping the capped parent"),
                    check=False,
                    guard=lock_fd,
                )
                status = _settled_unit(unit, deadline=deadline)
                if (stop_res is not None and getattr(stop_res, "returncode", 0)
                        and status["LoadState"] != "not-found"):
                    _refuse("the capped parent could not be stopped")
            if status["ActiveState"] != "inactive":
                _refuse("the capped parent is still active")
            while True:
                has_cg, populated = _cgroup_presence(unit)
                if not has_cg or not populated:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    _refuse("the capped parent is still populated")
                time.sleep(min(0.05, remaining))
            if _lstat_if_present(dropins) is not None:
                _systemctl(
                    "--no-reload", "revert", unit,
                    timeout=_remaining_timeout(deadline, "reverting the capped parent"),
                    guard=lock_fd,
                )
                if _lstat_if_present(dropins) is not None:
                    _refuse("the capped parent's runtime overrides remain")
            if time.monotonic() > deadline:
                _refuse("the capped parent collection timed out")
            _write_unit_state(
                directory, unit, generation=None, digest=None,
                next_child=next_child, settle_required=False, shared=False,
            )
            _reclaim_stale_hold_locks(
                directory, unit, active_generation=None, deadline=deadline,
            )
            if time.monotonic() > deadline:
                _refuse("the capped parent collection timed out")
            return ParentCollectionResult(
                seat_key=seat_key, unit=unit, existed=existed, killed=killed, collected=True,
            )
    except CapsUnavailable as exc:
        _refused(str(exc), exc)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _refused("the capped parent could not be collected", exc)


def _proc_cgroup_of(pid: int) -> str:
    """The unified (``0::``) cgroup path of ``pid`` as the kernel reports it."""
    text = Path(f"/proc/{pid}/cgroup").read_text(encoding="ascii")
    unified = [line[3:] for line in text.splitlines() if line.startswith("0::")]
    if len(unified) != 1:
        raise ValueError("unified cgroup line unavailable")
    return unified[0]


def _systemctl_kill_fallback(unit: str):
    """The bounded ``systemctl --user kill`` used where the kernel has no ``cgroup.kill``."""
    runtime = _runtime_dir()
    manager_env = {**os.environ, "XDG_RUNTIME_DIR": str(runtime),
                   "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime / 'bus'}"}
    argv = [str(_SYSTEMCTL), "--user", "kill", "--signal=SIGKILL", unit]

    def fallback(timeout: float) -> None:
        from . import provider_tree_proof as _tree_proof
        _tree_proof.run_bounded(argv, timeout, env=manager_env)

    return fallback


def _witness_scope(pid: int, parent_unit: str, child_unit: str) -> _tree_proof.TreeProof:
    """Hold the launch scope's ``cgroup.events`` (and ``cgroup.kill``) for unreaped ``pid``.

    The caller has started no reaper, so ``pid`` names its own child throughout.  The
    path must be exactly the generated scope below the seat slice, before and after the
    descriptors are opened, and the scope must read ``populated 1``.
    """
    # Imported here, not at module level: the jail profile digest's import graph (which
    # loads this module) stays exactly its declared sources.
    from . import provider_tree_proof as _tree_proof
    scope = _seat_slice_chain(parent_unit)[-1] / child_unit
    expected = "/" + scope.relative_to(_CGROUP_ROOT).as_posix()
    first = _proc_cgroup_of(pid)
    if first != expected:
        _refuse("the launch cgroup is not the expected scope")
    directory = os.open(scope, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    events = kill = None
    try:
        events = os.open("cgroup.events", os.O_RDONLY | os.O_CLOEXEC, dir_fd=directory)
        try:
            kill = os.open("cgroup.kill", os.O_WRONLY | os.O_CLOEXEC, dir_fd=directory)
        except FileNotFoundError:
            kill = None
        try:
            populated = not _tree_proof.parse_events(os.pread(events, 4096, 0))
        except _tree_proof.ProofFault as exc:
            _refuse("the launch cgroup events are malformed", exc)
        if not populated:
            _refuse("the launch cgroup is not populated")
        if _proc_cgroup_of(pid) != first:
            _refuse("the launch cgroup changed while it was witnessed")
        return _tree_proof.TreeProof.cgroup(
            events, kill, unit=child_unit,
            kill_fallback=None if kill is not None else _systemctl_kill_fallback(child_unit),
        )
    except BaseException:
        for descriptor in (events, kill):
            if descriptor is not None:
                os.close(descriptor)
        raise
    finally:
        os.close(directory)


def _await_refused_child(process: "subprocess.Popen[bytes]") -> None:
    """Wait for the helper's cooperative exit after its gate closed, then escalate."""
    try:
        process.wait(timeout=_ATTEST_TIMEOUT_S)
        return
    except subprocess.TimeoutExpired:
        pass
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _drain_failed_post_spawn(process: "subprocess.Popen[bytes]",
                             proof: "_tree_proof.TreeProof | None",
                             *, unit: str,
                             budget_s: float = _POST_SPAWN_DRAIN_BUDGET_S) -> None:
    """Drain descendants via TreeProof, reap the child, and close its pipes."""
    log = logging.getLogger(__name__)
    if proof is not None:
        drain_deadline = time.monotonic() + budget_s
        try:
            proof.kill(drain_deadline)
            while not proof.wait(drain_deadline):
                if time.monotonic() >= drain_deadline:
                    log.warning("post-spawn child scope drain timed out for %s", unit)
                    break
        except BaseException as exc:
            log.warning("post-spawn child scope drain failed for %s: %s", unit, exc)
        try:
            if proof.close(drain_deadline) is False:
                log.warning("post-spawn witness close contended for %s", unit)
        except BaseException as exc:
            log.warning("post-spawn witness close failed for %s: %s", unit, exc)
    try:
        _await_refused_child(process)
    except BaseException as exc:
        log.warning("post-spawn child reap failed for %s: %s", unit, exc)
    for pipe in (process.stdin, process.stdout, process.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except BaseException:
                pass


def _attach_spawn_evidence(exc: BaseException,
                           evidence: CappedSpawnEvidence | None) -> BaseException:
    if evidence is not None:
        setattr(exc, "spawn_evidence", evidence)
    return exc


def _refused(reason: str, exc: BaseException | None = None, *,
             evidence: CappedSpawnEvidence | None = None):
    from . import seat_jail
    error = seat_jail.SeatSandboxRefused(CODE, reason)
    _attach_spawn_evidence(error, evidence)
    if exc is not None:
        raise error from exc
    raise error


def _close_fd_best_effort(fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def capped_popen(command, *, seat_key: str, before_spawn=None,
                 expected_caps_sha256: str | None = None,
                 **popen_kwargs) -> "subprocess.Popen[bytes]":
    """Start one local seat child below its seat-key parent and prove every cap.

    ``before_spawn`` (grok tool-surface contract v1, erratum 4), when given, is called once
    after every preflight check here and immediately before the child is created; a refusal
    before it creates no child and never calls it."""
    scope = _CURRENT_SEAT_SCOPE.get()
    attempt = _CURRENT_MEMORY_ATTEMPT.get()
    valid_seat_key = seat_key if isinstance(seat_key, str) and seat_key else None
    effective_caps_sha256: str | None = None
    parent_unit: str | None = (
        scope.unit if scope is not None
        else (capped_parent_unit(valid_seat_key) if valid_seat_key is not None else None)
    )
    helper_started = False

    def _evidence() -> CappedSpawnEvidence:
        return CappedSpawnEvidence(
            phase=(CappedSpawnPhase.AFTER_HELPER_START if helper_started
                   else CappedSpawnPhase.BEFORE_HELPER_START),
            helper_started=helper_started,
            seat_key=valid_seat_key,
            caps_sha256=effective_caps_sha256,
            parent_unit=parent_unit,
        )

    if valid_seat_key is None:
        _refused("a live seat key is required", evidence=_evidence())
    if scope is not None and scope.seat_key != seat_key:
        _refused("the launch seat key disagrees with its live seat scope", evidence=_evidence())
    if expected_caps_sha256 is not None and (
            not isinstance(expected_caps_sha256, str)
            or not _SHA256_HEX_RE.fullmatch(expected_caps_sha256)):
        _refused("expected caps digest is invalid", evidence=_evidence())

    parent: _Parent | None = None
    carved: tuple[Path, ...] = ()
    setup_directory: int | None = None
    setup_lock_fd: int | None = None
    process = None
    proof: _tree_proof.TreeProof | None = None
    child_unit: str | None = None
    observing = False
    read_fd: int | None = None
    diagnostic_read: int | None = None
    gate_write: int | None = None
    reaper_started = False

    with ExitStack() as lock_stack:
        try:
            caps = load_caps()
            effective_caps_sha256 = caps_sha256(caps)
            if expected_caps_sha256 is not None and effective_caps_sha256 != expected_caps_sha256:
                _refuse("effective caps digest does not match expected_caps_sha256")
            devices, carved = _device_plan(caps)
            if readiness_code() is not None:
                _refuse("the host does not provide delegated seat controllers")
            if scope is not None:
                with _parent_unit_lock(scope.unit):
                    if scope.parent is None:
                        scope.parent, _unused = _acquire_parent(
                            seat_key, caps, devices, carved, child=False,
                        )
                    elif scope.parent.digest != effective_caps_sha256:
                        _refuse("the live seat's caps record changed")
            else:
                assert parent_unit is not None
                setup_directory, setup_lock_fd = lock_stack.enter_context(
                    _nonscoped_setup_lock(parent_unit, mode="launch")
                )
            parent, child_unit = _acquire_parent(
                seat_key, caps, devices, carved, child=True,
                setup_directory=setup_directory, setup_lock_fd=setup_lock_fd,
            )
            assert child_unit is not None
            parent_unit = parent.unit
            if attempt is not None:
                attempt.retain(seat_key, parent, caps.memory_max_bytes)
            # systemd-run must reach the user manager, so it runs with the bus address; the
            # helper hands the target the exact caller-selected environment, read from a pipe
            # (never argv), so the target environment equals an uncapped launch's.
            selected = popen_kwargs.get("env")
            target_env = {os.fsdecode(key): os.fsdecode(value) for key, value in
                          (os.environ if selected is None else selected).items()}
            payload = json.dumps(target_env, sort_keys=True, separators=(",", ":"),
                                 allow_nan=False).encode()
            if len(payload) > _ENV_PAYLOAD_CAP:
                _refuse("the target environment is too large to hand over")
            runtime = _runtime_dir()
            popen_kwargs["env"] = {**target_env, "XDG_RUNTIME_DIR": str(runtime),
                                   "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime / 'bus'}"}
            with _scope_setup_guard(parent) as guard:
                effective_guard = guard if guard is not None else setup_lock_fd
                env_read = write_fd = diagnostic_write = gate_read = None
                try:
                    env_read, env_write = os.pipe()
                    try:
                        os.write(env_write, payload)
                    finally:
                        os.close(env_write)
                    read_fd, write_fd = os.pipe()
                    diagnostic_read, diagnostic_write = os.pipe()
                    # The helper execs the target only after this gate opens, and the parent opens it
                    # only once it holds the launch cgroup's witness.
                    gate_read, gate_write = os.pipe()
                    expected = json.dumps(_expected(caps, devices, carved), sort_keys=True,
                                          separators=(",", ":"), allow_nan=False)
                    helper = Path(__file__).with_name("seat_resource_caps_enter.py")
                    description = f"phase-loop seat {_unit_key(seat_key)}"
                    if parent.record is not None:
                        description += f" owner {parent.record.pid} start {parent.record.start_time}"
                    argv = [
                        str(_SYSTEMD_RUN), "--user", "--scope", "--quiet", "--collect",
                        f"--unit={child_unit}", f"--slice={parent.unit}",
                        # A fixed description: without one, systemd describes a scope by its full
                        # command line. Name the redacted seat key and isolated owner only.
                        f"--description={description}",
                        "--same-dir", "--",
                        "/usr/bin/python3", "-I", "-S", str(helper), "--attest-fd", str(write_fd),
                        "--env-fd", str(env_read), "--diagnostic-fd", str(diagnostic_write),
                        "--gate-fd", str(gate_read),
                        "--expected", expected, "--cgroup-root", str(_CGROUP_ROOT),
                        "--proc-cgroup", str(_PROC_CGROUP),
                        "--", *[os.fsdecode(item) for item in command],
                    ]
                    pass_fds = set(popen_kwargs.get("pass_fds", ()))
                    pass_fds.update((write_fd, env_read, diagnostic_write, gate_read))
                    if effective_guard is not None:
                        pass_fds.add(effective_guard)
                        expected_index = argv.index("--expected")
                        argv[expected_index:expected_index] = ["--setup-fd", str(effective_guard)]
                    popen_kwargs["pass_fds"] = tuple(sorted(pass_fds))
                    popen_kwargs.setdefault("close_fds", True)
                    observing = attempt is not None and attempt.reserve_scope(child_unit)
                    # The spawn hook stays the statement right before the one Popen.
                    try:
                        if before_spawn is not None:
                            before_spawn()
                        process = subprocess.Popen(argv, **popen_kwargs)
                        helper_started = True
                    except BaseException:
                        raise
                finally:
                    _close_fd_best_effort(write_fd)
                    _close_fd_best_effort(env_read)
                    _close_fd_best_effort(diagnostic_write)
                    _close_fd_best_effort(gate_read)
            try:
                readable, _, _ = select.select([read_fd], [], [], _ATTEST_TIMEOUT_S)
                attested = bool(readable and os.read(read_fd, 1) == b"1")
            finally:
                _close_fd_best_effort(read_fd)
                read_fd = None
            if not attested:
                _close_fd_best_effort(gate_write)
                gate_write = None
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                try:
                    diagnostic = os.read(diagnostic_read, _DIAGNOSTIC_CAP)
                finally:
                    _close_fd_best_effort(diagnostic_read)
                    diagnostic_read = None
                if diagnostic.startswith(b"controller_unavailable\n"):
                    _refuse("the host does not provide delegated seat controllers")
                detail = _helper_failure(process, diagnostic)
                suffix = f"; {detail}" if detail else ""
                _refuse(f"the child did not attest its effective caps{suffix}")
            _close_fd_best_effort(diagnostic_read)
            diagnostic_read = None
            from . import provider_tree_proof as _tree_proof
            try:
                proof = _witness_scope(process.pid, parent.unit, child_unit)
                _tree_proof.attach(process, proof)
                try:
                    os.write(gate_write, b"1")
                except BrokenPipeError:
                    _refuse("the capped child exited before its gate opened")
            except (CapsUnavailable, OSError, ValueError) as exc:
                _refuse("the launch cgroup could not be witnessed", exc)
            _close_fd_best_effort(gate_write)
            gate_write = None
            # Until the gate opens, finalization sees a pending reservation and cannot
            # publish a final sample. The telemetry seal never controls the gate.
            try:
                if observing:
                    attempt.started(child_unit, process)
                child_parent = parent

                def reap() -> None:
                    try:
                        process.wait()
                    finally:
                        _release_parent(child_parent)

                threading.Thread(
                    target=reap, daemon=True, name=f"seat-caps-{_unit_key(seat_key)}",
                ).start()
                reaper_started = True
                parent = None  # The child reaper now owns this reference.
                return process
            except (CapsUnavailable, OSError, ValueError, RuntimeError) as exc:
                _refuse("the capped launch handoff failed", exc)
        except BaseException as exc:
            # Close gate_write first so any helper waiting on gate_read exits cooperatively.
            _close_fd_best_effort(gate_write)
            gate_write = None
            _close_fd_best_effort(read_fd)
            read_fd = None
            _close_fd_best_effort(diagnostic_read)
            diagnostic_read = None
            if helper_started and process is not None and not reaper_started:
                _drain_failed_post_spawn(process, proof, unit=child_unit or (parent_unit or ""))
            if observing and attempt is not None and child_unit is not None and not reaper_started:
                try:
                    attempt.abandon_scope(child_unit)
                except BaseException:
                    pass
            if parent is not None:
                try:
                    _release_parent(
                        parent,
                        holding_setup_lock=(scope is None and setup_directory is not None
                                            and setup_lock_fd is not None),
                        setup_directory=setup_directory,
                        setup_lock_fd=setup_lock_fd,
                    )
                except BaseException:
                    pass
                parent = None
            from . import seat_jail
            from .seat_provider_compatibility import CompatibilityUnavailable
            if isinstance(exc, (seat_jail.SeatSandboxRefused, CompatibilityUnavailable)):
                _attach_spawn_evidence(exc, _evidence())
                raise
            if isinstance(exc, CapsUnavailable):
                _refused(str(exc), exc, evidence=_evidence())
            if isinstance(exc, (OSError, ValueError, subprocess.SubprocessError)):
                _refused("the capped launch could not start", exc, evidence=_evidence())
            raise


__all__ = [
    "SCHEMA", "CODE", "REQUIRED_CONTROLLERS", "MANAGED_RECORD", "IoMax",
    "SeatResourceCaps", "load_caps", "caps_sha256", "io_devices", "readiness_code",
    "CappedSpawnPhase", "CappedSpawnEvidence", "spawn_evidence_of",
    "ParentCollectionResult", "capped_parent_unit", "kill_and_collect_capped_parent",
    "capped_popen",
]
