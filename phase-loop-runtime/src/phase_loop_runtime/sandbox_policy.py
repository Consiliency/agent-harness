"""Where a review sandbox lives, and what it may reach.

The configured sandbox root is parsed as a location. Bare paths and
``host:path`` selections are record-only; URL schemes select placement backends.
The production non-local execution driver remains disabled, so a remote-looking
root does not establish that a seat executed remotely. Local staging and scratch
selection are independent of that recorded placement choice.

Every knob here is env-overridable and defaults to a working local setup. With nothing
configured there is no probe and no fallback decision, only a free-space check.

**Where the stage lands, and how much of it is kept, is sized to the filesystem it is on**
(agent-harness#1147). The invariant: sandbox staging and spawned-CLI scratch are never
RAM-backed while a disk-backed candidate is usable; otherwise they run in a typed DEGRADED
mode (:class:`ScratchLocation`, one warning, hard-clamped retention), or are refused under
``PHASE_LOOP_SANDBOX_REFUSE_RAM=1``. Caps and floors scale to the filesystem, which protects
a small disk as well as a tmpfs. "RAM-backed" is a Linux tmpfs/ramfs, identified by the
device serving the path in the mount table; macOS and Windows temp dirs count as disk.

Two named exceptions, each a typed :func:`child_scratch_env` decision: the agy
QUALIFICATION and capture jails keep their tmpfs ``/tmp`` and frozen env, because they are
qualification evidence (follow-up agent-harness#1179); and the Gemini HEARTBEAT seat's jail
mounts its own private ``/tmp`` (agent-harness#1181). Neither covers a bounded Gemini leg.

A seat reaches no private address unless the operator names it: ``[sandbox]
allow_private_endpoints`` in the user's ``advisor-boards.toml`` (:func:`egress_allowlist`).
No environment variable and no repository file can set it.

Environment overrides (all optional):

* ``PHASE_LOOP_SANDBOX_STAGING_DIR`` -- the local directory each round's ``pl-panel-*``
  scratch is created in. Honoured as given, even on a tmpfs (degraded, with a warning).
  ``TMPDIR`` is deliberately NOT this override: systems commonly point it at a tmpfs.
* ``PHASE_LOOP_SANDBOX_REFUSE_RAM=1`` -- fail closed: refuse instead of the degraded fallback.
* ``PHASE_LOOP_SANDBOX_ROOT`` -- the *selected* root, recorded in the evidence as
  ``sandbox_root_*``. A bare path or ``host:path`` is record-only. A URL (``scheme://host/path``)
  names a placement backend (:mod:`phase_loop_runtime.sandbox_placement`); one with no
  registered backend is never probed and falls back to local, with the scheme in the reason.
  Userinfo and the query string are dropped when the value is parsed.
* ``PHASE_LOOP_SANDBOX_REMOTE_REQUIRED`` -- fail closed: refuse a seat leg that was not placed
  remotely (:func:`remote_required`). No release has a remote execution driver yet, so with
  it on every seat leg refuses.
* ``PHASE_LOOP_SANDBOX_LAST_RUNG``, ``PHASE_LOOP_SANDBOX_ADMIT_WAIT_S``,
  ``PHASE_LOOP_SANDBOX_TRANSFER_ALLOWANCE_S`` -- the placement walk's last rung and its
  budget (:func:`last_rung`, :func:`admit_wait_s`, :func:`transfer_allowance_s`). They have
  no effect until a placement backend exists and the execution driver is turned on.
* ``PHASE_LOOP_SANDBOX_FLOOR_BYTES`` -- free-space floor. When set it is used verbatim; the
  default (2 GiB) is lowered to a quarter of a filesystem smaller than 8 GiB, and is a quarter
  of a RAM-backed one.
* ``PHASE_LOOP_SANDBOX_MAX_TOTAL_BYTES`` -- retention ceiling (default 40 GiB), always
  further limited to a quarter of the staging filesystem (a tenth if it is RAM-backed).
* ``PHASE_LOOP_SANDBOX_TTL_S`` (default 24 h), ``PHASE_LOOP_SANDBOX_PROBE_TIMEOUT_S``,
  ``PHASE_LOOP_SANDBOX_ARCHIVE_DEST``, ``PHASE_LOOP_SANDBOX_DISABLE``.

Without an override the stage goes to the platform's per-user cache dir (``$XDG_CACHE_HOME``
or ``~/.cache`` on Linux, ``~/Library/Caches`` on macOS, ``%LOCALAPPDATA%`` on Windows) under
``phase-loop/sandboxes``, then to the system temp dir if that is not RAM-backed.

Spawned agent CLIs (board legs, advisory seats, the president, executors, convergence
adapters; not the two exceptions above) get ``TMPDIR`` and
``CLAUDE_CODE_TMPDIR`` pointed at a private (0700) disk-backed per-user dir with room --
``phase-loop/tmp`` in the cache dir -- for each variable that is unset and whose own default
destination is RAM-backed (:func:`fill_child_tmp_env`). Setting a variable yourself opts
out, except on the brokered route, whose allowlist drops ambient values: there only the
runtime's own dir can appear.

Two failure modes drive the shape of :func:`select_sandbox_root`:

* A dead remote root typically **hangs** rather than erroring, so the probe is bounded by a
  timeout and runs off-thread. Catching exceptions is not sufficient.
* Running the filesystem to zero does not degrade a review, it takes the host down with it.
  So below the floor we **refuse**; unreachability falls back, exhaustion does not.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutureTimeout
from dataclasses import dataclass
import hashlib
from ipaddress import ip_address
import errno
import os
from pathlib import Path
import re
from typing import Callable, Mapping, Sequence
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit
import warnings
import weakref

__all__ = [
    "SandboxLocation",
    "SandboxRootChoice",
    "SandboxSpaceError",
    "EgressPolicy",
    "SETTINGS_REFUSAL",
    "parse_location",
    "remote_required",
    "configured_roots",
    "candidate_roots",
    "last_rung",
    "PlacementDriverSettings",
    "placement_driver_settings",
    "admit_wait_s",
    "transfer_allowance_s",
    "SandboxConfigError",
    "select_sandbox_root",
    "egress_allowlist",
    "configured_root",
    "floor_bytes",
    "ttl_seconds",
    "max_total_bytes",
    "probe_timeout_s",
    "archive_destination",
    "sandbox_enabled",
    "staging_root",
    "legacy_staging_root",
    "is_ram_backed",
    "fill_child_tmp_env",
    "resolve_staging",
    "ScratchLocation",
    "SandboxRamBackedError",
    "refuse_ram",
    "effective_max_total_bytes",
    "effective_floor_bytes",
]

# Dev-friendly defaults. Production raises the floor by configuration, not by code.
_DEFAULT_FLOOR_BYTES = 2 * 1024**3
_DEFAULT_TTL_S = 24 * 3600
_DEFAULT_PROBE_TIMEOUT_S = 5.0
_DEFAULT_MAX_TOTAL_BYTES = 40 * 1024**3
# Retained sandboxes may occupy at most this share of the filesystem they are on, whatever
# the configured cap says. A quarter leaves the other three for everything else that shares
# the filesystem; with the floor below it never exceeds half, so the cap can always be
# satisfied without breaching the floor.
_MAX_TOTAL_FRACTION = 0.25
# On a RAM-backed root (only ever the least-bad fallback, or an explicit choice) retention is
# clamped hard: a tenth of it, with the floor raised to a quarter -- 35% at most, in RAM.
_RAM_MAX_TOTAL_FRACTION = 0.10
# The default floor never claims more than this share of the filesystem. A fixed 2 GiB on a
# filesystem of 8 GiB or less would be a quarter or more of it -- on a 2 GiB filesystem it
# refuses every round forever -- so below that size the floor scales with the filesystem.
_FLOOR_FRACTION = 0.25
_STAGING_DIR_ENV = "PHASE_LOOP_SANDBOX_STAGING_DIR"
_MOUNTINFO = Path("/proc/self/mountinfo")
_RAM_FSTYPES = frozenset({"tmpfs", "ramfs"})
_CHILD_TMP_ENV_VARS = ("TMPDIR", "CLAUDE_CODE_TMPDIR")

#: The refusal of a launch whose sandbox settings cannot be read. Fixed text: it never
#: carries a configured value, so it can be shown as a leg's detail.
SETTINGS_REFUSAL = (
    "sandbox settings are malformed; refusing to launch. Check [sandbox] in the operator's "
    "advisor-boards.toml and the PHASE_LOOP_SANDBOX_* variables"
)


class SandboxSpaceError(RuntimeError):
    """Refusing to create a sandbox that would exhaust the filesystem."""


@dataclass(frozen=True)
class SandboxLocation:
    host: str | None
    path: Path
    #: ``local``, ``hostpath``, a URL scheme naming a placement backend, or ``invalid``.
    scheme: str = "local"
    #: Written as a URL. Every rendering of it is rebuilt from the parsed parts.
    url: bool = False
    #: Why this root can never be used, as a fixed code; ``None`` when it can be.
    refusal: str | None = None

    def __str__(self) -> str:
        if self.scheme == "invalid":
            return "<unrecognised sandbox root>"
        if self.url:
            return f"{self.scheme}://{self.host or ''}{self.path.as_posix()}"
        return f"{self.host}:{self.path}" if self.host else str(self.path)


@dataclass(frozen=True)
class SandboxRootChoice:
    host: str | None
    path: Path
    fell_back: bool
    reason: str = ""
    scheme: str = "local"
    #: The configured backend name this root came from (``[sandbox] roots``), if any.
    name: str | None = None


_URL_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*")
_BUILTIN_SCHEMES = ("local", "hostpath")
# `user:secret@` in a value that is not a URL, whatever characters the secret holds. A slash
# or backslash between the colon and the `@` means a path (`host:/p/a@b`, `C:\\Users\\a@b`),
# not userinfo.
_USERINFO_SHAPED = re.compile(r"[^/\\@]*:[^/\\@]*@")


def _invalid(code: str) -> SandboxLocation:
    return SandboxLocation(None, Path(), "invalid", refusal=code)


def parse_location(value: str | os.PathLike[str]) -> SandboxLocation:
    """Parse a root spec. Bare path -> local; ``host:path`` -> that host; a URL -> its scheme.

    A Windows drive letter is a path, not a host: splitting on the first colon would read
    ``C:\\work`` as the host ``C``. A single-character prefix is therefore treated as a
    drive, and a value with no colon at all is always local.

    The value is stripped first. Anything containing ``://`` is a URL, recognised BEFORE the
    colon split, which would otherwise read ``https`` as an ssh host. A URL keeps only its
    scheme, host, port and path: userinfo, query and fragment are dropped here, at parse, so
    they never reach ``repr``, ``asdict``, a warning or the evidence. A URL whose scheme is
    malformed or built in (``local://``, ``hostpath://``), and a non-URL value carrying
    ``user:secret@`` or a query string, parse as ``invalid`` with a fixed refusal code and
    render as a placeholder -- they are never probed.
    """
    text = str(value).strip()
    if "://" in text:
        scheme, _, _rest = text.partition("://")
        scheme = scheme.lower()
        if not _URL_SCHEME.fullmatch(scheme):
            return _invalid("sandbox_root_scheme_invalid")
        try:
            parts = urlsplit(text)
            host = parts.hostname or ""
            if parts.port is not None:
                host = f"{host}:{parts.port}"
        except ValueError:
            return _invalid("sandbox_root_url_invalid")
        return SandboxLocation(
            host or None, Path(parts.path or "/"), scheme, url=True,
            refusal="sandbox_root_scheme_builtin" if scheme in _BUILTIN_SCHEMES else None,
        )
    if "?" in text or _USERINFO_SHAPED.search(text):
        return _invalid("sandbox_root_unrecognised")
    if ":" not in text:
        return SandboxLocation(None, Path(text))
    head, _, tail = text.partition(":")
    if len(head) <= 1 or not tail:
        return SandboxLocation(None, Path(text))
    if any(ch.isspace() for ch in head):
        # No host name contains whitespace.
        return _invalid("sandbox_root_unrecognised")
    return SandboxLocation(head, Path(tail), "hostpath")


def _free_bytes(path: str | os.PathLike[str]) -> int:
    """Free bytes at ``path``, walking up to the nearest existing ancestor."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _free_bytes_at(location: SandboxLocation, timeout_s: float) -> int | None:
    """Free bytes at a location, local or remote. ``None`` when it cannot be determined.

    One seam for both cases so the floor is enforced identically wherever the sandbox
    lands. Checking only the local side would let a remote root that is itself full pass
    the floor and then fail mid-stage.
    """
    if location.host is None:
        return _free_bytes(location.path)
    try:
        out = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={max(1, int(timeout_s))}",
             location.host, f"df -PB1 {location.path} 2>/dev/null | awk 'NR==2{{print $4}}'"],
            check=True, capture_output=True, text=True, timeout=timeout_s,
        ).stdout.strip()
        return int(out) if out.isdigit() else None
    except Exception:
        return None


def _probe_root(location: str, timeout_s: float) -> bool:
    """Is this root reachable AND writable? Bounded; never raises."""
    parsed = parse_location(location)
    try:
        if parsed.host is None:
            parsed.path.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=parsed.path):
                return True
        subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={max(1, int(timeout_s))}",
             parsed.host, f"mkdir -p {parsed.path} && touch {parsed.path}/.probe && rm -f {parsed.path}/.probe"],
            check=True, capture_output=True, timeout=timeout_s,
        )
        return True
    except Exception:
        return False


def _probe_with_deadline(location: str, timeout_s: float) -> bool:
    """Run the probe off-thread so a HANGING root loses to the clock.

    A wedged network filesystem or an unresponsive host does not raise; it blocks. A bare
    ``subprocess`` timeout does not cover every such path, so the whole probe is bounded
    here. The worker thread is abandoned rather than joined -- it is a probe with no
    side effects worth waiting for.
    """
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(_probe_root, location, timeout_s)
        try:
            return bool(future.result(timeout=timeout_s))
        except _FutureTimeout:
            return False
    finally:
        executor.shutdown(wait=False)


def sandbox_enabled() -> bool:
    """Should a review round stage a sandbox for its seats?

    Default ON: a board whose seats cannot open the code they review is the defect this
    exists to fix, and leaving it off by default would ship the machinery dormant -- which
    is exactly what happened before this knob existed.

    ``PHASE_LOOP_SANDBOX_DISABLE=1`` turns it off. A review seat is then never run with the
    bundle only (agent-harness#1244): every brokered review seat is degraded and not run with
    ``seat_sandbox_not_staged``, so the board is below its floor and refuses.
    """
    return os.environ.get("PHASE_LOOP_SANDBOX_DISABLE", "").strip() not in ("1", "true", "yes")


def configured_root() -> str | None:
    return os.environ.get("PHASE_LOOP_SANDBOX_ROOT", "").strip() or None


def configured_roots() -> tuple[tuple[str | None, str], ...]:
    """Every configured root, in the order to try them: ``(backend name, root)``.

    ``PHASE_LOOP_SANDBOX_ROOT`` is the single-root form and an alias for one backend: when
    it is set it is the only candidate. Otherwise the user config's ``[sandbox] roots``, one
    per named backend, in ``[sandbox] order`` (default ``("self-hosted", "e2b")``; named
    roots the order omits follow, in file order). A malformed table raises
    :class:`SandboxConfigError`.
    """
    single = configured_root()
    if single:
        return ((None, single),)
    from .advisor_board import config as _board_config

    try:
        return tuple(_board_config.load_sandbox_roots())
    except _board_config.BoardConfigError as exc:
        raise SandboxConfigError("sandbox_config_invalid") from exc


class SandboxConfigError(ValueError):
    """The ``[sandbox]`` configuration is malformed. ``str()`` is a fixed code."""


_REMOTE_REQUIRED_ENV = "PHASE_LOOP_SANDBOX_REMOTE_REQUIRED"
_ON = frozenset({"1", "true", "yes", "on"})
_OFF = frozenset({"", "0", "false", "no", "off"})


def remote_required() -> bool:
    """Must a seat leg be placed remotely? Opt-in, and it fails closed.

    Governs seat legs only: every review-mode leg ``_default_spawn`` launches for a board
    seat, whether or not a tree was authorized (RD3, seats only). An unrecognised value is
    read as ON, with a warning -- a typo in a fail-closed knob must not silently open it.
    """
    value = os.environ.get(_REMOTE_REQUIRED_ENV, "").strip().lower()
    if value in _OFF:
        return False
    if value not in _ON:
        warnings.warn(
            f"{_REMOTE_REQUIRED_ENV} has an unrecognised value; treating it as on",
            RuntimeWarning, stacklevel=2,
        )
    return True


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


def floor_bytes() -> int:
    return _env_int("PHASE_LOOP_SANDBOX_FLOOR_BYTES", _DEFAULT_FLOOR_BYTES)


def ttl_seconds() -> int:
    return _env_int("PHASE_LOOP_SANDBOX_TTL_S", _DEFAULT_TTL_S)


def max_total_bytes() -> int:
    return _env_int("PHASE_LOOP_SANDBOX_MAX_TOTAL_BYTES", _DEFAULT_MAX_TOTAL_BYTES)


def probe_timeout_s() -> float:
    try:
        return float(os.environ["PHASE_LOOP_SANDBOX_PROBE_TIMEOUT_S"])
    except (KeyError, ValueError):
        return _DEFAULT_PROBE_TIMEOUT_S


def candidate_roots(
    roots: "Sequence[tuple[str | None, str]] | None" = None,
) -> tuple[SandboxRootChoice, ...]:
    """The ranked rungs of the placement walk: local paths and URL roots, in the
    configured order (:func:`configured_roots` when ``roots`` is not given).

    A rung is a root written as a URL with a usable scheme. The legacy
    ``host:path`` form is never a rung (``host:path`` stays record-only), and neither is a
    root that does not parse. A root whose scheme has no registered backend, or whose
    plugin does not load, IS a rung: it fails its local checks in the walk. Nothing is
    looked up, called or probed here."""
    rungs: list[SandboxRootChoice] = []
    for name, raw in (configured_roots() if roots is None else roots):
        parsed = parse_location(raw)
        if (parsed.url or parsed.scheme == "local") and parsed.refusal is None:
            rungs.append(SandboxRootChoice(
                parsed.host, parsed.path, False, scheme=parsed.scheme, name=name,
            ))
    return tuple(rungs)


_LAST_RUNG_ENV = "PHASE_LOOP_SANDBOX_LAST_RUNG"


def last_rung() -> str:
    """Where the placement walk ends when no remote rung takes the seat: ``local`` (the
    launching host, the default) or ``none`` (the seat is not run). The fail-closed knob
    (:func:`remote_required`) forces ``none``. Any other value is a configuration error."""
    if remote_required():
        return "none"
    value = os.environ.get(_LAST_RUNG_ENV, "").strip().lower()
    if value in ("", "local"):
        return "local"
    if value == "none":
        return "none"
    raise SandboxConfigError("sandbox_config_invalid")


def _driver_value(key: str, value: object) -> int | None:
    """Validate before conversion, including values beyond Python's decimal digit limit."""
    positive = key not in {"admit_wait_s", "transfer_allowance_s"}
    limit = sys.maxsize if positive else int(threading.TIMEOUT_MAX // 2)
    if type(value) is int:
        if positive:
            if not 0 < value <= limit:
                raise SandboxConfigError("sandbox_config_invalid") from None
            return value
        return min(limit, max(0, value))
    if not isinstance(value, str):
        raise SandboxConfigError("sandbox_config_invalid") from None
    text = value.strip()
    if not text:
        return None
    if not re.fullmatch(r"[+-]?[0-9]+", text):
        raise SandboxConfigError("sandbox_config_invalid") from None
    negative = text.startswith("-")
    digits = text.lstrip("+-").lstrip("0") or "0"
    maximum = str(limit)
    oversized = (len(digits), digits) > (len(maximum), maximum)
    if positive:
        if negative or digits == "0" or oversized:
            raise SandboxConfigError("sandbox_config_invalid") from None
    elif negative:
        return 0
    elif oversized:
        return limit
    return int(digits)


@dataclass(frozen=True)
class PlacementDriverSettings:
    admit_wait_s: int
    transfer_allowance_s: int
    max_live_workers: int
    local_min_memory_bytes: int = 1073741824
    local_max_load_per_cpu_percent: int = 100
    local_max_live_sandboxes: int = 4
    capacity_max_age_s: int = 5

    def __post_init__(self) -> None:
        for key in self.__dataclass_fields__:
            value = _driver_value(key, getattr(self, key))
            if value is None:
                raise SandboxConfigError("sandbox_config_invalid") from None
            object.__setattr__(self, key, value)


def placement_driver_settings(
    repo_dir: Path | str | None = None, *, env: Mapping[str, str] | None = None,
    path: Path | None = None, review_base: bool = False,
) -> PlacementDriverSettings:
    from .advisor_board.config import load_placement_driver_settings

    try:
        return PlacementDriverSettings(**load_placement_driver_settings(
            repo_dir, env=env, path=path, review_base=review_base,
        ))
    except (ValueError, TypeError, OSError):
        raise SandboxConfigError("sandbox_config_invalid") from None


def admit_wait_s() -> int:
    """Seconds a seat may spend waiting at capacity, summed over all rungs."""
    return placement_driver_settings().admit_wait_s


def transfer_allowance_s() -> int:
    """Seconds allowed on top of the admission wait for the transfer and the sealing. The
    two together are the walk's whole budget."""
    return placement_driver_settings().transfer_allowance_s


def archive_destination() -> str | None:
    return os.environ.get("PHASE_LOOP_SANDBOX_ARCHIVE_DEST") or None


def _existing_ancestor(path: str | os.PathLike[str]) -> Path:
    probe = Path(os.path.abspath(path))
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def _unescape_mountinfo(field: str) -> str:
    # The kernel octal-escapes space, tab, newline and backslash in mountinfo paths.
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def _mount_fstype(path: str | os.PathLike[str]) -> str | None:
    """The fstype of the mount that actually holds ``path``; ``None`` when it cannot be read.

    Read from ``/proc/self/mountinfo``, never guessed from the path: ``/tmp`` is a disk
    directory on most hosts and a tmpfs on some, and a per-user cache can be either.

    The mount is identified by DEVICE, not by path: the resolved path's ``st_dev`` is
    matched against each entry's ``major:minor``. Path order alone gets overmounts wrong
    -- a tmpfs mounted over a directory that has a disk submount under it, or an older
    tmpfs moved on top of a newer bind mount, both leave a hidden disk entry that a
    longest-prefix or last-line rule picks instead of the tmpfs actually serving the path.
    Among entries on that device the visible one is the longest mountpoint containing the
    path (last line on a tie). Only if no entry carries the device (a filesystem whose
    ``st_dev`` is synthetic, e.g. a btrfs subvolume) does the path rule decide alone.
    No ``/proc`` (macOS, Windows) is unknown, and unknown is not tmpfs.
    """
    try:
        text = _MOUNTINFO.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    anchor = _existing_ancestor(path)
    target = os.path.realpath(anchor)
    try:
        st_dev = os.stat(target).st_dev
        device = f"{os.major(st_dev)}:{os.minor(st_dev)}"
    except (AttributeError, OSError):
        device = None
    entries: list[tuple[str, str, str]] = []  # (device, mountpoint, fstype), file order
    for line in text.splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        if not sep or len(fields) < 5 or not right.split():
            continue
        entries.append((fields[2], _unescape_mountinfo(fields[4]), right.split()[0]))

    def _inside(mountpoint: str) -> bool:
        return target == mountpoint or target.startswith(mountpoint.rstrip("/") + "/")

    def _visible(candidates: list[tuple[str, str, str]]) -> str | None:
        best: str | None = None
        best_len = -1
        for _dev, mountpoint, fstype in candidates:
            if _inside(mountpoint) and len(mountpoint) >= best_len:
                best, best_len = fstype, len(mountpoint)
        return best

    on_device = [e for e in entries if device is not None and e[0] == device]
    if on_device:
        return _visible(on_device) or on_device[-1][2]
    return _visible(entries)


def _fs_total_bytes(path: str | os.PathLike[str]) -> int | None:
    """Total size of the filesystem holding ``path``; ``None`` when it cannot be measured.

    ``shutil.disk_usage`` is portable (``os.statvfs`` does not exist on Windows, where the
    relative caps would then silently never apply).
    """
    try:
        return shutil.disk_usage(_existing_ancestor(path)).total
    except OSError:
        return None


def is_ram_backed(path: str | os.PathLike[str]) -> bool:
    """Is ``path`` on a tmpfs or ramfs -- storage that is spent out of RAM?

    Linux only, from the mount table. macOS and Windows temp dirs are disk-backed, and a
    host without a readable mount table is treated the same way: unknown is not RAM.
    """
    if not sys.platform.startswith("linux"):
        return False
    return _mount_fstype(path) in _RAM_FSTYPES


def _user_cache_dir() -> Path | None:
    """The platform's per-user cache directory, from the standard locations (stdlib only).

    Linux and other POSIX: ``$XDG_CACHE_HOME`` or ``~/.cache``. macOS: ``~/Library/Caches``.
    Windows: ``%LOCALAPPDATA%``.
    """
    try:
        home = Path.home()
    except (KeyError, RuntimeError):
        home = None
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            return Path(local)
        return home / "AppData" / "Local" if home is not None else None
    if sys.platform == "darwin":
        return home / "Library" / "Caches" if home is not None else None
    xdg = os.environ.get("XDG_CACHE_HOME", "")
    if os.path.isabs(xdg):
        return Path(xdg)
    return home / ".cache" if home is not None else None


def _usable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return False
    return os.access(path, os.W_OK | os.X_OK)


def _private(path: Path, base: Path) -> bool:
    """Create ``path`` below ``base`` as a directory only this account can use, or refuse it.

    ``base`` is a directory the runtime does not own (the user's cache dir, or the shared
    system temp dir); every component from below it down to ``path`` is the runtime's. Each
    such component is created on its own at 0700 and must then be a real directory (not a
    link) owned by this account, tightened to 0700 if it is looser. Used wherever a
    directory is handed to spawned CLIs or holds a staged tree.
    """
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        return False
    if not parts:
        return False
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    try:
        base_st = base.stat()
    except OSError:
        return False
    if not stat.S_ISDIR(base_st.st_mode) or not _held_by_us_or_root(base):
        return False
    current = base
    try:
        for part in parts:
            current = current / part
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                pass
            st = current.lstat()
            if not stat.S_ISDIR(st.st_mode):
                return False  # a link (to anything) or a non-directory
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                return False
            if hasattr(os, "getuid") and st.st_mode & 0o077:
                current.chmod(0o700)
    except OSError:
        return False
    return os.access(path, os.W_OK | os.X_OK)


def _held_by_us_or_root(base: Path) -> bool:
    """Can no other account replace ``base`` or anything above it? ``base`` and every
    resolved ancestor must be owned by this account or root, and neither it nor any
    ancestor may be writable by another account unless sticky (as a root-owned shared temp
    dir is) -- otherwise that account could rename the runtime's verified directories away
    and put its own in their place. Group write counts only for a group other than this
    account's own (umask 002 is common)."""
    if not hasattr(os, "getuid"):
        return True
    uid = os.getuid()
    try:
        resolved = Path(os.path.realpath(base))
        if resolved.stat().st_uid not in (uid, 0):
            return False
        for directory in (resolved, *resolved.parents):
            st = directory.stat()
            if st.st_uid not in (uid, 0):
                return False
            shared_write = st.st_mode & 0o002 or (
                st.st_mode & 0o020 and st.st_gid != os.getgid())
            if shared_write and not st.st_mode & stat.S_ISVTX:
                return False
    except OSError:
        return False
    return True


class SandboxRamBackedError(SandboxSpaceError):
    """``PHASE_LOOP_SANDBOX_REFUSE_RAM`` is set and no disk-backed location is usable."""


@dataclass(frozen=True)
class ScratchLocation:
    """Where per-user scratch goes, and whether that is the DEGRADED (RAM or unwritable)
    fallback. ``degraded`` is the typed form of the invariant's one exception: a
    RAM-backed location is used only when no disk-backed candidate is usable."""

    path: Path
    degraded: bool
    reason: str = ""


_RAM_FALLBACK_WARNED: set[str] = set()
_REFUSE_RAM_ENV = "PHASE_LOOP_SANDBOX_REFUSE_RAM"


def refuse_ram() -> bool:
    """Opt-in fail-closed: refuse rather than fall back to a RAM-backed location."""
    return os.environ.get(_REFUSE_RAM_ENV, "").strip().lower() in ("1", "true", "yes")


def _degraded(leaf: str, fallback: Path, reason: str) -> ScratchLocation:
    if refuse_ram():
        raise SandboxRamBackedError(
            f"no disk-backed location for phase-loop {leaf} ({reason}) and "
            f"{_REFUSE_RAM_ENV} is set; refusing rather than using RAM"
        )
    if leaf not in _RAM_FALLBACK_WARNED:
        _RAM_FALLBACK_WARNED.add(leaf)
        warnings.warn(
            f"no writable disk-backed directory for phase-loop {leaf}; using {fallback} "
            f"({reason}) in DEGRADED mode with hard-clamped retention. Set "
            f"{_STAGING_DIR_ENV} to a disk-backed directory, or {_REFUSE_RAM_ENV}=1 to refuse.",
            RuntimeWarning, stacklevel=4,
        )
    return ScratchLocation(fallback, True, reason)


def _staging_candidates() -> list[tuple[Path, Path | None]]:
    """``(directory, base)``: the cache candidate is the runtime's own below ``base`` and
    must be private (:func:`_private`); the temp dir is used as found (``base`` None), as
    before -- each round's scratch in it is a fresh ``mkdtemp``."""
    cache = _user_cache_dir()
    candidates = [(cache / "phase-loop" / "sandboxes", cache)] if cache is not None else []
    candidates.append((legacy_staging_root(), None))
    return candidates


def default_staging_in_use() -> Path | None:
    """The default staging directory, wherever staging is now, if it still has content: files
    of earlier rounds stay there after ``PHASE_LOOP_SANDBOX_STAGING_DIR`` is set. One that
    cannot be listed counts as in use."""
    cache = _user_cache_dir()
    if cache is None:
        return None
    path = cache / "phase-loop" / "sandboxes"
    try:
        return path if os.listdir(path) else None
    except FileNotFoundError:
        return None
    except OSError:
        return path


def _staging_usable(candidate: Path, base: Path | None) -> bool:
    return _usable(candidate) if base is None else _private(candidate, base)


def legacy_staging_root() -> Path:
    """Where releases before agent-harness#1147 staged: the system temp dir."""
    return Path(tempfile.gettempdir())


def resolve_staging() -> ScratchLocation:
    """The directory a round's ``pl-panel-*`` scratch (and its sandbox) is made in.

    Invariant: never RAM-backed while a disk-backed candidate is usable. Order:
    ``PHASE_LOOP_SANDBOX_STAGING_DIR`` if set (honoured as given; flagged degraded if it
    is RAM-backed); else the per-user cache dir's ``phase-loop/sandboxes``; else the
    system temp dir when it is not RAM-backed. With neither usable the result is the
    typed DEGRADED fallback -- the first writable candidate, else the temp dir -- with one
    warning and hard-clamped retention, or a :class:`SandboxRamBackedError` under
    ``PHASE_LOOP_SANDBOX_REFUSE_RAM=1``.
    """
    override = os.environ.get(_STAGING_DIR_ENV, "").strip()
    if override:
        path = Path(override).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            pass  # surfaces where the scratch dir is made, with the path in the error
        if is_ram_backed(path):
            if refuse_ram():
                raise SandboxRamBackedError(
                    f"{_STAGING_DIR_ENV}={override} is RAM-backed and {_REFUSE_RAM_ENV} is set"
                )
            warnings.warn(
                f"{_STAGING_DIR_ENV}={override} is RAM-backed; honouring the explicit choice, "
                "with hard-clamped retention",
                RuntimeWarning, stacklevel=3,
            )
            return ScratchLocation(path, True, "explicit override is RAM-backed")
        return ScratchLocation(path, False)
    candidates = _staging_candidates()
    for candidate, base in candidates:
        if not is_ram_backed(candidate) and _staging_usable(candidate, base):
            return ScratchLocation(candidate, False)
    fallback = next(
        (c for c, base in candidates if _staging_usable(c, base)), legacy_staging_root())
    return _degraded("sandboxes", fallback, "every candidate is RAM-backed or unwritable")


def staging_root() -> Path:
    """:func:`resolve_staging`'s directory."""
    return resolve_staging().path


#: Memory-backed, but on hosts that mount every disk folder ``noexec`` still able to run a program.
SHARED_MEMORY_ROOT = Path("/dev/shm")


def program_staging_root() -> Path:
    """Where a program copied for one launch can be started from: the staging root, or, when
    that is mounted ``noexec``, the system temp dir or shared memory. An explicit
    ``PHASE_LOOP_SANDBOX_STAGING_DIR`` is the only candidate when set. As for staging, RAM is
    the DEGRADED last choice, or refused under ``PHASE_LOOP_SANDBOX_REFUSE_RAM=1``."""
    def runs_programs(path: Path) -> bool:
        return path.is_dir() and not os.statvfs(path).f_flag & os.ST_NOEXEC

    root = staging_root()
    if runs_programs(root):
        return root
    if not os.environ.get(_STAGING_DIR_ENV, "").strip():
        others = [path for path in (legacy_staging_root(), SHARED_MEMORY_ROOT)
                  if runs_programs(path) and os.access(path, os.W_OK | os.X_OK)]
        for path in others:
            if not is_ram_backed(path):
                return path
        if others:
            return _degraded("program copies", others[0], "disk candidates cannot run programs").path
    raise OSError(errno.EACCES, "no staging directory can run a program")


def _child_tmp_dir() -> ScratchLocation:
    """A private (0700, ours) disk-backed dir for spawned CLIs' own scratch, with room.

    Candidates: the per-user cache dir's ``phase-loop/tmp``, then a per-user
    ``phase-loop-<uid>`` dir under the system temp dir. Each must be disk-backed, private,
    and above its free-space floor -- relocating multi-gigabyte CLI scratch onto a full
    small disk would trade one exhausted filesystem for another.
    """
    cache = _user_cache_dir()
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    shared = legacy_staging_root()
    candidates = [(cache / "phase-loop" / "tmp", cache)] if cache is not None else []
    candidates.append((shared / f"phase-loop-{uid}" / "tmp", shared))
    from .seat_host_namespace import scratch_root_allowed

    for candidate, base in candidates:
        if (not scratch_root_allowed(candidate)
                or is_ram_backed(candidate) or not _private(candidate, base)):
            continue
        try:
            if _free_bytes(candidate) < effective_floor_bytes(candidate):
                continue
        except OSError:
            continue
        return ScratchLocation(candidate, False)
    return ScratchLocation(legacy_staging_root(), True, "no private disk-backed dir with room")


def child_scratch_candidates() -> list[Path]:
    """The child-scratch directories :func:`_child_tmp_dir` may choose, without creating
    any of them (for the crash-residue sweep)."""
    cache = _user_cache_dir()
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    out = [cache / "phase-loop" / "tmp"] if cache is not None else []
    out += [legacy_staging_root() / f"phase-loop-{uid}" / "tmp"]
    from .seat_host_namespace import scratch_root_allowed

    return [candidate for candidate in out if scratch_root_allowed(candidate)]


def _child_default_tmp(name: str, env: Mapping[str, str]) -> list[str]:
    """Where a child CLI would put its scratch for ``name`` if ``name`` stays unset."""
    system = "/tmp" if os.name == "posix" else tempfile.gettempdir()
    if name == "TMPDIR":
        return [system]
    # CLAUDE_CODE_TMPDIR unset: Claude Code falls back to the temp dir, which may be the
    # child's TMPDIR or /tmp itself (`/tmp/claude-<uid>`) -- judge by both.
    return [p for p in (env.get("TMPDIR"), system) if p]


def fill_child_tmp_env(env: dict[str, str]) -> dict[str, str]:
    """Point a spawned agent CLI's own scratch at disk when it would otherwise land in RAM.

    Agent CLIs write large scratch of their own: Claude Code uses ``$CLAUDE_CODE_TMPDIR``,
    falling back to ``/tmp/claude-<uid>`` (agent-harness#1147). Each of ``TMPDIR`` and
    ``CLAUDE_CODE_TMPDIR`` that ``env`` does NOT already set is judged against its own
    default destination; if that is RAM-backed, it is set to a private disk-backed
    per-user dir. A value the caller set is never overridden. When no private disk-backed
    dir with room exists the env is left alone in the typed degraded mode (one warning),
    or ``PHASE_LOOP_SANDBOX_REFUSE_RAM=1`` raises :class:`SandboxRamBackedError`.
    Mutates and returns ``env``.
    """
    try:
        needed = [
            name for name in _CHILD_TMP_ENV_VARS
            if name not in env and any(is_ram_backed(p) for p in _child_default_tmp(name, env))
        ]
        if not needed:
            return env
        location = _child_tmp_dir()
    except Exception as exc:  # never silent: degraded (one warning) or refused, as below
        location = ScratchLocation(legacy_staging_root(), True,
                                   f"scratch probe failed: {type(exc).__name__}")
    if location.degraded:
        _degraded("child scratch", location.path, location.reason)  # warns or refuses
        return env
    for name in needed:
        env[name] = str(location.path)
    return env


#: The scratch decision every agent-CLI launch makes (:func:`child_scratch_env`).
CHILD_SCRATCH_RELOCATE = "relocate"
#: The child is jailed with its own private ``/tmp`` (the Gemini heartbeat seat,
#: agent-harness#1181); a host directory would not exist inside it.
CHILD_SCRATCH_PRIVATE_TMP = "private_tmp"
#: The agy capture/qualification jails' frozen env (named exception, agent-harness#1179).
CHILD_SCRATCH_FROZEN_CAPTURE = "frozen_capture"
CHILD_SCRATCH_DECISIONS = (
    CHILD_SCRATCH_RELOCATE, CHILD_SCRATCH_PRIVATE_TMP, CHILD_SCRATCH_FROZEN_CAPTURE,
)


#: A label naming the decision taken, set in every env :func:`child_scratch_env` returns.
#: It is informational only: nothing trusts it as proof of a decision.
CHILD_SCRATCH_MARKER = "PHASE_LOOP_SCRATCH_DECIDED"


class DecidedEnv(dict):
    """The env a scratch decision returned. A plain ``dict`` subclass, so every consumer
    (``subprocess``, ``os.exec*``, JSON, evidence) treats it as the mapping it is."""

    scratch_decision: str = ""


#: Every env :func:`child_scratch_env` has returned and that is still alive, by ``id``.
#: Weak, so it holds nothing alive and an ``id`` cannot be reused while it is listed.
_DECIDED: "weakref.WeakValueDictionary[int, DecidedEnv]" = weakref.WeakValueDictionary()


def decided_scratch(env: object) -> str | None:
    """The decision ``env`` IS the result of, or ``None``. Bound to the object itself: a
    copy, a rebuilt or hand-made env, or a process's own environment was not decided --
    the test suite's audit hook uses this as its regression tripwire (agent-harness#1147)."""
    if env is None or _DECIDED.get(id(env)) is not env:
        return None
    return env.scratch_decision


def child_scratch_env(env: Mapping[str, str], decision: str) -> DecidedEnv:
    """The env an agent CLI is launched with, after its scratch decision.

    ``CHILD_SCRATCH_RELOCATE`` applies :func:`fill_child_tmp_env`; the two named
    exceptions keep the env as built. Any other value is refused, so a launch site cannot
    state a decision this module does not know. The result is a new :class:`DecidedEnv`
    labelled ``CHILD_SCRATCH_MARKER=<decision>`` and recorded as decided
    (:func:`decided_scratch`).
    """
    if decision not in CHILD_SCRATCH_DECISIONS:
        raise ValueError(f"unknown child scratch decision {decision!r}")
    out = DecidedEnv(env)
    if decision == CHILD_SCRATCH_RELOCATE:
        fill_child_tmp_env(out)
    out[CHILD_SCRATCH_MARKER] = decision
    out.scratch_decision = decision
    _DECIDED[id(out)] = out
    return out


def effective_max_total_bytes(path: str | os.PathLike[str]) -> int:
    """The retention ceiling for sandboxes under ``path``: the configured cap, but never
    more than a quarter of the filesystem they are on -- a tenth if it is RAM-backed."""
    cap = max_total_bytes()
    total = _fs_total_bytes(path)
    if total:
        fraction = _RAM_MAX_TOTAL_FRACTION if is_ram_backed(path) else _MAX_TOTAL_FRACTION
        cap = min(cap, int(total * fraction))
    return cap


def _floor_configured() -> bool:
    """Was a floor CONFIGURED? Decided by the setting's presence, never by its value: a
    floor explicitly set to exactly the default must still be used verbatim."""
    value = os.environ.get("PHASE_LOOP_SANDBOX_FLOOR_BYTES", "").strip()
    try:
        int(value)
    except ValueError:
        return False
    return True


def effective_floor_bytes(path: str | os.PathLike[str]) -> int:
    """The free-space floor for staging at ``path``.

    A configured floor is used verbatim -- the operator's protection is never weakened.
    So is a non-default value from the ``floor_bytes()`` seam. The DEFAULT scales with the
    filesystem: on disk it is capped at a quarter, so a small filesystem is not refused
    forever by a floor as large as itself; on a RAM-backed filesystem it is a quarter of
    it, so staging always leaves that much memory free and never demands more than exists.
    """
    floor = floor_bytes()
    if _floor_configured() or floor != _DEFAULT_FLOOR_BYTES:
        return floor
    total = _fs_total_bytes(path)
    if total:
        quarter = int(total * _FLOOR_FRACTION)
        floor = quarter if is_ram_backed(path) else min(floor, quarter)
    return floor


def ensure_staging_space(destination: Path | str, floor_bytes: int | None = None) -> None:
    """Refuse if the filesystem that will ACTUALLY hold the sandbox is below the floor.

    `select_sandbox_root` checks the free space of the root it SELECTS. Nothing consumes
    that selection for placement yet (agent-harness#896): the clone is always staged
    locally under the leg's scratch dir. So a healthy configured root -- remote, or simply
    on another local filesystem -- returned early and the real destination was never
    measured, and recording `sandbox_root_applied=False` documents that without preventing
    it. Board round 7, codex, BLOCKING: "deferring remote placement is acceptable only if
    the actual staging filesystem is still checked."

    Filling the filesystem that holds the broker's scratch takes the host down with it,
    which is why this refuses rather than warns -- the same trade the floor was introduced
    for. Call it with the directory the clone will be written into, not the policy's
    selection.
    """
    floor = _DEFAULT_FLOOR_BYTES if floor_bytes is None else floor_bytes
    target = Path(destination)
    if not target.is_dir():
        # UNKNOWN IS NOT FULL, and this is where that has to be decided -- not by a
        # `free is not None` guard, which board round 8 showed is dead for a local path:
        # `_free_bytes_at` with no host always returns an int or raises. `_free_bytes`
        # walks up to the nearest existing ancestor, so an unmeasurable destination landed
        # on a pseudo-filesystem reporting 0 and REFUSED -- the opposite of the intent, and
        # the test that claimed otherwise monkeypatched a `None` production cannot produce.
        warnings.warn(
            f"cannot measure free space at {destination}; staging is NOT space-checked",
            RuntimeWarning, stacklevel=2,
        )
        return
    # `_free_bytes_at` with no host returns an int or raises -- it can never be None, so
    # the `free is not None` guard that stood here was DEAD, and the test that claimed to
    # cover it monkeypatched a None production cannot produce. That is the same vacuous
    # shape the comment above condemns, committed in the fix for it (board round 9).
    # Unmeasurable is decided above, by `is_dir()`, which is the reachable branch.
    free = _free_bytes_at(SandboxLocation(None, target), 5.0)
    if free < floor:
        raise SandboxSpaceError(
            f"the staging filesystem at {destination} has {free / 1024**3:.1f} GiB free, "
            f"below the {floor / 1024**3:.1f} GiB floor; refusing to stage a sandbox "
            "rather than fill the filesystem the broker and the host depend on"
        )


def select_sandbox_root(
    configured: str | None = None,
    fallback: str | os.PathLike[str] | None = None,
    *,
    floor_bytes: int | None = None,
    probe_timeout_s: float | None = None,
    roots: "Sequence[tuple[str | None, str]] | None" = None,
    accept: "Callable[[object], str | None] | None" = None,
) -> SandboxRootChoice:
    """Choose one root for a whole round, and say why.

    The choice is sticky per round, not per seat: four seats on different roots would have
    different speed and space characteristics while reviewing the same change, and cleanup
    would have to hunt in two places.

    ``roots`` is the ordered list of ``(backend name, root)`` candidates
    (:func:`configured_roots`); without it, ``configured`` is the single candidate. The
    first usable one is chosen; each one passed over adds its reason, and with none usable
    the round falls back to local. ``accept`` is asked about a candidate's placement backend
    BEFORE it is chosen and returns a refusal code or ``None``; it must not call the backend.
    A configured root is never rendered as written: every warning and reason uses the parsed,
    sanitized form.
    """
    floor = _DEFAULT_FLOOR_BYTES if floor_bytes is None else floor_bytes
    timeout = _DEFAULT_PROBE_TIMEOUT_S if probe_timeout_s is None else probe_timeout_s
    local = Path(fallback) if fallback is not None else Path(tempfile.gettempdir())
    if roots is None:
        configured = str(configured).strip() if configured else None
        roots = ((None, configured),) if configured else ()

    reasons: list[str] = []
    for name, raw in roots:
        choice, reason = _try_root(name, raw, floor=floor, timeout=timeout, accept=accept)
        if choice is not None:
            return choice
        label = f"{name}: {reason}" if name else reason
        warnings.warn(
            f"sandbox root {label}; falling back to {local}", RuntimeWarning, stacklevel=2,
        )
        reasons.append(label)
    if reasons:
        return _local_fallback(local, floor, timeout, "; ".join(reasons))

    free = _free_bytes_at(SandboxLocation(None, local), timeout) or 0
    if free < floor:
        raise SandboxSpaceError(
            f"refusing to create a sandbox: {local} has {free} bytes of free space, "
                f"below the {floor}-byte floor. Filling this filesystem would take the host "
                f"down; a refused round is recoverable."
        )
    return SandboxRootChoice(None, local, False)


def _try_root(
    name: str | None, raw: str, *, floor: int, timeout: float,
    accept: "Callable[[object], str | None] | None",
) -> tuple[SandboxRootChoice | None, str]:
    """One candidate: its choice, or why it was passed over (rendered sanitized)."""
    parsed = parse_location(raw)
    if parsed.refusal is not None:
        return None, f"{parsed}: {parsed.refusal}"
    if parsed.url:
        # A URL root names a placement backend. It is NEVER probed here: no ssh, no DNS, no
        # socket -- reachability is the backend's business, behind the placement seam.
        from . import sandbox_placement

        try:
            backend = sandbox_placement.backend_for_scheme(parsed.scheme)
        except sandbox_placement.PlacementUnavailable as exc:
            return None, f"{parsed}: {exc.code}"
        if backend is None:
            return None, f"{parsed}: no placement backend registered for scheme {parsed.scheme!r}"
        refusal = accept(backend) if accept is not None else None
        if refusal is not None:
            return None, f"{parsed}: {refusal}"
        return SandboxRootChoice(
            parsed.host, parsed.path, False, scheme=parsed.scheme, name=name,
        ), ""
    if _probe_with_deadline(str(parsed), timeout):
        remote_free = _free_bytes_at(parsed, timeout)
        # Unknown free space is not permission to proceed, but it is also not a reason to
        # abandon a reachable root: treat it as satisfying the floor only when it cannot be
        # measured at all.
        if remote_free is None or remote_free >= floor:
            return SandboxRootChoice(
                parsed.host, parsed.path, False, scheme=parsed.scheme, name=name,
            ), ""
        return None, f"{parsed} below floor"
    return None, f"{parsed} unreachable within {timeout}s"


def _local_fallback(local: Path, floor: int, timeout: float, reason: str) -> SandboxRootChoice:
    free = _free_bytes_at(SandboxLocation(None, local), timeout) or 0
    if free < floor:
        raise SandboxSpaceError(
            f"refusing to create a sandbox: {local} has {free} bytes of free space, "
            f"below the {floor}-byte floor. Filling this filesystem would take the host "
            f"down; a refused round is recoverable."
        )
    return SandboxRootChoice(None, local, True, reason)


@dataclass(frozen=True)
class EgressPolicy:
    """Deny private space, allow the public internet, allow the operator's named endpoints.

    A panelist needs to search, read documentation and install packages, so blanket egress
    denial is the wrong boundary. What must stay unreachable is everything INSIDE: the rest
    of the tailnet, loopback services (the review broker among them), docker bridges, and
    cloud metadata.

    ``allow`` is by HOST AND PORT, never by host alone: one machine often serves a model
    beside file shares, databases and ssh. It is empty unless the operator names endpoints.
    """

    allow: tuple[tuple[str, int], ...] = ()

    def allows(self, host: str, port: int) -> bool:
        if (host, port) in self.allow:
            return True
        try:
            address = ip_address(host)
        except ValueError:
            return True  # a name resolves publicly or not at all; the filter enforces on the resolved IP
        if address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved:
            return False
        if address.is_private:
            return False
        # 100.64.0.0/10 (CGNAT) is the tailnet. Python calls it neither private nor global.
        if address.version == 4 and int(address) >> 22 == (100 << 2 | 1):
            return False
        return bool(address.is_global)


def egress_allowlist() -> EgressPolicy:
    """The policy with the operator's ``[sandbox] allow_private_endpoints`` (default: none).

    A malformed setting raises ``EgressUnavailable`` in every egress mode, so it refuses the
    launch: it is neither ignored nor read as an allow.
    """
    from .advisor_board import config as _board_config
    from .sandbox_egress import EgressUnavailable

    try:
        return EgressPolicy(_board_config.load_private_endpoints())
    except (_board_config.BoardConfigError, OSError) as exc:
        raise EgressUnavailable(SETTINGS_REFUSAL) from exc


# ----------------------------------------------------------------------------------------
# Placement process configuration (v13 PLACECLI). The client flag selects exactly one
# operator-owned file under the account's home; no environment variable selects or
# overrides a client, a configuration, a certificate or an inventory.
# ----------------------------------------------------------------------------------------

PLACEMENT_CLIENT_CONFIG_SCHEMA = "placement.client-config.v1"
PLACEMENT_HOST_CONFIG_SCHEMA = "placement.host-config.v1"
#: ``sha256(b"seat_resource_caps_unavailable")``: the documented ``seat_caps_sha256``
#: sentinel when the caps record cannot be read; it matches no reservable configuration.
SEAT_CAPS_UNAVAILABLE_SHA256 = hashlib.sha256(b"seat_resource_caps_unavailable").hexdigest()
_PLACEMENT_CONFIG_MAX = 65536
_PLACEMENT_CLIENTS = ("agent-harness", "agent-toolkit")
_PLACEMENT_WORKLOADS = {
    "agent-harness": frozenset({"leg", "qualification", "implementation"}),
    "agent-toolkit": frozenset({"pi-runner"}),
}
_PLACEMENT_POLICY_VECTORS = ("minimal-with-app", "minimal-without-app", "full-remote-pi-runner")
_PLACEMENT_TARGET_ORDER = {"openshell": 0, "local": 1, "e2b": 2}
_PROVIDER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_OPAQUE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}")
_ENDPOINT_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_CLIENT_KEYS = frozenset({"schema", "client", "providers", "targets", "seat_route", "launch"})
_HOST_KEYS = frozenset({"schema", "local_headroom"})
#: One shape per provider kind. An endpoint provider adds its endpoints to the effective
#: egress grant; a provider reached only through the link (``"reach": "link"``) adds its
#: name and no rule. Any other shape refuses.
_ENDPOINT_PROVIDER_KEYS = frozenset({"endpoints", "workloads", "policy_vectors"})
_LINK_PROVIDER_KEYS = frozenset({"reach", "workloads", "policy_vectors"})
_PROVIDER_REACH_LINK = "link"
_TARGET_KEYS = frozenset({"name", "kind", "rank", "transport_id", "root",
                          "probe_receipt_providers", "od7_providers"})
_MAX_TARGETS = 8
_MAX_PROVIDERS = 64


class PlacementConfigError(ValueError):
    """The selected placement configuration is unusable. ``str()`` is a closed code."""

    def __init__(self, code: str = "placement_config_invalid") -> None:
        super().__init__(code)
        self.code = code

    def __str__(self) -> str:
        return self.code


@dataclass(frozen=True)
class PlacementProvider:
    name: str
    endpoints: tuple[tuple[str, int], ...]
    workloads: frozenset[str]
    policy_vectors: frozenset[str]

    @property
    def link_only(self) -> bool:
        """Reached only through the link: no endpoint of its own (the loader never admits an
        endpoint provider with an empty endpoint set)."""
        return not self.endpoints


@dataclass(frozen=True)
class PlacementTargetConfig:
    name: str
    kind: str
    rank: int
    transport_id: str
    #: The parsed root of a remote target (``openshell://host/path``); ``None`` otherwise.
    root: SandboxRootChoice | None
    #: Providers the generic egress-and-credential probe cleared on this owned host.
    probe_receipt_providers: frozenset[str]
    #: Providers with a current OD-7 clearance for this third-party target.
    od7_providers: frozenset[str]


@dataclass(frozen=True)
class PlacementClientConfig:
    """One client's effective operator configuration and its ``config_sha256``."""

    client: str
    local_headroom: Mapping[str, object]
    providers: Mapping[str, PlacementProvider]
    targets: tuple[PlacementTargetConfig, ...]
    seat_route: Mapping[str, str]
    launch: Mapping[str, object] | None
    policy_digests: Mapping[str, str]
    seat_caps_sha256: str
    canonical: bytes
    config_sha256: str

    def target(self, name: str) -> PlacementTargetConfig | None:
        return next((target for target in self.targets if target.name == name), None)


def account_home() -> Path:
    """The account's home directory, which holds the operator placement configuration and
    the per-client inventories. ``XDG_*`` and placement-named variables are not read."""
    return Path(os.path.expanduser("~"))


def placement_config_root() -> Path:
    return account_home() / ".config" / "agent-harness" / "placement"


def placement_state_root() -> Path:
    return account_home() / ".local" / "state" / "agent-harness" / "placement"


def _read_operator_file(path: Path) -> bytes | None:
    """A regular file owned by this user and writable by nobody else, or ``None`` if absent."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise PlacementConfigError() from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or info.st_size > _PLACEMENT_CONFIG_MAX):
            raise PlacementConfigError()
        data = os.read(fd, _PLACEMENT_CONFIG_MAX + 1)
    except PlacementConfigError:
        raise
    except OSError:
        raise PlacementConfigError() from None
    finally:
        os.close(fd)
    if len(data) > _PLACEMENT_CONFIG_MAX:
        raise PlacementConfigError()
    return data


def _strict_config_object(raw: bytes) -> dict[str, object]:
    from .placement_process_contract import ProtocolError, load_strict_object

    try:
        return load_strict_object(raw)
    except ProtocolError:
        raise PlacementConfigError() from None


def _require(condition: bool) -> None:
    if not condition:
        raise PlacementConfigError()


def _names(value: object, *, allowed: frozenset[str] | None = None, pattern=_PROVIDER_NAME) -> frozenset[str]:
    _require(isinstance(value, list) and all(isinstance(item, str) for item in value))
    names = frozenset(value)  # type: ignore[arg-type]
    _require(len(names) == len(value))  # type: ignore[arg-type]
    _require(all(pattern.fullmatch(name) for name in names))
    if allowed is not None:
        _require(names <= allowed)
    return names


def _endpoint(value: object) -> tuple[str, int]:
    _require(isinstance(value, dict) and set(value) == {"host", "port"})
    host, port = value["host"], value["port"]  # type: ignore[index]
    _require(isinstance(host, str) and bool(_ENDPOINT_HOST.fullmatch(host)))
    _require(all(label and len(label) <= 63 for label in host.split(".")))
    _require(type(port) is int and 0 < port < 65536)
    return host.lower(), port


def placement_headroom_defaults() -> dict[str, object]:
    from .advisor_board.config import BoardConfigError, load_placement_headroom_defaults

    try:
        return load_placement_headroom_defaults()
    except BoardConfigError:
        raise PlacementConfigError() from None


def _effective_headroom(host: dict[str, object] | None) -> dict[str, object]:
    from .placement_process_contract import LocalHeadroomConfig, ProtocolError

    values = placement_headroom_defaults()
    if host is not None:
        _require(set(host) <= _HOST_KEYS and host.get("schema") == PLACEMENT_HOST_CONFIG_SCHEMA)
        overrides = host.get("local_headroom", {})
        _require(isinstance(overrides, dict) and set(overrides) <= set(values))
        values.update(overrides)  # type: ignore[arg-type]
    try:
        return LocalHeadroomConfig.from_json(values).to_json()
    except ProtocolError:
        raise PlacementConfigError() from None


def _policy_digests() -> dict[str, str]:
    """The accepted policy names and their recorded digests (status may stay pending)."""
    from importlib import resources

    try:
        raw = resources.files(__package__).joinpath(
            "contracts/placement/vectors/policies.json").read_bytes()
        document = _strict_config_object(raw)
        valid = document["valid"]
        digests = {row["name"]: row["policy_digest"] for row in valid}  # type: ignore[index, union-attr]
    except (OSError, KeyError, TypeError, ValueError):
        raise PlacementConfigError() from None
    _require(all(name in digests for name in _PLACEMENT_POLICY_VECTORS))
    return {name: digests[name] for name in _PLACEMENT_POLICY_VECTORS}


def _placement_policies_raw() -> bytes:
    from importlib import resources

    return resources.files(__package__).joinpath("contracts/placement/vectors/policies.json").read_bytes()


def placement_policy_status() -> str:
    """The packaged policy vectors' ``status`` (``pending_qualification`` until ACTIVATE
    repins them). An unreadable file, a strict-parse failure, or a missing or non-string
    status raises :class:`PlacementConfigError`; it is never guessed at."""
    try:
        raw = _placement_policies_raw()
    except OSError:
        raise PlacementConfigError() from None
    document = _strict_config_object(raw)
    _require(isinstance(document, dict))
    status = document.get("status")
    _require(isinstance(status, str))
    return status  # type: ignore[return-value]


def placement_sandbox_egress_providers(config: PlacementClientConfig) -> tuple[str, ...]:
    """The sorted names of providers in this effective configuration that serve
    ``pi-runner`` and grant sandbox egress (any provider that is not link-only), whatever
    their policy vectors. Empty when every ``pi-runner`` provider is reached only through
    the link; always empty for a client without ``pi-runner``."""
    return tuple(sorted(name for name, provider in config.providers.items()
                        if "pi-runner" in provider.workloads and not provider.link_only))


def placement_policy_baseline(name: str) -> tuple[tuple[str, int], ...]:
    """The egress baseline a named policy vector grants: every ``host``/``port`` endpoint in
    its ``network_policies``. An unknown shape refuses rather than being guessed at."""
    from importlib import resources

    try:
        raw = resources.files(__package__).joinpath(
            "contracts/placement/vectors/policies.json").read_bytes()
        document = _strict_config_object(raw)
        rows = [row for row in document["valid"] if row["name"] == name]  # type: ignore[index, union-attr]
    except (OSError, KeyError, TypeError, ValueError):
        raise PlacementConfigError() from None
    _require(len(rows) == 1)
    policies = rows[0]["policy"].get("network_policies", {})  # type: ignore[union-attr]
    _require(isinstance(policies, dict))
    endpoints: set[tuple[str, int]] = set()
    for rule in policies.values():  # type: ignore[union-attr]
        _require(isinstance(rule, dict) and isinstance(rule.get("endpoints", []), list))
        for endpoint in rule.get("endpoints", []):  # type: ignore[union-attr]
            _require(isinstance(endpoint, dict) and {"host", "port"} <= set(endpoint))
            endpoints.add(_endpoint({"host": endpoint["host"], "port": endpoint["port"]}))
    return tuple(sorted(endpoints))


def _parse_target(value: object) -> PlacementTargetConfig:
    _require(isinstance(value, dict) and {"name", "kind", "rank", "transport_id"} <= set(value)
             and set(value) <= _TARGET_KEYS)
    name, kind, rank = value["name"], value["kind"], value["rank"]  # type: ignore[index]
    transport = value["transport_id"]  # type: ignore[index]
    _require(isinstance(name, str) and bool(_OPAQUE_ID.fullmatch(name)))
    _require(kind in _PLACEMENT_TARGET_ORDER)
    _require(type(rank) is int and 0 <= rank <= 255)
    _require(isinstance(transport, str) and bool(_OPAQUE_ID.fullmatch(transport)))
    root: SandboxRootChoice | None = None
    if kind == "openshell":
        text = value.get("root")  # type: ignore[union-attr]
        _require(isinstance(text, str))
        location = parse_location(text)  # type: ignore[arg-type]
        _require(location.scheme == "openshell" and location.url and location.refusal is None
                 and bool(location.host))
        root = SandboxRootChoice(location.host, location.path, False, scheme="openshell", name=name)
    else:
        _require("root" not in value)  # type: ignore[operator]
    if kind == "local":
        root = SandboxRootChoice(None, Path("/"), False, scheme="local", name=name)
    probe = _names(value.get("probe_receipt_providers", []))  # type: ignore[union-attr]
    od7 = _names(value.get("od7_providers", []))  # type: ignore[union-attr]
    return PlacementTargetConfig(name, kind, rank, transport, root, probe, od7)  # type: ignore[arg-type]


def _parse_placement_provider(name: str, body: object, workloads: frozenset[str]) -> PlacementProvider:
    """One operator provider body. Exactly one of two shapes: an endpoint provider
    (``endpoints``: 1-16 unique endpoints) or a provider reached only through the link
    (``"reach": "link"``, no ``endpoints``). Both name their ``workloads`` and
    ``policy_vectors``. Anything else refuses ``placement_config_invalid``."""
    _require(isinstance(body, dict))
    keys = set(body)  # type: ignore[arg-type]
    if keys == _LINK_PROVIDER_KEYS:
        reach = body["reach"]  # type: ignore[index]
        _require(type(reach) is str and reach == _PROVIDER_REACH_LINK)
        endpoints: tuple[tuple[str, int], ...] = ()
    else:
        _require(keys == _ENDPOINT_PROVIDER_KEYS)
        endpoints_raw = body["endpoints"]  # type: ignore[index]
        _require(isinstance(endpoints_raw, list) and 0 < len(endpoints_raw) <= 16)
        endpoints = tuple(sorted({_endpoint(item) for item in endpoints_raw}))
        _require(len(endpoints) == len(endpoints_raw))
    return PlacementProvider(
        name, endpoints,
        _names(body["workloads"], allowed=workloads, pattern=re.compile(r"[a-z-]+")),  # type: ignore[index]
        _names(body["policy_vectors"], allowed=frozenset(_PLACEMENT_POLICY_VECTORS),  # type: ignore[index]
               pattern=re.compile(r"[a-z-]+")),
    )


def _placement_provider_effective(provider: PlacementProvider) -> dict[str, object]:
    """A provider's canonical form inside the effective configuration. An endpoint provider
    keeps its v1 form byte for byte (no ``reach`` member), so its ``config_sha256`` is
    unchanged; a link-only provider carries ``"reach": "link"`` and no ``endpoints``."""
    if provider.link_only:
        return {"reach": _PROVIDER_REACH_LINK,
                "workloads": sorted(provider.workloads),
                "policy_vectors": sorted(provider.policy_vectors)}
    return {"endpoints": [{"host": h, "port": p} for h, p in provider.endpoints],
            "workloads": sorted(provider.workloads),
            "policy_vectors": sorted(provider.policy_vectors)}


def load_placement_client_config(
    client: str, *, config_root: Path | None = None, seat_caps_sha256: str,
) -> PlacementClientConfig:
    """Load the selected client's operator configuration (absent file: no providers and no
    targets, so every reservation refuses) and the host's thresholds, resolve every
    referenced artifact, and bind the whole effective value with ``config_sha256``: the
    SHA-256 of its RFC 8785 serialization, ``seat_caps_sha256`` and an uninterpreted
    top-level ``launch`` object included. Any other unknown member refuses."""
    from .placement_process_contract import canonical_bytes

    _require(client in _PLACEMENT_CLIENTS)
    _require(isinstance(seat_caps_sha256, str) and bool(re.fullmatch(r"[0-9a-f]{64}", seat_caps_sha256)))
    root = config_root if config_root is not None else placement_config_root()
    host_raw = _read_operator_file(root / "host.json")
    host = _strict_config_object(host_raw) if host_raw is not None else None
    headroom = _effective_headroom(host)
    raw = _read_operator_file(root / f"{client}.json")
    document = (_strict_config_object(raw) if raw is not None
                else {"schema": PLACEMENT_CLIENT_CONFIG_SCHEMA, "client": client})
    _require(set(document) <= _CLIENT_KEYS)
    _require(document.get("schema") == PLACEMENT_CLIENT_CONFIG_SCHEMA and document.get("client") == client)
    workloads = _PLACEMENT_WORKLOADS[client]
    providers_raw = document.get("providers", {})
    _require(isinstance(providers_raw, dict) and len(providers_raw) <= _MAX_PROVIDERS)
    providers: dict[str, PlacementProvider] = {}
    for name, body in sorted(providers_raw.items()):  # type: ignore[union-attr]
        _require(isinstance(name, str) and bool(_PROVIDER_NAME.fullmatch(name)))
        providers[name] = _parse_placement_provider(name, body, workloads)
    targets_raw = document.get("targets", [])
    _require(isinstance(targets_raw, list) and len(targets_raw) <= _MAX_TARGETS)
    targets = tuple(sorted((_parse_target(item) for item in targets_raw), key=lambda t: t.rank))
    _require(len({t.name for t in targets}) == len(targets) == len({t.rank for t in targets}))
    seat_route_raw = document.get("seat_route", {})
    _require(isinstance(seat_route_raw, dict))
    if client == "agent-toolkit":
        # pi-runner walks the agent and executor order: ai, then local, then E2B.
        _require(not seat_route_raw)
        kinds = [_PLACEMENT_TARGET_ORDER[t.kind] for t in targets]
        _require(kinds == sorted(kinds) and len({t.kind for t in targets if t.kind != "openshell"})
                 == len([t for t in targets if t.kind != "openshell"]))
    seat_route: dict[str, str] = {}
    for workload, target in sorted(seat_route_raw.items()):  # type: ignore[union-attr]
        _require(workload in workloads and isinstance(target, str))
        _require(any(t.name == target for t in targets))
        seat_route[workload] = target  # type: ignore[assignment]
    # A present ``launch`` member must be an object (binding §4.1); ``null`` is not absence.
    _require("launch" not in document or isinstance(document["launch"], dict))
    launch = document.get("launch")
    policy_digests = _policy_digests()
    effective: dict[str, object] = {
        "schema": PLACEMENT_CLIENT_CONFIG_SCHEMA,
        "client": client,
        "local_headroom": headroom,
        "providers": {name: _placement_provider_effective(provider)
                      for name, provider in providers.items()},
        "targets": [{"name": t.name, "kind": t.kind, "rank": t.rank, "transport_id": t.transport_id,
                     "root": None if t.kind != "openshell" else _root_text(t.root),
                     "probe_receipt_providers": sorted(t.probe_receipt_providers),
                     "od7_providers": sorted(t.od7_providers)} for t in targets],
        "seat_route": seat_route,
        "policy_vectors": policy_digests,
        "seat_caps_sha256": seat_caps_sha256,
    }
    if launch is not None:
        effective["launch"] = launch
    try:
        canonical = canonical_bytes(effective)
    except (TypeError, ValueError, OverflowError):
        raise PlacementConfigError() from None
    return PlacementClientConfig(
        client, headroom, providers, targets, seat_route,
        None if launch is None else dict(launch), policy_digests, seat_caps_sha256, canonical,  # type: ignore[arg-type]
        hashlib.sha256(canonical).hexdigest(),
    )


def _root_text(root: SandboxRootChoice | None) -> str | None:
    if root is None:
        return None
    return f"{root.scheme}://{root.host or ''}{root.path.as_posix()}"


# -- local headroom observation ------------------------------------------------------------

_PROC_MEMINFO = Path("/proc/meminfo")
_PROC_LOADAVG = Path("/proc/loadavg")
_PRESSURE_IO = Path("/proc/pressure/io")
_PRESSURE_MEMORY = Path("/proc/pressure/memory")


def _meminfo_bytes(text: str, key: str) -> int | None:
    for line in text.splitlines():
        name, sep, rest = line.partition(":")
        if sep and name == key:
            fields = rest.split()
            if len(fields) == 2 and fields[1] == "kB" and fields[0].isdigit():
                return int(fields[0]) * 1024
            return None
    return None


def _pressure_avg10(path: Path, line_kind: str) -> float | None:
    """``avg10`` of the ``some`` or ``full`` line of a PSI file; ``None`` when the file or
    the line is missing, unreadable or malformed."""
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0] == line_kind:
            values = dict(field.partition("=")[::2] for field in fields[1:])
            try:
                value = float(values["avg10"])
            except (KeyError, ValueError):
                return None
            return value if value == value and 0 <= value <= 100 else None
    return None


def observe_local_pressure() -> dict[str, float | int | None]:
    """One reading of the host's memory, load and pressure; any unreadable part is ``None``."""
    try:
        meminfo = _PROC_MEMINFO.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        meminfo = ""
    try:
        load = float(_PROC_LOADAVG.read_text(encoding="ascii").split()[0])
        cpus = os.sysconf("SC_NPROCESSORS_ONLN")
        load_percent = 100.0 * load / cpus if cpus and cpus > 0 else None
    except (OSError, UnicodeDecodeError, ValueError, IndexError):
        load_percent = None
    return {
        "memory_available_bytes": _meminfo_bytes(meminfo, "MemAvailable"),
        "memory_total_bytes": _meminfo_bytes(meminfo, "MemTotal"),
        "load_per_cpu_percent": load_percent,
        "io_full_avg10": _pressure_avg10(_PRESSURE_IO, "full"),
        "memory_some_avg10": _pressure_avg10(_PRESSURE_MEMORY, "some"),
    }
