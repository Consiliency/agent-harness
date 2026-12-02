"""Governed launcher and helper runtime projection for owned advisor research seats
(Consiliency/agent-harness#2297).

An owned bubblewrap review seat restricts ``PATH`` to ``/usr/bin:/bin`` (preceded only by
Codex's ``codex-path`` when applicable) and mounts only system directories plus explicit
validated inputs.  When ``ResearchPolicy.pmcp_command`` names a bare launcher such as
``uvx`` (or when the generated ``.mcp.json`` / ``.pmcp/manifest.yaml`` providers invoke
``npx``) and those tools live outside ``/usr/bin:/bin`` (for example under
``/opt/consiliency/tooling/current/bin/uvx``), this module resolves, validates, snapshots,
and projects the admitted runtime into ``/run/phase-loop-seat/research-runtime``.

Trust model (mirrors ``seat_codex_runtime.py`` and R3 plan review):
1. Every ancestor from ``/`` down to any host executable, wrapper, or ``npm`` package root
   must be a real directory owned by ``{0, os.geteuid()}`` and not group- or other-writable
   (with the standard root-owned sticky-dir exception such as ``/tmp``).  Permitted
   ancestor/entry symlinks are walked via ``O_PATH | O_NOFOLLOW``, required to be owned by
   ``{0, os.geteuid()}`` inside a verified parent, and resolved without escaping.
2. Regular executable files (``uvx``, sibling ``uv``, ``node``, standalone ``npx``) require
   ``st_nlink == 1``, trusted ownership/mode, open ``O_RDONLY | O_NOFOLLOW`` descriptors,
   full 9-tuple stat identities, and verified lookup chains.  They are projected via
   ``--ro-bind-data`` from reopened offset-0 descriptors.
3. For ``uvx``, ELF installations use an explicit deterministic paired layout: a validated
   sibling ``uv`` ELF binary MUST exist beside ``uvx``.  Both are projected into a private
   sibling directory ``/run/phase-loop-seat/research-runtime/libexec/{uvx,uv}``, with only
   ``/run/phase-loop-seat/research-runtime/bin/uvx -> .../libexec/uvx`` exposed on ``PATH``
   so ``uvx`` preserves ``uv tool uvx`` sibling lookup while ``uv`` stays off ``PATH``.
   Ambiguous ELF ``uvx`` binaries without a trusted sibling ``uv`` are refused fail-closed.
4. For JS ``npx`` (``.../npm/bin/npx-cli.js``), the host ``npm`` directory is NEVER bound
   live into the seat.  Instead, its validated entries are copied from ``O_NOFOLLOW`` FDs
   (verifying source FD identity before and after each copy) into a private per-launch
   staging snapshot outside every host-backed seat mount.  The snapshot itself is then
   validated (``package.json`` ``name == "npm"``, ``bin/npx-cli.js``, ``lib/cli.js``, and
   transitive symlink resolution rejecting escapes, cycles, and dangling targets), locked
   read-only, digested, and bound read-only at ``/run/phase-loop-seat/research-runtime/npm``.
5. Skipping projection of a bare executable requires proving the first executable match on
   the host's ``PATH`` has the exact same canonical ``(st_dev, st_ino)`` as the first match
   in the seat's effective base ``PATH`` (``(*codex_path_dirs, "/usr/bin", "/bin")``) and
   stays inside system mounts without unwrapping outside them.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
try:
    import fcntl
except ImportError:  # Non-POSIX hosts fail closed at admission.
    fcntl = None
import hashlib
import json
import math
import os
from pathlib import Path
import posixpath
import re
import stat
import tempfile
from typing import Callable, Literal, Mapping, Sequence

from . import review_stage as _review_stage
from . import sandbox_egress as _sandbox_egress
from . import sandbox_policy as _sandbox_policy
from . import seat_codex_runtime as _codex_runtime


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


def _loads_strict_json(raw: bytes) -> object:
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


RESEARCH_RUNTIME_ROOT = "/run/phase-loop-seat/research-runtime"
RESEARCH_RUNTIME_BIN = f"{RESEARCH_RUNTIME_ROOT}/bin"
RESEARCH_RUNTIME_LIBEXEC = f"{RESEARCH_RUNTIME_ROOT}/libexec"
RESEARCH_RUNTIME_NPM_DIR = f"{RESEARCH_RUNTIME_ROOT}/npm"

_SYSTEM_BASE_PATH_DIRS: tuple[str, ...] = ("/usr/bin", "/bin")
_SYSTEM_VIEW_PREFIXES: tuple[str, ...] = (
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/lib32",
    "/libx32",
)
_BARE_EXECUTABLE_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_FORBIDDEN_LAUNCHER_NAMES = frozenset({
    ".",
    "..",
    "rg",
    "codex",
    "codex-code-mode-host",
    "claude",
    "agy",
    "grok",
    "sh",
    "bash",
    "dash",
    "env",
    "python",
    "python3",
    "bwrap",
    "true",
    "false",
    "test",
    "cat",
    "ls",
    "mkdir",
    "rm",
    "cp",
    "mv",
    "ln",
    "chmod",
    "chown",
    "sed",
    "awk",
    "grep",
    "find",
    "xargs",
    "git",
    "node",
    "npx",
    "npm",
    "uv",
})

# Strict wrapper grammar matching dev0's `/opt/consiliency/tooling/current/bin/uvx`:
# only `#!/bin/sh`, optional `export PATH=/abs/dir:"$PATH"` lines, and
# `exec /abs/target "$@"`. Any dispatcher such as `project_runtime.py` is refused.
_WRAPPER_PATH_EXPORT = re.compile(r'^export PATH=(/[A-Za-z0-9._@+/-]+):"\$PATH"$')
_WRAPPER_EXEC = re.compile(r'^exec (/[A-Za-z0-9._@+/-]+) "\$@"$')
_SHEBANG_MAX_BYTES = 256
_WRAPPER_MAX_BYTES = 4096
_MAX_WRAPPER_HOPS = 4
_MAX_SYMLINK_HOPS = 40
_ELF_MAGIC = b"\x7fELF"
_COPY_CHUNK_BYTES = 65536
_PACKAGE_JSON_MAX_BYTES = 65536

if os.name != "nt":
    _WALK = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    _DIR_OPEN_RO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    _LINK_OPEN = getattr(os, "O_PATH", os.O_RDONLY) | os.O_NOFOLLOW | os.O_CLOEXEC
    _FILE_OPEN = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | getattr(os, "O_NONBLOCK", 0)
        | os.O_CLOEXEC
        | getattr(os, "O_NOCTTY", 0)
    )
    _REOPEN_FLAGS = os.O_RDONLY | os.O_CLOEXEC
else:
    _WALK = None
    _DIR_OPEN_RO = None
    _LINK_OPEN = None
    _FILE_OPEN = None
    _REOPEN_FLAGS = None

RuntimeDirIdentity = _codex_runtime.RuntimeDirIdentity
RuntimeStatIdentity = _codex_runtime.RuntimeStatIdentity

LauncherLayout = Literal["none", "native_system", "paired_uvx_uv", "standalone"]
HelperLayout = Literal[
    "none",
    "native_system",
    "projected_node_native_npx",
    "paired_release",
    "standalone_npx",
]


@dataclass(frozen=True)
class ResearchLauncherIdentity:
    """Verified identity bound between the host capability probe and the owned seat."""

    launcher_name: str | None
    layout: LauncherLayout
    canonical_source: str | None
    launcher_sha256: str | None
    sibling_uv_source: str | None = None
    sibling_uv_sha256: str | None = None
    wrapper_exported_dir: str | None = None
    helper_layout: HelperLayout = "none"
    node_source: str | None = None
    node_sha256: str | None = None
    npx_source: str | None = None
    npx_sha256: str | None = None
    npm_snapshot_digest: str | None = None


@dataclass(frozen=True)
class ResearchFileIdentity:
    """Validated file identity for one projected research runtime file."""

    relpath: str
    source: str
    destination: str
    mode: str
    stat_identity: RuntimeStatIdentity
    sha256: str


@dataclass(frozen=True)
class ResearchProjectedFile:
    """One reopened read-only descriptor for a projected research runtime file."""

    relpath: str
    source: str
    destination: str
    mode: str
    fd: int
    stat_identity: RuntimeStatIdentity


@dataclass(frozen=True)
class _HeldDirectory:
    path: str
    fd: int
    identity: RuntimeDirIdentity
    strict_ancestor: bool


@dataclass(frozen=True)
class _HeldResearchFile:
    info: ResearchFileIdentity
    fd: int


@dataclass(frozen=True)
class _HeldNativeTool:
    """Validated native system tool held open across admission and launch revalidation."""

    name: str
    lookup_name: str | None
    lookup_path: str
    canonical_source: str
    seat_lookup_paths: tuple[str, ...]
    stat_identity: RuntimeStatIdentity
    sha256: str
    fd: int
    ancestry: tuple[_HeldDirectory, ...]
    lookup_chain: tuple[tuple[str, RuntimeStatIdentity], ...]
    codex_path_dirs: tuple[str, ...]


@dataclass(frozen=True)
class ProbeExecutionUnit:
    """FD-anchored host capability probe execution unit."""

    argv: tuple[str, ...]
    executable: str
    pass_fds: tuple[int, ...]
    env: dict[str, str]
    identity: ResearchLauncherIdentity


def _close_quietly(fd: int | None) -> None:
    if fd is None or fd < 0:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def _refused(reason: str) -> _sandbox_egress.SeatIdentityUnverified:
    return _sandbox_egress.SeatIdentityUnverified(f"seat_bind_source_unavailable: {reason}")


def _trusted_owners() -> frozenset[int]:
    return frozenset({0, os.geteuid()})


def _dir_identity(info: os.stat_result) -> RuntimeDirIdentity:
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode)


def _stat_identity(info: os.stat_result) -> RuntimeStatIdentity:
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _require_trusted(info: os.stat_result, owners: frozenset[int], label: str) -> None:
    if info.st_uid not in owners:
        raise _refused(f"{label} owner {info.st_uid} is not trusted")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise _refused(f"{label} is group- or other-writable")


def _require_trusted_ancestor(info: os.stat_result, owners: frozenset[int], label: str) -> None:
    if info.st_uid not in owners:
        raise _refused(f"{label} owner {info.st_uid} is not trusted")
    mode = stat.S_IMODE(info.st_mode)
    if (mode & 0o022) and not (info.st_uid == 0 and bool(mode & stat.S_ISVTX)):
        raise _refused(f"{label} is group- or other-writable without sticky root ownership")


def _require_trusted_symlink(info: os.stat_result, owners: frozenset[int], label: str) -> None:
    """Validate symlink ownership (POSIX symlinks always carry 0777 mode bits)."""
    if info.st_uid not in owners:
        raise _refused(f"{label} owner {info.st_uid} is not trusted")


def _is_system_view_path(path: str | Path) -> bool:
    absolute = os.path.abspath(str(path))
    return any(
        absolute == prefix or absolute.startswith(prefix + "/")
        for prefix in _SYSTEM_VIEW_PREFIXES
    )


def _split_absolute_path_dirs(path_env: str | None) -> tuple[str, ...]:
    if not isinstance(path_env, str) or not path_env:
        return ()
    dirs: list[str] = []
    for item in path_env.split(os.pathsep):
        if item and os.path.isabs(item):
            dirs.append(os.path.normpath(item))
    return tuple(dirs)


def _first_executable_in_dirs(name: str, dirs: Sequence[str]) -> str | None:
    """Return the first matching executable path in ``dirs`` without skipping untrusted matches.

    Stops at the first entry that exists and has executable permission (even if it is a
    broken or untrusted file/symlink), so an untrusted shadowing match earlier on ``PATH``
    cannot silently fall through to a later trusted entry.
    """
    for directory in dirs:
        candidate = os.path.join(directory, name)
        try:
            st = os.stat(candidate)
        except OSError:
            # If a dangling symlink exists at the shadowed slot, stop fail-closed rather
            # than falling through past it.
            if os.path.lexists(candidate):
                return candidate
            continue
        if stat.S_ISREG(st.st_mode) and os.access(candidate, os.X_OK):
            return candidate
        if stat.S_ISDIR(st.st_mode):
            continue
        # Non-regular executable entry (e.g. FIFO/device) at this slot: return it so trust
        # validation refuses it instead of falling through.
        if os.access(candidate, os.X_OK):
            return candidate
    return None


def _open_trusted_path_follow_symlinks(
    raw_path: str,
    owners: frozenset[int],
    *,
    expect_dir: bool = False,
) -> tuple[str, list[_HeldDirectory], int, os.stat_result, list[tuple[str, RuntimeStatIdentity]]]:
    """Walk ``raw_path`` from ``/`` with ``O_NOFOLLOW``, validating every directory and symlink.

    Returns ``(canonical_path, held_ancestry, target_fd, target_stat, lookup_chain)``.
    Caller owns closing ``target_fd`` and every fd in ``held_ancestry``.
    """
    if _WALK is None or _LINK_OPEN is None or _FILE_OPEN is None:
        raise _refused("POSIX O_NOFOLLOW traversal is unavailable on this platform")
    if not os.path.isabs(raw_path):
        raise _refused(f"path {raw_path!r} must be absolute")

    held_stack: list[_HeldDirectory] = []
    lookup_chain: list[tuple[str, RuntimeStatIdentity]] = []
    target_fd: int | None = None
    try:
        root_fd = os.open("/", _WALK)
        root_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(root_stat.st_mode):
            _close_quietly(root_fd)
            raise _refused("filesystem root is not a directory")
        _require_trusted_ancestor(root_stat, owners, "ancestor '/'")
        held_stack.append(_HeldDirectory("/", root_fd, _dir_identity(root_stat), True))

        pending = [part for part in raw_path.split("/") if part and part != "."]
        hops = 0

        while pending:
            part = pending.pop(0)
            if part == "..":
                if len(held_stack) > 1:
                    popped = held_stack.pop()
                    _close_quietly(popped.fd)
                continue
            parent = held_stack[-1]
            child_path = "/" + part if parent.path == "/" else f"{parent.path}/{part}"
            is_last = not pending

            try:
                linfo = os.lstat(part, dir_fd=parent.fd)
            except OSError as exc:
                raise _refused(f"path component {child_path!r} unavailable ({exc.strerror})") from exc

            if stat.S_ISLNK(linfo.st_mode):
                hops += 1
                if hops > _MAX_SYMLINK_HOPS:
                    raise _refused(f"too many symlink hops resolving {raw_path!r}")
                _require_trusted_symlink(linfo, owners, f"symlink {child_path!r}")
                link_fd = os.open(part, _LINK_OPEN, dir_fd=parent.fd)
                try:
                    link_stat = os.fstat(link_fd)
                    if not stat.S_ISLNK(link_stat.st_mode):
                        raise _refused(f"symlink {child_path!r} changed type")
                    _require_trusted_symlink(link_stat, owners, f"symlink {child_path!r}")
                    lookup_chain.append((child_path, _stat_identity(link_stat)))
                    target = os.readlink("", dir_fd=link_fd)
                finally:
                    _close_quietly(link_fd)
                if not target:
                    raise _refused(f"empty symlink target at {child_path!r}")
                target_parts = [p for p in target.split("/") if p and p != "."]
                if target.startswith("/"):
                    # Reset stack back to `/`
                    while len(held_stack) > 1:
                        _close_quietly(held_stack.pop().fd)
                pending = target_parts + pending
                continue

            if not is_last or expect_dir:
                if not stat.S_ISDIR(linfo.st_mode):
                    raise _refused(f"expected directory at {child_path!r}")
                dir_fd = os.open(part, _WALK, dir_fd=parent.fd)
                try:
                    dir_stat = os.fstat(dir_fd)
                    if not stat.S_ISDIR(dir_stat.st_mode):
                        raise _refused(f"{child_path!r} changed from directory")
                    if is_last and expect_dir:
                        _require_trusted(dir_stat, owners, f"directory {child_path!r}")
                        held_stack.append(_HeldDirectory(child_path, dir_fd, _dir_identity(dir_stat), False))
                    else:
                        _require_trusted_ancestor(dir_stat, owners, f"ancestor {child_path!r}")
                        held_stack.append(_HeldDirectory(child_path, dir_fd, _dir_identity(dir_stat), True))
                except BaseException:
                    _close_quietly(dir_fd)
                    raise
                if is_last and expect_dir:
                    target_dir = held_stack[-1]
                    return target_dir.path, held_stack, target_dir.fd, dir_stat, lookup_chain
                continue

            # Final component, regular file expected.
            if not stat.S_ISREG(linfo.st_mode):
                raise _refused(f"target {child_path!r} is not a regular file")
            file_fd = os.open(part, _FILE_OPEN, dir_fd=parent.fd)
            try:
                file_stat = os.fstat(file_fd)
                if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
                    raise _refused(f"target {child_path!r} must be a single-link regular file")
                _require_trusted(file_stat, owners, f"executable {child_path!r}")
                lookup_chain.append((child_path, _stat_identity(file_stat)))
                target_fd = file_fd
                return child_path, held_stack, target_fd, file_stat, lookup_chain
            except BaseException:
                _close_quietly(file_fd)
                raise

        if expect_dir:
            target_dir = held_stack[-1]
            return target_dir.path, held_stack, target_dir.fd, os.fstat(target_dir.fd), lookup_chain
        raise _refused(f"path {raw_path!r} resolved to directory instead of file")
    except BaseException:
        if target_fd is not None and all(h.fd != target_fd for h in held_stack):
            _close_quietly(target_fd)
        for held in reversed(held_stack):
            _close_quietly(held.fd)
        raise


def _read_bounded_and_hash(fd: int, expected_stat: RuntimeStatIdentity) -> tuple[bytes, str]:
    """Read header bytes and full SHA-256 from ``fd``, verifying identity before and after."""
    before = os.fstat(fd)
    if _stat_identity(before) != expected_stat:
        raise _refused("file identity changed before read")
    os.lseek(fd, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    head = bytearray()
    while True:
        chunk = os.read(fd, _COPY_CHUNK_BYTES)
        if not chunk:
            break
        if len(head) < _WRAPPER_MAX_BYTES + 1:
            need = (_WRAPPER_MAX_BYTES + 1) - len(head)
            head.extend(chunk[:need])
        hasher.update(chunk)
    os.lseek(fd, 0, os.SEEK_SET)
    after = os.fstat(fd)
    if _stat_identity(after) != expected_stat:
        raise _refused("file identity changed during read")
    return bytes(head), hasher.hexdigest()


def _parse_strict_shell_wrapper(head: bytes, total_size: int) -> tuple[tuple[str, ...], str] | None:
    """If ``head`` is a strict POSIX shell wrapper, return ``(exported_path_dirs, exec_target)``.

    Returns ``None`` when the file is NOT a shell wrapper (e.g. ELF binary, JS file, or a
    non-wrapper script).  Raises ``SeatIdentityUnverified`` if the file IS a ``#!/bin/sh``
    script that looks like an unsupported dispatcher (e.g. invokes ``project_runtime.py``).
    """
    if head.startswith(_ELF_MAGIC):
        return None
    if not head.startswith(b"#!"):
        return None
    if total_size > _WRAPPER_MAX_BYTES:
        return None
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _refused("non-UTF-8 script executable") from exc
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    first_line = text.splitlines()[0].strip() if text.splitlines() else ""
    if first_line != "#!/bin/sh":
        return None
    if not lines:
        return None
    last = lines[-1]
    exec_match = _WRAPPER_EXEC.fullmatch(last)
    if exec_match is None:
        # Check for known unsupported multi-version dispatchers (such as dev0's
        # `exec /usr/bin/python3 .../project_runtime.py ...`) and refuse explicitly.
        if last.startswith("exec ") and "project_runtime.py" in last:
            raise _refused("unsupported project_runtime.py dispatcher wrapper")
        return None
    exported_dirs: list[str] = []
    for line in lines[:-1]:
        exp_match = _WRAPPER_PATH_EXPORT.fullmatch(line)
        if exp_match is None:
            raise _refused(f"unsupported shell wrapper export line: {line!r}")
        exported_dirs.append(os.path.normpath(exp_match.group(1)))
    return tuple(exported_dirs), exec_match.group(1)


def _check_script_shebang_compatible(head: bytes, *, allow_env_node: bool = False) -> None:
    """Reject scripts whose ``#!`` names an absolute interpreter outside system mounts."""
    if head.startswith(_ELF_MAGIC) or not head.startswith(b"#!"):
        return
    first_line = head[:_SHEBANG_MAX_BYTES].splitlines()[0].decode("utf-8", errors="replace")
    tokens = first_line[2:].strip().split()
    if not tokens:
        raise _refused("empty script shebang")
    interp = tokens[0]
    if not os.path.isabs(interp):
        raise _refused(f"non-absolute script shebang {interp!r}")
    if interp in {"/usr/bin/env", "/bin/env"}:
        if len(tokens) < 2:
            raise _refused("incomplete env shebang")
        tool = tokens[1]
        if tool == "node" and not allow_env_node:
            raise _refused("env node script requires paired node runtime")
        return
    if not _is_system_view_path(interp):
        raise _refused(f"script shebang interpreter {interp!r} is outside system mounts")


def _resolve_and_unwrap_executable(
    raw_path: str,
    owners: frozenset[int],
) -> tuple[
    str,
    list[_HeldDirectory],
    int,
    os.stat_result,
    bytes,
    str,
    tuple[str, ...],
    list[tuple[str, RuntimeStatIdentity]],
]:
    """Resolve ``raw_path`` through verified symlinks and up to ``_MAX_WRAPPER_HOPS`` strict
    POSIX shell wrappers.

    Returns ``(canonical_path, ancestry, fd, stat_result, head_bytes, sha256,
    exported_path_dirs, lookup_chain)``.
    """
    current = raw_path
    exported_dirs: list[str] = []
    all_ancestry: list[_HeldDirectory] = []
    full_chain: list[tuple[str, RuntimeStatIdentity]] = []
    current_fd: int | None = None
    try:
        for _hop in range(_MAX_WRAPPER_HOPS + 1):
            canon, ancestry, fd, fstat_res, chain = _open_trusted_path_follow_symlinks(
                current, owners, expect_dir=False,
            )
            all_ancestry.extend(ancestry)
            full_chain.extend(chain)
            current_fd = fd
            head, digest = _read_bounded_and_hash(fd, _stat_identity(fstat_res))
            wrapper = _parse_strict_shell_wrapper(head, fstat_res.st_size)
            if wrapper is None:
                return (
                    canon,
                    all_ancestry,
                    fd,
                    fstat_res,
                    head,
                    digest,
                    tuple(dict.fromkeys(exported_dirs)),
                    full_chain,
                )
            wrap_dirs, exec_target = wrapper
            exported_dirs.extend(wrap_dirs)
            _close_quietly(fd)
            current_fd = None
            current = exec_target
        raise _refused(f"too many shell wrapper hops resolving {raw_path!r}")
    except BaseException:
        _close_quietly(current_fd)
        for held in reversed(all_ancestry):
            _close_quietly(held.fd)
        raise


def _verify_lookup_chain(
    chain: Sequence[tuple[str, RuntimeStatIdentity]],
    owners: frozenset[int],
) -> None:
    """Re-verify every symlink/file identity recorded along a lookup chain without following."""
    for path, expected in chain:
        try:
            observed = os.lstat(path)
        except OSError as exc:
            raise _refused(f"lookup chain entry {path!r} disappeared") from exc
        if _stat_identity(observed) != expected:
            raise _refused(f"lookup chain entry {path!r} changed")
        if stat.S_ISLNK(observed.st_mode):
            _require_trusted_symlink(observed, owners, f"lookup symlink {path!r}")
        elif stat.S_ISREG(observed.st_mode):
            if observed.st_nlink != 1:
                raise _refused(f"lookup file {path!r} link count changed")
            _require_trusted(observed, owners, f"lookup file {path!r}")
        else:
            raise _refused(f"lookup entry {path!r} changed type")


def _reopen_validated_file(held: _HeldResearchFile) -> int:
    if _REOPEN_FLAGS is None:
        raise _refused("POSIX descriptor reopen is unavailable")
    fd = os.open(f"/proc/self/fd/{held.fd}", _REOPEN_FLAGS)
    try:
        observed = os.fstat(fd)
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_nlink != 1
            or _stat_identity(observed) != held.info.stat_identity
        ):
            raise _refused(f"reopened fd for {held.info.relpath!r} drifted")
        os.lseek(fd, 0, os.SEEK_SET)
        return fd
    except BaseException:
        _close_quietly(fd)
        raise


def _chain_stays_in_system_view(
    chain: Sequence[tuple[str, RuntimeStatIdentity]],
    ancestry: Sequence[_HeldDirectory],
) -> bool:
    """Return True iff every intermediate symlink, file, and non-prefix-ancestor directory
    traversed during lookup remains inside ``_SYSTEM_VIEW_PREFIXES``."""
    for entry_path, _ident in chain:
        if not _is_system_view_path(entry_path):
            return False
    for directory in ancestry:
        if _is_system_view_path(directory.path):
            continue
        # Only strict ancestors of a declared system-view prefix (in production, solely '/')
        # may appear in the ancestry walk without themselves matching a prefix.
        if any(_path_is_same_or_under(prefix, directory.path) for prefix in _SYSTEM_VIEW_PREFIXES):
            continue
        return False
    return True


def _admit_if_native_seat_lookup(
    name: str,
    host_match: str,
    *,
    codex_path_dirs: Sequence[str],
    owners: frozenset[int],
    allow_elf_uvx_sibling: bool = False,
) -> tuple[bool, list[_HeldNativeTool]]:
    """Check if ``host_match`` matches the seat's effective base lookup and preserve FDs.

    Skipping projection is permitted ONLY when:
    1. The first executable match on the host's PATH resolves (without crossing outside
       system mounts via wrappers) to the exact same canonical ``(st_dev, st_ino)`` as the
       first executable match in the seat's effective base ``PATH``
       (``(*codex_path_dirs, "/usr/bin", "/bin")``);
    2. The ENTIRE lookup chain traversed by the seat (every intermediate symlink, non-root
       directory, and final canonical binary) stays inside ``_SYSTEM_VIEW_PREFIXES``; AND
    3. For ELF ``uvx`` (when ``allow_elf_uvx_sibling=True``), a trusted direct ELF sibling
       ``uv`` also exists in the same system directory with its entire lookup chain inside
       ``_SYSTEM_VIEW_PREFIXES`` and is held open alongside ``uvx``.

    Returns ``(True, held_native_tools)`` with open verified FDs preserved, or
    ``(False, [])`` with all temporary FDs closed.
    """
    effective_seat_dirs = (*codex_path_dirs, *_SYSTEM_BASE_PATH_DIRS)
    seat_match = _first_executable_in_dirs(name, effective_seat_dirs)
    if seat_match is None:
        return False, []
    # If a codex-path entry wins effective seat lookup ahead of system dirs, do not treat
    # this tool as native_system: fall through so the probe-verified host tool is projected
    # into RESEARCH_RUNTIME_BIN ahead of codex-path.
    if not _is_system_view_path(seat_match):
        return False, []

    canon, ancestry, fd, fstat_res, head, digest, exported_dirs, chain = (
        _resolve_and_unwrap_executable(host_match, owners)
    )
    transferred = False
    try:
        if exported_dirs or not _is_system_view_path(canon):
            return False, []
        seat_canon, seat_ancestry, seat_fd, seat_stat, _sh, _sd, seat_exp, seat_chain = (
            _resolve_and_unwrap_executable(seat_match, owners)
        )
        seat_ancestry_transferred = False
        try:
            if (
                seat_exp
                or not _is_system_view_path(seat_canon)
                or not _chain_stays_in_system_view(seat_chain, seat_ancestry)
            ):
                return False, []
            same_inode = (
                fstat_res.st_dev == seat_stat.st_dev
                and fstat_res.st_ino == seat_stat.st_ino
            )
            if not same_inode:
                return False, []
            seat_lookup_paths = tuple(
                dict.fromkeys((seat_match, *(p for p, _ in seat_chain), seat_canon))
            )
            # Keep both host and seat ancestry FDs open for launch-time revalidation.
            combined_ancestry = (*ancestry, *seat_ancestry)
            seat_ancestry_transferred = True
        finally:
            _close_quietly(seat_fd)
            if not seat_ancestry_transferred:
                for h in reversed(seat_ancestry):
                    _close_quietly(h.fd)

        # Preserve both host and seat lookup chains (deduplicated by entry) for revalidation.
        combined_chain = tuple(dict.fromkeys((*chain, *seat_chain)))
        held_tools: list[_HeldNativeTool] = [
            _HeldNativeTool(
                name=name,
                lookup_name=name,
                lookup_path=seat_match,
                canonical_source=canon,
                seat_lookup_paths=seat_lookup_paths,
                stat_identity=_stat_identity(fstat_res),
                sha256=digest,
                fd=fd,
                ancestry=combined_ancestry,
                lookup_chain=combined_chain,
                codex_path_dirs=tuple(codex_path_dirs),
            )
        ]
        transferred = True

        if allow_elf_uvx_sibling and name == "uvx" and head.startswith(_ELF_MAGIC):
            uv_candidate = str(Path(canon).parent / "uv")
            try:
                uv_canon, uv_anc, uv_fd, uv_stat, uv_head, uv_sha, uv_exp, uv_chain = (
                    _resolve_and_unwrap_executable(uv_candidate, owners)
                )
            except BaseException:
                for tool in held_tools:
                    _close_quietly(tool.fd)
                    for h in reversed(tool.ancestry):
                        _close_quietly(h.fd)
                raise
            if uv_exp or not uv_head.startswith(_ELF_MAGIC):
                _close_quietly(uv_fd)
                for h in reversed(uv_anc):
                    _close_quietly(h.fd)
                for tool in held_tools:
                    _close_quietly(tool.fd)
                    for h in reversed(tool.ancestry):
                        _close_quietly(h.fd)
                raise _refused("native uvx ELF requires a direct ELF sibling uv binary")
            if not _is_system_view_path(uv_canon) or not _chain_stays_in_system_view(uv_chain, uv_anc):
                # Sibling uv traverses outside system mounts -> project paired uvx/uv instead.
                _close_quietly(uv_fd)
                for h in reversed(uv_anc):
                    _close_quietly(h.fd)
                for tool in held_tools:
                    _close_quietly(tool.fd)
                    for h in reversed(tool.ancestry):
                        _close_quietly(h.fd)
                return False, []
            uv_lookup_paths = tuple(
                dict.fromkeys((uv_candidate, *(p for p, _ in uv_chain), uv_canon))
            )
            held_tools.append(
                _HeldNativeTool(
                    name="uv",
                    lookup_name=None,
                    lookup_path=uv_candidate,
                    canonical_source=uv_canon,
                    seat_lookup_paths=uv_lookup_paths,
                    stat_identity=_stat_identity(uv_stat),
                    sha256=uv_sha,
                    fd=uv_fd,
                    ancestry=tuple(uv_anc),
                    lookup_chain=tuple(uv_chain),
                    codex_path_dirs=tuple(codex_path_dirs),
                )
            )
        return True, held_tools
    finally:
        if not transferred:
            _close_quietly(fd)
            for h in reversed(ancestry):
                _close_quietly(h.fd)


def _ensure_trusted_staging_root(
    staging_root: Path,
    owners: frozenset[int],
) -> tuple[Path, list[_HeldDirectory]]:
    """Validate and open ``staging_root`` ancestry from ``/`` using ``O_DIRECTORY | O_NOFOLLOW``.

    Every existing ancestor from ``/`` down to ``staging_root`` must be owned by ``owners``
    and either non-group/other-writable or root-owned sticky (such as ``/tmp``).  Missing
    trailing components are created with mode ``0700`` ONLY beneath already-verified
    ancestors.  Returns ``(canonical_staging_path, held_ancestry)``.
    """
    if _WALK is None or _DIR_OPEN_RO is None:
        raise _refused("POSIX directory validation unavailable")
    raw = os.path.abspath(os.fspath(staging_root))
    if not raw.startswith("/"):
        raise _refused(f"staging root {raw!r} must be absolute")

    held: list[_HeldDirectory] = []
    symlinks_seen = 0
    pending: list[str] = [p for p in raw.split("/") if p]

    try:
        root_fd = os.open("/", _WALK)
        root_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(root_stat.st_mode):
            _close_quietly(root_fd)
            raise _refused("root '/' is not a directory")
        _require_trusted_ancestor(root_stat, owners, "staging ancestor '/'")
        held.append(_HeldDirectory("/", root_fd, _dir_identity(root_stat), strict_ancestor=True))
        cur_path = "/"

        idx = 0
        while idx < len(pending):
            part = pending[idx]
            idx += 1
            if part == ".":
                continue
            if part == "..":
                if len(held) > 1:
                    popped = held.pop()
                    _close_quietly(popped.fd)
                    cur_path = held[-1].path
                continue

            parent_fd = held[-1].fd
            child_path = f"/{part}" if cur_path == "/" else f"{cur_path}/{part}"
            try:
                linfo = os.lstat(part, dir_fd=parent_fd)
            except FileNotFoundError:
                os.mkdir(part, 0o700, dir_fd=parent_fd)
                child_fd = os.open(part, _DIR_OPEN_RO, dir_fd=parent_fd)
                try:
                    os.fchmod(child_fd, 0o700)
                    child_stat = os.fstat(child_fd)
                    if (
                        not stat.S_ISDIR(child_stat.st_mode)
                        or child_stat.st_uid != os.geteuid()
                        or (stat.S_IMODE(child_stat.st_mode) & 0o077) != 0
                    ):
                        raise _refused(f"created staging directory {child_path!r} is not private")
                    held.append(
                        _HeldDirectory(
                            child_path,
                            child_fd,
                            _dir_identity(child_stat),
                            strict_ancestor=False,
                        )
                    )
                except BaseException:
                    _close_quietly(child_fd)
                    raise
                cur_path = child_path
                continue
            except OSError as exc:
                raise _refused(f"cannot stat staging component {child_path!r}") from exc

            if stat.S_ISLNK(linfo.st_mode):
                _require_trusted_symlink(linfo, owners, f"staging symlink {child_path!r}")
                symlinks_seen += 1
                if symlinks_seen > _MAX_SYMLINK_HOPS:
                    raise _refused(f"staging symlink depth exceeded at {child_path!r}")
                target = os.readlink(part, dir_fd=parent_fd)
                rest = pending[idx:]
                if target.startswith("/"):
                    while len(held) > 1:
                        _close_quietly(held.pop().fd)
                    cur_path = "/"
                    pending = [p for p in target.split("/") if p] + rest
                    idx = 0
                else:
                    pending = [p for p in target.split("/") if p] + rest
                    idx = 0
                continue

            if not stat.S_ISDIR(linfo.st_mode):
                raise _refused(f"staging component {child_path!r} is not a directory")

            child_fd = os.open(part, _WALK, dir_fd=parent_fd)
            try:
                child_stat = os.fstat(child_fd)
                if not stat.S_ISDIR(child_stat.st_mode):
                    raise _refused(f"staging component {child_path!r} changed from directory")
                _require_trusted_ancestor(child_stat, owners, f"staging ancestor {child_path!r}")
                held.append(
                    _HeldDirectory(
                        child_path,
                        child_fd,
                        _dir_identity(child_stat),
                        strict_ancestor=True,
                    )
                )
            except BaseException:
                _close_quietly(child_fd)
                raise
            cur_path = child_path

        return Path(cur_path), held
    except BaseException:
        for entry in reversed(held):
            _close_quietly(entry.fd)
        raise


def _create_trusted_holder(
    staging_root: Path,
    prefix: str,
    owners: frozenset[int],
    *,
    staging_validator: Callable[[Path], None] | None = None,
) -> tuple[Path, int, list[_HeldDirectory]]:
    """Create a private ``0700`` holder under a verified ``staging_root`` and keep FDs held."""
    canon_staging, held_ancestry = _ensure_trusted_staging_root(staging_root, owners)
    holder: Path | None = None
    try:
        if staging_validator is not None:
            staging_validator(canon_staging)
        holder = Path(tempfile.mkdtemp(prefix=prefix, dir=str(canon_staging)))
        holder_fd = os.open(holder.name, _DIR_OPEN_RO, dir_fd=held_ancestry[-1].fd)
        try:
            os.fchmod(holder_fd, 0o700)
            h_stat = os.fstat(holder_fd)
            l_stat = os.lstat(str(holder))
            if (
                not stat.S_ISDIR(h_stat.st_mode)
                or h_stat.st_uid != os.geteuid()
                or (stat.S_IMODE(h_stat.st_mode) & 0o077) != 0
                or _dir_identity(h_stat) != _dir_identity(l_stat)
            ):
                raise _refused(f"staging holder {str(holder)!r} failed private verification")
            held_ancestry.append(
                _HeldDirectory(
                    str(holder),
                    holder_fd,
                    _dir_identity(h_stat),
                    strict_ancestor=False,
                )
            )
        except BaseException:
            _close_quietly(holder_fd)
            raise
        return holder, holder_fd, held_ancestry
    except BaseException:
        for entry in reversed(held_ancestry):
            _close_quietly(entry.fd)
        _remove_snapshot_holder(holder)
        raise


def _copy_file_verified(
    src_fd: int,
    expected_stat: RuntimeStatIdentity,
    dst_path: Path | str,
    mode: int,
    *,
    dir_fd: int | None = None,
) -> str:
    """Copy ``src_fd`` to ``dst_path`` (optionally relative to ``dir_fd``), verifying
    source FD stat before and after copy."""
    before = os.fstat(src_fd)
    if _stat_identity(before) != expected_stat:
        raise _refused("source file changed before snapshot copy")
    os.lseek(src_fd, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    if dir_fd is not None:
        dst_fd = os.open(str(dst_path), open_flags, 0o600, dir_fd=dir_fd)
    else:
        dst_fd = os.open(str(dst_path), open_flags, 0o600)
    try:
        while True:
            chunk = os.read(src_fd, _COPY_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(dst_fd, view)
                view = view[written:]
        os.fchmod(dst_fd, mode)
    finally:
        _close_quietly(dst_fd)
    after = os.fstat(src_fd)
    if _stat_identity(after) != expected_stat:
        raise _refused("source file changed during snapshot copy")
    return hasher.hexdigest()


def _remove_snapshot_holder(holder: Path | None) -> None:
    """Remove a private snapshot/probe holder using the iterative, descriptor-relative,
    ``O_NOFOLLOW`` tree remover (never following or chmod-ing symlinks)."""
    if holder is None:
        return
    _review_stage.remove_review_stage(holder)


def _validate_npm_snapshot_tree(snapshot_dir: Path) -> tuple[str, int, RuntimeDirIdentity]:
    """Validate the materialized immutable ``npm`` snapshot itself.

    Verifies:
    - ``package.json`` exists as a regular file with ``"name" == "npm"``;
    - ``bin/npx-cli.js`` and ``lib/cli.js`` exist as regular files;
    - every entry in the snapshot is a directory, single-link regular file, or symlink;
    - every symlink resolves transitively inside ``snapshot_dir`` with no escapes, cycles,
      or dangling targets;
    - locks permissions read-only (``0555`` dirs/executables, ``0444`` regular files) and
      returns ``(snapshot_digest, snapshot_dir_fd, snapshot_dir_identity)``.
    """
    if _WALK is None or _FILE_OPEN is None:
        raise _refused("POSIX snapshot validation unavailable")

    snapshot_entries: dict[str, tuple[str, str]] = {}  # relpath -> (kind, digest_or_target)
    symlinks_to_check: list[tuple[str, str]] = []
    dirs_to_lock: list[Path] = []
    files_to_lock: list[tuple[Path, int]] = []

    def _walk_snapshot(cur_dir: Path, rel_prefix: str) -> None:
        dir_fd = os.open(str(cur_dir), _WALK)
        try:
            names = sorted(os.listdir(str(cur_dir)))
            for name in names:
                rel = f"{rel_prefix}/{name}" if rel_prefix else name
                full = cur_dir / name
                linfo = os.lstat(name, dir_fd=dir_fd)
                if stat.S_ISDIR(linfo.st_mode):
                    snapshot_entries[rel] = ("dir", "")
                    dirs_to_lock.append(full)
                    _walk_snapshot(full, rel)
                elif stat.S_ISLNK(linfo.st_mode):
                    target = os.readlink(name, dir_fd=dir_fd)
                    if not target or target.startswith("/"):
                        raise _refused(f"npm snapshot symlink {rel!r} has non-relative target {target!r}")
                    snapshot_entries[rel] = ("symlink", target)
                    symlinks_to_check.append((rel, target))
                elif stat.S_ISREG(linfo.st_mode):
                    if linfo.st_nlink != 1:
                        raise _refused(f"npm snapshot file {rel!r} has unexpected hard link count")
                    ffd = os.open(name, _FILE_OPEN, dir_fd=dir_fd)
                    try:
                        fstat_res = os.fstat(ffd)
                        _head, digest = _read_bounded_and_hash(ffd, _stat_identity(fstat_res))
                    finally:
                        _close_quietly(ffd)
                    mode = 0o555 if (stat.S_IMODE(linfo.st_mode) & 0o111) else 0o444
                    snapshot_entries[rel] = ("file", f"{mode:04o}:{digest}")
                    files_to_lock.append((full, mode))
                else:
                    raise _refused(f"npm snapshot contains unsupported entry type at {rel!r}")
        finally:
            _close_quietly(dir_fd)

    _walk_snapshot(snapshot_dir, "")

    # Verify required npm package layout on the snapshot itself.
    for required in ("package.json", "bin/npx-cli.js", "lib/cli.js"):
        entry = snapshot_entries.get(required)
        if entry is None or entry[0] != "file":
            raise _refused(f"npm snapshot missing required regular file {required!r}")

    pkg_path = snapshot_dir / "package.json"
    pkg_fd = os.open(str(pkg_path), _FILE_OPEN)
    try:
        pkg_stat = os.fstat(pkg_fd)
        if pkg_stat.st_size > _PACKAGE_JSON_MAX_BYTES:
            raise _refused("npm package.json exceeds size limit")
        pkg_raw = _read_fd_bounded(pkg_fd, _PACKAGE_JSON_MAX_BYTES)
        if pkg_raw is None:
            raise _refused("npm package.json exceeds size limit")
    finally:
        _close_quietly(pkg_fd)
    try:
        pkg_data = _loads_strict_json(pkg_raw)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise _refused("npm package.json is invalid JSON") from exc
    if not isinstance(pkg_data, dict) or pkg_data.get("name") != "npm":
        raise _refused("npm package.json does not identify package 'npm'")

    # Transitively resolve every symlink within snapshot_entries, rejecting escapes,
    # cycles, and dangling targets.
    def _resolve_in_snapshot(rel_parts: list[str], *, hops: int = 0, visiting: frozenset[str] = frozenset()) -> str:
        resolved: list[str] = []
        idx = 0
        parts = list(rel_parts)
        while idx < len(parts):
            comp = parts[idx]
            idx += 1
            if not comp or comp == ".":
                continue
            if comp == "..":
                if not resolved:
                    raise _refused("npm snapshot symlink escapes package root")
                resolved.pop()
                continue
            resolved.append(comp)
            key = "/".join(resolved)
            entry = snapshot_entries.get(key)
            if entry is None:
                raise _refused(f"npm snapshot symlink target {key!r} is dangling")
            kind, meta = entry
            if kind == "symlink":
                if key in visiting:
                    raise _refused(f"npm snapshot symlink cycle at {key!r}")
                hops += 1
                if hops > _MAX_SYMLINK_HOPS:
                    raise _refused(f"npm snapshot symlink hop limit exceeded at {key!r}")
                # Replace current component with target relative to parent directory
                parent_parts = resolved[:-1]
                target_parts = [p for p in meta.split("/") if p and p != "."]
                rest = parts[idx:]
                return _resolve_in_snapshot(
                    parent_parts + target_parts + rest,
                    hops=hops,
                    visiting=visiting | {key},
                )
            if kind == "file" and idx < len(parts):
                raise _refused(f"npm snapshot symlink traverses non-directory {key!r}")
        final_key = "/".join(resolved)
        if not final_key or final_key not in snapshot_entries:
            raise _refused(f"npm snapshot symlink resolved to missing entry {final_key!r}")
        return final_key

    for rel, _target in symlinks_to_check:
        _resolve_in_snapshot(rel.split("/"))

    # Lock permissions read-only (files first, then deepest directories first, then root).
    for fpath, mode in files_to_lock:
        os.chmod(fpath, mode)
    for dpath in sorted(dirs_to_lock, key=lambda p: len(p.parts), reverse=True):
        os.chmod(dpath, 0o555)
    os.chmod(snapshot_dir, 0o555)

    # Compute deterministic full content+structure digest.
    hasher = hashlib.sha256()
    hasher.update(b"org.agent-harness.research-npm-snapshot.v1\0")
    for rel in sorted(snapshot_entries):
        kind, meta = snapshot_entries[rel]
        hasher.update(f"{rel}\0{kind}\0{meta}\n".encode("utf-8"))
    digest = hasher.hexdigest()

    snap_fd = os.open(str(snapshot_dir), _DIR_OPEN_RO)
    try:
        snap_stat = os.fstat(snap_fd)
        return digest, snap_fd, _dir_identity(snap_stat)
    except BaseException:
        _close_quietly(snap_fd)
        raise


def _materialize_npm_snapshot(
    npm_root: Path,
    owners: frozenset[int],
    *,
    staging_root: Path,
    staging_validator: Callable[[Path], None] | None = None,
) -> tuple[
    Path,
    Path,
    str,
    int,
    RuntimeDirIdentity,
    list[_HeldDirectory],
    list[tuple[str, RuntimeStatIdentity]],
]:
    """Copy a validated host ``npm`` package tree into an immutable private snapshot."""
    canon_root, ancestry, root_fd, _root_stat, chain = _open_trusted_path_follow_symlinks(
        str(npm_root), owners, expect_dir=True,
    )
    staging_ancestry: list[_HeldDirectory] = []
    holder: Path | None = None
    try:
        holder, holder_fd, staging_ancestry = _create_trusted_holder(
            staging_root,
            "pl-research-npm-",
            owners,
            staging_validator=staging_validator,
        )
        os.mkdir("npm", 0o700, dir_fd=holder_fd)
        snapshot_dir = holder / "npm"
        snap_dst_fd = os.open("npm", _WALK, dir_fd=holder_fd)
        try:
            def _copy_dir(src_dir_fd: int, src_rel: str, dst_dir_fd: int) -> None:
                # Enumerate directory entries via `/proc/self/fd/<src_dir_fd>` on Linux.
                names = sorted(os.listdir(f"/proc/self/fd/{src_dir_fd}"))
                for name in names:
                    rel = f"{src_rel}/{name}" if src_rel else name
                    linfo = os.lstat(name, dir_fd=src_dir_fd)
                    if stat.S_ISDIR(linfo.st_mode):
                        _require_trusted(linfo, owners, f"npm dir {rel!r}")
                        sub_fd = os.open(name, _WALK, dir_fd=src_dir_fd)
                        try:
                            sub_stat = os.fstat(sub_fd)
                            if not stat.S_ISDIR(sub_stat.st_mode):
                                raise _refused(f"npm entry {rel!r} changed from dir")
                            _require_trusted(sub_stat, owners, f"npm dir {rel!r}")
                            os.mkdir(name, 0o700, dir_fd=dst_dir_fd)
                            sub_dst_fd = os.open(name, _WALK, dir_fd=dst_dir_fd)
                            try:
                                _copy_dir(sub_fd, rel, sub_dst_fd)
                            finally:
                                _close_quietly(sub_dst_fd)
                        finally:
                            _close_quietly(sub_fd)
                    elif stat.S_ISLNK(linfo.st_mode):
                        _require_trusted_symlink(linfo, owners, f"npm symlink {rel!r}")
                        link_fd = os.open(name, _LINK_OPEN, dir_fd=src_dir_fd)
                        try:
                            link_stat = os.fstat(link_fd)
                            if not stat.S_ISLNK(link_stat.st_mode):
                                raise _refused(f"npm symlink {rel!r} changed type")
                            _require_trusted_symlink(link_stat, owners, f"npm symlink {rel!r}")
                            target = os.readlink("", dir_fd=link_fd)
                        finally:
                            _close_quietly(link_fd)
                        if not target or target.startswith("/"):
                            raise _refused(f"npm symlink {rel!r} target {target!r} must be relative")
                        os.symlink(target, name, dir_fd=dst_dir_fd)
                    elif stat.S_ISREG(linfo.st_mode):
                        if linfo.st_nlink != 1:
                            raise _refused(f"npm file {rel!r} must be single-link")
                        _require_trusted(linfo, owners, f"npm file {rel!r}")
                        src_fd = os.open(name, _FILE_OPEN, dir_fd=src_dir_fd)
                        try:
                            src_stat = os.fstat(src_fd)
                            if not stat.S_ISREG(src_stat.st_mode) or src_stat.st_nlink != 1:
                                raise _refused(f"npm file {rel!r} changed type or link count")
                            _require_trusted(src_stat, owners, f"npm file {rel!r}")
                            dst_mode = 0o700 if (stat.S_IMODE(src_stat.st_mode) & 0o111) else 0o600
                            _copy_file_verified(
                                src_fd,
                                _stat_identity(src_stat),
                                name,
                                dst_mode,
                                dir_fd=dst_dir_fd,
                            )
                        finally:
                            _close_quietly(src_fd)
                    else:
                        raise _refused(f"npm package contains unsupported entry {rel!r}")

            _copy_dir(root_fd, "", snap_dst_fd)
        finally:
            _close_quietly(snap_dst_fd)
        digest, snap_fd, snap_stat = _validate_npm_snapshot_tree(snapshot_dir)
        return (
            holder,
            snapshot_dir,
            digest,
            snap_fd,
            snap_stat,
            [*ancestry, *staging_ancestry],
            chain,
        )
    except BaseException:
        for held in reversed(staging_ancestry):
            _close_quietly(held.fd)
        for held in reversed(ancestry):
            _close_quietly(held.fd)
        _remove_snapshot_holder(holder)
        raise


def _verify_snapshot_tree_unchanged(snapshot_dir: Path, expected_digest: str) -> None:
    """Re-verify the materialized immutable snapshot before spawn."""
    digest, fd, _stat_id = _validate_npm_snapshot_tree(snapshot_dir)
    _close_quietly(fd)
    if digest != expected_digest:
        raise _refused("npm snapshot drifted before launch")


class ResearchRuntimeProjection:
    """One consumer-owned set of reopened research runtime descriptors and mounts."""

    def __init__(
        self,
        *,
        directories: tuple[str, ...],
        files: tuple[ResearchProjectedFile, ...],
        symlinks: tuple[tuple[str, str], ...],
        npm_snapshot_dir: str | None,
        npm_snapshot_digest: str | None,
        digest: str,
        npm_dir_fd: int | None = None,
    ) -> None:
        self.directories = directories
        self.files = files
        self.symlinks = symlinks
        self.npm_snapshot_dir = npm_snapshot_dir
        self.npm_snapshot_digest = npm_snapshot_digest
        self.npm_dir_fd = npm_dir_fd
        self.digest = digest
        self._closed = False

    @property
    def has_projection(self) -> bool:
        return bool(self.files or self.symlinks or self.npm_dir_fd is not None)

    @property
    def pass_fds(self) -> tuple[int, ...]:
        fds = [item.fd for item in self.files]
        if self.npm_dir_fd is not None:
            fds.append(self.npm_dir_fd)
        return tuple(fds)

    @property
    def destinations(self) -> tuple[str, ...]:
        dests = [item.destination for item in self.files]
        if self.npm_dir_fd is not None:
            dests.append(RESEARCH_RUNTIME_NPM_DIR)
        dests.extend(link for _target, link in self.symlinks)
        return tuple(dests)

    def mount_args(self, *, include_shared_parents: bool = True) -> tuple[str, ...]:
        if not self.has_projection:
            return ()
        args: list[str] = []
        dirs = (
            ("/run", "/run/phase-loop-seat", *self.directories)
            if include_shared_parents
            else self.directories
        )
        for directory in dirs:
            args.extend(("--perms", "0755", "--dir", directory))
        for item in self.files:
            args.extend(("--perms", item.mode, "--ro-bind-data", str(item.fd), item.destination))
        if self.npm_dir_fd is not None:
            args.extend(("--ro-bind", f"/proc/self/fd/{self.npm_dir_fd}", RESEARCH_RUNTIME_NPM_DIR))
        for target, link_path in self.symlinks:
            args.extend(("--symlink", target, link_path))
        return tuple(args)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _close_quietly(self.npm_dir_fd)
        self.npm_dir_fd = None
        for item in self.files:
            _close_quietly(item.fd)

    def __enter__(self) -> ResearchRuntimeProjection:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class AdmittedResearchRuntime:
    """Descriptor- and snapshot-held research launcher runtime with launch-time revalidation."""

    def __init__(
        self,
        *,
        identity: ResearchLauncherIdentity,
        directories: tuple[str, ...],
        ancestry: tuple[_HeldDirectory, ...],
        files: tuple[_HeldResearchFile, ...],
        symlinks: tuple[tuple[str, str], ...],
        lookup_chains: tuple[tuple[tuple[str, RuntimeStatIdentity], ...], ...],
        native_tools: tuple[_HeldNativeTool, ...] = (),
        npm_snapshot_holder: Path | None = None,
        npm_snapshot_dir: Path | None = None,
        npm_snapshot_digest: str | None = None,
        npm_snapshot_fd: int | None = None,
        npm_snapshot_stat: RuntimeDirIdentity | None = None,
    ) -> None:
        self.identity = identity
        self.directories = directories
        self._ancestry = ancestry
        self._files = files
        self.symlinks = symlinks
        self._lookup_chains = lookup_chains
        self._native_tools = native_tools
        self._npm_snapshot_holder = npm_snapshot_holder
        self.npm_snapshot_dir = npm_snapshot_dir
        self.npm_snapshot_digest = npm_snapshot_digest
        self._npm_snapshot_fd = npm_snapshot_fd
        self._npm_snapshot_stat = npm_snapshot_stat
        self.projection_digest = _research_projection_digest(
            identity=identity,
            directories=directories,
            files=tuple(item.info for item in files),
            symlinks=symlinks,
            native_tools=native_tools,
            npm_snapshot_dir=str(npm_snapshot_dir) if npm_snapshot_dir is not None else None,
            npm_snapshot_digest=npm_snapshot_digest,
        )
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def has_projection(self) -> bool:
        return bool(self._files or self.symlinks or self.npm_snapshot_dir is not None)

    @property
    def native_tools(self) -> tuple[_HeldNativeTool, ...]:
        return self._native_tools

    @property
    def needs_bin_on_path(self) -> bool:
        return any(
            item.info.destination.startswith(RESEARCH_RUNTIME_BIN + "/")
            for item in self._files
        ) or any(
            link.startswith(RESEARCH_RUNTIME_BIN + "/")
            for _target, link in self.symlinks
        )

    @property
    def npm_snapshot_holder(self) -> Path | None:
        return self._npm_snapshot_holder

    @property
    def files(self) -> tuple[ResearchFileIdentity, ...]:
        return tuple(item.info for item in self._files)

    def revalidate(self) -> None:
        if self._closed:
            raise _refused("research runtime closed")
        owners = _trusted_owners()
        for directory in self._ancestry:
            try:
                observed = os.fstat(directory.fd)
                disk = os.lstat(directory.path)
            except OSError as exc:
                raise _refused(f"research directory {directory.path!r} unavailable") from exc
            if (
                _dir_identity(observed) != directory.identity
                or _dir_identity(disk) != directory.identity
            ):
                raise _refused(f"research directory {directory.path!r} changed")
            if directory.strict_ancestor:
                _require_trusted_ancestor(observed, owners, f"research ancestor {directory.path!r}")
            else:
                _require_trusted(observed, owners, f"research directory {directory.path!r}")
        for held in self._files:
            try:
                observed = os.fstat(held.fd)
            except OSError as exc:
                raise _refused(f"research file {held.info.relpath!r} unavailable") from exc
            if (
                not stat.S_ISREG(observed.st_mode)
                or observed.st_nlink != 1
                or _stat_identity(observed) != held.info.stat_identity
            ):
                raise _refused(f"research file {held.info.relpath!r} changed")
            _require_trusted(observed, owners, f"research file {held.info.relpath!r}")
        for chain in self._lookup_chains:
            _verify_lookup_chain(chain, owners)
        for tool in self._native_tools:
            for directory in tool.ancestry:
                try:
                    observed = os.fstat(directory.fd)
                    disk = os.lstat(directory.path)
                except OSError as exc:
                    raise _refused(
                        f"native tool directory {directory.path!r} unavailable"
                    ) from exc
                if (
                    _dir_identity(observed) != directory.identity
                    or _dir_identity(disk) != directory.identity
                ):
                    raise _refused(f"native tool directory {directory.path!r} changed")
                if directory.strict_ancestor:
                    _require_trusted_ancestor(
                        observed, owners, f"native ancestor {directory.path!r}",
                    )
                else:
                    _require_trusted(observed, owners, f"native directory {directory.path!r}")
            try:
                observed_tool = os.fstat(tool.fd)
            except OSError as exc:
                raise _refused(f"native tool {tool.name!r} unavailable") from exc
            if (
                not stat.S_ISREG(observed_tool.st_mode)
                or observed_tool.st_nlink != 1
                or _stat_identity(observed_tool) != tool.stat_identity
            ):
                raise _refused(f"native tool {tool.name!r} changed")
            _require_trusted(observed_tool, owners, f"native tool {tool.name!r}")
            _verify_lookup_chain(tool.lookup_chain, owners)
            if tool.lookup_name is not None:
                effective_dirs = (*tool.codex_path_dirs, *_SYSTEM_BASE_PATH_DIRS)
                current_match = _first_executable_in_dirs(tool.lookup_name, effective_dirs)
                if current_match != tool.lookup_path:
                    raise _refused(f"native seat lookup for {tool.lookup_name!r} changed")
        if self.npm_snapshot_dir is not None:
            if (
                self._npm_snapshot_fd is None
                or self._npm_snapshot_stat is None
                or not self.npm_snapshot_digest
            ):
                raise _refused("npm snapshot descriptor missing")
            try:
                observed_snap = os.fstat(self._npm_snapshot_fd)
                disk_snap = os.lstat(self.npm_snapshot_dir)
            except OSError as exc:
                raise _refused("npm snapshot unavailable") from exc
            if (
                _dir_identity(observed_snap) != self._npm_snapshot_stat
                or _dir_identity(disk_snap) != self._npm_snapshot_stat
            ):
                raise _refused("npm snapshot root identity drifted")
            _verify_snapshot_tree_unchanged(self.npm_snapshot_dir, self.npm_snapshot_digest)

    def reopen_projection(self) -> ResearchRuntimeProjection:
        self.revalidate()
        reopened: list[ResearchProjectedFile] = []
        npm_dir_fd: int | None = None
        try:
            for held in self._files:
                fd = _reopen_validated_file(held)
                reopened.append(
                    ResearchProjectedFile(
                        relpath=held.info.relpath,
                        source=held.info.source,
                        destination=held.info.destination,
                        mode=held.info.mode,
                        fd=fd,
                        stat_identity=held.info.stat_identity,
                    )
                )
            if self._npm_snapshot_fd is not None:
                npm_dir_fd = os.dup(self._npm_snapshot_fd)
                observed_dup = os.fstat(npm_dir_fd)
                if (
                    self._npm_snapshot_stat is None
                    or _dir_identity(observed_dup) != self._npm_snapshot_stat
                ):
                    raise _refused("reopened npm snapshot descriptor drifted")
        except BaseException:
            _close_quietly(npm_dir_fd)
            for item in reopened:
                _close_quietly(item.fd)
            raise
        return ResearchRuntimeProjection(
            directories=self.directories if self.has_projection else (),
            files=tuple(reopened),
            symlinks=self.symlinks,
            npm_snapshot_dir=(
                str(self.npm_snapshot_dir) if self.npm_snapshot_dir is not None else None
            ),
            npm_snapshot_digest=self.npm_snapshot_digest,
            npm_dir_fd=npm_dir_fd,
            digest=self.projection_digest,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _close_quietly(self._npm_snapshot_fd)
        self._npm_snapshot_fd = None
        for held in reversed(self._files):
            _close_quietly(held.fd)
        for tool in reversed(self._native_tools):
            _close_quietly(tool.fd)
            for directory in reversed(tool.ancestry):
                _close_quietly(directory.fd)
        for directory in reversed(self._ancestry):
            _close_quietly(directory.fd)
        _remove_snapshot_holder(self._npm_snapshot_holder)
        self._npm_snapshot_holder = None

    def __enter__(self) -> AdmittedResearchRuntime:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _research_projection_digest(
    *,
    identity: ResearchLauncherIdentity,
    directories: tuple[str, ...],
    files: tuple[ResearchFileIdentity, ...],
    symlinks: tuple[tuple[str, str], ...],
    native_tools: tuple[_HeldNativeTool, ...],
    npm_snapshot_dir: str | None,
    npm_snapshot_digest: str | None,
) -> str:
    document = {
        "schema": "org.agent-harness.research-runtime.v1",
        "launcher_name": identity.launcher_name,
        "layout": identity.layout,
        "canonical_source": identity.canonical_source,
        "launcher_sha256": identity.launcher_sha256,
        "sibling_uv_source": identity.sibling_uv_source,
        "sibling_uv_sha256": identity.sibling_uv_sha256,
        "wrapper_exported_dir": identity.wrapper_exported_dir,
        "helper_layout": identity.helper_layout,
        "node_source": identity.node_source,
        "node_sha256": identity.node_sha256,
        "npx_source": identity.npx_source,
        "npx_sha256": identity.npx_sha256,
        "directories": list(directories),
        "files": [
            {
                "relpath": item.relpath,
                "source": item.source,
                "destination": item.destination,
                "mode": item.mode,
                "stat_identity": list(item.stat_identity),
                "sha256": item.sha256,
            }
            for item in files
        ],
        "symlinks": [list(pair) for pair in symlinks],
        "native_tools": [
            {
                "name": tool.name,
                "lookup_name": tool.lookup_name,
                "lookup_path": tool.lookup_path,
                "canonical_source": tool.canonical_source,
                "stat_identity": list(tool.stat_identity),
                "sha256": tool.sha256,
            }
            for tool in native_tools
        ],
        "npm_snapshot_dir": npm_snapshot_dir,
        "npm_snapshot_digest": npm_snapshot_digest,
    }
    raw = json.dumps(document, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _identity_matches_probe(
    admitted: ResearchLauncherIdentity,
    expected: ResearchLauncherIdentity,
    *,
    has_codex_path_dirs: bool,
) -> bool:
    """Return True iff seat admission matches the host capability probe identity.

    Exact equality is required unless a mounted ``codex-path`` directory forced projection
    of an otherwise native system tool so ``RESEARCH_RUNTIME_BIN`` takes precedence over
    ``codex-path`` — in which case every canonical source and SHA-256 digest must still
    match identically.
    """
    if admitted == expected:
        return True
    if not has_codex_path_dirs:
        return False
    if (
        admitted.launcher_name != expected.launcher_name
        or admitted.canonical_source != expected.canonical_source
        or admitted.launcher_sha256 != expected.launcher_sha256
        or admitted.sibling_uv_source != expected.sibling_uv_source
        or admitted.sibling_uv_sha256 != expected.sibling_uv_sha256
        or admitted.wrapper_exported_dir != expected.wrapper_exported_dir
        or admitted.node_source != expected.node_source
        or admitted.node_sha256 != expected.node_sha256
        or admitted.npx_source != expected.npx_source
        or admitted.npx_sha256 != expected.npx_sha256
    ):
        return False
    if admitted.npm_snapshot_digest != expected.npm_snapshot_digest:
        return False
    launcher_ok = admitted.layout == expected.layout or (
        expected.layout == "native_system" and admitted.layout in {"standalone", "paired_uvx_uv"}
    )
    # Never allow native_system -> paired_release without a probe-bound npm_snapshot_digest.
    helper_ok = admitted.helper_layout == expected.helper_layout or (
        expected.helper_layout == "native_system"
        and admitted.helper_layout in {"standalone_npx", "projected_node_native_npx"}
    )
    return launcher_ok and helper_ok


def _validate_bare_launcher_name(token: str) -> str:
    if (
        not isinstance(token, str)
        or not token
        or "/" in token
        or not _BARE_EXECUTABLE_RE.fullmatch(token)
        or token in _FORBIDDEN_LAUNCHER_NAMES
    ):
        raise _refused(f"research launcher name {token!r} is disallowed")
    return token


def open_research_runtime(
    *,
    pmcp_command: Sequence[str],
    env: Mapping[str, str],
    codex_path_dirs: Sequence[str] = (),
    require_launcher: bool = True,
    require_provider_helpers: bool = True,
    expected_identity: ResearchLauncherIdentity | None = None,
    staging_root: Path | None = None,
    staging_validator: Callable[[Path], None] | None = None,
) -> AdmittedResearchRuntime | None:
    """Resolve, validate, snapshot, and open the governed research launcher runtime.

    Explicit absolute ``pmcp_command[0]`` commands remain on the existing
    ``Consiliency/agent-harness#1524`` path (returning ``None`` unless ``require_launcher``
    explicitly demands a bare launcher).  Bare launchers ALWAYS return an
    :class:`AdmittedResearchRuntime` holding verified descriptors for both projected and
    native-system tools so pre-spawn revalidation covers every admitted tool.
    """
    if not pmcp_command or not isinstance(pmcp_command[0], str) or not pmcp_command[0]:
        raise _refused("empty pmcp_command")
    if os.name == "nt":
        raise _refused("research runtime projection requires POSIX")

    launcher_token = pmcp_command[0]
    is_bare_launcher = not os.path.isabs(launcher_token)
    if not is_bare_launcher:
        if require_launcher:
            raise _refused("bare research launcher required")
        return None

    owners = _trusted_owners()
    host_path_dirs = _split_absolute_path_dirs(env.get("PATH"))
    raw_staging = Path(staging_root) if staging_root is not None else _sandbox_policy.staging_root()

    ancestry_all: list[_HeldDirectory] = []
    files_all: list[_HeldResearchFile] = []
    native_tools_all: list[_HeldNativeTool] = []
    loose_fds: list[int] = []
    symlinks_all: list[tuple[str, str]] = []
    lookup_chains_all: list[tuple[tuple[str, RuntimeStatIdentity], ...]] = []
    directories: list[str] = [RESEARCH_RUNTIME_ROOT, RESEARCH_RUNTIME_BIN]

    launcher_name: str | None = None
    launcher_layout: LauncherLayout = "none"
    canonical_launcher: str | None = None
    launcher_sha256: str | None = None
    sibling_uv_source: str | None = None
    sibling_uv_sha256: str | None = None
    wrapper_exported_dir: str | None = None

    helper_layout: HelperLayout = "none"
    node_source: str | None = None
    node_sha256: str | None = None
    npx_source: str | None = None
    npx_sha256: str | None = None
    npm_snapshot_holder: Path | None = None
    npm_snapshot_dir: Path | None = None
    npm_snapshot_digest: str | None = None
    npm_snapshot_fd: int | None = None
    npm_snapshot_stat: RuntimeDirIdentity | None = None

    def _release_loose_fd(fd_val: int) -> None:
        try:
            loose_fds.remove(fd_val)
        except ValueError:
            pass

    try:
        # 1. Resolve bare launcher.
        launcher_name = _validate_bare_launcher_name(launcher_token)
        host_launcher = _first_executable_in_dirs(launcher_name, host_path_dirs)
        if host_launcher is None:
            if require_launcher:
                raise _refused(f"bare research launcher {launcher_name!r} not found on PATH")
        else:
            matches_seat, native_launcher_tools = _admit_if_native_seat_lookup(
                launcher_name,
                host_launcher,
                codex_path_dirs=codex_path_dirs,
                owners=owners,
                allow_elf_uvx_sibling=True,
            )
            if matches_seat:
                native_tools_all.extend(native_launcher_tools)
                primary = native_launcher_tools[0]
                launcher_layout = "native_system"
                canonical_launcher = primary.canonical_source
                launcher_sha256 = primary.sha256
                if len(native_launcher_tools) > 1:
                    sibling = native_launcher_tools[1]
                    sibling_uv_source = sibling.canonical_source
                    sibling_uv_sha256 = sibling.sha256
            else:
                canon, anc, fd, fstat_res, head, digest, exported_dirs, chain = (
                    _resolve_and_unwrap_executable(host_launcher, owners)
                )
                loose_fds.append(fd)
                ancestry_all.extend(anc)
                lookup_chains_all.append(tuple(chain))
                if len(exported_dirs) > 1:
                    raise _refused("shell wrapper exported multiple PATH directories")
                wrapper_exported_dir = exported_dirs[0] if exported_dirs else None
                is_elf = head.startswith(_ELF_MAGIC)
                if launcher_name == "uvx" and is_elf:
                    # Deterministic paired layout: ELF uvx MUST have a validated sibling
                    # ELF `uv` in the same directory; both live in private libexec/.
                    uv_candidate = str(Path(canon).parent / "uv")
                    uv_canon, uv_anc, uv_fd, uv_stat, uv_head, uv_sha, uv_exp, uv_chain = (
                        _resolve_and_unwrap_executable(uv_candidate, owners)
                    )
                    loose_fds.append(uv_fd)
                    ancestry_all.extend(uv_anc)
                    lookup_chains_all.append(tuple(uv_chain))
                    if uv_exp or not uv_head.startswith(_ELF_MAGIC):
                        raise _refused("uvx ELF requires a direct ELF sibling uv binary")
                    launcher_layout = "paired_uvx_uv"
                    canonical_launcher = canon
                    launcher_sha256 = digest
                    sibling_uv_source = uv_canon
                    sibling_uv_sha256 = uv_sha
                    directories.append(RESEARCH_RUNTIME_LIBEXEC)
                    _release_loose_fd(fd)
                    files_all.append(
                        _HeldResearchFile(
                            ResearchFileIdentity(
                                relpath="libexec/uvx",
                                source=canon,
                                destination=f"{RESEARCH_RUNTIME_LIBEXEC}/uvx",
                                mode="0555",
                                stat_identity=_stat_identity(fstat_res),
                                sha256=digest,
                            ),
                            fd=fd,
                        )
                    )
                    _release_loose_fd(uv_fd)
                    files_all.append(
                        _HeldResearchFile(
                            ResearchFileIdentity(
                                relpath="libexec/uv",
                                source=uv_canon,
                                destination=f"{RESEARCH_RUNTIME_LIBEXEC}/uv",
                                mode="0555",
                                stat_identity=_stat_identity(uv_stat),
                                sha256=uv_sha,
                            ),
                            fd=uv_fd,
                        )
                    )
                    symlinks_all.append(
                        (f"{RESEARCH_RUNTIME_LIBEXEC}/uvx", f"{RESEARCH_RUNTIME_BIN}/uvx")
                    )
                else:
                    if not is_elf:
                        _check_script_shebang_compatible(head, allow_env_node=False)
                    launcher_layout = "standalone"
                    canonical_launcher = canon
                    launcher_sha256 = digest
                    _release_loose_fd(fd)
                    files_all.append(
                        _HeldResearchFile(
                            ResearchFileIdentity(
                                relpath=f"bin/{launcher_name}",
                                source=canon,
                                destination=f"{RESEARCH_RUNTIME_BIN}/{launcher_name}",
                                mode="0555",
                                stat_identity=_stat_identity(fstat_res),
                                sha256=digest,
                            ),
                            fd=fd,
                        )
                    )

        # 2. Resolve atomic `node` + `npx` helper pair when required (or present via wrapper).
        if require_provider_helpers or wrapper_exported_dir is not None:
            helper_dirs = (
                (wrapper_exported_dir,)
                if wrapper_exported_dir is not None
                else host_path_dirs
            )
            host_npx = _first_executable_in_dirs("npx", helper_dirs)
            if host_npx is None:
                if require_provider_helpers:
                    raise _refused("npx provider helper not found on admitted PATH")
            else:
                npx_matches_seat, native_npx_tools = _admit_if_native_seat_lookup(
                    "npx",
                    host_npx,
                    codex_path_dirs=codex_path_dirs,
                    owners=owners,
                )
                if npx_matches_seat:
                    native_tools_all.extend(native_npx_tools)
                    # System npx wins seat lookup; require matching system node too.
                    host_node = _first_executable_in_dirs("node", helper_dirs)
                    if host_node is None:
                        raise _refused("system npx requires node on PATH")
                    node_matches_seat, native_node_tools = _admit_if_native_seat_lookup(
                        "node",
                        host_node,
                        codex_path_dirs=codex_path_dirs,
                        owners=owners,
                    )
                    if node_matches_seat:
                        native_tools_all.extend(native_node_tools)
                        helper_layout = "native_system"
                        npx_source = native_npx_tools[0].canonical_source
                        npx_sha256 = native_npx_tools[0].sha256
                        node_source = native_node_tools[0].canonical_source
                        node_sha256 = native_node_tools[0].sha256
                    else:
                        # Check whether `host_node` IS a native system binary that was only
                        # shadowed by a `codex-path/node` collision.  If so, project the
                        # verified system `node` into RESEARCH_RUNTIME_BIN ahead of
                        # `codex-path` while keeping `npx` native (never projecting an
                        # unverified npm tree).
                        node_is_system, sys_only_node_tools = (
                            _admit_if_native_seat_lookup(
                                "node",
                                host_node,
                                codex_path_dirs=(),
                                owners=owners,
                            )
                            if codex_path_dirs
                            else (False, [])
                        )
                        if not node_is_system:
                            raise _refused("system npx paired with non-system node")
                        for sys_tool in sys_only_node_tools:
                            _close_quietly(sys_tool.fd)
                            for held_nd in reversed(sys_tool.ancestry):
                                _close_quietly(held_nd.fd)
                        n_canon, n_anc, n_fd, n_stat, n_head, n_sha, n_exp, n_chain = (
                            _resolve_and_unwrap_executable(host_node, owners)
                        )
                        loose_fds.append(n_fd)
                        ancestry_all.extend(n_anc)
                        lookup_chains_all.append(tuple(n_chain))
                        if n_exp:
                            raise _refused("system node wrapper PATH exports are unsupported")
                        if not n_head.startswith(_ELF_MAGIC):
                            _check_script_shebang_compatible(n_head, allow_env_node=False)
                        helper_layout = "projected_node_native_npx"
                        npx_source = native_npx_tools[0].canonical_source
                        npx_sha256 = native_npx_tools[0].sha256
                        node_source = n_canon
                        node_sha256 = n_sha
                        _release_loose_fd(n_fd)
                        files_all.append(
                            _HeldResearchFile(
                                ResearchFileIdentity(
                                    relpath="bin/node",
                                    source=n_canon,
                                    destination=f"{RESEARCH_RUNTIME_BIN}/node",
                                    mode="0555",
                                    stat_identity=_stat_identity(n_stat),
                                    sha256=n_sha,
                                ),
                                fd=n_fd,
                            )
                        )
                else:
                    npx_canon, npx_anc, npx_fd, npx_stat, npx_head, npx_sha, npx_exp, npx_chain = (
                        _resolve_and_unwrap_executable(host_npx, owners)
                    )
                    loose_fds.append(npx_fd)
                    ancestry_all.extend(npx_anc)
                    lookup_chains_all.append(tuple(npx_chain))
                    if npx_exp:
                        raise _refused("npx wrapper PATH exports are unsupported")

                    is_npm_js = (
                        npx_head.startswith(b"#!/usr/bin/env node")
                        and Path(npx_canon).name == "npx-cli.js"
                        and Path(npx_canon).parent.name == "bin"
                    )
                    if is_npm_js:
                        # Close direct file fd; npm package is materialized into an immutable snapshot.
                        _release_loose_fd(npx_fd)
                        _close_quietly(npx_fd)
                        # Require paired `node` in the EXACT SAME bin directory as `host_npx`
                        # (never silently pair a release npx with an unrelated system /usr/bin/node).
                        pair_bin_dir = str(Path(host_npx).parent)
                        host_node = _first_executable_in_dirs("node", (pair_bin_dir,))
                        if host_node is None:
                            raise _refused(
                                f"paired node binary not found beside npx in {pair_bin_dir!r}"
                            )
                        n_canon, n_anc, n_fd, n_stat, n_head, n_sha, n_exp, n_chain = (
                            _resolve_and_unwrap_executable(host_node, owners)
                        )
                        loose_fds.append(n_fd)
                        ancestry_all.extend(n_anc)
                        lookup_chains_all.append(tuple(n_chain))
                        if n_exp or not n_head.startswith(_ELF_MAGIC):
                            raise _refused("paired node must be a direct ELF executable")

                        npm_pkg_root = Path(npx_canon).parent.parent
                        (
                            npm_snapshot_holder,
                            npm_snapshot_dir,
                            npm_snapshot_digest,
                            npm_snapshot_fd,
                            npm_snapshot_stat,
                            npm_anc,
                            npm_chain,
                        ) = _materialize_npm_snapshot(
                            npm_pkg_root,
                            owners,
                            staging_root=raw_staging,
                            staging_validator=staging_validator,
                        )
                        ancestry_all.extend(npm_anc)
                        lookup_chains_all.append(tuple(npm_chain))

                        helper_layout = "paired_release"
                        node_source = n_canon
                        node_sha256 = n_sha
                        npx_source = npx_canon
                        npx_sha256 = npx_sha
                        _release_loose_fd(n_fd)
                        files_all.append(
                            _HeldResearchFile(
                                ResearchFileIdentity(
                                    relpath="bin/node",
                                    source=n_canon,
                                    destination=f"{RESEARCH_RUNTIME_BIN}/node",
                                    mode="0555",
                                    stat_identity=_stat_identity(n_stat),
                                    sha256=n_sha,
                                ),
                                fd=n_fd,
                            )
                        )
                        symlinks_all.append(
                            (
                                f"{RESEARCH_RUNTIME_NPM_DIR}/bin/npx-cli.js",
                                f"{RESEARCH_RUNTIME_BIN}/npx",
                            )
                        )
                    else:
                        # Standalone non-Node npx executable or test-double script (e.g. #!/bin/sh).
                        _check_script_shebang_compatible(npx_head, allow_env_node=False)
                        helper_layout = "standalone_npx"
                        npx_source = npx_canon
                        npx_sha256 = npx_sha
                        _release_loose_fd(npx_fd)
                        files_all.append(
                            _HeldResearchFile(
                                ResearchFileIdentity(
                                    relpath="bin/npx",
                                    source=npx_canon,
                                    destination=f"{RESEARCH_RUNTIME_BIN}/npx",
                                    mode="0555",
                                    stat_identity=_stat_identity(npx_stat),
                                    sha256=npx_sha,
                                ),
                                fd=npx_fd,
                            )
                        )

        identity = ResearchLauncherIdentity(
            launcher_name=launcher_name,
            layout=launcher_layout,
            canonical_source=canonical_launcher,
            launcher_sha256=launcher_sha256,
            sibling_uv_source=sibling_uv_source,
            sibling_uv_sha256=sibling_uv_sha256,
            wrapper_exported_dir=wrapper_exported_dir,
            helper_layout=helper_layout,
            node_source=node_source,
            node_sha256=node_sha256,
            npx_source=npx_source,
            npx_sha256=npx_sha256,
            npm_snapshot_digest=npm_snapshot_digest,
        )

        # 3. Verify probe-to-seat launcher identity agreement when expected_identity is bound.
        if expected_identity is not None and not _identity_matches_probe(
            identity, expected_identity, has_codex_path_dirs=bool(codex_path_dirs),
        ):
            raise _refused("admitted research runtime identity drifted from host capability probe")

        # If nothing was admitted (neither projected nor native), close empty state and return None.
        if not files_all and not symlinks_all and npm_snapshot_dir is None and not native_tools_all:
            for h in reversed(ancestry_all):
                _close_quietly(h.fd)
            return None

        has_proj = bool(files_all or symlinks_all or npm_snapshot_dir is not None)
        return AdmittedResearchRuntime(
            identity=identity,
            directories=tuple(dict.fromkeys(directories)) if has_proj else (),
            ancestry=tuple(ancestry_all),
            files=tuple(files_all),
            symlinks=tuple(symlinks_all),
            lookup_chains=tuple(lookup_chains_all),
            native_tools=tuple(native_tools_all),
            npm_snapshot_holder=npm_snapshot_holder,
            npm_snapshot_dir=npm_snapshot_dir,
            npm_snapshot_digest=npm_snapshot_digest,
            npm_snapshot_fd=npm_snapshot_fd,
            npm_snapshot_stat=npm_snapshot_stat,
        )
    except BaseException:
        for loose_fd in reversed(loose_fds):
            _close_quietly(loose_fd)
        _close_quietly(npm_snapshot_fd)
        for held_f in reversed(files_all):
            _close_quietly(held_f.fd)
        for native_tool in reversed(native_tools_all):
            _close_quietly(native_tool.fd)
            for held_nd in reversed(native_tool.ancestry):
                _close_quietly(held_nd.fd)
        for held_d in reversed(ancestry_all):
            _close_quietly(held_d.fd)
        _remove_snapshot_holder(npm_snapshot_holder)
        raise


@contextlib.contextmanager
def open_probe_execution_unit(
    *,
    pmcp_command: Sequence[str],
    env: Mapping[str, str],
    staging_root: Path | None = None,
):
    """Materialize a verified, FD-anchored host execution unit for ``probe_research_capability``.

    Yields a :class:`ProbeExecutionUnit` whose ``executable`` is ``/proc/self/fd/<fd>``
    bound directly to the verified executable descriptor (both for projected bare
    launchers and for native system launchers), with ``argv[0]`` set to the bare launcher
    name and ``PATH`` restricted to the verified private ``0500`` snapshot ``bin`` (when
    projected) plus ``/usr/bin:/bin``.
    """
    is_bare = (
        bool(pmcp_command)
        and isinstance(pmcp_command[0], str)
        and not os.path.isabs(pmcp_command[0])
    )
    if not is_bare:
        yield ProbeExecutionUnit(
            argv=tuple(pmcp_command),
            executable=str(pmcp_command[0]),
            pass_fds=(),
            env=dict(env),
            identity=None,  # type: ignore[arg-type]
        )
        return

    owners = _trusted_owners()
    raw_staging = Path(staging_root) if staging_root is not None else _sandbox_policy.staging_root()

    runtime = open_research_runtime(
        pmcp_command=pmcp_command,
        env=env,
        codex_path_dirs=(),
        require_launcher=True,
        require_provider_helpers=True,
        staging_root=raw_staging,
    )
    if runtime is None:
        raise _refused("bare research launcher admission returned no runtime")

    probe_holder: Path | None = None
    probe_staging_ancestry: list[_HeldDirectory] = []
    probe_bin_fd: int | None = None
    probe_libexec_fd: int | None = None
    exec_fd: int | None = None
    try:
        launcher_name = runtime.identity.launcher_name or pmcp_command[0]
        probe_bin: Path | None = None

        if runtime.has_projection:
            probe_holder, probe_holder_fd, probe_staging_ancestry = _create_trusted_holder(
                raw_staging, "pl-research-probe-", owners,
            )
            os.mkdir("bin", 0o700, dir_fd=probe_holder_fd)
            probe_bin_fd = os.open("bin", _DIR_OPEN_RO, dir_fd=probe_holder_fd)
            os.mkdir("libexec", 0o700, dir_fd=probe_holder_fd)
            probe_libexec_fd = os.open("libexec", _DIR_OPEN_RO, dir_fd=probe_holder_fd)
            probe_bin = probe_holder / "bin"
            probe_libexec = probe_holder / "libexec"

            with runtime.reopen_projection() as proj:
                for item in proj.files:
                    if item.destination == f"{RESEARCH_RUNTIME_LIBEXEC}/uvx":
                        _copy_file_verified(
                            item.fd, item.stat_identity, "uvx", 0o500, dir_fd=probe_libexec_fd,
                        )
                    elif item.destination == f"{RESEARCH_RUNTIME_LIBEXEC}/uv":
                        _copy_file_verified(
                            item.fd, item.stat_identity, "uv", 0o500, dir_fd=probe_libexec_fd,
                        )
                    elif item.destination.startswith(RESEARCH_RUNTIME_BIN + "/"):
                        name = Path(item.destination).name
                        _copy_file_verified(
                            item.fd, item.stat_identity, name, 0o500, dir_fd=probe_bin_fd,
                        )

                for target, link_path in proj.symlinks:
                    link_name = Path(link_path).name
                    if target == f"{RESEARCH_RUNTIME_LIBEXEC}/uvx":
                        os.symlink(str(probe_libexec / "uvx"), link_name, dir_fd=probe_bin_fd)
                    elif (
                        target == f"{RESEARCH_RUNTIME_NPM_DIR}/bin/npx-cli.js"
                        and runtime.npm_snapshot_dir is not None
                    ):
                        os.symlink(
                            str(runtime.npm_snapshot_dir / "bin" / "npx-cli.js"),
                            link_name,
                            dir_fd=probe_bin_fd,
                        )

            # Lock probe holder directories read-only before opening the execution FD.
            os.fchmod(probe_bin_fd, 0o500)
            os.fchmod(probe_libexec_fd, 0o500)
            os.fchmod(probe_holder_fd, 0o500)

        if runtime.identity.layout == "native_system":
            native_launcher = next(
                (t for t in runtime.native_tools if t.lookup_name == launcher_name),
                None,
            )
            if native_launcher is None:
                raise _refused(f"native launcher descriptor for {launcher_name!r} missing")
            runtime.revalidate()
            exec_fd = os.dup(native_launcher.fd)
            obs = os.fstat(exec_fd)
            if (
                not stat.S_ISREG(obs.st_mode)
                or obs.st_nlink != 1
                or _stat_identity(obs) != native_launcher.stat_identity
            ):
                raise _refused(f"native launcher fd for {launcher_name!r} drifted")
            os.lseek(exec_fd, 0, os.SEEK_SET)
        elif runtime.identity.layout == "paired_uvx_uv":
            if probe_libexec_fd is None:
                raise _refused("paired probe libexec missing")
            exec_fd = os.open("uvx", _FILE_OPEN, dir_fd=probe_libexec_fd)
            obs = os.fstat(exec_fd)
            _head, observed_sha = _read_bounded_and_hash(exec_fd, _stat_identity(obs))
            if observed_sha != runtime.identity.launcher_sha256:
                raise _refused("probe uvx binary digest mismatch")
            os.lseek(exec_fd, 0, os.SEEK_SET)
        else:
            if probe_bin_fd is None:
                raise _refused("probe bin missing")
            exec_fd = os.open(launcher_name, _FILE_OPEN, dir_fd=probe_bin_fd)
            obs = os.fstat(exec_fd)
            _head, observed_sha = _read_bounded_and_hash(exec_fd, _stat_identity(obs))
            if observed_sha != runtime.identity.launcher_sha256:
                raise _refused("probe launcher binary digest mismatch")
            os.lseek(exec_fd, 0, os.SEEK_SET)

        probe_env = dict(env)
        probe_env["PATH"] = f"{probe_bin}:/usr/bin:/bin" if probe_bin is not None else "/usr/bin:/bin"
        yield ProbeExecutionUnit(
            argv=(launcher_name, *pmcp_command[1:]),
            executable=f"/proc/self/fd/{exec_fd}",
            pass_fds=(exec_fd,),
            env=probe_env,
            identity=runtime.identity,
        )
    finally:
        _close_quietly(exec_fd)
        _close_quietly(probe_bin_fd)
        _close_quietly(probe_libexec_fd)
        for held_dir in reversed(probe_staging_ancestry):
            _close_quietly(held_dir.fd)
        _remove_snapshot_holder(probe_holder)
        runtime.close()


# Complete bubblewrap CLI option arity table for fail-closed mount-order verification.
_BWRAP_ZERO_ARG_FLAGS = frozenset({
    "--help",
    "--version",
    "--level-prefix",
    "--unshare-all",
    "--share-net",
    "--unshare-user",
    "--unshare-user-try",
    "--unshare-ipc",
    "--unshare-pid",
    "--unshare-net",
    "--unshare-uts",
    "--unshare-cgroup",
    "--unshare-cgroup-try",
    "--disable-userns",
    "--assert-userns-disabled",
    "--clearenv",
    "--new-session",
    "--die-with-parent",
    "--as-pid-1",
})
_BWRAP_ONE_ARG_NON_MOUNT_FLAGS = frozenset({
    "--argv0",
    "--userns",
    "--userns2",
    "--pidns",
    "--uid",
    "--gid",
    "--hostname",
    "--chdir",
    "--unsetenv",
    "--lock-file",
    "--sync-fd",
    "--overlay-src",
    "--exec-label",
    "--file-label",
    "--seccomp",
    "--add-seccomp-fd",
    "--block-fd",
    "--userns-block-fd",
    "--info-fd",
    "--json-status-fd",
    "--cap-add",
    "--cap-drop",
    "--perms",
    "--size",
})
_BWRAP_TWO_ARG_NON_MOUNT_FLAGS = frozenset({
    "--setenv",
})
_BWRAP_ONE_ARG_MOUNT_FLAGS = frozenset({
    "--tmpfs",
    "--proc",
    "--dev",
    "--mqueue",
    "--tmp-overlay",
    "--ro-overlay",
})
_BWRAP_ONE_ARG_FS_NON_HIDING_FLAGS = frozenset({
    "--dir",
    "--remount-ro",
})
_BWRAP_TWO_ARG_MOUNT_FLAGS = frozenset({
    "--bind",
    "--bind-try",
    "--dev-bind",
    "--dev-bind-try",
    "--ro-bind",
    "--ro-bind-try",
    "--bind-fd",
    "--ro-bind-fd",
    "--file",
    "--bind-data",
    "--ro-bind-data",
    "--symlink",
})
_BWRAP_TWO_ARG_MUTATE_FLAGS = frozenset({
    "--chmod",
})
_BWRAP_THREE_ARG_MOUNT_FLAGS = frozenset({
    "--overlay",
})

_RESEARCH_ROOT_ANCESTORS = frozenset({"/", "/run", "/run/phase-loop-seat"})


@dataclass(frozen=True)
class _ParsedBwrapOp:
    start: int
    end: int
    flag: str
    src: str | None
    dest: str | None
    hides_subtree: bool


def _norm_bwrap_path(raw: str) -> str:
    """Normalize a Bubblewrap container destination using Linux path semantics.

    Unlike POSIX ``os.path.abspath`` (which preserves exactly two leading slashes ``//``),
    Linux collapses any number of leading slashes to ``/``.  Relative destinations are
    refused fail-closed.
    """
    if not raw or not raw.startswith("/"):
        raise _refused(f"bwrap destination {raw!r} must be absolute")
    norm = posixpath.normpath(raw)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def _parse_bwrap_ops(container: tuple[str, ...]) -> tuple[list[_ParsedBwrapOp], bool]:
    """Parse bubblewrap option tokens before ``--`` fail-closed.

    Returns ``(ops, is_full_bwrap_argv)``.  Refuses ``--args`` (which can smuggle hidden
    options via FD) and any unknown or truncated option before ``--``.
    """
    ops: list[_ParsedBwrapOp] = []
    idx = 0
    is_full = False
    if container and not container[0].startswith("--"):
        is_full = True
        idx = 1

    while idx < len(container):
        flag = container[idx]
        if flag == "--":
            break
        if flag == "--args":
            raise _refused("bwrap --args option is disallowed in research projection")
        if flag in _BWRAP_ZERO_ARG_FLAGS:
            ops.append(_ParsedBwrapOp(idx, idx + 1, flag, None, None, False))
            idx += 1
        elif flag in _BWRAP_ONE_ARG_NON_MOUNT_FLAGS:
            if idx + 1 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            ops.append(_ParsedBwrapOp(idx, idx + 2, flag, container[idx + 1], None, False))
            idx += 2
        elif flag in _BWRAP_TWO_ARG_NON_MOUNT_FLAGS:
            if idx + 2 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            ops.append(_ParsedBwrapOp(idx, idx + 3, flag, container[idx + 1], None, False))
            idx += 3
        elif flag in _BWRAP_ONE_ARG_MOUNT_FLAGS:
            if idx + 1 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            dest = _norm_bwrap_path(container[idx + 1])
            ops.append(_ParsedBwrapOp(idx, idx + 2, flag, None, dest, True))
            idx += 2
        elif flag in _BWRAP_ONE_ARG_FS_NON_HIDING_FLAGS:
            if idx + 1 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            dest = _norm_bwrap_path(container[idx + 1])
            ops.append(_ParsedBwrapOp(idx, idx + 2, flag, None, dest, False))
            idx += 2
        elif flag in _BWRAP_TWO_ARG_MOUNT_FLAGS:
            if idx + 2 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            src = container[idx + 1]
            dest = _norm_bwrap_path(container[idx + 2])
            ops.append(_ParsedBwrapOp(idx, idx + 3, flag, src, dest, True))
            idx += 3
        elif flag in _BWRAP_TWO_ARG_MUTATE_FLAGS:
            if idx + 2 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            dest = _norm_bwrap_path(container[idx + 2])
            ops.append(_ParsedBwrapOp(idx, idx + 3, flag, container[idx + 1], dest, False))
            idx += 3
        elif flag in _BWRAP_THREE_ARG_MOUNT_FLAGS:
            if idx + 3 >= len(container):
                raise _refused(f"truncated bwrap option {flag!r}")
            dest = _norm_bwrap_path(container[idx + 3])
            ops.append(_ParsedBwrapOp(idx, idx + 4, flag, container[idx + 1], dest, True))
            idx += 4
        else:
            raise _refused(f"unrecognized bwrap option {flag!r} before '--'")

    return ops, is_full


def _path_is_same_or_under(path: str, prefix: str) -> bool:
    if prefix == "/":
        return path.startswith("/")
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


def _ancestors_of_path(path: str) -> set[str]:
    norm = _norm_bwrap_path(path)
    out: set[str] = set()
    cur = posixpath.dirname(norm)
    while True:
        out.add(cur)
        if cur == "/":
            break
        cur = posixpath.dirname(cur)
    return out


def _verify_native_tools_against_bwrap_ops(
    native_tools: tuple[_HeldNativeTool, ...],
    ops: Sequence[_ParsedBwrapOp],
    *,
    is_full_bwrap: bool,
) -> None:
    """Verify bwrap mounts preserve host-passthrough views for the complete seat lookup
    chain (every intermediate symlink, directory, and final binary) of every native tool."""
    for tool in native_tools:
        protected_paths = tuple(
            dict.fromkeys(
                _norm_bwrap_path(p)
                for p in (tool.canonical_source, tool.lookup_path, *tool.seat_lookup_paths)
            )
        )
        ancestors: set[str] = set()
        for p in protected_paths:
            ancestors.update(_ancestors_of_path(p))

        covered_paths: set[str] = set()
        for op in ops:
            if op.dest is None:
                continue
            dest = op.dest
            touches_target = any(
                dest == p or _path_is_same_or_under(dest, p) for p in protected_paths
            )
            touches_ancestor = dest in ancestors
            if not touches_target and not touches_ancestor:
                continue

            # Allow standard final read-only remount of '/'.
            if op.flag == "--remount-ro" and dest == "/":
                continue
            # Allow host-passthrough read-only bind where src == dest.
            if (
                op.flag in {"--ro-bind", "--ro-bind-try"}
                and op.src is not None
                and op.src.startswith("/")
                and _norm_bwrap_path(op.src) == dest
            ):
                if op.flag == "--ro-bind":
                    for p in protected_paths:
                        if _path_is_same_or_under(p, dest):
                            covered_paths.add(p)
                continue
            # Allow host-matching system symlink (e.g. --symlink usr/bin /bin on usr-merged Linux).
            if (
                op.flag == "--symlink"
                and op.src is not None
                and (touches_ancestor or dest in protected_paths)
                and os.path.islink(dest)
                and os.readlink(dest) == op.src
            ):
                for p in protected_paths:
                    if p == dest or _path_is_same_or_under(p, dest):
                        covered_paths.add(p)
                continue

            raise _refused(
                f"bwrap option {op.flag!r} at {dest!r} shadows or replaces native tool {tool.name!r}"
            )

        if is_full_bwrap:
            uncovered = [p for p in protected_paths if p not in covered_paths]
            if uncovered:
                raise _refused(
                    f"native tool {tool.name!r} lookup path(s) {uncovered!r} are not covered by "
                    "host-passthrough --ro-bind or host-matching system symlink mounts"
                )


def verify_research_projection(
    runtime: object,
    mount_args: Sequence[str],
    pass_fds: Sequence[int],
    expected_digest: str,
    *,
    container_argv: Sequence[str] | None = None,
    include_shared_parents: bool = True,
) -> tuple[int, ...]:
    """Verify live research runtime projection mounts, descriptors, identities, zero offsets,
    effective mount order, native-tool preservation, and destination disjointness immediately
    before spawn."""
    if not isinstance(runtime, AdmittedResearchRuntime):
        raise _refused("research runtime missing")
    runtime.revalidate()
    if not expected_digest or runtime.projection_digest != expected_digest:
        raise _refused("research runtime projection digest mismatch")

    args = tuple(mount_args)
    pass_set = set(pass_fds)
    fds: list[int] = []

    if not runtime.has_projection:
        if args:
            raise _refused("all-native research runtime must not carry mount_args")
        if container_argv is not None:
            container = tuple(container_argv)
            ops, is_full = _parse_bwrap_ops(container)
            _verify_native_tools_against_bwrap_ops(
                runtime.native_tools, ops, is_full_bwrap=is_full,
            )
        return ()

    expected_dirs = (
        ("/run", "/run/phase-loop-seat", *runtime.directories)
        if include_shared_parents
        else runtime.directories
    )
    cursor = 0
    for expected_dir in expected_dirs:
        chunk = args[cursor : cursor + 4]
        if chunk != ("--perms", "0755", "--dir", expected_dir):
            raise _refused("research runtime directory mount tampered")
        cursor += 4

    for expected_file in runtime.files:
        chunk = args[cursor : cursor + 5]
        if (
            len(chunk) != 5
            or chunk[0] != "--perms"
            or chunk[1] != expected_file.mode
            or chunk[2] != "--ro-bind-data"
            or chunk[4] != expected_file.destination
        ):
            raise _refused("research runtime file mount tampered")
        try:
            fd = int(chunk[3])
        except ValueError as exc:
            raise _refused("research runtime mount descriptor invalid") from exc
        if str(fd) != chunk[3] or fd < 3 or fd not in pass_set:
            raise _refused("research runtime mount descriptor not in pass_fds")
        fds.append(fd)
        try:
            if fcntl is None or not hasattr(os, "O_ACCMODE"):
                raise _refused("POSIX fcntl unavailable")
            fd_flags = fcntl.fcntl(fd, fcntl.F_GETFL)
            observed = os.fstat(fd)
            offset = os.lseek(fd, 0, os.SEEK_CUR)
        except OSError as exc:
            raise _refused("research runtime projection descriptor unavailable") from exc
        if (fd_flags & os.O_ACCMODE) != os.O_RDONLY:
            raise _refused(f"research runtime fd for {expected_file.relpath!r} is not read-only")
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_nlink != 1
            or _stat_identity(observed) != expected_file.stat_identity
        ):
            raise _refused(f"research runtime fd for {expected_file.relpath!r} drifted")
        if offset != 0:
            raise _refused(f"research runtime fd for {expected_file.relpath!r} has nonzero offset")
        cursor += 5

    expected_fd_count = len(runtime.files)
    if runtime.npm_snapshot_dir is not None:
        chunk = args[cursor : cursor + 3]
        if (
            len(chunk) != 3
            or chunk[0] != "--ro-bind"
            or not chunk[1].startswith("/proc/self/fd/")
            or chunk[2] != RESEARCH_RUNTIME_NPM_DIR
        ):
            raise _refused("research runtime npm snapshot mount tampered")
        fd_str = chunk[1][len("/proc/self/fd/") :]
        try:
            npm_fd = int(fd_str)
        except ValueError as exc:
            raise _refused("research runtime npm snapshot descriptor invalid") from exc
        if str(npm_fd) != fd_str or npm_fd < 3 or npm_fd not in pass_set:
            raise _refused("research runtime npm snapshot descriptor not in pass_fds")
        fds.append(npm_fd)
        expected_fd_count += 1
        try:
            if fcntl is None or not hasattr(os, "O_ACCMODE"):
                raise _refused("POSIX fcntl unavailable")
            npm_flags = fcntl.fcntl(npm_fd, fcntl.F_GETFL)
            observed_npm = os.fstat(npm_fd)
        except OSError as exc:
            raise _refused("research runtime npm snapshot descriptor unavailable") from exc
        if (npm_flags & os.O_ACCMODE) != os.O_RDONLY:
            raise _refused("research runtime npm snapshot fd is not read-only")
        if (
            not stat.S_ISDIR(observed_npm.st_mode)
            or runtime._npm_snapshot_stat is None
            or _dir_identity(observed_npm) != runtime._npm_snapshot_stat
        ):
            raise _refused("research runtime npm snapshot fd drifted")
        cursor += 3

    if len(set(fds)) != expected_fd_count:
        raise _refused("research runtime projection descriptors are not distinct")

    for expected_target, expected_link in runtime.symlinks:
        chunk = args[cursor : cursor + 3]
        if chunk != ("--symlink", expected_target, expected_link):
            raise _refused("research runtime symlink mount tampered")
        cursor += 3

    if cursor != len(args):
        raise _refused("research runtime mount grammar has unexpected trailing args")

    if container_argv is not None:
        container = tuple(container_argv)
        ops, is_full = _parse_bwrap_ops(container)
        op_starts = {op.start for op in ops}
        op_ends = {op.end for op in ops}
        width = len(args)
        matches = [
            idx
            for idx in range(len(container) - width + 1)
            if idx in op_starts
            and (idx + width) in op_ends
            and container[idx : idx + width] == args
        ]
        if len(matches) != 1:
            raise _refused("research runtime mounts missing, misaligned, or duplicated in container argv")
        start = matches[0]
        end = start + width

        for op in ops:
            if start <= op.start and op.end <= end:
                continue
            if op.dest is None:
                continue
            dest = op.dest
            if _path_is_same_or_under(dest, RESEARCH_RUNTIME_ROOT):
                raise _refused(f"unexpected bwrap option {op.flag!r} at {dest!r} overlaps research runtime root")
            if dest in _RESEARCH_ROOT_ANCESTORS:
                if op.start < start:
                    # Before the research block, allow ONLY private root/parent setup
                    # (--dir, --tmpfs on /run or /run/phase-loop-seat, or --remount-ro /).
                    if op.flag == "--dir":
                        continue
                    if op.flag == "--tmpfs" and dest in {"/run", "/run/phase-loop-seat"}:
                        continue
                    if op.flag == "--remount-ro" and dest == "/":
                        continue
                    raise _refused(
                        f"earlier bwrap option {op.flag!r} at ancestor {dest!r} is not private setup"
                    )
                if op.start >= end:
                    if op.flag == "--remount-ro" and dest == "/":
                        continue
                    raise _refused(
                        f"later bwrap option {op.flag!r} at ancestor {dest!r} can hide research runtime"
                    )

        if runtime.native_tools:
            _verify_native_tools_against_bwrap_ops(
                runtime.native_tools, ops, is_full_bwrap=is_full,
            )

    return tuple(fds)
