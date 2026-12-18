"""Reject provider lookup through the host PATH in hermetic seat tests."""

import os
from pathlib import Path
import shutil
import pytest


def _host_path_dirs(env_path: str | None = None) -> frozenset[str]:
    """Normalized absolute directories present on the host's real PATH / os.defpath."""
    raw = os.environ.get("PATH", "") if env_path is None else env_path
    dirs: set[str] = set()
    for source in (raw, os.defpath):
        if not source:
            continue
        for raw_entry in source.split(os.pathsep):
            entry = os.getcwd() if raw_entry == "" else raw_entry
            dirs.add(os.path.abspath(entry))
            dirs.add(os.path.realpath(entry))
    return frozenset(dirs)


def _provider_executable_names() -> frozenset[str]:
    from phase_loop_runtime import panel_invoker as pi, seat_subject

    with seat_subject._PROVIDER_LOCK:
        registered = tuple(seat_subject._PROVIDER_EXECUTABLES.values())
    return frozenset(
        name.lower() for name in (*pi._PROVIDER_BASENAMES, *registered)
    )


def _dir_in_host_dirs(directory: str, host_dirs: frozenset[str]) -> bool:
    return (
        os.path.abspath(directory) in host_dirs
        or os.path.realpath(directory) in host_dirs
    )


def _split_unnormalized_parts(raw_str: str) -> tuple[str, list[str]]:
    """Split ``raw_str`` into ``(anchor, parts)`` without collapsing ``..`` before symlink resolution."""
    if os.path.isabs(raw_str):
        anchor = Path(raw_str).anchor or os.sep
        tail = raw_str[len(anchor):]
        return anchor, [part for part in tail.split(os.sep) if part]
    cwd = os.getcwd()
    anchor = Path(cwd).anchor or os.sep
    cwd_parts = [part for part in cwd[len(anchor):].split(os.sep) if part]
    rel_parts = [part for part in raw_str.split(os.sep) if part]
    return anchor, cwd_parts + rel_parts


def _walk_path_hops(
    candidate: Path | str,
    *,
    is_dir: bool = False,
    max_hops: int = 40,
) -> tuple[set[str], set[str]]:
    """Resolve ``candidate`` component-by-component, preserving symlinks before ``..``.

    ``touched_dirs`` records only directories where an entry was actually looked up or
    traversed via a symlink hop (the final search directory / leaf parent directory, plus
    the containing directory of each symlink encountered) — never ordinary non-symlink
    ancestor directories above an isolated subdirectory.
    """
    anchor, remaining = _split_unnormalized_parts(os.fsdecode(candidate))
    resolved = anchor
    touched_dirs: set[str] = set()
    touched_leaf_names: set[str] = set()
    hops = 0

    while remaining:
        part = remaining.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            resolved = os.path.dirname(resolved)
            continue
        next_path = os.path.join(resolved, part)
        is_leaf = not remaining
        if is_leaf and not is_dir:
            touched_dirs.add(resolved)
            touched_leaf_names.add(part.lower())
        if os.path.islink(next_path) and hops < max_hops:
            hops += 1
            # The symlink entry itself resides in ``resolved``.
            touched_dirs.add(resolved)
            try:
                target = os.readlink(next_path)
            except OSError:
                resolved = next_path
                continue
            target_path = Path(target)
            if is_leaf and not is_dir and target_path.name:
                touched_leaf_names.add(target_path.name.lower())
            if os.path.isabs(target):
                target_anchor = target_path.anchor or os.sep
                resolved = target_anchor
                target_parts = [p for p in target[len(target_anchor):].split(os.sep) if p]
                remaining = target_parts + remaining
            else:
                target_parts = [p for p in target.split(os.sep) if p]
                remaining = target_parts + remaining
        else:
            resolved = next_path

    if is_dir:
        touched_dirs.add(resolved)
        touched_dirs.add(os.path.realpath(resolved))
    else:
        final_real = os.path.realpath(resolved)
        touched_dirs.add(os.path.dirname(resolved))
        touched_dirs.add(os.path.dirname(final_real))
        if os.path.basename(final_real):
            touched_leaf_names.add(os.path.basename(final_real).lower())
    return touched_dirs, touched_leaf_names


def _path_touches_host_dirs(
    candidate: Path | str,
    host_dirs: frozenset[str],
    *,
    is_dir: bool = False,
) -> bool:
    """Return True if any traversed parent/directory component or symlink hop lies in ``host_dirs``."""
    touched_dirs, _ = _walk_path_hops(candidate, is_dir=is_dir)
    return any(_dir_in_host_dirs(directory, host_dirs) for directory in touched_dirs)


def _path_links_provider_through_host_dirs(
    candidate: Path | str,
    host_dirs: frozenset[str],
    provider_names: frozenset[str],
) -> bool:
    """Return True if ``candidate`` touches ``host_dirs`` and names a provider at any leaf hop."""
    touched_dirs, touched_leaf_names = _walk_path_hops(candidate, is_dir=False)
    return bool(
        (touched_leaf_names & provider_names)
        and any(_dir_in_host_dirs(directory, host_dirs) for directory in touched_dirs)
    )


def _install_real_path_provider_guard(
    monkeypatch,
    *,
    host_dirs: frozenset[str] | None = None,
) -> None:
    """Install the real-PATH provider resolution guard (agent-harness#2054)."""
    from phase_loop_runtime import panel_invoker as pi, seat_subject

    blocked_dirs = _host_path_dirs() if host_dirs is None else host_dirs
    real_which = getattr(shutil.which, "_real_which", shutil.which)
    real_resolve_subject = getattr(
        seat_subject.resolve_seat_subject,
        "_real_resolve_seat_subject",
        seat_subject.resolve_seat_subject,
    )
    real_wrapper_lines = getattr(
        seat_subject._wrapper_lines,
        "_real_wrapper_lines",
        seat_subject._wrapper_lines,
    )
    real_provider_source = getattr(
        pi._seat_provider_source,
        "_real_seat_provider_source",
        pi._seat_provider_source,
    )
    real_shell_wrapper_target = getattr(
        pi._shell_wrapper_target,
        "_real_shell_wrapper_target",
        pi._shell_wrapper_target,
    )
    real_native_provider_target = getattr(
        pi._native_provider_target,
        "_real_native_provider_target",
        pi._native_provider_target,
    )
    real_frontdoor_target = getattr(
        pi._frontdoor_target,
        "_real_frontdoor_target",
        pi._frontdoor_target,
    )

    def _guarded_which(cmd, mode=os.F_OK | os.X_OK, path=None):
        text = os.fsdecode(cmd)
        basename = Path(text).name.lower()
        provider_names = _provider_executable_names()
        dirname = os.path.dirname(text)
        if dirname:
            if basename in provider_names and _path_touches_host_dirs(text, blocked_dirs):
                pytest.fail(
                    f"provider executable {text!r} resolved from real PATH during "
                    "a hermetic seat test (agent-harness#2054)"
                )
            if os.path.lexists(text) and _path_links_provider_through_host_dirs(
                text, blocked_dirs, provider_names
            ):
                pytest.fail(
                    f"provider executable alias {text!r} resolved through real PATH during "
                    "a hermetic seat test (agent-harness#2054)"
                )
        else:
            effective_path = (
                os.environ.get("PATH", os.defpath)
                if path is None
                else os.fsdecode(path)
            )
            if effective_path:
                for raw_entry in effective_path.split(os.pathsep):
                    entry = os.getcwd() if raw_entry == "" else raw_entry
                    if basename in provider_names and _path_touches_host_dirs(
                        entry, blocked_dirs, is_dir=True
                    ):
                        pytest.fail(
                            f"provider executable {text!r} searched in real PATH directory "
                            f"{entry!r} during a hermetic seat test (agent-harness#2054)"
                        )
                    candidate = os.path.join(entry, text)
                    if os.path.lexists(candidate):
                        if basename in provider_names and _path_touches_host_dirs(
                            candidate, blocked_dirs
                        ):
                            pytest.fail(
                                f"provider executable {text!r} links through real PATH at "
                                f"{candidate!r} during a hermetic seat test (agent-harness#2054)"
                            )
                        if _path_links_provider_through_host_dirs(
                            candidate, blocked_dirs, provider_names
                        ):
                            pytest.fail(
                                f"provider executable alias {text!r} links through real PATH at "
                                f"{candidate!r} during a hermetic seat test (agent-harness#2054)"
                            )
        found = real_which(cmd, mode=mode, path=path)
        if found is not None:
            found_text = os.fsdecode(found)
            if (
                basename in provider_names and _path_touches_host_dirs(found_text, blocked_dirs)
            ) or _path_links_provider_through_host_dirs(found_text, blocked_dirs, provider_names):
                pytest.fail(
                    f"provider executable {text!r} resolved to real PATH binary {found!r} "
                    "during a hermetic seat test (agent-harness#2054)"
                )
        return found

    def _guarded_wrapper_lines(path):
        lines, trusted = real_wrapper_lines(path)
        if lines:
            last = lines[-1]
            match = seat_subject._SHELL_WRAPPER_EXEC.fullmatch(last)
            if match is not None and _path_touches_host_dirs(match.group(1), blocked_dirs):
                pytest.fail(
                    f"provider wrapper target {match.group(1)!r} resolved into real PATH during "
                    "a hermetic seat test (agent-harness#2054)"
                )
        return lines, trusted

    def _guarded_resolve_subject(leg, env):
        subject = real_resolve_subject(leg, env)
        if subject.subject_path is not None and _path_touches_host_dirs(
            subject.subject_path, blocked_dirs
        ):
            pytest.fail(
                f"seat subject {leg!r} resolved to real PATH binary {subject.subject_path!r} "
                "during a hermetic seat test (agent-harness#2054)"
            )
        return subject

    def _guarded_native_provider_target(target, provider, *args, **kwargs):
        if _path_touches_host_dirs(target, blocked_dirs):
            pytest.fail(
                f"provider launcher target {target!r} resolved through real PATH during "
                "a hermetic seat test (agent-harness#2054)"
            )
        resolved = real_native_provider_target(target, provider, *args, **kwargs)
        if resolved is not None and _path_touches_host_dirs(resolved, blocked_dirs):
            pytest.fail(
                f"provider launcher target {target!r} resolved to real PATH binary {resolved!r} "
                "during a hermetic seat test (agent-harness#2054)"
            )
        return resolved

    def _guarded_frontdoor_target(line, provider, *args, **kwargs):
        resolved = real_frontdoor_target(line, provider, *args, **kwargs)
        if resolved is not None and _path_touches_host_dirs(resolved, blocked_dirs):
            pytest.fail(
                f"provider frontdoor target {resolved!r} resolved through real PATH during "
                "a hermetic seat test (agent-harness#2054)"
            )
        return resolved

    def _guarded_shell_wrapper_target(source, name=None):
        target = real_shell_wrapper_target(source, name)
        if target is not None and _path_touches_host_dirs(target, blocked_dirs):
            pytest.fail(
                f"provider shell wrapper {source!r} targeted real PATH binary {target!r} "
                "during a hermetic seat test (agent-harness#2054)"
            )
        return target

    def _guarded_provider_source(command, env):
        cmd_text = os.fsdecode(command)
        if os.path.dirname(cmd_text) and _path_touches_host_dirs(cmd_text, blocked_dirs):
            pytest.fail(
                f"provider source {command!r} resolved through real PATH during "
                "a hermetic seat test (agent-harness#2054)"
            )
        harness, source = real_provider_source(command, env)
        if source is not None and _path_touches_host_dirs(source, blocked_dirs):
            pytest.fail(
                f"provider source {command!r} resolved to real PATH binary {source!r} "
                "during a hermetic seat test (agent-harness#2054)"
            )
        return harness, source

    _guarded_which._real_which = real_which
    _guarded_wrapper_lines._real_wrapper_lines = real_wrapper_lines
    _guarded_resolve_subject._real_resolve_seat_subject = real_resolve_subject
    _guarded_native_provider_target._real_native_provider_target = real_native_provider_target
    _guarded_frontdoor_target._real_frontdoor_target = real_frontdoor_target
    _guarded_shell_wrapper_target._real_shell_wrapper_target = real_shell_wrapper_target
    _guarded_provider_source._real_seat_provider_source = real_provider_source

    monkeypatch.setattr(shutil, "which", _guarded_which)
    monkeypatch.setattr(seat_subject, "_wrapper_lines", _guarded_wrapper_lines)
    monkeypatch.setattr(seat_subject, "resolve_seat_subject", _guarded_resolve_subject)
    monkeypatch.setattr(pi, "_native_provider_target", _guarded_native_provider_target)
    monkeypatch.setattr(pi, "_frontdoor_target", _guarded_frontdoor_target)
    monkeypatch.setattr(pi, "_shell_wrapper_target", _guarded_shell_wrapper_target)
    monkeypatch.setattr(pi, "_seat_provider_source", _guarded_provider_source)
