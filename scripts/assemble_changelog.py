#!/usr/bin/env python3
"""Assemble agent-harness changelog fragments and verify release preparation."""

from __future__ import annotations

import argparse
import datetime
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO_ROOT / "phase-loop-runtime" / "src"))

from phase_loop_runtime._changelog_fragments import (  # noqa: E402
    FRAGMENT_DIR,
    GUIDE,
    REGULAR_GIT_MODES,
    TYPES,
    FragmentError,
    fragment_key,
    validate_body,
)

CHANGELOG = "CHANGELOG.md"
PACKAGE = "phase-loop-runtime/pyproject.toml"
HEADINGS = tuple(f"### {kind.title()}".encode() for kind in TYPES)
EDITORIAL = {b"### Upgrade notes", b"### Known issues", b"### Release preparation"}
UNRELEASED = b"## [Unreleased]"
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
RELEASE_HEADING = re.compile(rb"## \[(" + VERSION.encode() + rb")\] - (\d{4}-\d{2}-\d{2})")
SECTION = re.compile(rb"^## [^\r\n]+(?:\r?\n|\Z)", re.M)
GROUP = re.compile(rb"^### [^\r\n]+(?:\r?\n|\Z)", re.M)
BULLET_START = re.compile(rb"(?m)(?=^- )")


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=False,
    )
    if result.returncode:
        raise FragmentError(f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def _tree_file(root: Path, ref: str, path: str) -> bytes:
    entry = _git(root, "ls-tree", ref, "--", path)
    if not entry or entry.split(maxsplit=1)[0] not in REGULAR_GIT_MODES:
        raise FragmentError(f"{ref}:{path}: expected a regular file")
    return _git(root, "show", f"{ref}:{path}")


def _disk_entries(root: Path):
    directory = root / FRAGMENT_DIR
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise FragmentError(f"{FRAGMENT_DIR}: expected a real directory")
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise FragmentError(f"{FRAGMENT_DIR}/{path.name}: expected a regular file")
            yield path.name, path.read_bytes()


def _tree_entries(root: Path, ref: str):
    data = _git(root, "ls-tree", "-z", ref, "--", FRAGMENT_DIR)
    if not data:
        return
    if not data.startswith(b"040000 tree "):
        raise FragmentError(f"{ref}:{FRAGMENT_DIR}: expected a real directory")
    files = _git(root, "ls-tree", "-z", f"{ref}:{FRAGMENT_DIR}")
    for record in files.split(b"\0")[:-1]:
        metadata, name = record.split(b"\t", 1)
        mode, _, oid = metadata.split()
        name = os.fsdecode(name)
        if mode not in REGULAR_GIT_MODES:
            raise FragmentError(f"{ref}:{FRAGMENT_DIR}/{name}: expected a regular file")
        yield name, _git(root, "cat-file", "blob", oid.decode())


def _load_fragments(entries):
    fragments = []
    bodies = {}
    for name, body in entries:
        if name == GUIDE:
            continue
        try:
            key = fragment_key(name)
            validate_body(name, body)
        except FragmentError as exc:
            raise FragmentError(f"{FRAGMENT_DIR}/{exc}") from exc
        content = body.replace(b"\r\n", b"\n").removesuffix(b"\n")
        if content in bodies:
            raise FragmentError(f"{FRAGMENT_DIR}/{name}: duplicates {bodies[content]}")
        bodies[content] = name
        fragments.append((key, name, body))
    return sorted(fragments)


def _package_version(raw: bytes) -> str:
    try:
        version = tomllib.loads(raw.decode("utf-8"))["project"]["version"]
    except (ValueError, KeyError, TypeError) as exc:
        raise FragmentError(f"{PACKAGE}: cannot read package version") from exc
    if not isinstance(version, str) or not re.fullmatch(VERSION, version):
        raise FragmentError(f"{PACKAGE}: package version must be X.Y.Z")
    return version


def _split_changelog(data: bytes) -> tuple[bytes, bytes, bytes]:
    sections = list(SECTION.finditer(data))
    pending = [section for section in sections if section[0].rstrip(b"\r\n") == UNRELEASED]
    if len(pending) != 1 or pending[0] != sections[0]:
        raise FragmentError(f"{CHANGELOG}: expected exactly one topmost {UNRELEASED.decode()} heading")
    end = sections[1].start() if len(sections) > 1 else len(data)
    return data[:pending[0].end()], data[pending[0].end():end], data[end:]


def _split_release(history: bytes) -> tuple[str, bytes, bytes, bytes]:
    sections = list(SECTION.finditer(history))
    heading = sections[0][0] if sections and sections[0].start() == 0 else b""
    match = RELEASE_HEADING.fullmatch(heading.rstrip(b"\r\n"))
    if not match:
        raise FragmentError(f"{CHANGELOG}: expected a topmost versioned release heading")
    _validate_date(match[2].decode())
    end = sections[1].start() if len(sections) > 1 else len(history)
    return match[1].decode(), heading, history[len(heading):end], history[end:]


def _groups(body: bytes) -> list[tuple[bytes, bytes, bytes]]:
    headings = list(GROUP.finditer(body))
    first = headings[0].start() if headings else len(body)
    groups = [(b"", b"", body[:first])]
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        groups.append((heading[0].rstrip(b"\r\n"), heading[0], body[heading.end():end]))
    return groups


def _insert_fragments(body: bytes, fragments) -> bytes:
    """Insert new bytes while preserving all existing bytes and group boundaries."""
    additions = {heading: [] for heading in HEADINGS}
    for (kind, _, _), _, raw in fragments:
        additions[HEADINGS[kind]].append(raw + (b"\n" if raw.endswith(b"\n") else b"\n\n"))
    by_heading = {heading: b"".join(entries) for heading, entries in additions.items()}
    groups = _groups(body)
    existing = {heading for heading, _, _ in groups}
    pieces = []
    for heading, line, contents in groups:
        if heading:
            # Put missing groups before the next later group or editorial section.
            before = HEADINGS[:HEADINGS.index(heading)] if heading in HEADINGS else HEADINGS
            for missing in before:
                if missing not in existing and by_heading[missing]:
                    pieces.extend((missing, b"\n\n", by_heading[missing]))
                    by_heading[missing] = b""
        pieces.append(line)
        if by_heading.get(heading):
            leading = re.match(rb"(?:[ \t]*\r?\n)*", contents).end()
            pieces.extend((contents[:leading] or b"\n", by_heading.pop(heading), contents[leading:]))
        else:
            pieces.append(contents)
    prefix = b"".join(pieces)
    tail = b"".join(heading + b"\n\n" + addition for heading, addition in by_heading.items() if addition)
    if tail and prefix and not prefix.endswith(b"\n"):
        prefix += b"\n\n"
    return prefix + tail


def _fragment_spans(body: bytes, fragments) -> dict[bytes, list[tuple[int, int]]]:
    groups = _groups(body)
    spans = {}
    for (kind, _, _), name, raw in fragments:
        # A match must occupy whole bullet text, including any continuation, and
        # its exact bytes must occur only once across the entire release.
        line_end = b"" if raw.endswith(b"\n") else rb"(?=\r?$)\r?\n?"
        pattern = re.compile(
            rb"^(?=(" + re.escape(raw) + rb")" + line_end + rb"(?!(?:[ \t]*\r?\n)*[ \t]+\S))",
            re.M,
        )
        matches = [(heading, hit.span(1)) for heading, _, text in groups for hit in pattern.finditer(text)]
        if len(matches) != 1:
            raise FragmentError(f"{FRAGMENT_DIR}/{name}: must appear byte for byte exactly once in the release")
        heading, span = matches[0]
        if heading != HEADINGS[kind]:
            raise FragmentError(f"{FRAGMENT_DIR}/{name}: must appear under {HEADINGS[kind].decode()}")
        spans.setdefault(heading, []).append(span)
    for group_spans in spans.values():
        group_spans.sort()
        if any(left[1] > right[0] for left, right in zip(group_spans, group_spans[1:])):
            raise FragmentError(f"{FRAGMENT_DIR}: releases cannot count the same bullet toward multiple fragments")
    return spans


def _legacy_bullets(content: bytes) -> list[bytes]:
    bullets = BULLET_START.split(content)
    if bullets[0].strip():
        raise FragmentError(f"{CHANGELOG}: content outside editorial sections must be release or legacy bullets")
    return [bullet.rstrip(b"\r\n") for bullet in bullets[1:]]


def _check_release_content(body: bytes, pending: bytes, fragments) -> None:
    groups = _groups(body)
    names = [heading for heading, _, _ in groups if heading]
    for heading in names:
        if heading not in EDITORIAL and heading not in HEADINGS:
            raise FragmentError(f"{CHANGELOG}: unsupported release heading {heading.decode(errors='replace')}")
    if len(set(names)) != len(names):
        raise FragmentError(f"{CHANGELOG}: repeated release group heading")

    spans = _fragment_spans(body, fragments)
    legacy = Counter()
    migration = Counter()
    editorial = {}
    for heading, _, text in _groups(pending):
        if heading in EDITORIAL:
            editorial[heading] = text
        else:
            legacy.update(_legacy_bullets(text))
    for heading, _, text in groups:
        if heading in EDITORIAL:
            if editorial.pop(heading, b"") not in text:
                raise FragmentError(f"{CHANGELOG}: legacy editorial text changed")
            continue
        if heading == b"" and text.strip():
            raise FragmentError(f"{CHANGELOG}: classify legacy bullets under a release heading and place forward-release notes under ### Release preparation")
        for start, end in sorted(spans.get(heading, ()), reverse=True):
            text = text[:start] + text[end:]
        migration.update(_legacy_bullets(text))
    if editorial or legacy - migration:
        raise FragmentError(f"{CHANGELOG}: legacy pending text was omitted or changed")
    if migration - legacy:
        raise FragmentError(f"{CHANGELOG}: new bullets outside editorial sections must come from fragments")


def _ensure_untagged(root: Path, version: str) -> None:
    refs = (f"refs/tags/v{version}", f"refs/tags/{version}")
    if _git(root, "tag", "--list", f"v{version}", version):
        raise FragmentError(f"{version} is already tagged locally")
    # Absence in the checkout is inconclusive, especially on a shallow PR ref.
    # ls-remote exit 2 means the origin answered and neither exact ref exists.
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-remote", "--exit-code", "--refs", "origin", *refs],
            capture_output=True, check=False, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FragmentError(f"cannot verify that {version} is untagged at origin") from exc
    if result.returncode == 0:
        raise FragmentError(f"{version} is already tagged at origin")
    if result.returncode != 2:
        raise FragmentError(f"cannot verify that {version} is untagged at origin")


def _corrected_history(history: bytes, version: str, fragments) -> bytes:
    top, heading, body, suffix = _split_release(history)
    if top != version:
        raise FragmentError(f"topmost release must match package version {version}")
    updated = _insert_fragments(body, fragments)
    _fragment_spans(updated, fragments)
    return heading + (b"" if heading.endswith(b"\n") else b"\n") + updated + suffix


def _check_pr(root: Path) -> None:
    base = "HEAD^1"
    before = _tree_file(root, base, CHANGELOG)
    after = _tree_file(root, "HEAD", CHANGELOG)
    base_version = _package_version(_tree_file(root, base, PACKAGE))
    version = _package_version(_tree_file(root, "HEAD", PACKAGE))
    remaining = _load_fragments(_tree_entries(root, "HEAD"))
    if base_version == version and before == after:
        return

    before_header, before_pending, before_history = _split_changelog(before)
    header, pending, history = _split_changelog(after)
    consumed = _load_fragments(_tree_entries(root, base))
    if before_header != header:
        raise FragmentError(f"{CHANGELOG}: release preparation must preserve the header")
    if pending.strip():
        raise FragmentError(f"{CHANGELOG}: [Unreleased] must be empty. Add a changelog.d fragment instead.")
    if base_version == version and history != before_history and (not consumed or remaining):
        raise FragmentError(f"{CHANGELOG}: preserve released history byte for byte. Add a changelog.d fragment instead.")
    if remaining:
        raise FragmentError(f"{CHANGELOG}: release preparation leaves {len(remaining)} fragment(s), possibly late arrivals")

    if base_version == version:
        if not consumed or before_pending != pending:
            raise FragmentError(f"{CHANGELOG}: edits require release preparation")
        if history != _corrected_history(before_history, version, consumed):
            raise FragmentError(f"{CHANGELOG}: correction must be the deterministic insertion of all remaining fragments")
        _ensure_untagged(root, version)
        return

    if tuple(map(int, version.split("."))) <= tuple(map(int, base_version.split("."))):
        raise FragmentError("release preparation must increase the package version")
    top, _, body, suffix = _split_release(history)
    if top != version:
        raise FragmentError(f"{CHANGELOG}: new release must match package version {version}")
    if re.search(rb"^## \[" + re.escape(version.encode()) + rb"\]", before_history, re.M):
        raise FragmentError(f"{CHANGELOG}: release {version} already exists")
    if suffix != before_history:
        raise FragmentError(f"{CHANGELOG}: release preparation must preserve release history byte for byte")
    _check_release_content(body, before_pending, consumed)


def _validate_date(date: str) -> str:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
        raise FragmentError("release date must be YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(date)
    except ValueError as exc:
        raise FragmentError(f"invalid release date {date!r}") from exc
    return date


def _replace(path: Path, updated: bytes) -> None:
    output = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False)
    temp = Path(output.name)
    try:
        with output:
            output.write(updated)
            output.flush()
            os.fsync(output.fileno())
        temp.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--version", help="assemble a new release for X.Y.Z")
    parser.add_argument("--date", help="release date as YYYY-MM-DD")
    parser.add_argument("--extend", metavar="VERSION", help="insert late fragments into an untagged top release")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="print the candidate changelog")
    modes.add_argument("--check", action="store_true", help="validate the checkout without changing files")
    modes.add_argument("--check-pr", action="store_true", help="validate HEAD against its first parent")
    parser.add_argument("--require-empty", action="store_true", help="with --check, validate the exact pre-tag candidate")
    args = parser.parse_args(argv)
    if args.require_empty and not args.check:
        parser.error("--require-empty requires --check")
    if args.check or args.check_pr:
        if args.version is not None or args.date is not None or args.extend is not None:
            parser.error("release assembly options cannot be used in check mode")
    elif args.extend is not None:
        if args.version is not None or args.date is not None:
            parser.error("--extend preserves the existing version and date")
    elif args.version is None or args.date is None:
        parser.error("new releases require explicit --version and --date")

    root = args.root
    try:
        if args.check_pr:
            _check_pr(root)
            print("PR changelog consistency OK")
            return 0

        fragments = _load_fragments(_disk_entries(root))
        changelog = root / CHANGELOG
        if changelog.is_symlink() or not changelog.is_file():
            raise FragmentError(f"{CHANGELOG}: expected a regular file")
        header, pending, history = _split_changelog(changelog.read_bytes())
        if args.check:
            if args.require_empty:
                if fragments:
                    raise FragmentError(f"{len(fragments)} changelog fragment(s) remain")
                if pending.strip():
                    raise FragmentError(f"{CHANGELOG}: [Unreleased] must be empty before tagging")
                top, _, _, _ = _split_release(history)
                if top != _package_version((root / PACKAGE).read_bytes()):
                    raise FragmentError(f"{CHANGELOG}: topmost release must match the package version")
            print(f"{len(fragments)} changelog fragment(s) OK")
            return 0

        version = _package_version((root / PACKAGE).read_bytes())
        requested = args.extend if args.extend is not None else args.version
        if requested != version:
            raise FragmentError(f"requested release {requested!r} must match package version {version}")
        newline = b"\r\n" if header.endswith(b"\r\n") else b"\n"
        if args.extend is not None:
            if not fragments or pending.strip():
                raise FragmentError("a correction needs remaining fragments and an empty [Unreleased] section")
            updated = header + pending + _corrected_history(history, version, fragments)
            _ensure_untagged(root, version)
        else:
            date = _validate_date(args.date)
            heading = f"## [{version}] - {date}".encode()
            if re.search(rb"^## \[" + re.escape(version.encode()) + rb"\]", history, re.M):
                raise FragmentError(f"{CHANGELOG}: release {version} already exists")
            if history:
                top, _, _, _ = _split_release(history)
                if tuple(map(int, version.split("."))) <= tuple(map(int, top.split("."))):
                    raise FragmentError(f"{CHANGELOG}: new release must be newer than {top}")
            if not header.endswith(b"\n"):
                raise FragmentError(f"{CHANGELOG}: [Unreleased] heading must end with a newline")
            body = _insert_fragments(pending or newline, fragments)
            _fragment_spans(body, fragments)
            updated = header + newline + heading + newline + body + history

        if args.dry_run:
            sys.stdout.buffer.write(updated)
            return 0
        _replace(changelog, updated)
        for _, name, _ in fragments:
            try:
                (root / FRAGMENT_DIR / name).unlink()
            except OSError as exc:
                raise FragmentError(
                    f"{CHANGELOG} was written but fragment cleanup failed at {name}: {exc}. "
                    "Restore the changelog and consumed fragments from Git before retrying."
                ) from exc
        print(f"assembled {len(fragments)} changelog fragment(s)", file=sys.stderr)
        return 0
    except (OSError, FragmentError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
