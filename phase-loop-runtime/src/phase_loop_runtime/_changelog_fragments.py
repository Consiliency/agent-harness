"""Changelog fragment format shared by agent-harness release tooling and docs audit."""

import re

FRAGMENT_DIR = "changelog.d"
GUIDE = "README.md"
AUDIT_OPT_IN = b"<!-- agent-harness:changelog-fragments -->"
TYPES = ("added", "changed", "fixed")
REGULAR_GIT_MODES = {b"100644", b"100755"}

_NAME = re.compile(r"([1-9][0-9]*)\.(added|changed|fixed)(?:\.([2-9]|[1-9][0-9]+))?\.md")
_BULLET = re.compile(rb"- +(?P<text>\S.*)")
_BLOCK_MARKER = re.compile(rb"(?:#{1,6}(?:[ \t]|$)|(?:=+|-+)[ \t]*$|\x60{3,}|~{3,}|</?h[1-6]\b)", re.I)


class FragmentError(ValueError):
    pass


def fragment_key(name: str) -> tuple[int, int, int]:
    match = _NAME.fullmatch(name)
    if match is None:
        raise FragmentError(f"{name}: expected <number>.<added|changed|fixed>[.<part>].md, part >= 2")
    number, kind, part = match.groups()
    return TYPES.index(kind), int(number), int(part or "1")


def validate_body(name: str, body: bytes) -> None:
    try:
        body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FragmentError(f"{name}: fragment must be UTF-8") from exc
    normalized = body.replace(b"\r\n", b"\n")
    if b"\r" in normalized or b"\0" in normalized:
        raise FragmentError(f"{name}: fragment must be plain text with LF or CRLF line endings")
    lines = normalized.removesuffix(b"\n").split(b"\n")
    if not _BULLET.fullmatch(lines[0]) or not lines[-1].strip():
        raise FragmentError(f"{name}: fragment must begin with a nonempty '- ' bullet and end with its text")
    for line in lines:
        bullet = _BULLET.fullmatch(line)
        if line.strip() and not bullet and not line.startswith(b"  "):
            raise FragmentError(f"{name}: fragment must contain bullets and indented continuations")
        content = bullet["text"] if bullet else line.lstrip()
        if _BLOCK_MARKER.match(content):
            raise FragmentError(f"{name}: fragment must be heading-free bullet text")
