"""Per-run workspace-backed temporary scratch directories and FD-anchored cleanup (agent-harness#1220).

Threat model and POSIX boundary
-------------------------------
Enforced invariants on POSIX platforms supporting ``O_NOFOLLOW`` and ``dir_fd``:

1. **Cross-user isolation**: Every scratch leaf (``<run_dir>/tmp`` and
   ``.phase-loop/tmp/<run_id>``) and the ``.phase-loop/tmp`` container are
   enforced mode ``0o700`` via ``os.fchmod``; every ``.phase-loop/...`` ancestor
   is verified owned by ``os.getuid()`` and non-writable by group/others
   (``st_mode & 0o022 == 0``), preserving owned ``0o755`` checkouts while
   refusing ``0o775``/``0o777`` ancestors.
2. **Hostile child-process contents**: All traversal, stat, sentinel reading,
   and unlinking inside a scratch leaf run strictly through verified directory
   file descriptors with ``O_NOFOLLOW`` and ``O_NONBLOCK`` (FIFO-safe). Regular
   files and symlinks are never ``chmod``ded, so externally hard-linked files
   keep their permissions untouched.
3. **Cooperative ``phase-loop`` concurrency**: Allocation and the entire cleanup
   critical section (from ancestor/leaf open and sentinel validation through
   final ``rmdir``) are serialized on ``.phase-loop/.scratch-namespace.lock``
   (verified regular, caller-owned, ``st_nlink == 1``, mode ``0o600``).
4. **Pre-drain and pre-``rmdir`` replacement refusal**: Before calling
   ``os.rmdir(leaf_name, dir_fd=parent_fd)`` while holding the namespace lock
   and keeping ``leaf_fd`` open, ``os.stat(leaf_name, dir_fd=parent_fd,
   follow_symlinks=False)`` must still match ``(leaf_dev, leaf_ino)``; otherwise
   ``rmdir`` is skipped and the replacement directory survives untouched.

Explicitly stated residual POSIX kernel limitation: POSIX/Linux provides neither
an atomic ``mkdir_returning_fd`` syscall nor an ``rmdir_by_fd`` syscall, so a
*non-cooperative* same-UID process mutating ``parent_dir`` outside
``.scratch-namespace.lock`` during the uninterruptible ``mkdir``->``open`` or
``stat``->``rmdir`` syscall window cannot be ruled out by userspace syscalls
alone.

On platforms without ``O_NOFOLLOW`` + ``dir_fd`` support (such as native
Windows), scratch directories are still allocated under the workspace and
exported to child environments, while closeout retains scratch safely with
``cleanup_refused_reason="fd_anchored_cleanup_unavailable_on_platform"`` rather
than performing unsafe pathname-based recursive deletion.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import math
import os
import secrets
import stat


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
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Mapping

from .models import utc_now

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

RUN_SCRATCH_SENTINEL_NAME = ".phase-loop-scratch.json"
RUN_SCRATCH_LOCK_NAME = ".scratch-namespace.lock"
RUN_SCRATCH_SENTINEL_MAX_BYTES = 65536
KEEP_RUN_TMP_ENV = "PHASE_LOOP_KEEP_RUN_TMP"
RUN_TMP_ENV_VARS = ("TMPDIR", "TEMP", "TMP", "CLAUDE_CODE_TMPDIR")
VERIFICATION_TMP_ENV_VARS = ("TMPDIR", "TEMP", "TMP")

_ACTIVE_RUN_TMP_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "phase_loop_active_run_tmp_dir",
    default=None,
)

# Test-only hooks for deterministic concurrency / race simulations.
_TEST_HOOK_AFTER_LEAF_MKDIR = None
_TEST_HOOK_DURING_DRAIN = None
_TEST_HOOK_BEFORE_PRE_RMDIR_STAT = None
_TEST_HOOK_BEFORE_LOCK_ACQUIRE = None
_TEST_HOOK_AFTER_EACCES_BEFORE_STAT = None
_TEST_HOOK_BEFORE_INODE_CHMOD = None


class RunScratchAllocationError(RuntimeError):
    """Raised when a per-run scratch directory cannot be safely allocated."""


class _CleanupRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def keep_run_tmp_from_env(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    raw = str(source.get(KEEP_RUN_TMP_ENV, "")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def active_run_tmp_dir() -> Path | None:
    return _ACTIVE_RUN_TMP_DIR.get()


def run_tmp_dir_str(explicit: Path | str | None = None) -> str | None:
    if explicit is not None:
        return str(explicit)
    active = _ACTIVE_RUN_TMP_DIR.get()
    return str(active) if active is not None else None


@contextlib.contextmanager
def run_tmp_context(path: Path | str | None) -> Iterator[Path | None]:
    target = Path(path) if path is not None else None
    token = _ACTIVE_RUN_TMP_DIR.set(target)
    try:
        yield target
    finally:
        _ACTIVE_RUN_TMP_DIR.reset(token)


def apply_run_tmp_env(
    env: dict[str, str],
    run_tmp_dir: Path | str | None,
    *,
    include_claude: bool = True,
    preserve_keys: frozenset[str] = frozenset(),
) -> dict[str, str]:
    """Point temporary-directory environment variables at ``run_tmp_dir``."""
    if run_tmp_dir is None:
        return env
    target = str(run_tmp_dir)
    keys = RUN_TMP_ENV_VARS if include_claude else VERIFICATION_TMP_ENV_VARS
    for key in keys:
        if key in preserve_keys:
            continue
        env[key] = target
    return env


def _supports_fd_anchored_ops() -> bool:
    return (
        os.name == "posix"
        and fcntl is not None
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and os.open in getattr(os, "supports_dir_fd", set())
        and os.stat in getattr(os, "supports_dir_fd", set())
        and os.unlink in getattr(os, "supports_dir_fd", set())
        and os.rmdir in getattr(os, "supports_dir_fd", set())
    )


def _is_valid_rel_part(part: str) -> bool:
    return bool(part) and part not in {".", ".."} and "/" not in part and "\\" not in part and "\x00" not in part


@dataclass(frozen=True)
class RunScratchHandle:
    repo_root: Path
    rel_parent_parts: tuple[str, ...]
    leaf_name: str
    tmp_dir: Path
    repo_dev: int
    repo_ino: int
    parent_dev: int
    parent_ino: int
    leaf_dev: int
    leaf_ino: int
    owner_uid: int | None
    scratch_token: str
    keep_run_tmp: bool = False
    fd_anchored: bool = True

    def to_metadata(self) -> dict[str, object]:
        return {
            "rel_parent_parts": list(self.rel_parent_parts),
            "leaf_name": self.leaf_name,
            "tmp_dir": str(self.tmp_dir),
            "repo_dev": self.repo_dev,
            "repo_ino": self.repo_ino,
            "parent_dev": self.parent_dev,
            "parent_ino": self.parent_ino,
            "leaf_dev": self.leaf_dev,
            "leaf_ino": self.leaf_ino,
            "owner_uid": self.owner_uid,
            "scratch_token": self.scratch_token,
            "keep_run_tmp": bool(self.keep_run_tmp),
            "fd_anchored": bool(self.fd_anchored),
        }

    @classmethod
    def from_metadata(cls, repo_root: Path, data: object) -> "RunScratchHandle | None":
        if not isinstance(data, Mapping):
            return None
        raw_parts = data.get("rel_parent_parts")
        leaf_name = data.get("leaf_name")
        scratch_token = data.get("scratch_token")
        if (
            not isinstance(raw_parts, (list, tuple))
            or not raw_parts
            or not all(isinstance(part, str) and _is_valid_rel_part(part) for part in raw_parts)
            or raw_parts[0] != ".phase-loop"
            or not isinstance(leaf_name, str)
            or not _is_valid_rel_part(leaf_name)
            or not isinstance(scratch_token, str)
            or not scratch_token
        ):
            return None
        int_fields: dict[str, int] = {}
        for field_name in ("repo_dev", "repo_ino", "parent_dev", "parent_ino", "leaf_dev", "leaf_ino"):
            value = data.get(field_name)
            if isinstance(value, bool) or not isinstance(value, int):
                return None
            int_fields[field_name] = value
        owner_uid = data.get("owner_uid")
        if owner_uid is not None and (isinstance(owner_uid, bool) or not isinstance(owner_uid, int)):
            return None
        resolved_repo = Path(repo_root).resolve()
        parts_tuple = tuple(raw_parts)
        tmp_dir = resolved_repo.joinpath(*parts_tuple, leaf_name)
        return cls(
            repo_root=resolved_repo,
            rel_parent_parts=parts_tuple,
            leaf_name=leaf_name,
            tmp_dir=tmp_dir,
            repo_dev=int_fields["repo_dev"],
            repo_ino=int_fields["repo_ino"],
            parent_dev=int_fields["parent_dev"],
            parent_ino=int_fields["parent_ino"],
            leaf_dev=int_fields["leaf_dev"],
            leaf_ino=int_fields["leaf_ino"],
            owner_uid=owner_uid,
            scratch_token=scratch_token,
            keep_run_tmp=bool(data.get("keep_run_tmp", False)),
            fd_anchored=bool(data.get("fd_anchored", True)),
        )


def _supports_inode_chmod_recovery() -> bool:
    return hasattr(os, "O_PATH") and os.path.isdir("/proc/self/fd")


def _repair_mode_via_inode(
    parent_fd: int,
    name: str,
    *,
    expect_dir: bool,
    my_uid: int,
    required_bits: int,
    target_mode_fn: Callable[[os.stat_result], int],
    require_no_other_write: bool = False,
    require_nlink_one: bool = False,
    require_nlink_two: bool = False,
    expected_identity: tuple[int, int] | None = None,
    refuse_on_error: bool = False,
    invalid_reason: str = "ancestor_identity_invalid",
    writable_reason: str = "ancestor_writable_by_others",
) -> os.stat_result:
    """Validate and (when missing owner bits) repair ``parent_fd/name`` strictly through an
    ``O_PATH | O_NOFOLLOW`` inode handle, never via pathname-based ``os.chmod``."""
    def _fail(reason: str, message: str, cause: Exception | None = None) -> None:
        if refuse_on_error:
            raise _CleanupRefused(reason) from cause
        raise RunScratchAllocationError(message) from cause

    if _TEST_HOOK_AFTER_EACCES_BEFORE_STAT is not None:
        _TEST_HOOK_AFTER_EACCES_BEFORE_STAT(parent_fd, name)

    if _supports_inode_chmod_recovery():
        o_path_flags = os.O_PATH | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            path_fd = os.open(name, o_path_flags, dir_fd=parent_fd)
        except OSError as exc:
            _fail(invalid_reason, f"{invalid_reason}: {name!r}", exc)
        try:
            st = os.fstat(path_fd)
            type_ok = stat.S_ISDIR(st.st_mode) if expect_dir else stat.S_ISREG(st.st_mode)
            if (
                not type_ok
                or st.st_uid != my_uid
                or (require_nlink_one and st.st_nlink != 1)
                or (require_nlink_two and st.st_nlink != 2)
                or (expected_identity is not None and (st.st_dev, st.st_ino) != expected_identity)
            ):
                _fail(invalid_reason, f"{invalid_reason}: {name!r}")
            if require_no_other_write and (st.st_mode & 0o022) != 0:
                _fail(
                    writable_reason,
                    f"scratch ancestor {name!r} is writable by group/others (mode {stat.S_IMODE(st.st_mode):#o})",
                )
            if (st.st_mode & required_bits) == required_bits:
                # Peer already restored required owner bits between EACCES and inspection.
                return st
            if _TEST_HOOK_BEFORE_INODE_CHMOD is not None:
                _TEST_HOOK_BEFORE_INODE_CHMOD(parent_fd, name)
            try:
                os.chmod(f"/proc/self/fd/{path_fd}", target_mode_fn(st))
            except OSError as exc:
                _fail("permission_repair_unavailable", f"cannot repair permissions on {name!r}", exc)
            return st
        finally:
            os.close(path_fd)

    # Platform lacks O_PATH + /proc/self/fd: inspect read-only via lstat-equivalent dir_fd stat
    # ONLY to allow retry when a peer already repaired permissions; never call pathname chmod.
    try:
        st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        _fail(invalid_reason, f"{invalid_reason}: {name!r}", exc)
    type_ok = stat.S_ISDIR(st.st_mode) if expect_dir else stat.S_ISREG(st.st_mode)
    if (
        not type_ok
        or st.st_uid != my_uid
        or (require_nlink_one and st.st_nlink != 1)
        or (require_nlink_two and st.st_nlink != 2)
        or (expected_identity is not None and (st.st_dev, st.st_ino) != expected_identity)
    ):
        _fail(invalid_reason, f"{invalid_reason}: {name!r}")
    if require_no_other_write and (st.st_mode & 0o022) != 0:
        _fail(
            writable_reason,
            f"scratch ancestor {name!r} is writable by group/others (mode {stat.S_IMODE(st.st_mode):#o})",
        )
    if (st.st_mode & required_bits) == required_bits:
        return st
    _fail(
        "permission_repair_unavailable",
        f"cannot safely repair permissions on {name!r} without inode-pinned handle",
    )
    raise AssertionError("unreachable")


def _open_dir_component_fd(
    parent_fd: int,
    name: str,
    *,
    create: bool,
    enforce_private: bool,
    require_no_other_write: bool = True,
    refuse_on_error: bool = False,
) -> tuple[int, os.stat_result]:
    """Open (and optionally create) a single directory component via ``dir_fd``."""
    my_uid = os.getuid()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    last_exc: Exception | None = None
    for _ in range(4):
        try:
            fd = os.open(name, flags, dir_fd=parent_fd)
        except FileNotFoundError as exc:
            if not create:
                raise
            try:
                os.mkdir(name, 0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            last_exc = exc
            continue
        except PermissionError as exc:
            _repair_mode_via_inode(
                parent_fd,
                name,
                expect_dir=True,
                my_uid=my_uid,
                required_bits=0o700,
                target_mode_fn=lambda st: 0o700 if enforce_private else ((st.st_mode & 0o777) | 0o700),
                require_no_other_write=require_no_other_write,
                refuse_on_error=refuse_on_error,
                invalid_reason="ancestor_identity_invalid",
                writable_reason="ancestor_writable_by_others",
            )
            last_exc = exc
            continue

        try:
            st = os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != my_uid:
                if refuse_on_error:
                    raise _CleanupRefused("ancestor_identity_invalid")
                raise RunScratchAllocationError(f"scratch ancestor {name!r} is not an owned directory")
            if require_no_other_write and (st.st_mode & 0o022) != 0:
                if refuse_on_error:
                    raise _CleanupRefused("ancestor_writable_by_others")
                raise RunScratchAllocationError(
                    f"scratch ancestor {name!r} is writable by group/others (mode {stat.S_IMODE(st.st_mode):#o})"
                )
            if enforce_private and (st.st_mode & 0o777) != 0o700:
                os.fchmod(fd, 0o700)
                st = os.fstat(fd)
            elif (st.st_mode & 0o700) != 0o700:
                os.fchmod(fd, (st.st_mode & 0o777) | 0o700)
                st = os.fstat(fd)
            return fd, st
        except Exception:
            os.close(fd)
            raise

    if refuse_on_error:
        raise _CleanupRefused("ancestor_open_retry_exhausted") from last_exc
    raise RunScratchAllocationError(f"failed to open scratch ancestor {name!r}") from last_exc


def _acquire_namespace_lock(pl_fd: int, *, refuse_on_error: bool = False) -> int:
    """Open, validate (regular, owned, ``st_nlink == 1``, mode ``0o600``), and exclusively lock
    ``.phase-loop/.scratch-namespace.lock`` via ``dir_fd``."""
    my_uid = os.getuid()
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
    last_exc: Exception | None = None
    for _ in range(4):
        try:
            lock_fd = os.open(RUN_SCRATCH_LOCK_NAME, flags, 0o600, dir_fd=pl_fd)
        except PermissionError as exc:
            _repair_mode_via_inode(
                pl_fd,
                RUN_SCRATCH_LOCK_NAME,
                expect_dir=False,
                my_uid=my_uid,
                required_bits=0o600,
                target_mode_fn=lambda _st: 0o600,
                require_nlink_one=True,
                refuse_on_error=refuse_on_error,
                invalid_reason="invalid_namespace_lock",
            )
            last_exc = exc
            continue
        except OSError as exc:
            if refuse_on_error:
                raise _CleanupRefused("invalid_namespace_lock") from exc
            raise RunScratchAllocationError(f"cannot open scratch namespace lock: {exc}") from exc

        try:
            st = os.fstat(lock_fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != my_uid or st.st_nlink != 1:
                if refuse_on_error:
                    raise _CleanupRefused("invalid_namespace_lock")
                raise RunScratchAllocationError("invalid scratch namespace lock file")
            if (st.st_mode & 0o777) != 0o600:
                os.fchmod(lock_fd, 0o600)
            if _TEST_HOOK_BEFORE_LOCK_ACQUIRE is not None:
                _TEST_HOOK_BEFORE_LOCK_ACQUIRE(lock_fd)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                cur_st = os.stat(RUN_SCRATCH_LOCK_NAME, dir_fd=pl_fd, follow_symlinks=False)
            except FileNotFoundError:
                os.close(lock_fd)
                continue
            if (cur_st.st_dev, cur_st.st_ino) != (st.st_dev, st.st_ino) or cur_st.st_nlink != 1:
                os.close(lock_fd)
                continue
            return lock_fd
        except Exception:
            os.close(lock_fd)
            raise

    if refuse_on_error:
        raise _CleanupRefused("invalid_namespace_lock") from last_exc
    raise RunScratchAllocationError("failed to acquire scratch namespace lock") from last_exc


def _is_reparse_point(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse_flag and (attrs & reparse_flag))


def _allocate_non_posix(
    repo_root: Path,
    rel_parent_parts: tuple[str, ...],
    leaf_name: str,
    *,
    run_id: str,
    keep_run_tmp: bool,
) -> RunScratchHandle:
    resolved_repo = Path(repo_root).resolve()
    repo_st = os.lstat(resolved_repo)
    if stat.S_ISLNK(repo_st.st_mode) or _is_reparse_point(repo_st) or not stat.S_ISDIR(repo_st.st_mode):
        raise RunScratchAllocationError("repo root is not a real directory")
    cur = resolved_repo
    for part in rel_parent_parts:
        cur = cur / part
        if cur.exists() or cur.is_symlink():
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode) or _is_reparse_point(st) or not stat.S_ISDIR(st.st_mode):
                raise RunScratchAllocationError(f"scratch ancestor {cur} is a symlink or reparse point")
        else:
            os.mkdir(cur, 0o700)
    parent_st = os.lstat(cur)
    leaf_path = cur / leaf_name
    try:
        os.mkdir(leaf_path, 0o700)
    except FileExistsError as exc:
        raise RunScratchAllocationError(f"scratch leaf already exists: {leaf_path}") from exc
    leaf_st = os.lstat(leaf_path)
    if stat.S_ISLNK(leaf_st.st_mode) or _is_reparse_point(leaf_st) or not stat.S_ISDIR(leaf_st.st_mode):
        raise RunScratchAllocationError(f"scratch leaf is not a real directory: {leaf_path}")
    token = secrets.token_hex(16)
    sentinel_path = leaf_path / RUN_SCRATCH_SENTINEL_NAME
    payload = json.dumps(
        {"scratch_token": token, "run_id": run_id, "pid": os.getpid(), "created_at": utc_now()},
        sort_keys=True,
        allow_nan=False,
    ).encode("utf-8")
    fd = os.open(str(sentinel_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return RunScratchHandle(
        repo_root=resolved_repo,
        rel_parent_parts=rel_parent_parts,
        leaf_name=leaf_name,
        tmp_dir=leaf_path,
        repo_dev=repo_st.st_dev,
        repo_ino=repo_st.st_ino,
        parent_dev=parent_st.st_dev,
        parent_ino=parent_st.st_ino,
        leaf_dev=leaf_st.st_dev,
        leaf_ino=leaf_st.st_ino,
        owner_uid=None,
        scratch_token=token,
        keep_run_tmp=bool(keep_run_tmp),
        fd_anchored=False,
    )


def allocate_run_tmp_dir(
    repo_root: Path,
    rel_parent_parts: tuple[str, ...],
    leaf_name: str,
    *,
    run_id: str = "",
    keep_run_tmp: bool = False,
) -> RunScratchHandle:
    """Allocate a private per-run scratch directory anchored to ``repo_root``."""
    if (
        not rel_parent_parts
        or rel_parent_parts[0] != ".phase-loop"
        or not all(_is_valid_rel_part(part) for part in rel_parent_parts)
        or not _is_valid_rel_part(leaf_name)
    ):
        raise RunScratchAllocationError("invalid relative scratch path components")

    resolved_repo = Path(repo_root).resolve()
    if not _supports_fd_anchored_ops():
        return _allocate_non_posix(
            resolved_repo,
            rel_parent_parts,
            leaf_name,
            run_id=run_id,
            keep_run_tmp=keep_run_tmp,
        )

    my_uid = os.getuid()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    repo_fd = os.open(str(resolved_repo), dir_flags)
    pl_fd: int | None = None
    lock_fd: int | None = None
    parent_fd: int | None = None
    leaf_fd: int | None = None
    try:
        repo_st = os.fstat(repo_fd)
        if not stat.S_ISDIR(repo_st.st_mode):
            raise RunScratchAllocationError("repo root is not a directory")
        pl_fd, pl_st = _open_dir_component_fd(
            repo_fd,
            ".phase-loop",
            create=True,
            enforce_private=False,
            require_no_other_write=True,
        )
        lock_fd = _acquire_namespace_lock(pl_fd)

        parent_fd = pl_fd
        parent_st = pl_st
        for index, part in enumerate(rel_parent_parts[1:], start=1):
            enforce_priv = index == 1 and part == "tmp"
            next_fd, next_st = _open_dir_component_fd(
                parent_fd,
                part,
                create=True,
                enforce_private=enforce_priv,
                require_no_other_write=True,
            )
            if parent_fd != pl_fd:
                os.close(parent_fd)
            parent_fd = next_fd
            parent_st = next_st

        try:
            os.mkdir(leaf_name, 0o700, dir_fd=parent_fd)
        except FileExistsError as exc:
            raise RunScratchAllocationError(
                f"refusing to adopt unexpected pre-existing scratch leaf {leaf_name!r}"
            ) from exc

        if _TEST_HOOK_AFTER_LEAF_MKDIR is not None:
            _TEST_HOOK_AFTER_LEAF_MKDIR(parent_fd, leaf_name)

        try:
            leaf_fd = os.open(leaf_name, dir_flags, dir_fd=parent_fd)
        except PermissionError:
            pre_st = _repair_mode_via_inode(
                parent_fd,
                leaf_name,
                expect_dir=True,
                my_uid=my_uid,
                required_bits=0o700,
                target_mode_fn=lambda _st: 0o700,
                require_nlink_two=True,
                refuse_on_error=False,
                invalid_reason=f"scratch leaf {leaf_name!r} failed ownership/emptiness check",
            )
            leaf_fd = os.open(leaf_name, dir_flags, dir_fd=parent_fd)
            opened_st = os.fstat(leaf_fd)
            if (opened_st.st_dev, opened_st.st_ino) != (pre_st.st_dev, pre_st.st_ino):
                raise RunScratchAllocationError(f"scratch leaf {leaf_name!r} replaced during open")

        leaf_st = os.fstat(leaf_fd)
        if not stat.S_ISDIR(leaf_st.st_mode) or leaf_st.st_uid != my_uid:
            raise RunScratchAllocationError(f"scratch leaf {leaf_name!r} is not an owned directory")
        if (leaf_st.st_mode & 0o777) != 0o700:
            os.fchmod(leaf_fd, 0o700)
            leaf_st = os.fstat(leaf_fd)
        if leaf_st.st_nlink != 2 or os.listdir(leaf_fd) != []:
            raise RunScratchAllocationError(f"scratch leaf {leaf_name!r} is not newly created and empty")

        token = secrets.token_hex(16)
        sentinel_payload = json.dumps(
            {
                "scratch_token": token,
                "run_id": run_id,
                "pid": os.getpid(),
                "created_at": utc_now(),
            },
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")
        sentinel_fd = os.open(
            RUN_SCRATCH_SENTINEL_NAME,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=leaf_fd,
        )
        try:
            os.fchmod(sentinel_fd, 0o600)
            os.write(sentinel_fd, sentinel_payload)
        finally:
            os.close(sentinel_fd)

        post_st = os.stat(leaf_name, dir_fd=parent_fd, follow_symlinks=False)
        if (post_st.st_dev, post_st.st_ino) != (leaf_st.st_dev, leaf_st.st_ino):
            try:
                os.unlink(RUN_SCRATCH_SENTINEL_NAME, dir_fd=leaf_fd)
            except OSError:
                pass
            raise RunScratchAllocationError(f"scratch leaf {leaf_name!r} replaced before sentinel binding")

        tmp_dir = resolved_repo.joinpath(*rel_parent_parts, leaf_name)
        return RunScratchHandle(
            repo_root=resolved_repo,
            rel_parent_parts=rel_parent_parts,
            leaf_name=leaf_name,
            tmp_dir=tmp_dir,
            repo_dev=repo_st.st_dev,
            repo_ino=repo_st.st_ino,
            parent_dev=parent_st.st_dev,
            parent_ino=parent_st.st_ino,
            leaf_dev=leaf_st.st_dev,
            leaf_ino=leaf_st.st_ino,
            owner_uid=my_uid,
            scratch_token=token,
            keep_run_tmp=bool(keep_run_tmp),
            fd_anchored=True,
        )
    finally:
        if leaf_fd is not None:
            os.close(leaf_fd)
        if parent_fd is not None and parent_fd != pl_fd:
            os.close(parent_fd)
        if lock_fd is not None:
            os.close(lock_fd)
        if pl_fd is not None:
            os.close(pl_fd)
        os.close(repo_fd)


def allocate_observed_run_tmp(
    repo_root: Path,
    run_dir: Path,
    *,
    run_id: str = "",
    keep_run_tmp: bool = False,
    leaf_name: str = "tmp",
) -> RunScratchHandle:
    """Allocate ``<run_dir>/<leaf_name>`` (default ``tmp``) for an observed run directory under ``repo_root/.phase-loop/...``."""
    resolved_repo = Path(repo_root).resolve()
    resolved_run = Path(run_dir).resolve()
    try:
        rel_parts = resolved_run.relative_to(resolved_repo).parts
    except ValueError as exc:
        raise RunScratchAllocationError(f"run_dir {run_dir} is outside repo {repo_root}") from exc
    if not rel_parts or rel_parts[0] != ".phase-loop":
        raise RunScratchAllocationError(f"run_dir {run_dir} must reside under .phase-loop/")
    return allocate_run_tmp_dir(
        resolved_repo,
        tuple(rel_parts),
        leaf_name,
        run_id=run_id or resolved_run.name,
        keep_run_tmp=keep_run_tmp,
    )


def allocate_ephemeral_run_tmp(
    repo_root: Path,
    run_id: str,
    *,
    keep_run_tmp: bool = False,
) -> RunScratchHandle:
    """Allocate ``<repo>/.phase-loop/tmp/<run_id>`` for ``--no-observe`` live runs."""
    safe_id = run_id if _is_valid_rel_part(run_id) else f"run-{secrets.token_hex(6)}"
    return allocate_run_tmp_dir(
        Path(repo_root).resolve(),
        (".phase-loop", "tmp"),
        safe_id,
        run_id=safe_id,
        keep_run_tmp=keep_run_tmp,
    )


def _read_and_verify_sentinel(leaf_fd: int, expected_token: str, my_uid: int) -> None:
    open_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    try:
        sfd = os.open(RUN_SCRATCH_SENTINEL_NAME, open_flags, dir_fd=leaf_fd)
    except OSError as exc:
        raise _CleanupRefused("invalid_scratch_sentinel") from exc
    try:
        st = os.fstat(sfd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != my_uid:
            raise _CleanupRefused("invalid_scratch_sentinel")
        chunks: list[bytes] = []
        total = 0
        limit = RUN_SCRATCH_SENTINEL_MAX_BYTES + 1
        while total < limit:
            chunk = os.read(sfd, limit - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > RUN_SCRATCH_SENTINEL_MAX_BYTES:
            raise _CleanupRefused("invalid_scratch_sentinel")
        raw = b"".join(chunks)
    finally:
        os.close(sfd)

    try:
        doc = _loads_strict(raw)
    except (UnicodeError, ValueError) as exc:
        raise _CleanupRefused("invalid_scratch_sentinel") from exc
    if not isinstance(doc, dict) or doc.get("scratch_token") != expected_token:
        raise _CleanupRefused("scratch_token_mismatch")


def _drain_dir_fd(
    dir_fd: int,
    *,
    my_uid: int,
    inode_meta: dict[tuple[int, int], tuple[int, int]],
    removed_links: dict[tuple[int, int], int],
    skip_name: str | None = None,
) -> None:
    """Recursively drain ``dir_fd`` strictly using FD-anchored syscalls without ever
    calling ``chmod`` on regular files or symlinks."""
    st_dir = os.fstat(dir_fd)
    if (st_dir.st_mode & 0o700) != 0o700:
        if st_dir.st_uid != my_uid:
            raise _CleanupRefused("unowned_scratch_subdir")
        os.fchmod(dir_fd, (st_dir.st_mode & 0o777) | 0o700)

    with os.scandir(dir_fd) as entries:
        names = [entry.name for entry in entries]

    for name in names:
        if skip_name is not None and name == skip_name:
            continue
        entry_st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if stat.S_ISDIR(entry_st.st_mode):
            if entry_st.st_uid != my_uid:
                raise _CleanupRefused("unowned_scratch_subdir")
            expected_sub_id = (entry_st.st_dev, entry_st.st_ino)
            sub_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            sub_fd: int | None = None
            for _ in range(2):
                try:
                    sub_fd = os.open(name, sub_flags, dir_fd=dir_fd)
                    break
                except PermissionError:
                    _repair_mode_via_inode(
                        dir_fd,
                        name,
                        expect_dir=True,
                        my_uid=my_uid,
                        required_bits=0o700,
                        target_mode_fn=lambda st: (st.st_mode & 0o777) | 0o700,
                        expected_identity=expected_sub_id,
                        refuse_on_error=True,
                        invalid_reason="scratch_subdir_replaced_during_repair",
                    )
            if sub_fd is None:
                raise _CleanupRefused("scratch_subdir_open_failed")
            try:
                sub_st = os.fstat(sub_fd)
                if (sub_st.st_dev, sub_st.st_ino) != expected_sub_id:
                    raise _CleanupRefused("scratch_subdir_replaced_during_drain")
                _drain_dir_fd(
                    sub_fd,
                    my_uid=my_uid,
                    inode_meta=inode_meta,
                    removed_links=removed_links,
                )
                pre_rmdir_sub = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if (pre_rmdir_sub.st_dev, pre_rmdir_sub.st_ino) != expected_sub_id:
                    raise _CleanupRefused("scratch_subdir_replaced_before_rmdir")
                os.rmdir(name, dir_fd=dir_fd)
            finally:
                os.close(sub_fd)
        else:
            key: tuple[int, int] | None = None
            if stat.S_ISREG(entry_st.st_mode):
                key = (entry_st.st_dev, entry_st.st_ino)
                inode_meta.setdefault(key, (entry_st.st_size, entry_st.st_nlink))
            os.unlink(name, dir_fd=dir_fd)
            if key is not None:
                removed_links[key] = removed_links.get(key, 0) + 1


def cleanup_run_tmp(
    handle: RunScratchHandle | None,
    *,
    succeeded: bool,
    keep_run_tmp: bool = False,
) -> dict[str, object]:
    """Safely clean up ``handle`` on successful closeout or retain it on failure/keep."""
    if handle is None:
        return {}
    if not succeeded or keep_run_tmp or handle.keep_run_tmp:
        return {
            "retained": True,
            "retained_path": str(handle.tmp_dir),
        }
    if not handle.fd_anchored or not _supports_fd_anchored_ops():
        return {
            "retained": True,
            "retained_path": str(handle.tmp_dir),
            "cleanup_refused_reason": "fd_anchored_cleanup_unavailable_on_platform",
        }

    my_uid = os.getuid()
    if handle.owner_uid is not None and handle.owner_uid != my_uid:
        return {
            "retained": True,
            "retained_path": str(handle.tmp_dir),
            "cleanup_refused_reason": "owner_uid_mismatch",
        }

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    repo_fd: int | None = None
    pl_fd: int | None = None
    lock_fd: int | None = None
    parent_fd: int | None = None
    leaf_fd: int | None = None
    try:
        try:
            repo_fd = os.open(str(handle.repo_root), dir_flags)
        except OSError:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "repo_root_identity_mismatch",
            }
        repo_st = os.fstat(repo_fd)
        if (repo_st.st_dev, repo_st.st_ino) != (handle.repo_dev, handle.repo_ino):
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "repo_root_identity_mismatch",
            }

        try:
            pl_fd, pl_st = _open_dir_component_fd(
                repo_fd,
                ".phase-loop",
                create=False,
                enforce_private=False,
                require_no_other_write=True,
                refuse_on_error=True,
            )
            lock_fd = _acquire_namespace_lock(pl_fd, refuse_on_error=True)

            parent_fd = pl_fd
            parent_st = pl_st
            for part in handle.rel_parent_parts[1:]:
                next_fd, next_st = _open_dir_component_fd(
                    parent_fd,
                    part,
                    create=False,
                    enforce_private=False,
                    require_no_other_write=True,
                    refuse_on_error=True,
                )
                if parent_fd != pl_fd:
                    os.close(parent_fd)
                parent_fd = next_fd
                parent_st = next_st
        except FileNotFoundError:
            return {"retained": False, "already_removed": True}
        except _CleanupRefused as refused:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": refused.reason,
            }
        except OSError as exc:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": f"ancestor_open_failed:{type(exc).__name__}",
            }

        if (parent_st.st_dev, parent_st.st_ino) != (handle.parent_dev, handle.parent_ino):
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "parent_dir_identity_mismatch",
            }

        try:
            for _ in range(2):
                try:
                    leaf_fd = os.open(handle.leaf_name, dir_flags, dir_fd=parent_fd)
                    break
                except PermissionError:
                    _repair_mode_via_inode(
                        parent_fd,
                        handle.leaf_name,
                        expect_dir=True,
                        my_uid=my_uid,
                        required_bits=0o700,
                        target_mode_fn=lambda _st: 0o700,
                        expected_identity=(handle.leaf_dev, handle.leaf_ino),
                        refuse_on_error=True,
                        invalid_reason="tmp_dir_identity_mismatch",
                    )
            if leaf_fd is None:
                return {
                    "retained": True,
                    "retained_path": str(handle.tmp_dir),
                    "cleanup_refused_reason": "tmp_dir_identity_mismatch",
                }
        except FileNotFoundError:
            return {"retained": False, "already_removed": True}
        except _CleanupRefused as refused:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": refused.reason,
            }
        except OSError:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "tmp_dir_identity_mismatch",
            }

        leaf_st = os.fstat(leaf_fd)
        if (
            not stat.S_ISDIR(leaf_st.st_mode)
            or leaf_st.st_uid != my_uid
            or (leaf_st.st_dev, leaf_st.st_ino) != (handle.leaf_dev, handle.leaf_ino)
        ):
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "tmp_dir_identity_mismatch",
            }

        try:
            _read_and_verify_sentinel(leaf_fd, handle.scratch_token, my_uid)
        except _CleanupRefused as refused:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": refused.reason,
            }

        inode_meta: dict[tuple[int, int], tuple[int, int]] = {}
        removed_links: dict[tuple[int, int], int] = {}
        try:
            if _TEST_HOOK_DURING_DRAIN is not None:
                _TEST_HOOK_DURING_DRAIN(handle)
            _drain_dir_fd(
                leaf_fd,
                my_uid=my_uid,
                inode_meta=inode_meta,
                removed_links=removed_links,
                skip_name=RUN_SCRATCH_SENTINEL_NAME,
            )
            os.unlink(RUN_SCRATCH_SENTINEL_NAME, dir_fd=leaf_fd)
        except _CleanupRefused as refused:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": refused.reason,
            }
        except OSError as exc:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_error": type(exc).__name__,
            }

        if _TEST_HOOK_BEFORE_PRE_RMDIR_STAT is not None:
            _TEST_HOOK_BEFORE_PRE_RMDIR_STAT(parent_fd, handle.leaf_name)

        try:
            pre_rmdir_st = os.stat(handle.leaf_name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "leaf_replaced_before_rmdir",
            }
        if (pre_rmdir_st.st_dev, pre_rmdir_st.st_ino) != (handle.leaf_dev, handle.leaf_ino):
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_refused_reason": "leaf_replaced_before_rmdir",
            }

        try:
            os.rmdir(handle.leaf_name, dir_fd=parent_fd)
        except OSError as exc:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_error": type(exc).__name__,
            }

        if os.fstat(leaf_fd).st_nlink != 0:
            return {
                "retained": True,
                "retained_path": str(handle.tmp_dir),
                "cleanup_error": "leaf_replaced_during_rmdir",
            }

        reclaimed_bytes = sum(
            size
            for key, (size, initial_nlink) in inode_meta.items()
            if removed_links.get(key, 0) >= initial_nlink
        )
        return {
            "retained": False,
            "reclaimed_bytes": reclaimed_bytes,
        }
    finally:
        if leaf_fd is not None:
            os.close(leaf_fd)
        if parent_fd is not None and parent_fd != pl_fd:
            os.close(parent_fd)
        if lock_fd is not None:
            os.close(lock_fd)
        if pl_fd is not None:
            os.close(pl_fd)
        if repo_fd is not None:
            os.close(repo_fd)
