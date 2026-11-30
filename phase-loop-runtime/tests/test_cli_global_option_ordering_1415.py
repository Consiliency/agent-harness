"""Regression guard against global-option ordering drift in documented `phase-loop` examples.

Consiliency/agent-harness#1415: ``phase_loop_runtime.cli.build_parser()`` registers
top-level options (such as ``--phase-scheduler``, and for subcommands that do not
re-declare them, options like ``--closeout-mode``) on the root parser, so placing a
global-only option after the subcommand (e.g.
``phase-loop dry-run --phase-scheduler concurrent`` or
``phase-loop status --json --closeout-mode manual``) exits 2 while placing it before
the subcommand succeeds.

This suite:
1. Pins the parser contract directly (global-only options accepted before the subcommand
   and rejected after it).
2. Proves the Markdown command-example extractor handles shell syntax and Markdown block
   boundaries accurately (adjacent redirections like ``--json>/dev/null`` and
   ``<in>out``, space-separated descriptor targets like ``2>& 1``, quoted redirect
   targets like ``>"out.json"``, here-document bodies like ``cat <<'EOF'``,
   command-position matching including ``command`` / ``exec -a`` / ``uv run`` / env
   assignments while ignoring ``echo -n "phase-loop"`` and ``command -v phase-loop``,
   quoted literal arguments like ``"|"`` / ``"ci|dev"`` / ``">draft"``, multiline
   continuations, block-bounded single- and multi-line inline code spans across
   paragraphs/blockquotes/headings/Setext headings, and per-subcommand inline filters)
   and catches misplaced global options on constructed negative fixtures.
3. Scans ``specs/phase-plans-v11.md`` (present in both canonical and Gate A checkouts)
   and, in the full repository checkout, ``README.md``, ``docs/**/*.md``, and
   ``phase-loop-skills/**/*.md``, asserting that every concrete fenced ``phase-loop``
   invocation (and every inline backticked ``phase-loop`` invocation referencing an
   option that is global-only for its subcommand) parses cleanly under
   ``build_parser().parse_args()``.
"""

from __future__ import annotations

import argparse
import functools
import io
import re
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest

from phase_loop_runtime.cli import build_parser

REPO_ROOT = Path(__file__).resolve().parents[2]
_SHELL_FENCE_LANGS = frozenset({"", "bash", "sh", "shell", "zsh", "console", "text"})
_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_THEMATIC_BREAK_RE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")


def _match_fence_open(stripped: str) -> tuple[str, int, str] | None:
    """Match a CommonMark §4.5 fence opener on a space-trimmed line, returning
    ``(fence_char, fence_len, lang)`` or ``None``. Backtick fences forbid backticks
    in their info string (so triple-backtick inline code spans never open a fence)."""
    m = _FENCE_OPEN_RE.match(stripped)
    if not m:
        return None
    fence_run, info_rest = m.group(1), m.group(2)
    fence_char = fence_run[0]
    if fence_char == "`" and "`" in info_rest:
        return None
    info_words = info_rest.strip().split()
    lang = info_words[0].lower() if info_words else ""
    return fence_char, len(fence_run), lang
_PHASE_LOOP_WORD_RE = re.compile(r"\bphase-loop\b")
_CHOICE_TEMPLATE_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:\|[A-Za-z0-9_.-]+)+$")
_ENV_ASSIGN_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

_UV_RUN_VALUE_OPTS = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--python",
        "-p",
        "--directory",
        "--project",
        "--group",
        "--extra",
        "--module",
        "-m",
        "--env-file",
        "--index",
        "--default-index",
        "--find-links",
        "-f",
        "--cache-dir",
        "--config-file",
    }
)


@dataclass(frozen=True)
class _ShellToken:
    word: str
    any_quoted: bool
    unquoted_prefix: str
    is_redir_op: bool = False


def _is_canonical_checkout() -> bool:
    return (
        (REPO_ROOT / "phase-loop-skills").is_dir()
        and (REPO_ROOT / "docs").is_dir()
        and (REPO_ROOT / "README.md").is_file()
    )


def _finalize_word(chars: list[tuple[str, bool]]) -> _ShellToken:
    word = "".join(ch for ch, _ in chars)
    any_quoted = any(q for _, q in chars)
    prefix_chars: list[str] = []
    for ch, q in chars:
        if q:
            break
        prefix_chars.append(ch)
    return _ShellToken(word=word, any_quoted=any_quoted, unquoted_prefix="".join(prefix_chars))


@functools.lru_cache(maxsize=1)
def _cached_parser_and_tables() -> tuple[
    argparse.ArgumentParser, set[str], dict[str, set[str]], dict[str, int]
]:
    """Cached ``(parser, global_opts, subcommand_opts, global_option_arities)`` for
    disambiguating doc ``<placeholder>`` syntax from strict Bash redirections."""
    parser = build_parser()
    global_opts, sub_opts, global_arity = _parser_option_tables(parser)
    return parser, global_opts, sub_opts, global_arity


@functools.lru_cache(maxsize=1)
def _value_taking_options_by_scope() -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    """Return ``(global_value_opts, subcommand_value_opts)`` mapping each CLI scope to
    its option strings that require a value argument (excluding ``nargs == 0`` flags
    like ``--json`` and the ``--`` terminator)."""
    parser, _, _, _ = _cached_parser_and_tables()
    global_vals: set[str] = set()
    sub_vals: dict[str, frozenset[str]] = {}
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            for name, sp in act.choices.items():
                sub_vals[name] = frozenset(
                    opt
                    for sact in sp._actions
                    if sact.option_strings and sact.nargs != 0
                    for opt in sact.option_strings
                )
        elif act.option_strings and act.nargs != 0:
            global_vals.update(act.option_strings)
    return frozenset(global_vals), sub_vals


def _active_value_taking_options(tokens: list[_ShellToken]) -> frozenset[str]:
    """Return the value-taking options valid at the end of ``tokens`` for the active
    ``phase-loop`` command (subcommand-specific once a subcommand has appeared, else
    global options; empty when ``--`` has already terminated option parsing)."""
    stripped = _strip_shell_redirections(tokens)
    cmd_idx = _find_phase_loop_command_index(stripped)
    if cmd_idx is None:
        return frozenset()
    argv = [t.word for t in stripped[cmd_idx + 1 :]]
    if "--" in argv:
        return frozenset()
    global_vals, sub_vals = _value_taking_options_by_scope()
    _, _, sub_opts, global_arity = _cached_parser_and_tables()
    subcmd = _subcommand_of_argv(argv, sub_opts, global_arity)
    if subcmd is not None:
        return sub_vals.get(subcmd, frozenset())
    return global_vals


def _is_doc_angle_placeholder(
    segment: str, idx: int, *, allow_path_suffix: bool = False
) -> bool:
    """True when ``segment[idx] == '<'`` starts an unquoted doc placeholder like
    ``<artifact>`` or ``claude=<dir>``, or (only when ``allow_path_suffix=True`` after
    an option flag like ``--source``) the documented single-segment path template
    ``<path-to>/<name>`` (never adjacent Bash redirections like ``<in>/dev/null``,
    ``<in>/var/tmp/out``, or ``<path>/home/user/out``)."""
    j = idx + 1
    n = len(segment)
    if j >= n or segment[j] in ("&", "<", ">", " ", "\t"):
        return False
    while j < n:
        ch = segment[j]
        if ch == ">":
            end_word = j + 1
            if end_word < n and segment[end_word] == "/":
                if not allow_path_suffix:
                    return False
                inner = segment[idx + 1 : j].lower()
                if inner != "path-to":
                    return False
                # Require a single relative path component (`<path-to>/phase-loop-skills`),
                # never a multi-segment OS path like `/home/user/out` or `/var/tmp/out`.
                rest_start = end_word + 1
                if rest_start >= n or segment[rest_start].isspace():
                    return False
                end_word = rest_start
                while end_word < n and not segment[end_word].isspace():
                    if segment[end_word] in ("/", "<", ">", "|", "&", ";", "'", '"'):
                        return False
                    end_word += 1
                return True
            return end_word == n or segment[end_word].isspace()
        if ch.isspace() or ch in ("'", '"', "<", "|", "&", ";"):
            return False
        j += 1
    return False


def _consume_backtick_subst(
    text: str, open_idx: int, *, in_double: bool = False
) -> tuple[int, bool, str]:
    """Given ``text[open_idx] == '`'``, return ``(end_idx, closed, decoded_body)`` for a
    POSIX/Bash backtick command substitution (handling POSIX ``\\$``, ``\\` ``, ``\\\\``,
    ``\\<newline>``, and ``\\"`` when inside double quotes)."""
    n = len(text)
    j = open_idx + 1
    body: list[str] = []
    escape_chars = ('$', '`', '\\', '"') if in_double else ('$', '`', '\\')
    while j < n:
        c = text[j]
        if c == "\\" and j + 1 < n:
            nxt = text[j + 1]
            if nxt == "\n":
                j += 2
                continue
            if nxt in escape_chars:
                body.append(nxt)
                j += 2
                continue
            body.append(c)
            body.append(nxt)
            j += 2
            continue
        if c == "`":
            return j + 1, True, "".join(body)
        body.append(c)
        j += 1
    return n, False, "".join(body)


def _has_dangling_redirection(tokens: list[_ShellToken]) -> bool:
    """True when a strict-Bash tokenization leaves any redirection operator without a
    following word operand (syntactically invalid in Bash, e.g. ``<artifact>`` or
    ``claude=<dir>``)."""
    for idx, tok in enumerate(tokens):
        if tok.is_redir_op and (idx + 1 >= len(tokens) or tokens[idx + 1].is_redir_op):
            return True
    return False


def _extract_argv_from_tokens(tokens: list[_ShellToken]) -> list[str] | None:
    """Extract ``phase-loop`` argv (without the command word) from tokenized segment,
    or ``None`` if the segment does not invoke ``phase-loop``."""
    stripped = _strip_shell_redirections(tokens)
    cmd_idx = _find_phase_loop_command_index(stripped)
    if cmd_idx is None:
        return None
    argv = [t.word for t in stripped[cmd_idx + 1 :]]
    return argv if argv else None


def _parses_when_global_opts_hoisted(
    parser: argparse.ArgumentParser,
    argv: list[str],
    global_opts: set[str],
    sub_opts: dict[str, set[str]],
    global_arity: dict[str, int],
) -> bool:
    """True when hoisting any misplaced global-only options in ``argv`` before the
    subcommand makes ``argv`` parse cleanly (proving the example is a doc command with
    a misplaced global option rather than Bash redirecting output to a flag-like file)."""
    subcmd = _subcommand_of_argv(argv, sub_opts, global_arity)
    if subcmd is None:
        return False
    global_only = global_opts - sub_opts[subcmd]
    # Find subcommand index in argv.
    i = 0
    while i < len(argv) and argv[i] != subcmd:
        tok = argv[i]
        if tok in global_arity:
            i += 1 + global_arity[tok]
        else:
            i += 1
    if i >= len(argv):
        return False
    prefix = list(argv[:i])
    rest = list(argv[i + 1 :])
    hoisted: list[str] = []
    kept: list[str] = []
    j = 0
    while j < len(rest):
        tok = rest[j]
        base = tok.split("=", 1)[0]
        if base in global_only:
            hoisted.append(tok)
            if "=" not in tok and global_arity.get(base, 0) == 1:
                if j + 1 >= len(rest):
                    return False
                hoisted.append(rest[j + 1])
                j += 2
                continue
            j += 1
            continue
        kept.append(tok)
        j += 1
    if not hoisted:
        return False
    return _parse_phase_loop_argv(parser, prefix + hoisted + [subcmd] + kept) is None


def _ends_with_unescaped_backslash(line: str) -> bool:
    """True when ``line`` ends with an odd number of trailing backslashes (so an
    unquoted Bash heredoc joins ``line`` onto the next physical line before testing
    for the heredoc delimiter)."""
    count = 0
    idx = len(line) - 1
    while idx >= 0 and line[idx] == "\\":
        count += 1
        idx -= 1
    return (count % 2) == 1


def _advance_heredoc_line(
    pending_heredocs: list[tuple[str, bool, bool]],
    body_line: str,
    heredoc_buf: list[str],
) -> tuple[bool, bool]:
    """Consume one physical body line against ``pending_heredocs[0]``
    ``(delimiter, strip_tabs, is_quoted)``, accumulating unquoted ``\\<newline>``
    continuations in ``heredoc_buf`` before comparing against the delimiter.
    Returns ``(closed, continuing)`` where ``closed`` is ``True`` iff this line closed
    ``pending_heredocs[0]`` and ``continuing`` is ``True`` iff this line was buffered
    as an unquoted ``\\`` continuation."""
    delim, strip_tabs, is_quoted = pending_heredocs[0]
    if not is_quoted and _ends_with_unescaped_backslash(body_line):
        heredoc_buf.append(body_line[:-1])
        return False, True
    if heredoc_buf:
        logical_line = "".join(heredoc_buf) + body_line
        heredoc_buf.clear()
    else:
        logical_line = body_line
    candidate = logical_line.lstrip("\t") if strip_tabs else logical_line
    if candidate == delim:
        pending_heredocs.pop(0)
        return True, False
    return False, False


def _skip_line_cont(text: str, idx: int, end: int | None = None) -> int:
    """Advance ``idx`` past zero or more POSIX ``\\<newline>`` line continuations."""
    limit = len(text) if end is None else end
    while idx + 1 < limit and text[idx] == "\\" and text[idx + 1] == "\n":
        idx += 2
    return idx


_ANSI_C_SIMPLE_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_OCT_DIGITS = frozenset("01234567")


def _decode_ansi_c_escapes(raw: str) -> str:
    """Decode Bash ANSI-C ``$'...'`` escape sequences (``\\a``, ``\\b``, ``\\e``/``\\E``,
    ``\\f``, ``\\n``, ``\\r``, ``\\t``, ``\\v``, ``\\\\``, ``\\'``, ``\\"``, ``\\?``,
    byte-level octal ``\\NNN`` and hex ``\\xHH``, Unicode ``\\uHHHH``/``\\UHHHHHHHH``,
    and ``\\cX``) into a UTF-8 string matching GNU Bash under UTF-8 locales."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != "\\" or i + 1 >= n:
            out.extend(ch.encode("utf-8"))
            i += 1
            continue
        esc = raw[i + 1]
        if esc in _ANSI_C_SIMPLE_ESCAPES:
            out.extend(_ANSI_C_SIMPLE_ESCAPES[esc].encode("utf-8"))
            i += 2
            continue
        if esc in _OCT_DIGITS:
            end = i + 2
            while end < n and end - (i + 1) < 3 and raw[end] in _OCT_DIGITS:
                end += 1
            val = int(raw[i + 1 : end], 8) & 0xFF
            if val == 0:
                break
            out.append(val)
            i = end
            continue
        if esc == "x":
            end = i + 2
            while end < n and end - (i + 2) < 2 and raw[end] in _HEX_DIGITS:
                end += 1
            if end > i + 2:
                val = int(raw[i + 2 : end], 16)
                if val == 0:
                    break
                out.append(val)
                i = end
                continue
            out.extend(b"\\x")
            i += 2
            continue
        if esc in ("u", "U"):
            max_len = 4 if esc == "u" else 8
            end = i + 2
            while end < n and end - (i + 2) < max_len and raw[end] in _HEX_DIGITS:
                end += 1
            if end > i + 2:
                val = int(raw[i + 2 : end], 16)
                if val == 0:
                    break
                if val <= 0x10FFFF and not (0xD800 <= val <= 0xDFFF):
                    out.extend(chr(val).encode("utf-8"))
                else:
                    out.extend(raw[i:end].encode("utf-8"))
                i = end
                continue
            out.extend(("\\" + esc).encode("utf-8"))
            i += 2
            continue
        if esc == "c" and i + 2 < n:
            ctrl = raw[i + 2]
            if ctrl == "\\":
                if i + 3 < n and raw[i + 3] == "\\":
                    out.append(ord("\\") & 0x1F)
                    i += 4
                    continue
                out.append(ord("\\") & 0x1F)
                i += 3
                continue
            val = 0x7F if ctrl == "?" else (ord(ctrl) & 0x1F)
            if val == 0:
                break
            out.append(val)
            i += 3
            continue
        out.extend(("\\" + esc).encode("utf-8"))
        i += 2
    return out.decode("utf-8", errors="surrogateescape")


def _consume_ansi_c_single(
    text: str, dollar_idx: int, end: int | None = None
) -> tuple[int, bool] | None:
    """If ``text[dollar_idx:]`` opens Bash ANSI-C quoting ``$'...'`` (allowing POSIX
    ``\\<newline>`` between ``$`` and ``'``), return ``(end_idx, closed)`` immediately
    after its closing unescaped ``'`` (treating ``\\x`` as escaped inside ``$'...'``),
    else ``None``."""
    limit = len(text) if end is None else end
    if dollar_idx >= limit or text[dollar_idx] != "$":
        return None
    q_idx = _skip_line_cont(text, dollar_idx + 1, limit)
    if q_idx >= limit or text[q_idx] != "'":
        return None
    j = q_idx + 1
    while j < limit:
        c = text[j]
        if c == "\\":
            if j + 1 < limit:
                j += 2
                continue
            return limit, False
        if c == "'":
            return j + 1, True
        j += 1
    return limit, False


def _dollar_pid_end(text: str, dollar_idx: int, end: int | None = None) -> int | None:
    """If ``text[dollar_idx:]`` is the POSIX/Bash ``$$`` PID special parameter (allowing
    ``\\<newline>`` between the two ``$``), return the index immediately after the second
    ``$``, else ``None``."""
    limit = len(text) if end is None else end
    if dollar_idx >= limit or text[dollar_idx] != "$":
        return None
    nxt = _skip_line_cont(text, dollar_idx + 1, limit)
    if nxt < limit and text[nxt] == "$":
        return nxt + 1
    return None


def _dollar_paren_open(text: str, dollar_idx: int, end: int | None = None) -> int | None:
    """If ``text[dollar_idx:]`` opens ``$(...)`` or ``$((...))`` (allowing POSIX
    ``\\<newline>`` between ``$`` and ``(``), return the index of the first ``(``,
    else ``None``."""
    limit = len(text) if end is None else end
    if dollar_idx >= limit or text[dollar_idx] != "$":
        return None
    p1 = _skip_line_cont(text, dollar_idx + 1, limit)
    if p1 < limit and text[p1] == "(":
        return p1
    return None


def _consume_dollar_brace(
    text: str,
    dollar_idx: int,
    *,
    end: int | None = None,
    nested_bodies: list[tuple[int, str]] | None = None,
    in_double: bool = False,
) -> tuple[int, bool] | None:
    """If ``text[dollar_idx:]`` opens a POSIX/Bash ``${...}`` parameter expansion
    (allowing ``\\<newline>`` between ``$`` and ``{``), consume through its matching
    unescaped ``}`` and return ``(end_idx, closed)``, else ``None``. Respects single
    quotes, double quotes, ANSI-C ``$'...'``, escapes, ``$$``, nested ``${...}``,
    ``$(...)`` / ``$((...))``, and `` `...` `` (collecting command substitutions into
    ``nested_bodies`` when provided) without nesting bare ``{`` (matching GNU Bash)."""
    limit = len(text) if end is None else end
    if dollar_idx >= limit or text[dollar_idx] != "$":
        return None
    b_open = _skip_line_cont(text, dollar_idx + 1, limit)
    if b_open >= limit or text[b_open] != "{":
        return None
    in_s = False
    in_d = False
    j = b_open + 1
    while j < limit:
        c = text[j]
        if in_s:
            if c == "'":
                in_s = False
            j += 1
            continue
        if in_d:
            if c == "$":
                pid_end = _dollar_pid_end(text, j, limit)
                if pid_end is not None:
                    j = pid_end
                    continue
                db_res = _consume_dollar_brace(
                    text,
                    j,
                    end=limit,
                    nested_bodies=nested_bodies,
                    in_double=True,
                )
                if db_res is not None:
                    end_db, inner_closed = db_res
                    if not inner_closed:
                        return end_db, False
                    j = end_db
                    continue
                if _dollar_paren_open(text, j, limit) is not None:
                    end_p, inner_closed = _consume_dollar_parens(
                        text, j, nested_bodies=nested_bodies
                    )
                    if not inner_closed or end_p > limit:
                        return min(end_p, limit), False
                    j = end_p
                    continue
            if c == "`":
                end_b, inner_closed, b_body = _consume_backtick_subst(
                    text, j, in_double=True
                )
                if not inner_closed or end_b > limit:
                    return min(end_b, limit), False
                if nested_bodies is not None and b_body:
                    nested_bodies.append((text.count("\n", 0, j), b_body))
                j = end_b
                continue
            if c == "\\":
                if j + 1 < limit:
                    j += 2
                    continue
                return limit, False
            if c == '"':
                in_d = False
            j += 1
            continue
        if c == "\\":
            if j + 1 < limit:
                j += 2
                continue
            return limit, False
        if c == "'":
            in_s = True
            j += 1
            continue
        if c == '"':
            in_d = True
            j += 1
            continue
        if c == "$":
            pid_end = _dollar_pid_end(text, j, limit)
            if pid_end is not None:
                j = pid_end
                continue
            ansi_res = _consume_ansi_c_single(text, j, limit)
            if ansi_res is not None:
                end_a, inner_closed = ansi_res
                if not inner_closed:
                    return end_a, False
                j = end_a
                continue
            db_res = _consume_dollar_brace(
                text,
                j,
                end=limit,
                nested_bodies=nested_bodies,
                in_double=in_double,
            )
            if db_res is not None:
                end_db, inner_closed = db_res
                if not inner_closed:
                    return end_db, False
                j = end_db
                continue
            if _dollar_paren_open(text, j, limit) is not None:
                end_p, inner_closed = _consume_dollar_parens(
                    text, j, nested_bodies=nested_bodies
                )
                if not inner_closed or end_p > limit:
                    return min(end_p, limit), False
                j = end_p
                continue
        if c == "`":
            end_b, inner_closed, b_body = _consume_backtick_subst(
                text, j, in_double=in_double
            )
            if not inner_closed or end_b > limit:
                return min(end_b, limit), False
            if nested_bodies is not None and b_body:
                nested_bodies.append((text.count("\n", 0, j), b_body))
            j = end_b
            continue
        if c == "}":
            return j + 1, True
        j += 1
    return limit, False


def _proc_subst_open(text: str, op_idx: int, end: int | None = None) -> int | None:
    """If ``text[op_idx:]`` opens ``>(...)`` or ``<(...)`` (allowing POSIX
    ``\\<newline>`` between the operator and ``(``), return the index of ``(``,
    else ``None``."""
    limit = len(text) if end is None else end
    if op_idx >= limit or text[op_idx] not in (">", "<"):
        return None
    p1 = _skip_line_cont(text, op_idx + 1, limit)
    if p1 < limit and text[p1] == "(":
        return p1
    return None


def _consume_dollar_parens(
    text: str,
    dollar_idx: int,
    *,
    nested_bodies: list[tuple[int, str]] | None = None,
) -> tuple[int, bool]:
    """Given ``text[dollar_idx:]`` opening ``$(...)`` or ``$((...))`` (including across
    ``\\<newline>`` continuations), consume either a Bash ``$((...))`` arithmetic
    expansion (if closed by adjacent ``))`` or still open at EOF) or fall back to an
    ordinary ``$(...)`` command substitution (e.g. ``$(( cmd ); :)``). Appends collected
    command-substitution bodies to ``nested_bodies`` when provided."""
    n = len(text)
    p1 = _dollar_paren_open(text, dollar_idx)
    if p1 is None:
        return dollar_idx + 1, False
    p2 = _skip_line_cont(text, p1 + 1)
    if p2 < n and text[p2] == "(":
        arith_res = _consume_arithmetic_command(
            text, p1, nested_bodies=nested_bodies
        )
        if arith_res is not None:
            return arith_res
    end_p, closed = _consume_balanced_parens(text, p1)
    if closed and nested_bodies is not None and end_p > p1 + 1:
        nested_bodies.append((text.count("\n", 0, p1), text[p1 + 1 : end_p - 1]))
    return end_p, closed


_CMD_POSITION_KEYWORDS = frozenset(
    {"if", "elif", "while", "until", "then", "else", "do", "!", "{", "time"}
)


def _is_escaped_at(text: str, idx: int) -> bool:
    """True when ``text[idx]`` is preceded by an odd number of backslashes."""
    bs = 0
    j = idx - 1
    while j >= 0 and text[j] == "\\":
        bs += 1
        j -= 1
    return (bs % 2) == 1


def _prev_shell_word(text: str, pos: int) -> tuple[str, int] | None:
    """Walk backward from ``pos`` past unescaped spaces/tabs and ``\\<newline>``
    continuations and return ``(word, word_start)`` if immediately preceded by a shell
    word (joining any internal ``\\<newline>`` continuations inside that word, and
    returning ``None`` at start-of-input, newline, or unescaped ``;|&()``)."""
    k = pos
    while k > 0:
        if k >= 2 and text[k - 2 : k] == "\\\n" and not _is_escaped_at(text, k - 2):
            k -= 2
            continue
        if text[k - 1] in (" ", "\t") and not _is_escaped_at(text, k - 1):
            k -= 1
            continue
        break
    if k == 0 or text[k - 1] == "\n":
        return None
    if text[k - 1] in ";|&()" and not _is_escaped_at(text, k - 1):
        return None
    chars: list[str] = []
    while k > 0:
        if k >= 2 and text[k - 2 : k] == "\\\n" and not _is_escaped_at(text, k - 2):
            k -= 2
            continue
        ch = text[k - 1]
        if ch.isspace() or ch in ";|&()":
            break
        chars.append(ch)
        k -= 1
    chars.reverse()
    return "".join(chars), k


def _is_cmd_position(text: str, pos: int) -> bool:
    """True when ``text[pos:]`` sits in Bash command position (start of input, after an
    unescaped shell command separator ``; | & ( ) \\n``, or after a command-introducing
    keyword such as ``if``, ``elif``, ``while``, ``until``, ``then``, ``else``, ``do``,
    ``!``, ``{``, ``time`` — including ``time [-p] [--]`` — that is itself in command
    position)."""
    prev = _prev_shell_word(text, pos)
    if prev is None:
        return True
    word, k = prev
    if word in _CMD_POSITION_KEYWORDS:
        return _is_cmd_position(text, k)
    if word == "-p":
        prev2 = _prev_shell_word(text, k)
        if prev2 is not None and prev2[0] == "time":
            return _is_cmd_position(text, prev2[1])
    elif word == "--":
        prev2 = _prev_shell_word(text, k)
        if prev2 is not None:
            if prev2[0] == "time":
                return _is_cmd_position(text, prev2[1])
            if prev2[0] == "-p":
                prev3 = _prev_shell_word(text, prev2[1])
                if prev3 is not None and prev3[0] == "time":
                    return _is_cmd_position(text, prev3[1])
    return False


def _consume_bash_cond(
    text: str,
    start: int,
    *,
    nested_bodies: list[tuple[int, str]] | None = None,
) -> tuple[int, bool] | None:
    """If ``text[start:]`` opens a Bash ``[[ ... ]]`` conditional expression in command
    position (requiring whitespace/newline or ``(`` after ``[[``), consume through its
    matching unquoted ``]]`` word (collecting any ``$(...)``, `` `...` ``, or process
    substitutions inside it into ``nested_bodies`` when provided) and return
    ``(end_idx, closed)``, else ``None``."""
    n = len(text)
    if start >= n or text[start] != "[" or not _is_cmd_position(text, start):
        return None
    b2 = _skip_line_cont(text, start + 1)
    if b2 >= n or text[b2] != "[":
        return None
    after_open = _skip_line_cont(text, b2 + 1)
    if after_open < n and not (text[after_open].isspace() or text[after_open] == "("):
        return None
    in_single = False
    in_double = False
    at_word_start = True
    j = after_open
    while j < n:
        c = text[j]
        if in_single:
            if c == "'":
                in_single = False
            j += 1
            continue
        if in_double:
            if c == "$":
                pid_end = _dollar_pid_end(text, j)
                if pid_end is not None:
                    j = pid_end
                    continue
                db_res = _consume_dollar_brace(
                    text, j, nested_bodies=nested_bodies, in_double=True
                )
                if db_res is not None:
                    end_db, inner_closed = db_res
                    if not inner_closed:
                        return n, False
                    j = end_db
                    continue
                if _dollar_paren_open(text, j) is not None:
                    end_p, inner_closed = _consume_dollar_parens(
                        text, j, nested_bodies=nested_bodies
                    )
                    if not inner_closed:
                        return n, False
                    j = end_p
                    continue
            if c == "`":
                end_b, inner_closed, b_body = _consume_backtick_subst(
                    text, j, in_double=True
                )
                if not inner_closed:
                    return n, False
                if nested_bodies is not None and b_body:
                    nested_bodies.append((text.count("\n", 0, j), b_body))
                j = end_b
                continue
            if c == "\\" and j + 1 < n:
                j += 2
                continue
            if c == '"':
                in_double = False
            j += 1
            continue
        if c == "\\" and j + 1 < n:
            if text[j + 1] != "\n":
                at_word_start = False
            j += 2
            continue
        if c == "'":
            in_single = True
            at_word_start = False
            j += 1
            continue
        if c == '"':
            in_double = True
            at_word_start = False
            j += 1
            continue
        if c == "#" and at_word_start:
            nl = text.find("\n", j)
            if nl == -1:
                return n, False
            at_word_start = True
            j = nl + 1
            continue
        if c == "$":
            pid_end = _dollar_pid_end(text, j)
            if pid_end is not None:
                at_word_start = False
                j = pid_end
                continue
            ansi_res = _consume_ansi_c_single(text, j)
            if ansi_res is not None:
                end_a, inner_closed = ansi_res
                if not inner_closed:
                    return n, False
                at_word_start = False
                j = end_a
                continue
            db_res = _consume_dollar_brace(
                text, j, nested_bodies=nested_bodies, in_double=False
            )
            if db_res is not None:
                end_db, inner_closed = db_res
                if not inner_closed:
                    return n, False
                at_word_start = False
                j = end_db
                continue
            if _dollar_paren_open(text, j) is not None:
                end_p, inner_closed = _consume_dollar_parens(
                    text, j, nested_bodies=nested_bodies
                )
                if not inner_closed:
                    return n, False
                at_word_start = False
                j = end_p
                continue
        proc_p = _proc_subst_open(text, j)
        if proc_p is not None:
            end_p, inner_closed = _consume_balanced_parens(text, proc_p)
            if not inner_closed:
                return n, False
            if nested_bodies is not None and end_p > proc_p + 1:
                nested_bodies.append((text.count("\n", 0, proc_p), text[proc_p + 1 : end_p - 1]))
            at_word_start = False
            j = end_p
            continue
        if c == "`":
            end_b, inner_closed, b_body = _consume_backtick_subst(
                text, j, in_double=False
            )
            if not inner_closed:
                return n, False
            if nested_bodies is not None and b_body:
                nested_bodies.append((text.count("\n", 0, j), b_body))
            at_word_start = False
            j = end_b
            continue
        if at_word_start and c == "]":
            c2 = _skip_line_cont(text, j + 1)
            if c2 < n and text[c2] == "]":
                after_close = _skip_line_cont(text, c2 + 1)
                if after_close >= n or text[after_close].isspace() or text[after_close] in ";|&()><":
                    return c2 + 1, True
        at_word_start = c.isspace() or c in ";|&()"
        j += 1
    return n, False


def _consume_arithmetic_command(
    text: str,
    open_idx: int,
    *,
    nested_bodies: list[tuple[int, str]] | None = None,
) -> tuple[int, bool] | None:
    """If ``text[open_idx:]`` opens ``((`` (allowing ``\\<newline>`` between the two
    ``(``) and parses as a Bash ``((...))`` arithmetic compound command or ``$((...))``
    arithmetic expansion (closed by ``))`` with balanced inner parens), return
    ``(end_idx, True)`` (and append any ``$(...)`` bodies inside it to ``nested_bodies``
    when provided); if still open at EOF return ``(len(text), False)``; if the inner ``(``
    closes without a matching second ``)`` (e.g. nested subshell ``((cmd1); cmd2)`` or
    ``$((cmd1); cmd2)``), return ``None`` so callers fall back to subshell /
    command-substitution scanning."""
    n = len(text)
    if open_idx >= n or text[open_idx] != "(":
        return None
    p2 = _skip_line_cont(text, open_idx + 1)
    if p2 >= n or text[p2] != "(":
        return None
    inner_depth = 0
    in_single = False
    in_double = False
    at_word_start = True
    local_bodies: list[tuple[int, str]] | None = [] if nested_bodies is not None else None
    j = p2 + 1
    while j < n:
        c = text[j]
        if in_single:
            if c == "'":
                in_single = False
            j += 1
            continue
        if in_double:
            if c == "$":
                pid_end = _dollar_pid_end(text, j)
                if pid_end is not None:
                    j = pid_end
                    continue
                db_res = _consume_dollar_brace(
                    text, j, nested_bodies=local_bodies, in_double=True
                )
                if db_res is not None:
                    end_db, inner_closed = db_res
                    if not inner_closed:
                        return n, False
                    j = end_db
                    continue
                if _dollar_paren_open(text, j) is not None:
                    end_p, inner_closed = _consume_dollar_parens(
                        text, j, nested_bodies=local_bodies
                    )
                    if not inner_closed:
                        return n, False
                    j = end_p
                    continue
            if c == "`":
                end_b, inner_closed, b_body = _consume_backtick_subst(
                    text, j, in_double=True
                )
                if not inner_closed:
                    return n, False
                if local_bodies is not None and b_body:
                    local_bodies.append((text.count("\n", 0, j), b_body))
                j = end_b
                continue
            if c == "\\" and j + 1 < n:
                j += 2
                continue
            if c == '"':
                in_double = False
            j += 1
            continue
        if c == "\\" and j + 1 < n:
            if text[j + 1] != "\n":
                at_word_start = False
            j += 2
            continue
        if c == "'":
            in_single = True
            at_word_start = False
            j += 1
            continue
        if c == '"':
            in_double = True
            at_word_start = False
            j += 1
            continue
        if c == "$":
            pid_end = _dollar_pid_end(text, j)
            if pid_end is not None:
                at_word_start = False
                j = pid_end
                continue
            ansi_res = _consume_ansi_c_single(text, j)
            if ansi_res is not None:
                end_a, inner_closed = ansi_res
                if not inner_closed:
                    return n, False
                at_word_start = False
                j = end_a
                continue
            db_res = _consume_dollar_brace(
                text, j, nested_bodies=local_bodies, in_double=False
            )
            if db_res is not None:
                end_db, inner_closed = db_res
                if not inner_closed:
                    return n, False
                at_word_start = False
                j = end_db
                continue
            if _dollar_paren_open(text, j) is not None:
                end_p, inner_closed = _consume_dollar_parens(
                    text, j, nested_bodies=local_bodies
                )
                if not inner_closed:
                    return n, False
                at_word_start = False
                j = end_p
                continue
        if c == "`":
            end_b, inner_closed, b_body = _consume_backtick_subst(
                text, j, in_double=False
            )
            if not inner_closed:
                return n, False
            if local_bodies is not None and b_body:
                local_bodies.append((text.count("\n", 0, j), b_body))
            at_word_start = False
            j = end_b
            continue
        # A `#` at word start is never valid in Bash arithmetic (where `#` only appears
        # inside base-N constants like `16#ff` or parameter ops like `$#` / `${#x}`), so
        # it indicates a shell comment inside a `$(( # ))\n...); :)` subshell fallback.
        if c == "#" and at_word_start:
            return None
        if c == "(":
            inner_depth += 1
            at_word_start = True
            j += 1
            continue
        if c == ")":
            if inner_depth > 0:
                inner_depth -= 1
                at_word_start = True
                j += 1
                continue
            close2 = _skip_line_cont(text, j + 1)
            if close2 < n and text[close2] == ")":
                if nested_bodies is not None and local_bodies:
                    nested_bodies.extend(local_bodies)
                return close2 + 1, True
            return None
        at_word_start = c.isspace() or c in ";|&"
        j += 1
    return n, False


def _read_heredoc_delimiter(
    text: str, pos: int
) -> tuple[tuple[str, bool, bool] | None, int]:
    """Given ``text[pos:pos+2] == '<<'`` (and not ``'<<<'``), parse its delimiter word
    and return ``((delimiter, strip_tabs, is_quoted) | None, next_idx)`` (stripping
    POSIX ``\\<newline>`` line continuations before operator recognition and inside
    the delimiter without marking it quoted)."""
    n = len(text)
    j = pos + 2
    while j + 1 < n and text[j] == "\\" and text[j + 1] == "\n":
        j += 2
    if j < n and text[j] == "<":
        return None, j + 1
    strip_tabs = j < n and text[j] == "-"
    if strip_tabs:
        j += 1
    while j < n:
        if text[j] in (" ", "\t"):
            j += 1
        elif text[j] == "\\" and j + 1 < n and text[j + 1] == "\n":
            j += 2
        else:
            break
    word_chars: list[str] = []
    saw_delim = False
    is_quoted = False
    d_single = False
    d_double = False
    while j < n:
        c = text[j]
        if d_single:
            if c == "'":
                d_single = False
            else:
                word_chars.append(c)
            j += 1
            continue
        if d_double:
            if c == "\\" and j + 1 < n and text[j + 1] == "\n":
                j += 2
                continue
            if c == "\\" and j + 1 < n and text[j + 1] in ('"', "\\", "$", "`"):
                word_chars.append(text[j + 1])
                j += 2
                continue
            if c == '"':
                d_double = False
            else:
                word_chars.append(c)
            j += 1
            continue
        if c == "\\" and j + 1 < n and text[j + 1] == "\n":
            j += 2
            continue
        if c.isspace() or c in (";", "|", "&", "<", ">", "(", ")"):
            break
        saw_delim = True
        if c == "\\" and j + 1 < n:
            is_quoted = True
            word_chars.append(text[j + 1])
            j += 2
            continue
        if c == "'":
            is_quoted = True
            d_single = True
            j += 1
            continue
        if c == '"':
            is_quoted = True
            d_double = True
            j += 1
            continue
        if c == "$":
            ansi_res = _consume_ansi_c_single(text, j)
            if ansi_res is not None:
                end_a, closed_a = ansi_res
                is_quoted = True
                q_start = _skip_line_cont(text, j + 1) + 1
                inner = text[q_start : end_a - 1] if closed_a else text[q_start:end_a]
                word_chars.append(_decode_ansi_c_escapes(inner))
                j = end_a
                continue
            dq_idx = _skip_line_cont(text, j + 1)
            if dq_idx < n and text[dq_idx] == '"':
                is_quoted = True
                d_double = True
                j = dq_idx + 1
                continue
        word_chars.append(c)
        j += 1
    if saw_delim:
        return ("".join(word_chars), strip_tabs, is_quoted), j
    return None, j


def _extract_heredoc_delimiters(command: str) -> list[tuple[str, bool, bool]]:
    """Return ``(delimiter, strip_tabs, is_quoted)`` tuples for unquoted ``<<`` / ``<<-``
    here-doc openers on ``command`` (ignoring ``<<<`` here-strings, quoted strings,
    substitutions including ``"$(...)"``, and shell comments while tracking true unquoted
    word boundaries)."""
    delims: list[tuple[str, bool, bool]] = []
    in_single = False
    in_double = False
    at_word_start = True
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "$":
                pid_end = _dollar_pid_end(command, i)
                if pid_end is not None:
                    i = pid_end
                    continue
                db_res = _consume_dollar_brace(command, i, in_double=True)
                if db_res is not None:
                    i = db_res[0]
                    continue
                if _dollar_paren_open(command, i) is not None:
                    i, _ = _consume_dollar_parens(command, i)
                    continue
            if ch == "`":
                i, _, _ = _consume_backtick_subst(command, i, in_double=True)
                continue
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if command[i + 1] != "\n":
                at_word_start = False
            i += 2
            continue
        if ch == "'":
            in_single = True
            at_word_start = False
            i += 1
            continue
        if ch == '"':
            in_double = True
            at_word_start = False
            i += 1
            continue
        if ch == "$":
            pid_end = _dollar_pid_end(command, i)
            if pid_end is not None:
                i = pid_end
                at_word_start = False
                continue
            ansi_res = _consume_ansi_c_single(command, i)
            if ansi_res is not None:
                i = ansi_res[0]
                at_word_start = False
                continue
            db_res = _consume_dollar_brace(command, i, in_double=False)
            if db_res is not None:
                i = db_res[0]
                at_word_start = False
                continue
            if _dollar_paren_open(command, i) is not None:
                end_p, _ = _consume_dollar_parens(command, i)
                at_word_start = False
                i = end_p
                continue
        if ch == "`":
            i, _, _ = _consume_backtick_subst(command, i, in_double=False)
            at_word_start = False
            continue
        if ch == "#" and at_word_start:
            nl = command.find("\n", i)
            if nl == -1:
                break
            at_word_start = True
            i = nl + 1
            continue
        # Skip balanced `>(...)`, `<(...)` process substitutions: heredocs opened inside
        # a substitution are local.
        proc_p = _proc_subst_open(command, i)
        if proc_p is not None:
            end_p, _ = _consume_balanced_parens(command, proc_p)
            at_word_start = False
            i = end_p
            continue
        # Skip Bash array assignment literals `args=(...)` / `args+=(...)` so tokens
        # inside them never spuriously queue a top-level heredoc.
        if ch == "(" and _is_array_assign_open(command, i):
            end_p, _ = _consume_balanced_parens(command, i)
            at_word_start = False
            i = end_p
            continue
        # Skip Bash `[[ ... ]]` conditional expressions so `<` / `<<` inside them never
        # spuriously queue a heredoc.
        if at_word_start and ch == "[":
            cond_res = _consume_bash_cond(command, i)
            if cond_res is not None:
                i = cond_res[0]
                at_word_start = True
                continue
        # Skip standalone Bash `((...))` arithmetic commands (`(( mask = 1 << 3 ))`,
        # `for (( i = 1 << 2; ... ))`) so `<<` inside them is never treated as a heredoc.
        if at_word_start and ch == "(":
            arith_res = _consume_arithmetic_command(command, i)
            if arith_res is not None:
                i = arith_res[0]
                at_word_start = True
                continue
        if ch.isspace() or ch in ";|&()":
            at_word_start = True
            i += 1
            continue
        if ch == "<" and i + 1 < n and command[i + 1] == "<":
            parsed, next_i = _read_heredoc_delimiter(command, i)
            if parsed is not None:
                delims.append(parsed)
                at_word_start = False
            else:
                at_word_start = True
            i = next_i
            continue
        at_word_start = False
        i += 1
    return delims


_ARRAY_ASSIGN_PREFIX_RE = re.compile(
    r"(?:^|[\s;|&(])[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]\n]*\])?\+?=$"
)


def _is_array_assign_open(text: str, paren_idx: int) -> bool:
    """True when ``text[paren_idx] == '('`` opens a Bash array assignment like
    ``args=(...)`` or ``args+=(...)`` (not a subshell ``(cmd)``), allowing POSIX
    ``\\<newline>`` continuations before ``(``."""
    j = paren_idx
    while j >= 2 and text[j - 2 : j] == "\\\n":
        j -= 2
    return j > 0 and text[j - 1] == "=" and bool(
        _ARRAY_ASSIGN_PREFIX_RE.search(text[:j])
    )


def _collect_substs_in_span(
    text: str, start: int, end: int, nested_bodies: list[tuple[int, str]]
) -> None:
    """Collect any ``$(...)``, `` `...` ``, or process substitutions ``>(...)``/``<(...)``
    inside an opaque span such as a Bash array assignment ``args=( $(phase-loop ...) )``
    while ignoring ``#`` comments, single quotes, and ANSI-C ``$'...'`` literals."""
    in_single = False
    in_double = False
    at_word_start = True
    j = start
    while j < end:
        c = text[j]
        if in_single:
            if c == "'":
                in_single = False
            j += 1
            continue
        if in_double:
            if c == "$":
                pid_end = _dollar_pid_end(text, j, end)
                if pid_end is not None:
                    j = min(pid_end, end)
                    continue
                db_res = _consume_dollar_brace(
                    text, j, end=end, nested_bodies=nested_bodies, in_double=True
                )
                if db_res is not None:
                    j = min(db_res[0], end)
                    continue
                if _dollar_paren_open(text, j, end) is not None:
                    end_p, _ = _consume_dollar_parens(text, j, nested_bodies=nested_bodies)
                    j = min(end_p, end)
                    continue
            if c == "`":
                end_b, closed_b, b_body = _consume_backtick_subst(text, j, in_double=True)
                if closed_b and b_body:
                    nested_bodies.append((text.count("\n", 0, j), b_body))
                j = min(end_b, end)
                continue
            if c == "\\" and j + 1 < end:
                j += 2
                continue
            if c == '"':
                in_double = False
            j += 1
            continue
        if c == "\\" and j + 1 < end:
            if text[j + 1] != "\n":
                at_word_start = False
            j += 2
            continue
        if c == "'":
            in_single = True
            at_word_start = False
            j += 1
            continue
        if c == '"':
            in_double = True
            at_word_start = False
            j += 1
            continue
        if c == "#" and at_word_start:
            nl = text.find("\n", j, end)
            if nl == -1:
                break
            at_word_start = True
            j = nl + 1
            continue
        if c == "$":
            pid_end = _dollar_pid_end(text, j, end)
            if pid_end is not None:
                at_word_start = False
                j = min(pid_end, end)
                continue
            ansi_res = _consume_ansi_c_single(text, j, end)
            if ansi_res is not None:
                at_word_start = False
                j = min(ansi_res[0], end)
                continue
            db_res = _consume_dollar_brace(
                text, j, end=end, nested_bodies=nested_bodies, in_double=False
            )
            if db_res is not None:
                at_word_start = False
                j = min(db_res[0], end)
                continue
            if _dollar_paren_open(text, j, end) is not None:
                end_p, _ = _consume_dollar_parens(text, j, nested_bodies=nested_bodies)
                at_word_start = False
                j = min(end_p, end)
                continue
        proc_p = _proc_subst_open(text, j, end)
        if proc_p is not None:
            end_p, closed = _consume_balanced_parens(text, proc_p)
            if closed and end_p <= end and end_p > proc_p + 1:
                nested_bodies.append((text.count("\n", 0, proc_p), text[proc_p + 1 : end_p - 1]))
            at_word_start = False
            j = min(end_p, end)
            continue
        if c == "`":
            end_b, closed_b, b_body = _consume_backtick_subst(text, j, in_double=False)
            if closed_b and b_body:
                nested_bodies.append((text.count("\n", 0, j), b_body))
            at_word_start = False
            j = min(end_b, end)
            continue
        at_word_start = c.isspace() or c in ";|&()"
        j += 1


def _consume_balanced_parens(text: str, open_idx: int) -> tuple[int, bool]:
    """Given ``text[open_idx] == '('``, return ``(end_idx, closed)`` immediately after its
    matching unquoted ``')'``, ignoring parentheses inside quotes, ``#`` comments,
    here-document bodies, and POSIX/Bash ``case ... in ... ) ... ;; esac`` pattern lists.
    Nested substitutions recurse with their own local heredoc queues."""
    depth = 1
    in_single = False
    in_double = False
    at_word_start = True
    pending_heredocs: list[tuple[str, bool, bool]] = []
    # Stack of active `case` statements: `[paren_depth, state, pattern_started]` where
    # state is `"word"` -> `"expect_in"` -> `"pattern"` <-> `"body"`.
    case_stack: list[list[object]] = []
    word_active = False
    word_is_plain = True
    word_was_cmd_pos = False
    word_buf: list[str] = []
    j = open_idx + 1
    n = len(text)

    def _start_word(pos: int, *, plain: bool) -> None:
        nonlocal word_active, word_is_plain, word_was_cmd_pos
        if not word_active:
            word_active = True
            word_is_plain = plain
            word_was_cmd_pos = _is_cmd_position(text, pos)
            word_buf.clear()
        elif not plain:
            word_is_plain = False

    def _finish_word() -> None:
        nonlocal word_active, word_is_plain
        if not word_active:
            return
        plain_word = "".join(word_buf) if word_is_plain else None
        word_active = False
        word_buf.clear()
        if case_stack and case_stack[-1][0] == depth:
            st = case_stack[-1][1]
            if st == "word":
                case_stack[-1][1] = "expect_in"
                return
            if st == "expect_in":
                if plain_word == "in":
                    case_stack[-1][1] = "pattern"
                    case_stack[-1][2] = False
                return
            if st == "pattern":
                if plain_word == "esac" and not case_stack[-1][2]:
                    case_stack.pop()
                else:
                    case_stack[-1][2] = True
                return
            if st == "body":
                if plain_word == "esac" and word_was_cmd_pos:
                    case_stack.pop()
                    return
                if plain_word == "case" and word_was_cmd_pos:
                    case_stack.append([depth, "word", False])
                return
        if plain_word == "case" and word_was_cmd_pos:
            case_stack.append([depth, "word", False])

    while j < n and depth > 0:
        c = text[j]
        if in_single:
            if c == "'":
                in_single = False
            j += 1
            continue
        if in_double:
            if c == "$":
                pid_end = _dollar_pid_end(text, j)
                if pid_end is not None:
                    j = pid_end
                    continue
                db_res = _consume_dollar_brace(text, j, in_double=True)
                if db_res is not None:
                    end_db, inner_closed = db_res
                    if not inner_closed:
                        return end_db, False
                    j = end_db
                    continue
                if _dollar_paren_open(text, j) is not None:
                    end_p, inner_closed = _consume_dollar_parens(text, j)
                    if not inner_closed:
                        return end_p, False
                    j = end_p
                    continue
            if c == "`":
                end_b, inner_closed, _ = _consume_backtick_subst(text, j, in_double=True)
                if not inner_closed:
                    return end_b, False
                j = end_b
                continue
            if c == "\\" and j + 1 < n:
                j += 2
                continue
            if c == '"':
                in_double = False
            j += 1
            continue
        if c == "\n":
            _finish_word()
            j += 1
            at_word_start = True
            heredoc_buf: list[str] = []
            while pending_heredocs and j < n:
                nl = text.find("\n", j)
                line_end = n if nl == -1 else nl
                body_line = text[j:line_end]
                _advance_heredoc_line(pending_heredocs, body_line, heredoc_buf)
                j = n if nl == -1 else nl + 1
            if pending_heredocs:
                return n, False
            continue
        if c == "\\" and j + 1 < n:
            if text[j + 1] != "\n":
                _start_word(j, plain=False)
                at_word_start = False
            j += 2
            continue
        if c == "'":
            _start_word(j, plain=False)
            in_single = True
            at_word_start = False
            j += 1
            continue
        if c == '"':
            _start_word(j, plain=False)
            in_double = True
            at_word_start = False
            j += 1
            continue
        if c == "`":
            _start_word(j, plain=False)
            end_b, inner_closed, _ = _consume_backtick_subst(text, j, in_double=False)
            if not inner_closed:
                return end_b, False
            at_word_start = False
            j = end_b
            continue
        if c == "#" and at_word_start:
            _finish_word()
            nl = text.find("\n", j)
            if nl == -1:
                return n, False
            j = nl  # let the `\n` branch handle any queued heredocs on this line
            continue
        # Handle `$$`, ANSI-C quoting `$'...'`, parameter expansions `${...}`, and
        # nested unquoted substitutions `$(...)` / `$((...))`.
        if c == "$":
            pid_end = _dollar_pid_end(text, j)
            if pid_end is not None:
                _start_word(j, plain=False)
                at_word_start = False
                j = pid_end
                continue
            ansi_res = _consume_ansi_c_single(text, j)
            if ansi_res is not None:
                _start_word(j, plain=False)
                end_a, inner_closed = ansi_res
                if not inner_closed:
                    return end_a, False
                at_word_start = False
                j = end_a
                continue
            db_res = _consume_dollar_brace(text, j, in_double=False)
            if db_res is not None:
                _start_word(j, plain=False)
                end_db, inner_closed = db_res
                if not inner_closed:
                    return end_db, False
                at_word_start = False
                j = end_db
                continue
            if _dollar_paren_open(text, j) is not None:
                _start_word(j, plain=False)
                end_p, inner_closed = _consume_dollar_parens(text, j)
                if not inner_closed:
                    return end_p, False
                at_word_start = False
                j = end_p
                continue
        proc_p = _proc_subst_open(text, j)
        if proc_p is not None:
            _start_word(j, plain=False)
            end_p, inner_closed = _consume_balanced_parens(text, proc_p)
            if not inner_closed:
                return end_p, False
            at_word_start = False
            j = end_p
            continue
        if at_word_start and c == "[":
            cond_res = _consume_bash_cond(text, j)
            if cond_res is not None:
                _finish_word()
                end_c, closed_c = cond_res
                if not closed_c:
                    return end_c, False
                j = end_c
                at_word_start = True
                continue
        if at_word_start and c == "(":
            arith_res = _consume_arithmetic_command(text, j)
            if arith_res is not None:
                _finish_word()
                end_a, closed_a = arith_res
                if not closed_a:
                    return end_a, False
                j = end_a
                at_word_start = True
                continue
        if c == "<" and j + 1 < n and text[j + 1] == "<":
            _finish_word()
            parsed, next_j = _read_heredoc_delimiter(text, j)
            if parsed is not None:
                pending_heredocs.append(parsed)
                at_word_start = False
            else:
                at_word_start = True
            j = next_j
            continue
        if c == ";" and case_stack and case_stack[-1][0] == depth and case_stack[-1][1] == "body":
            _finish_word()
            nxt = _skip_line_cont(text, j + 1)
            if nxt < n and text[nxt] in (";", "&"):
                if text[nxt] == ";":
                    nxt2 = _skip_line_cont(text, nxt + 1)
                    j = nxt2 + 1 if (nxt2 < n and text[nxt2] == "&") else nxt + 1
                else:
                    j = nxt + 1
                case_stack[-1][1] = "pattern"
                case_stack[-1][2] = False
                at_word_start = True
                continue
        if c == "(":
            _finish_word()
            if (
                case_stack
                and case_stack[-1][0] == depth
                and case_stack[-1][1] == "pattern"
                and not case_stack[-1][2]
            ):
                case_stack[-1][2] = True
                at_word_start = True
                j += 1
                continue
            depth += 1
            at_word_start = True
        elif c == ")":
            _finish_word()
            if case_stack and case_stack[-1][0] == depth and case_stack[-1][1] == "pattern":
                case_stack[-1][1] = "body"
                at_word_start = True
                j += 1
                continue
            depth -= 1
            at_word_start = True
        elif c.isspace() or c in ";|&":
            _finish_word()
            if c == "|" and case_stack and case_stack[-1][0] == depth and case_stack[-1][1] == "pattern":
                case_stack[-1][2] = True
            at_word_start = True
        else:
            _start_word(j, plain=True)
            if word_is_plain:
                word_buf.append(c)
            at_word_start = False
        j += 1
    return j, depth == 0


def _tokenize_shell_segment_raw(
    segment: str, *, allow_angle_placeholders: bool
) -> list[_ShellToken] | None:
    """POSIX-like shell tokenizer that splits unquoted redirection operators (including
    adjacent ``--json>/dev/null``, ``<in>out``, ``<in>/dev/null``, ``<2>out``, quoted
    targets ``>"out.json"``, and space-separated fd targets ``2>& 1``) into
    ``_ShellToken(..., is_redir_op=True)`` while preserving quoted literals like
    ``">draft"`` and ``"ci|dev"``. Returns ``None`` on unterminated quotes."""
    tokens: list[_ShellToken] = []
    cur: list[tuple[str, bool]] = []
    in_token = False
    in_single = False
    in_double = False
    i = 0
    n = len(segment)

    def _flush_cur() -> None:
        nonlocal cur, in_token
        if in_token:
            tokens.append(_finalize_word(cur))
            cur = []
            in_token = False

    def _pop_fd_prefix() -> str:
        nonlocal cur, in_token
        # A numeric token immediately following a redirection operator (e.g. `2` in
        # `<2>out`) is that redirection's filename operand, NOT an fd prefix for `>`.
        if (
            in_token
            and cur
            and not (tokens and tokens[-1].is_redir_op)
            and all((not q) and ch.isdigit() for ch, q in cur)
        ):
            fd = "".join(ch for ch, _ in cur)
            cur = []
            in_token = False
            return fd
        _flush_cur()
        return ""

    while i < n:
        ch = segment[i]
        if in_single:
            if ch == "'":
                in_single = False
            else:
                cur.append((ch, True))
            i += 1
            continue
        if in_double:
            if ch == "$":
                pid_end = _dollar_pid_end(segment, i)
                if pid_end is not None:
                    for p_ch in segment[i:pid_end]:
                        cur.append((p_ch, True))
                    i = pid_end
                    continue
                db_res = _consume_dollar_brace(segment, i, in_double=True)
                if db_res is not None:
                    end_db, _ = db_res
                    for p_ch in segment[i:end_db]:
                        cur.append((p_ch, True))
                    i = end_db
                    continue
                if _dollar_paren_open(segment, i) is not None:
                    end_p, _ = _consume_dollar_parens(segment, i)
                    for p_ch in segment[i:end_p]:
                        cur.append((p_ch, True))
                    i = end_p
                    continue
            if ch == "`":
                end_b, _, _ = _consume_backtick_subst(segment, i, in_double=True)
                for p_ch in segment[i:end_b]:
                    cur.append((p_ch, True))
                i = end_b
                continue
            if ch == "\\" and i + 1 < n and segment[i + 1] == "\n":
                i += 2
                continue
            if ch == "\\" and i + 1 < n and segment[i + 1] in ('"', "\\", "$", "`"):
                cur.append((segment[i + 1], True))
                i += 2
                continue
            if ch == '"':
                in_double = False
            else:
                cur.append((ch, True))
            i += 1
            continue

        if ch.isspace():
            _flush_cur()
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if segment[i + 1] == "\n":
                i += 2
                continue
            cur.append((segment[i + 1], True))
            in_token = True
            i += 2
            continue
        if ch == "'":
            in_single = True
            in_token = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            in_token = True
            i += 1
            continue
        if ch == "`":
            end_b, _, _ = _consume_backtick_subst(segment, i, in_double=False)
            for p_ch in segment[i:end_b]:
                cur.append((p_ch, False))
            in_token = True
            i = end_b
            continue

        # `$$`, ANSI-C quoting `$'...'`, locale quoting `$"..."`, parameter expansions
        # `${...}`, and unquoted process/command/arithmetic substitutions `>(...)`,
        # `<(...)`, `$(...)`, `$((...))` stay as ordinary word tokens.
        if ch == "$":
            pid_end = _dollar_pid_end(segment, i)
            if pid_end is not None:
                for p_ch in segment[i:pid_end]:
                    cur.append((p_ch, False))
                in_token = True
                i = pid_end
                continue
            ansi_res = _consume_ansi_c_single(segment, i)
            if ansi_res is not None:
                end_a, closed_a = ansi_res
                if not closed_a:
                    return None
                q_start = _skip_line_cont(segment, i + 1) + 1
                for dec_ch in _decode_ansi_c_escapes(segment[q_start : end_a - 1]):
                    cur.append((dec_ch, True))
                in_token = True
                i = end_a
                continue
            dq_idx = _skip_line_cont(segment, i + 1)
            if dq_idx < n and segment[dq_idx] == '"':
                in_double = True
                in_token = True
                i = dq_idx + 1
                continue
            db_res = _consume_dollar_brace(segment, i, in_double=False)
            if db_res is not None:
                end_db, _ = db_res
                for p_ch in segment[i:end_db]:
                    cur.append((p_ch, False))
                in_token = True
                i = end_db
                continue
            if _dollar_paren_open(segment, i) is not None:
                end_p, _ = _consume_dollar_parens(segment, i)
                for p_ch in segment[i:end_p]:
                    cur.append((p_ch, False))
                in_token = True
                i = end_p
                continue
        proc_p = _proc_subst_open(segment, i)
        if proc_p is not None:
            end_p, _ = _consume_balanced_parens(segment, proc_p)
            for p_ch in segment[i:end_p]:
                cur.append((p_ch, False))
            in_token = True
            i = end_p
            continue
        # Keep Bash `[[ ... ]]` conditional expressions as one opaque token so `<` / `>`
        # comparison operators inside them never look like redirections.
        if not in_token and ch == "[":
            cond_res = _consume_bash_cond(segment, i)
            if cond_res is not None:
                end_c = cond_res[0]
                for p_ch in segment[i:end_c]:
                    cur.append((p_ch, False))
                in_token = True
                i = end_c
                continue
        # Keep Bash array assignment literals `args=(...)` / `args+=(...)` as one opaque
        # assignment token so inner elements (including `phase-loop` after spaces/newlines)
        # are never tokenized as standalone commands.
        if ch == "(" and _is_array_assign_open(segment, i):
            end_p, _ = _consume_balanced_parens(segment, i)
            for p_ch in segment[i:end_p]:
                cur.append((p_ch, False))
            in_token = True
            i = end_p
            continue

        # Unquoted `&>` / `&>>` redirection operator.
        if ch == "&" and i + 1 < n and segment[i + 1] == ">":
            _flush_cur()
            if i + 2 < n and segment[i + 2] == ">":
                tokens.append(_ShellToken("&>>", False, "&>>", is_redir_op=True))
                i += 3
            else:
                tokens.append(_ShellToken("&>", False, "&>", is_redir_op=True))
                i += 2
            continue

        # Unquoted `>` / `>>` / `>&` / `>|` redirection operator (with optional fd prefix).
        if ch == ">":
            fd = _pop_fd_prefix()
            if i + 1 < n and segment[i + 1] in (">", "&", "|"):
                op = fd + ch + segment[i + 1]
                i += 2
            else:
                op = fd + ch
                i += 1
            tokens.append(_ShellToken(op, False, op, is_redir_op=True))
            continue

        # Unquoted `<placeholder>` doc syntax is only consumed when explicitly requested
        # by the doc-placeholder pass; strict Bash mode treats `<` and `>` purely as
        # POSIX redirection operators. Slash-suffixed `<path-to>/<name>` templates are
        # permitted only immediately after a value-taking option valid for the active
        # command (e.g. `install --source`, never boolean `--json` or `--`).
        if allow_angle_placeholders and ch == "<":
            prev_is_value_opt = (
                not in_token
                and bool(tokens)
                and not tokens[-1].is_redir_op
                and not (len(tokens) >= 2 and tokens[-2].is_redir_op)
                and tokens[-1].word in _active_value_taking_options(tokens)
            )
            if _is_doc_angle_placeholder(segment, i, allow_path_suffix=prev_is_value_opt):
                close_gt = segment.index(">", i + 1)
                for p_ch in segment[i : close_gt + 1]:
                    cur.append((p_ch, False))
                in_token = True
                i = close_gt + 1
                continue

        # Unquoted `<` / `<<` / `<<-` / `<<<` / `<&` / `<>` redirection operator.
        if ch == "<":
            fd = _pop_fd_prefix()
            if i + 2 < n and segment[i : i + 3] in ("<<<", "<<-"):
                op = fd + segment[i : i + 3]
                i += 3
            elif i + 1 < n and segment[i + 1] in ("<", "&", ">"):
                op = fd + ch + segment[i + 1]
                i += 2
            else:
                op = fd + ch
                i += 1
            tokens.append(_ShellToken(op, False, op, is_redir_op=True))
            continue

        cur.append((ch, False))
        in_token = True
        i += 1

    if in_single or in_double:
        return None
    _flush_cur()
    return tokens


def _tokenize_shell_segment(segment: str) -> list[_ShellToken] | None:
    """Tokenize a shell segment using pure strict Bash redirection rules first, and
    promote ``<placeholder>`` syntax only when:
    1. strict Bash leaves a syntax-invalid dangling redirection (e.g. ``<artifact>``,
       ``claude=<dir>``, ``<output-path>``), OR
    2. strict Bash fails CLI parsing while angle-placeholder tokenization parses cleanly
       (e.g. ``--source <path-to>/phase-loop-skills --copy``), OR
    3. strict Bash redirected output into a global-only CLI option (e.g.
       ``advisor-board --json <artifact> --closeout-mode manual``) AND hoisting that
       global option before the subcommand parses cleanly in placeholder mode."""
    strict = _tokenize_shell_segment_raw(segment, allow_angle_placeholders=False)
    if strict is None or "<" not in segment:
        return strict
    if _has_dangling_redirection(strict):
        return _tokenize_shell_segment_raw(segment, allow_angle_placeholders=True)
    strict_argv = _extract_argv_from_tokens(strict)
    if strict_argv is None:
        return strict
    placeholder = _tokenize_shell_segment_raw(segment, allow_angle_placeholders=True)
    if placeholder is None:
        return strict
    placeholder_argv = _extract_argv_from_tokens(placeholder)
    if placeholder_argv is None or placeholder_argv == strict_argv:
        return strict

    parser, global_opts, sub_opts, global_arity = _cached_parser_and_tables()
    if (
        _parse_phase_loop_argv(parser, strict_argv) is not None
        and _parse_phase_loop_argv(parser, placeholder_argv) is None
    ):
        return placeholder

    subcmd = _subcommand_of_argv(strict_argv, sub_opts, global_arity)
    if subcmd is None:
        return strict
    global_only = global_opts - sub_opts[subcmd]
    swallowed_global_opt = any(
        tok.is_redir_op
        and tok.word.endswith(">")
        and idx + 1 < len(strict)
        and strict[idx + 1].word.split("=", 1)[0] in global_only
        for idx, tok in enumerate(strict)
    )
    if swallowed_global_opt and _parses_when_global_opts_hoisted(
        parser, placeholder_argv, global_opts, sub_opts, global_arity
    ):
        return placeholder
    return strict


def _split_shell_segments(
    command: str,
) -> tuple[list[list[_ShellToken]], list[tuple[int, str]]]:
    """Split a shell command line on unquoted pipeline/chain operators (``|``, ``||``,
    ``&&``, ``;``, background ``&``, subshell ``(`` / ``)``) without splitting inside
    quotes, ``2>&1``/``&>``/``>|`` redirections, or ``>(...)``/``<(...)``/``$(...)``
    substitutions, returning ``(segments, [(line_offset, body), ...])``."""
    raw_segments: list[str] = []
    nested_bodies: list[tuple[int, str]] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    at_word_start = True
    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        if in_single:
            buf.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "$":
                pid_end = _dollar_pid_end(command, i)
                if pid_end is not None:
                    buf.append(command[i:pid_end])
                    i = pid_end
                    continue
                db_res = _consume_dollar_brace(
                    command, i, nested_bodies=nested_bodies, in_double=True
                )
                if db_res is not None:
                    end_db = db_res[0]
                    buf.append(command[i:end_db])
                    i = end_db
                    continue
                if _dollar_paren_open(command, i) is not None:
                    end_p, _ = _consume_dollar_parens(command, i, nested_bodies=nested_bodies)
                    buf.append(command[i:end_p])
                    i = end_p
                    continue
            if ch == "`":
                end_b, closed_b, b_body = _consume_backtick_subst(
                    command, i, in_double=True
                )
                buf.append(command[i:end_b])
                if closed_b and b_body:
                    nested_bodies.append((command.count("\n", 0, i), b_body))
                i = end_b
                continue
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(command[i + 1])
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        # Unquoted context.
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(command[i + 1])
            if command[i + 1] != "\n":
                at_word_start = False
            i += 2
            continue
        if ch == "'":
            in_single = True
            at_word_start = False
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            at_word_start = False
            buf.append(ch)
            i += 1
            continue
        if ch == "`":
            end_b, closed_b, b_body = _consume_backtick_subst(
                command, i, in_double=False
            )
            buf.append(command[i:end_b])
            if closed_b and b_body:
                nested_bodies.append((command.count("\n", 0, i), b_body))
            at_word_start = False
            i = end_b
            continue
        if ch == "#" and at_word_start:
            nl = command.find("\n", i)
            if nl == -1:
                break
            at_word_start = True
            i = nl + 1
            continue

        # Keep `$$`, ANSI-C `$'...'`, parameter expansions `${...}`, and Bash process/
        # command/arithmetic substitutions `>(...)`, `<(...)`, `$(...)`, `$((...))`
        # intact inside the outer command so arguments following them are never
        # truncated, while ALSO queuing command/process-substitution inner bodies
        # (including inside `${...}`, `$(( cmd ); :)` fallback, and `$(...)` nested
        # inside arithmetic) for command assembly.
        if ch == "$":
            pid_end = _dollar_pid_end(command, i)
            if pid_end is not None:
                buf.append(command[i:pid_end])
                at_word_start = False
                i = pid_end
                continue
            ansi_res = _consume_ansi_c_single(command, i)
            if ansi_res is not None:
                end_a = ansi_res[0]
                buf.append(command[i:end_a])
                at_word_start = False
                i = end_a
                continue
            db_res = _consume_dollar_brace(
                command, i, nested_bodies=nested_bodies, in_double=False
            )
            if db_res is not None:
                end_db = db_res[0]
                buf.append(command[i:end_db])
                at_word_start = False
                i = end_db
                continue
            if _dollar_paren_open(command, i) is not None:
                end_p, _ = _consume_dollar_parens(command, i, nested_bodies=nested_bodies)
                buf.append(command[i:end_p])
                at_word_start = False
                i = end_p
                continue
        proc_p = _proc_subst_open(command, i)
        if proc_p is not None:
            end_p, closed = _consume_balanced_parens(command, proc_p)
            buf.append(command[i:end_p])
            if closed and end_p > proc_p + 1:
                nested_bodies.append((command.count("\n", 0, proc_p), command[proc_p + 1 : end_p - 1]))
            at_word_start = False
            i = end_p
            continue

        # Keep `&` / `|` attached when part of redirections (`2>&1`, `>& 1`, `<&0`, `>|`, `&>`, `&>>`).
        if ch in (">", "<") and i + 1 < n and command[i + 1] in ("&", "|"):
            buf.append(ch)
            buf.append(command[i + 1])
            at_word_start = True
            i += 2
            continue
        if ch == "&" and i + 1 < n and command[i + 1] == ">":
            buf.append("&")
            buf.append(">")
            at_word_start = True
            i += 2
            continue

        # Keep Bash `[[ ... ]]` conditional expressions intact so `||` / `&&` / `(` / `)`
        # inside them never split into bogus shell commands (while still collecting any
        # `$(...)` / `` `...` `` / process substitutions inside them).
        if at_word_start and ch == "[":
            cond_res = _consume_bash_cond(command, i, nested_bodies=nested_bodies)
            if cond_res is not None:
                end_c = cond_res[0]
                buf.append(command[i:end_c])
                at_word_start = True
                i = end_c
                continue

        # Keep Bash `((...))` arithmetic commands intact so `<<` / `;` inside them do
        # not split or look like redirections (while still collecting any `$(...)` inside
        # them), and falling back on nested subshells like `((echo a); phase-loop ...)`.
        if at_word_start and ch == "(":
            arith_res = _consume_arithmetic_command(command, i, nested_bodies=nested_bodies)
            if arith_res is not None:
                end_a = arith_res[0]
                buf.append(command[i:end_a])
                at_word_start = True
                i = end_a
                continue

        # Preserve doc brace-choice synopses like `{manual|supervised}` as a single token
        # rather than splitting on `|` (Bash `{ cmd; }` group commands require whitespace
        # after `{`, so `{word|word}` is never a valid shell pipeline).
        if ch == "{":
            m_brace = _BRACE_CHOICE_RE.match(command, i)
            if m_brace is not None:
                buf.append(m_brace.group(0))
                at_word_start = False
                i = m_brace.end()
                continue

        # Keep Bash array assignments `args=(...)` / `args+=(...)` intact as a single
        # assignment word (never splitting on `(` / `)` as a subshell), while still
        # scanning any `$(...)` / `` `...` `` command substitutions inside the array.
        if ch == "(" and _is_array_assign_open(command, i):
            end_p, _ = _consume_balanced_parens(command, i)
            buf.append(command[i:end_p])
            _collect_substs_in_span(command, i + 1, max(i + 1, end_p - 1), nested_bodies)
            at_word_start = False
            i = end_p
            continue

        if ch in ";()":
            raw_segments.append("".join(buf))
            buf = []
            at_word_start = True
            i += 1
            continue
        if ch == "|":
            raw_segments.append("".join(buf))
            buf = []
            at_word_start = True
            i += 2 if (i + 1 < n and command[i + 1] == "|") else 1
            continue
        if ch == "&":
            raw_segments.append("".join(buf))
            buf = []
            at_word_start = True
            i += 2 if (i + 1 < n and command[i + 1] == "&") else 1
            continue

        buf.append(ch)
        at_word_start = ch.isspace()
        i += 1

    if buf:
        raw_segments.append("".join(buf))

    segments: list[list[_ShellToken]] = []
    for seg in raw_segments:
        stripped = seg.strip()
        if not stripped:
            continue
        toks = _tokenize_shell_segment(stripped)
        if toks:
            segments.append(toks)
    return segments, nested_bodies


def _strip_shell_redirections(tokens: list[_ShellToken]) -> list[_ShellToken]:
    """Drop unquoted redirection operators and their immediately following target token."""
    out: list[_ShellToken] = []
    skip_next = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if tok.is_redir_op:
            skip_next = True
            continue
        out.append(tok)
    return out


def _is_phase_loop_executable(word: str) -> bool:
    """True when ``word`` invokes ``phase-loop`` directly or via a filesystem path
    (e.g. ``phase-loop``, ``.venv/bin/phase-loop``, ``~/.local/bin/phase-loop``,
    ``/usr/local/bin/phase-loop``), excluding URLs."""
    return word == "phase-loop" or (word.endswith("/phase-loop") and "://" not in word)


def _find_phase_loop_command_index(tokens: list[_ShellToken]) -> int | None:
    """Return the index of ``phase-loop`` ONLY when it appears in shell command position
    (directly, via a path ending in ``/phase-loop``, after env assignments, or after
    supported command wrappers such as ``command``, ``env``, ``exec``, ``nohup``,
    ``time``, ``timeout``, or ``uv run``). Non-invocations like ``echo -n "phase-loop"``
    or ``command -v phase-loop`` return ``None``."""
    i = 0
    n = len(tokens)
    while i < n:
        # Skip leading environment assignments (`FOO=bar`, `FOO="bar"`).
        while i < n and _ENV_ASSIGN_PREFIX_RE.match(tokens[i].unquoted_prefix):
            i += 1
        if i >= n:
            return None

        cmd = tokens[i].word
        if _is_phase_loop_executable(cmd):
            return i

        # Shell compound-command / negation prefixes that introduce a command position.
        if cmd in ("if", "elif", "while", "until", "then", "else", "do", "!", "{"):
            i += 1
            continue

        if cmd == "command":
            i += 1
            while i < n and tokens[i].word.startswith("-"):
                flag = tokens[i].word
                if flag == "--":
                    i += 1
                    break
                if "v" in flag[1:] or "V" in flag[1:]:
                    return None
                i += 1
            continue

        if cmd == "env":
            i += 1
            while i < n:
                w = tokens[i].word
                if w == "--":
                    i += 1
                    break
                if w in ("-u", "-C", "-S", "--unset", "--chdir", "--split-string"):
                    i += 2
                    continue
                if w.startswith("-"):
                    i += 1
                    continue
                if _ENV_ASSIGN_PREFIX_RE.match(tokens[i].unquoted_prefix):
                    i += 1
                    continue
                break
            continue

        if cmd == "exec":
            i += 1
            while i < n and tokens[i].word.startswith("-"):
                flag = tokens[i].word
                if flag == "--":
                    i += 1
                    break
                if flag == "-a":
                    i += 2
                    continue
                i += 1
            continue

        if cmd in ("nohup", "time"):
            i += 1
            while i < n and tokens[i].word.startswith("-"):
                flag = tokens[i].word
                i += 1
                if flag == "--":
                    break
            continue

        if cmd == "timeout":
            i += 1
            while i < n and tokens[i].word.startswith("-"):
                flag = tokens[i].word
                if flag == "--":
                    i += 1
                    break
                if flag in ("-k", "-s", "--kill-after", "--signal"):
                    i += 2
                    continue
                i += 1
            # Consume the required duration positional argument.
            if i < n:
                i += 1
            continue

        if cmd == "uv" and i + 1 < n and tokens[i + 1].word == "run":
            i += 2
            while i < n:
                w = tokens[i].word
                if w == "--":
                    i += 1
                    break
                if w in _UV_RUN_VALUE_OPTS:
                    i += 2
                    continue
                if w.startswith("-"):
                    i += 1
                    continue
                break
            continue

        return None
    return None


_BRACE_CHOICE_RE = re.compile(r"\{[A-Za-z0-9_.-]+(?:\|[A-Za-z0-9_.-]+)+\}")
_ABSTRACT_TEMPLATE_TOKEN_RE = re.compile(
    r"^(?:"
    r"\[--?[A-Za-z0-9_-]+\]?$"
    r"|\[\.\.\.\]$"
    r"|\{[^}]*\|[^}]*\}$"
    r"|\.\.\.$"
    r")",
    re.IGNORECASE,
)


def _match_html_comment_end(text: str, start: int) -> int:
    """If ``text[start:]`` begins a complete CommonMark 0.31.2 §6.6 HTML comment
    (``<!-->``, ``<!--->``, or ``<!--...-->``), return its end index; else ``-1``."""
    if not text.startswith("<!--", start):
        return -1
    if text.startswith("<!-->", start):
        return start + 5
    if text.startswith("<!--->", start):
        return start + 6
    close = text.find("-->", start + 4)
    return close + 3 if close != -1 else -1


def _extract_from_command_line(lineno: int, cmd: str) -> Iterator[tuple[int, list[str]]]:
    cleaned = re.sub(r"^\$\s+", "", cmd.strip())
    segments, nested_bodies = _split_shell_segments(cleaned)
    for raw_toks in segments:
        toks = _strip_shell_redirections(raw_toks)
        pos = _find_phase_loop_command_index(toks)
        if pos is None:
            continue
        arg_tokens = toks[pos + 1 :]
        if not arg_tokens:
            continue
        # Skip unquoted abstract syntax templates such as `<subcommand>`, `[--json]`,
        # `[options]`, `{a|b}`, `--opt={a|b}`, `...`, `a|b` — without skipping shell
        # globs like `[ab].md` or `[file]` / `[options]` passed as an option's operand
        # (resolved against the active command scope at that operand's position).
        def _is_abstract_template(tok_idx: int, tok: _ShellToken) -> bool:
            if tok.any_quoted:
                return False
            if _CHOICE_TEMPLATE_RE.match(tok.word):
                return True
            if tok.word.startswith("-") and "=" in tok.word:
                opt_val = tok.word.split("=", 1)[1]
                if _BRACE_CHOICE_RE.fullmatch(opt_val) or _CHOICE_TEMPLATE_RE.match(opt_val):
                    return True
            if _ABSTRACT_TEMPLATE_TOKEN_RE.match(tok.word):
                if (
                    tok.word.startswith("[")
                    and tok_idx > 0
                    and arg_tokens[tok_idx - 1].word
                    in _active_value_taking_options(toks[: pos + 1 + tok_idx])
                ):
                    return False
                return True
            return False

        if any(_is_abstract_template(tok_idx, tok) for tok_idx, tok in enumerate(arg_tokens)):
            continue
        if (
            not arg_tokens[0].any_quoted
            and arg_tokens[0].word.startswith("<")
            and ">" in arg_tokens[0].word
        ):
            continue
        yield lineno, [tok.word for tok in arg_tokens]
    for line_offset, body in nested_bodies:
        body_lines = [
            (lineno + line_offset + j, ln) for j, ln in enumerate(body.splitlines())
        ]
        for sub_ln, sub_cmd in _assemble_shell_commands(body_lines):
            yield from _extract_from_command_line(sub_ln, sub_cmd)


def _iter_inline_code_spans(block: str, start_lineno: int) -> Iterator[tuple[int, str]]:
    """Yield ``(opening_lineno, span_text)`` for properly paired CommonMark inline code
    spans across soft line breaks within a single Markdown block, skipping inline HTML
    comments (``<!-- ... -->``)."""
    i = 0
    n = len(block)
    while i < n:
        if block[i] == "\\":
            i += 2
            continue
        if block[i] == "<":
            comment_end = _match_html_comment_end(block, i)
            if comment_end != -1:
                i = comment_end
                continue
        if block[i] != "`":
            i += 1
            continue
        run_end = i
        while run_end < n and block[run_end] == "`":
            run_end += 1
        tick_len = run_end - i
        # Scan forward for a matching closing run of exact length `tick_len`.
        j = run_end
        close_start = -1
        while j < n:
            if block[j] == "`":
                c_end = j
                while c_end < n and block[c_end] == "`":
                    c_end += 1
                if (c_end - j) == tick_len:
                    close_start = j
                    break
                j = c_end
            else:
                j += 1
        if close_start == -1:
            i = run_end
            continue
        open_lineno = start_lineno + block.count("\n", 0, i)
        # CommonMark §6.1: line endings inside code spans are converted to single spaces.
        span = block[run_end:close_start].replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        if len(span) >= 2 and span[0] == " " and span[-1] == " " and span.strip(" "):
            span = span[1:-1]
        yield open_lineno, span
        i = close_start + tick_len


_LIST_MARKER_RE = re.compile(r"^([-+*]|[0-9]{1,9}[.)])([ \t]+|$)")


def _consume_blockquote_prefix(rest: str, base_col: int) -> tuple[str, int] | None:
    """Match a CommonMark 0.31.2 §5.1 blockquote marker ``>`` preceded by 0–3 indentation
    columns (expanding leading tabs relative to ``base_col`` per §2.2) plus optional
    space/tab."""
    lead_cols = _leading_indent_cols(rest, base_col)
    if lead_cols > 3:
        return None
    stripped = rest.lstrip(" \t")
    if not stripped.startswith(">"):
        return None
    col = base_col + lead_cols + 1
    after_gt = stripped[1:]
    if after_gt.startswith(" "):
        return after_gt[1:], col + 1
    if after_gt.startswith("\t"):
        step = 4 - (col % 4)
        return (" " * (step - 1)) + after_gt[1:], col + 1
    return after_gt, col


def _peel_leading_cols(line: str, cols: int, base_col: int = 0) -> str | None:
    """Strip exactly ``cols`` leading indentation columns starting from source column
    ``base_col`` (expanding tabs to 4-col stops relative to the source line per
    CommonMark §2.2). Returns ``None`` if fewer than ``cols`` whitespace columns exist."""
    if cols <= 0:
        return line
    peeled = 0
    col = base_col
    for idx, ch in enumerate(line):
        if peeled >= cols:
            return line[idx:]
        if ch == " ":
            step = 1
        elif ch == "\t":
            step = 4 - (col % 4)
        else:
            return None
        peeled += step
        col += step
        if peeled >= cols:
            extra = peeled - cols
            return (" " * extra) + line[idx + 1 :]
    return "" if peeled >= cols else None


def _dedent_fence_line(line: str, fence_indent: int, base_col: int = 0) -> str:
    """Strip up to ``fence_indent`` leading indentation columns per CommonMark §4.5
    (expanding tabs relative to ``base_col`` per §2.2)."""
    if fence_indent <= 0:
        return line
    peeled = 0
    col = base_col
    for idx, ch in enumerate(line):
        if peeled >= fence_indent:
            return line[idx:]
        if ch == " ":
            step = 1
        elif ch == "\t":
            step = 4 - (col % 4)
        else:
            return line[idx:]
        peeled += step
        col += step
        if peeled >= fence_indent:
            extra = peeled - fence_indent
            return (" " * extra) + line[idx + 1 :]
    return ""


def _match_containers(
    line: str,
    containers: list[tuple[str, int, str]],
    *,
    open_new: bool,
    in_paragraph: bool = False,
) -> tuple[str, list[tuple[str, int, str]], int, bool, int]:
    """Walk CommonMark containers (``("blockquote", 0, "")`` and
    ``("list", cols, delim)``) in exact nesting order, tracking the exact 0-based source
    column ``base_col`` for CommonMark §2.2 tab expansion, and returning
    ``(content, next_containers, matched_count, started_list, base_col)``.
    Enforces CommonMark 0.31.2 §5.2–§5.3 rules for paragraph interruption (sibling items
    of an open list with the same delimiter always continue the list; new lists
    interrupting a paragraph must be non-empty and, if ordered, start at ``1``) and
    indented-code list padding (5+ columns after a marker consume only 1 space)."""
    rest = line
    base_col = 0
    kept: list[tuple[str, int, str]] = []
    for kind, req, delim in containers:
        if kind == "blockquote":
            bq = _consume_blockquote_prefix(rest, base_col)
            if bq is None:
                break
            rest, base_col = bq
            kept.append((kind, req, delim))
        else:
            if not rest.strip(" \t"):
                kept.append((kind, req, delim))
                continue
            peeled = _peel_leading_cols(rest, req, base_col)
            if peeled is None:
                break
            kept.append((kind, req, delim))
            rest = peeled
            base_col += req
    matched_count = len(kept)
    sibling_delim = (
        containers[matched_count][2]
        if matched_count < len(containers) and containers[matched_count][0] == "list"
        else None
    )
    started_list = False
    para_open = in_paragraph
    if open_new and rest.strip(" \t"):
        while True:
            bq = _consume_blockquote_prefix(rest, base_col)
            if bq is not None:
                rest, base_col = bq
                kept.append(("blockquote", 0, ""))
                para_open = False
                continue
            lead_cols = _leading_indent_cols(rest, base_col)
            if lead_cols <= 3:
                rest_stripped = rest.lstrip(" \t")
                # CommonMark 0.31.2 §4.1: when both a thematic break and a list item
                # match (`* * *`, `- - -`), the thematic break takes precedence.
                if _THEMATIC_BREAK_RE.match(rest_stripped):
                    break
                lm = _LIST_MARKER_RE.match(rest_stripped)
            else:
                lm = None
            if lm:
                marker, sep = lm.group(1), lm.group(2)
                after_marker = rest_stripped[lm.end() :]
                is_blank_after = not after_marker.strip(" \t")
                cur_delim = marker[-1] if marker[0].isdigit() else marker
                is_sibling = (
                    len(kept) == matched_count
                    and sibling_delim is not None
                    and cur_delim == sibling_delim
                )
                if para_open and not is_sibling:
                    if is_blank_after:
                        break
                    if marker[0].isdigit() and int(marker[:-1]) != 1:
                        break
                marker_width = lead_cols + len(marker)
                sep_cols = 0
                col = base_col + marker_width
                for ch in sep:
                    step = (4 - (col % 4)) if ch == "\t" else 1
                    sep_cols += step
                    col += step
                if is_blank_after:
                    req = marker_width + 1
                    rest = ""
                elif sep_cols >= 5:
                    req = marker_width + 1
                    rest = (" " * (sep_cols - 1)) + after_marker
                else:
                    req = marker_width + sep_cols
                    rest = after_marker
                kept.append(("list", req, cur_delim))
                base_col += req
                started_list = True
                para_open = False
                continue
            break
    return rest, kept, matched_count, started_list, base_col


def _scan_logical_command_state(text: str) -> tuple[bool, bool, bool, bool]:
    """Scan ``text`` and return ``(in_single, in_double, unclosed_subst, trailing_backslash)``
    so multiline quotes (``'...'`` / ``"..."``), multiline substitutions (``$(...)``,
    ``$((...))``, ``>(...)``, ``<(...)``), and POSIX backslash-newline continuations
    are buffered accurately without mis-splitting logical commands."""
    in_single = False
    in_double = False
    at_word_start = True
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "$":
                pid_end = _dollar_pid_end(text, i)
                if pid_end is not None:
                    i = pid_end
                    continue
                db_res = _consume_dollar_brace(text, i, in_double=True)
                if db_res is not None:
                    end_db, closed = db_res
                    if not closed:
                        return False, True, True, False
                    i = end_db
                    continue
                if _dollar_paren_open(text, i) is not None:
                    end_p, closed = _consume_dollar_parens(text, i)
                    if not closed:
                        return False, True, True, False
                    i = end_p
                    continue
            if ch == "`":
                end_b, closed_b, _ = _consume_backtick_subst(text, i, in_double=True)
                if not closed_b:
                    return False, True, True, False
                i = end_b
                continue
            if ch == "\\":
                if i + 1 == n:
                    return False, True, False, True
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\":
            if i + 1 == n:
                return False, False, False, True
            if text[i + 1] != "\n":
                at_word_start = False
            i += 2
            continue
        if ch == "'":
            in_single = True
            at_word_start = False
            i += 1
            continue
        if ch == '"':
            in_double = True
            at_word_start = False
            i += 1
            continue
        if ch == "`":
            end_b, closed_b, _ = _consume_backtick_subst(text, i, in_double=False)
            if not closed_b:
                return False, False, True, False
            at_word_start = False
            i = end_b
            continue
        if ch == "#" and at_word_start:
            # Skip to end of this physical line only (multiline constructs contain `\n`).
            nl = text.find("\n", i)
            if nl == -1:
                return False, False, False, False
            at_word_start = True
            i = nl + 1
            continue
        if ch == "$":
            pid_end = _dollar_pid_end(text, i)
            if pid_end is not None:
                at_word_start = False
                i = pid_end
                continue
            ansi_res = _consume_ansi_c_single(text, i)
            if ansi_res is not None:
                end_a, closed = ansi_res
                if not closed:
                    return True, False, False, False
                at_word_start = False
                i = end_a
                continue
            db_res = _consume_dollar_brace(text, i, in_double=False)
            if db_res is not None:
                end_db, closed = db_res
                if not closed:
                    return False, False, True, False
                at_word_start = False
                i = end_db
                continue
            if _dollar_paren_open(text, i) is not None:
                end_p, closed = _consume_dollar_parens(text, i)
                if not closed:
                    return False, False, True, False
                at_word_start = False
                i = end_p
                continue
        proc_p = _proc_subst_open(text, i)
        if proc_p is not None:
            end_p, closed = _consume_balanced_parens(text, proc_p)
            if not closed:
                return False, False, True, False
            at_word_start = False
            i = end_p
            continue
        if ch == "(" and _is_array_assign_open(text, i):
            end_p, closed = _consume_balanced_parens(text, i)
            if not closed:
                return False, False, True, False
            at_word_start = False
            i = end_p
            continue
        if at_word_start and ch == "[":
            cond_res = _consume_bash_cond(text, i)
            if cond_res is not None:
                end_c, closed_c = cond_res
                if not closed_c:
                    return False, False, True, False
                at_word_start = True
                i = end_c
                continue
        if at_word_start and ch == "(":
            arith_res = _consume_arithmetic_command(text, i)
            if arith_res is not None:
                end_a, closed_a = arith_res
                if not closed_a:
                    return False, False, True, False
                at_word_start = True
                i = end_a
                continue
        at_word_start = ch.isspace() or ch in ";|&()"
        i += 1
    return in_single, in_double, False, False


def _extract_unquoted_heredoc_subst_commands(
    body_lines: list[tuple[int, str]],
) -> list[tuple[int, str]]:
    """Scan an unquoted Bash heredoc body for ``$(...)``, ``$((...))``, and `` `...` ``
    command substitutions (ignoring escaped ``\\$``, ``\\` ``, and ``\\\\``; single and
    double quotes remain literal in unquoted heredocs) and return assembled inner
    ``(lineno, cmd)`` pairs."""
    if not body_lines:
        return []
    line_nums = [ln for ln, _ in body_lines]
    text = "\n".join(txt for _, txt in body_lines)
    nested: list[tuple[int, str]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("$", "`", "\\", "\n"):
            i += 2
            continue
        if ch == "$":
            pid_end = _dollar_pid_end(text, i)
            if pid_end is not None:
                i = pid_end
                continue
            db_res = _consume_dollar_brace(text, i, nested_bodies=nested, in_double=True)
            if db_res is not None:
                i = db_res[0]
                continue
            if _dollar_paren_open(text, i) is not None:
                end_p, _ = _consume_dollar_parens(text, i, nested_bodies=nested)
                i = end_p
                continue
        if ch == "`":
            end_b, closed_b, b_body = _consume_backtick_subst(text, i, in_double=False)
            if closed_b and b_body:
                nested.append((text.count("\n", 0, i), b_body))
            i = end_b
            continue
        i += 1
    out: list[tuple[int, str]] = []
    for rel_off, body in nested:
        base_ln = line_nums[min(rel_off, len(line_nums) - 1)]
        sub_numbered = [(base_ln + k, sline) for k, sline in enumerate(body.splitlines())]
        out.extend(_assemble_shell_commands(sub_numbered))
    return out


def _assemble_shell_commands(
    numbered_lines: list[tuple[int, str]],
) -> list[tuple[int, str]]:
    """Assemble logical shell commands from ``(lineno, dedented_line)`` pairs with local
    here-document skipping (including Bash unquoted ``\\`` line-joining and scanning
    substitutions inside unquoted heredocs), multiline quoted string buffering, POSIX
    backslash-newline joins, and multiline substitution buffering. Used for both fenced
    shell blocks and nested substitution bodies."""
    buf: list[str] = []
    start_line = 0
    pending_heredocs: list[tuple[str, bool, bool]] = []
    heredoc_buf: list[str] = []
    heredoc_phys_buf: list[tuple[int, str]] = []
    heredoc_unquoted_body: list[tuple[int, str]] = []
    commands: list[tuple[int, str]] = []

    for lineno, line_text in numbered_lines:
        if pending_heredocs:
            is_quoted = pending_heredocs[0][2]
            closed, continuing = _advance_heredoc_line(
                pending_heredocs, line_text, heredoc_buf
            )
            if not is_quoted:
                if continuing:
                    heredoc_phys_buf.append((lineno, line_text))
                elif closed:
                    heredoc_phys_buf.clear()
                    commands.extend(
                        _extract_unquoted_heredoc_subst_commands(heredoc_unquoted_body)
                    )
                    heredoc_unquoted_body.clear()
                else:
                    if heredoc_phys_buf:
                        joined_ln = heredoc_phys_buf[0][0]
                        joined_txt = "".join(p[:-1] for _, p in heredoc_phys_buf) + line_text
                        heredoc_phys_buf.clear()
                        heredoc_unquoted_body.append((joined_ln, joined_txt))
                    else:
                        heredoc_unquoted_body.append((lineno, line_text))
            continue
        if not buf:
            raw = line_text.strip()
            if not raw or raw.startswith("#"):
                continue
            start_line = lineno
        candidate_cmd = "".join(buf) + line_text
        in_single, in_double, unclosed_subst, trailing_bs = _scan_logical_command_state(
            candidate_cmd
        )
        if unclosed_subst or in_single:
            buf.append(line_text + "\n")
        elif in_double:
            if trailing_bs:
                buf.append(line_text[:-1])
            else:
                buf.append(line_text + "\n")
        elif trailing_bs:
            buf.append(line_text[:-1])
        else:
            commands.append((start_line, candidate_cmd))
            pending_heredocs.extend(_extract_heredoc_delimiters(candidate_cmd))
            heredoc_buf.clear()
            heredoc_phys_buf.clear()
            heredoc_unquoted_body.clear()
            buf = []

    if heredoc_phys_buf:
        joined_ln = heredoc_phys_buf[0][0]
        joined_txt = "".join(p[:-1] for _, p in heredoc_phys_buf)
        heredoc_unquoted_body.append((joined_ln, joined_txt))
    if heredoc_unquoted_body:
        commands.extend(_extract_unquoted_heredoc_subst_commands(heredoc_unquoted_body))
    if buf:
        commands.append((start_line, "".join(buf)))
    return commands


def _leading_indent_cols(line: str, base_col: int = 0) -> int:
    """Count leading CommonMark indentation columns starting at source column ``base_col``
    (expanding tabs to 4-col stops relative to the source line per CommonMark §2.2)."""
    indent = 0
    col = base_col
    for ch in line:
        if ch == " ":
            step = 1
        elif ch == "\t":
            step = 4 - (col % 4)
        else:
            break
        indent += step
        col += step
    return indent


_HTML_TYPE1_OPEN_RE = re.compile(
    r"^ {0,3}<(?:pre|script|style|textarea)(?:[ \t>]|$)", re.IGNORECASE
)
_HTML_TYPE1_CLOSE_RE = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE)
_HTML_TYPE2_OPEN_RE = re.compile(r"^ {0,3}<!--")
_HTML_TYPE3_OPEN_RE = re.compile(r"^ {0,3}<\?")
_HTML_TYPE4_OPEN_RE = re.compile(r"^ {0,3}<![A-Za-z]")
_HTML_TYPE5_OPEN_RE = re.compile(r"^ {0,3}<!\[CDATA\[")
_HTML_TYPE6_OPEN_RE = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|"
    r"col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|"
    r"form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|li|link|"
    r"main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|"
    r"summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t]|$|/?>)",
    re.IGNORECASE,
)
_HTML_ATTR_RE = (
    r"""[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"""
    r"""(?:[ \t]*=[ \t]*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?"""
)
_HTML_TYPE7_OPEN_RE = re.compile(
    r"^ {0,3}(?:"
    rf"<[A-Za-z][A-Za-z0-9-]*(?:{_HTML_ATTR_RE})*[ \t]*/?>"
    r"|</[A-Za-z][A-Za-z0-9-]*[ \t]*>"
    r")[ \t]*$"
)


def _match_html_block_open(line_body: str, *, allow_type7: bool) -> str | None:
    """If ``line_body`` (container-stripped) opens a CommonMark 0.31.2 §4.6 HTML block
    (types 1–6 always, plus type 7 complete standalone open/close tag when
    ``allow_type7=True``, i.e. not interrupting a paragraph), return its block kind
    (``'type1'``, ``'comment'``, ``'pi'``, ``'decl'``, ``'cdata'``, or ``'blank'``),
    else ``None``."""
    if _HTML_TYPE1_OPEN_RE.match(line_body):
        return "type1"
    if _HTML_TYPE2_OPEN_RE.match(line_body):
        return "comment"
    if _HTML_TYPE3_OPEN_RE.match(line_body):
        return "pi"
    if _HTML_TYPE4_OPEN_RE.match(line_body):
        return "decl"
    if _HTML_TYPE5_OPEN_RE.match(line_body):
        return "cdata"
    if _HTML_TYPE6_OPEN_RE.match(line_body):
        return "blank"
    if allow_type7 and _HTML_TYPE7_OPEN_RE.match(line_body):
        return "blank"
    return None


def _html_block_closes_on_line(kind: str, line_body: str) -> bool:
    """True when ``line_body`` satisfies the CommonMark §4.6 closing condition for
    HTML block types 1–5 (type 6 ``'blank'`` closes on a blank line)."""
    if kind == "type1":
        return bool(_HTML_TYPE1_CLOSE_RE.search(line_body))
    if kind == "comment":
        return "-->" in line_body
    if kind == "pi":
        return "?>" in line_body
    if kind == "decl":
        return ">" in line_body
    if kind == "cdata":
        return "]]>" in line_body
    return False


def _extract_phase_loop_invocations(markdown: str) -> Iterator[tuple[int, list[str]]]:
    """Yield ``(line_number, argv)`` for concrete ``phase-loop`` commands in shell fences
    (including fences inside arbitrarily nested blockquotes/list items and indented fences),
    preserving POSIX backslash-newline joins, multiline substitutions, and skipping
    here-document data bodies and CommonMark §4.6 raw HTML blocks."""
    lines = markdown.splitlines()
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lang = ""
    fence_indent = 0
    fence_containers: list[tuple[str, int, str]] = []
    html_block_kind: str | None = None
    html_block_containers: list[tuple[str, int, str]] = []
    containers: list[tuple[str, int, str]] = []
    in_paragraph = False
    para_containers: list[tuple[str, int, str]] = []
    fence_lines: list[tuple[int, str]] = []
    raw_commands: list[tuple[int, str]] = []

    def _close_fence() -> None:
        nonlocal in_fence, fence_lines
        if fence_lines:
            raw_commands.extend(_assemble_shell_commands(fence_lines))
            fence_lines = []
        in_fence = False

    for idx, line in enumerate(lines, 1):
        if html_block_kind is not None:
            c_body, kept, matched, _, _ = _match_containers(
                line, html_block_containers, open_new=False
            )
            if matched < len(html_block_containers):
                html_block_kind = None
                in_paragraph = False
                containers = kept
            elif html_block_kind == "blank":
                if not c_body.strip(" \t"):
                    html_block_kind = None
                    in_paragraph = False
                continue
            else:
                if _html_block_closes_on_line(html_block_kind, c_body):
                    html_block_kind = None
                    in_paragraph = False
                continue
        if in_fence:
            container_body, kept, matched, _, c_base_col = _match_containers(
                line, fence_containers, open_new=False
            )
            if matched < len(fence_containers):
                _close_fence()
                in_paragraph = False
                containers = kept
            else:
                c_stripped = container_body.lstrip(" \t")
                c_indent = _leading_indent_cols(container_body, c_base_col)
                if c_indent <= 3 and re.match(
                    rf"^{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", c_stripped
                ):
                    _close_fence()
                    in_paragraph = False
                    continue
                if fence_lang not in _SHELL_FENCE_LANGS:
                    continue
                fence_lines.append(
                    (idx, _dedent_fence_line(container_body, fence_indent, c_base_col))
                )
                continue

        content, containers, matched, started_item, base_col = _match_containers(
            line, containers, open_new=True, in_paragraph=in_paragraph
        )
        stripped = content.lstrip(" \t")
        indent_cols = _leading_indent_cols(content, base_col)
        is_lazy_cont = (
            in_paragraph
            and not started_item
            and len(containers) < len(para_containers)
            and matched == len(containers)
        )
        if not stripped:
            in_paragraph = False
            continue
        allow_type7 = not in_paragraph or (
            (started_item or containers != para_containers) and not is_lazy_cont
        )
        if indent_cols <= 3:
            hb_kind = _match_html_block_open(stripped, allow_type7=allow_type7)
            if hb_kind is not None:
                in_paragraph = False
                if hb_kind == "blank" or not _html_block_closes_on_line(hb_kind, stripped):
                    html_block_kind = hb_kind
                    html_block_containers = list(containers)
                continue
            opened = _match_fence_open(stripped)
            if opened is not None:
                in_paragraph = False
                fence_char, fence_len, fence_lang = opened
                in_fence = True
                fence_indent = indent_cols
                fence_containers = list(containers)
                fence_lines = []
                continue
            if (
                in_paragraph
                and containers == para_containers
                and not started_item
                and _SETEXT_UNDERLINE_RE.match(stripped)
            ) or _THEMATIC_BREAK_RE.match(stripped) or _ATX_HEADING_RE.match(stripped):
                in_paragraph = False
                continue
        if is_lazy_cont:
            containers = list(para_containers)
            continue
        if started_item or containers != para_containers:
            in_paragraph = False
            para_containers = list(containers)
        if not in_paragraph and indent_cols >= 4:
            continue
        in_paragraph = True
        para_containers = list(containers)

    if fence_lines:
        raw_commands.extend(_assemble_shell_commands(fence_lines))

    for lineno, cmd in raw_commands:
        yield from _extract_from_command_line(lineno, cmd)


def _parser_option_tables(
    parser: argparse.ArgumentParser,
) -> tuple[set[str], dict[str, set[str]], dict[str, int]]:
    """Return ``(global_opts, subcommand_opts, global_option_arities)``."""
    sub_action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    global_opts: set[str] = set()
    global_arity: dict[str, int] = {}
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            continue
        takes_val = 0 if act.nargs == 0 else 1
        for opt in act.option_strings:
            if opt not in ("-h", "--help", "--version"):
                global_opts.add(opt)
                global_arity[opt] = takes_val
    sub_opts = {
        name: {
            opt
            for act in sp._actions
            for opt in act.option_strings
        }
        for name, sp in sub_action.choices.items()
    }
    return global_opts, sub_opts, global_arity


def _subcommand_of_argv(
    argv: list[str],
    sub_opts: dict[str, set[str]],
    global_arity: dict[str, int],
) -> str | None:
    """Identify the subcommand name in ``argv`` after any leading global options."""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            return None
        if tok.startswith("-"):
            opt_name = tok.split("=", 1)[0]
            if "=" not in tok and global_arity.get(opt_name, 0) > 0:
                i += 2
            else:
                i += 1
            continue
        return tok if tok in sub_opts else None
    return None


def _extract_inline_global_option_invocations(
    markdown: str, parser: argparse.ArgumentParser
) -> Iterator[tuple[int, list[str]]]:
    """Yield ``(line_number, argv)`` for properly paired inline code spans bounded to
    each Markdown block (ATX headings, Setext headings, thematic breaks, list items,
    blockquotes, and paragraphs — preserving soft line breaks within paragraphs and
    blockquotes) containing ``phase-loop`` with any option registered on the root
    parser but NOT on the span's own subcommand."""
    global_opts, sub_opts, global_arity = _parser_option_tables(parser)
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_containers: list[tuple[str, int, str]] = []
    html_block_kind: str | None = None
    html_block_containers: list[tuple[str, int, str]] = []
    containers: list[tuple[str, int, str]] = []
    block_lines: list[str] = []
    block_start = 1
    block_containers: list[tuple[str, int, str]] = []

    def _flush_block(
        lines_to_scan: list[str], start_ln: int
    ) -> Iterator[tuple[int, list[str]]]:
        if not lines_to_scan:
            return
        block_text = "\n".join(lines_to_scan)
        for open_lineno, span in _iter_inline_code_spans(block_text, start_ln):
            if not _PHASE_LOOP_WORD_RE.search(span):
                continue
            for ln, argv in _extract_from_command_line(open_lineno, span):
                subcmd = _subcommand_of_argv(argv, sub_opts, global_arity)
                if subcmd is None:
                    continue
                subcmd_global_only = global_opts - sub_opts[subcmd]
                if any(tok.split("=", 1)[0] in subcmd_global_only for tok in argv):
                    yield ln, argv

    for idx, line in enumerate(markdown.splitlines(), 1):
        if html_block_kind is not None:
            c_body, kept, matched, _, _ = _match_containers(
                line, html_block_containers, open_new=False
            )
            if matched < len(html_block_containers):
                html_block_kind = None
                containers = kept
            elif html_block_kind == "blank":
                if not c_body.strip(" \t"):
                    html_block_kind = None
                continue
            else:
                if _html_block_closes_on_line(html_block_kind, c_body):
                    html_block_kind = None
                continue
        if in_fence:
            f_body, kept, matched, _, f_base_col = _match_containers(
                line, fence_containers, open_new=False
            )
            if matched < len(fence_containers):
                in_fence = False
                containers = kept
            else:
                f_stripped = f_body.lstrip(" \t")
                if _leading_indent_cols(f_body, f_base_col) <= 3 and re.match(
                    rf"^{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", f_stripped
                ):
                    in_fence = False
                continue

        content, containers, matched, started_item, base_col = _match_containers(
            line, containers, open_new=True, in_paragraph=bool(block_lines)
        )
        stripped = content.lstrip(" \t")
        indent_cols = _leading_indent_cols(content, base_col)
        is_lazy_cont_preview = (
            bool(block_lines)
            and not started_item
            and len(containers) < len(block_containers)
            and matched == len(containers)
        )
        allow_type7 = not block_lines or (
            (started_item or containers != block_containers) and not is_lazy_cont_preview
        )
        if indent_cols <= 3:
            hb_kind = _match_html_block_open(stripped, allow_type7=allow_type7)
            if hb_kind is not None:
                yield from _flush_block(block_lines, block_start)
                block_lines = []
                if hb_kind == "blank" or not _html_block_closes_on_line(hb_kind, stripped):
                    html_block_kind = hb_kind
                    html_block_containers = list(containers)
                continue
            opened = _match_fence_open(stripped)
            if opened is not None:
                yield from _flush_block(block_lines, block_start)
                block_lines = []
                fence_char, fence_len, _ = opened
                in_fence = True
                fence_containers = list(containers)
                continue
        # Setext underline (`===` / `---`) directly below paragraph lines terminates
        # that Setext heading block so stray backticks cannot leak into the next block.
        if (
            block_lines
            and containers == block_containers
            and not started_item
            and indent_cols <= 3
            and _SETEXT_UNDERLINE_RE.match(stripped)
        ):
            yield from _flush_block(block_lines, block_start)
            block_lines = []
            continue
        if not stripped or (indent_cols <= 3 and _THEMATIC_BREAK_RE.match(stripped)):
            yield from _flush_block(block_lines, block_start)
            block_lines = []
            continue
        # An ATX heading is always its own single-line block.
        if indent_cols <= 3 and _ATX_HEADING_RE.match(stripped):
            yield from _flush_block(block_lines, block_start)
            block_lines = []
            yield from _flush_block([content], idx)
            continue
        # CommonMark §5.1–§5.2 lazy container continuation: a plain paragraph line that
        # drops outer blockquote or list-item markers continues the open paragraph.
        is_lazy_cont = (
            bool(block_lines)
            and not started_item
            and len(containers) < len(block_containers)
            and matched == len(containers)
        )
        if is_lazy_cont:
            block_lines.append(content)
            containers = list(block_containers)
            continue
        # Changing container stack or starting a new list item ends any prior paragraph
        # BEFORE checking whether the new container starts an indented code block.
        if containers != block_containers or started_item:
            yield from _flush_block(block_lines, block_start)
            block_lines = []
            block_containers = list(containers)
        # Indented code blocks (4+ cols when no paragraph is open in the current container)
        # carry literal backticks and must not be scanned as inline code spans.
        if not block_lines and indent_cols >= 4:
            continue
        if not block_lines:
            block_start = idx
            block_containers = list(containers)
        block_lines.append(content)

    yield from _flush_block(block_lines, block_start)


def _parse_phase_loop_argv(parser: argparse.ArgumentParser, argv: list[str]) -> str | None:
    """Return ``None`` if ``parser.parse_args(argv)`` succeeds, else stderr text."""
    err_buf = io.StringIO()
    out_buf = io.StringIO()
    try:
        with redirect_stderr(err_buf), redirect_stdout(out_buf):
            parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            return None
        return err_buf.getvalue().strip() or f"exited with code {exc.code}"
    return None


def _global_only_options_for_subcommand(
    parser: argparse.ArgumentParser, subcommand: str
) -> set[str]:
    global_opts, sub_opts, _ = _parser_option_tables(parser)
    return global_opts - sub_opts[subcommand]


def test_phase_scheduler_global_option_must_precede_subcommand() -> None:
    """Global-only ``--phase-scheduler`` parses before ``dry-run``/``run``/``resume``
    and fails after them."""
    parser = build_parser()
    for subcommand in ("dry-run", "run", "resume"):
        assert "--phase-scheduler" in _global_only_options_for_subcommand(parser, subcommand)

        ok = parser.parse_args(["--phase-scheduler", "concurrent", subcommand, "--json"])
        assert ok.command == subcommand
        assert ok.phase_scheduler_mode == "concurrent"
        assert ok.json is True

        err = _parse_phase_loop_argv(
            parser, [subcommand, "--phase-scheduler", "concurrent", "--json"]
        )
        assert err is not None
        assert "unrecognized arguments" in err
        assert "--phase-scheduler" in err


def test_extractor_handles_shell_syntax_and_catches_misplaced_global_options() -> None:
    """Extractor preserves exact argv across redirections (``2>&1``, ``2>& 1``,
    ``--json>/dev/null``, ``<in>out``, ``>"out.json"``), here-docs (``cat <<'EOF'``),
    command-position detection (``command``, ``exec -a``, ``"phase-loop"``, ``uv run``,
    ignoring ``echo -n "phase-loop"`` and ``command -v``), quoted literal arguments
    (``"|"``, ``"ci|dev"``, ``">draft"``), block-bounded single- and multi-line inline
    code spans (headings, Setext headings, blockquotes, paragraphs), and per-subcommand
    inline filters."""
    parser = build_parser()

    # Fenced `2>&1` before a misplaced global option must NOT truncate the trailing option,
    # and adjacent `--json>/dev/null`, `<in>out`, and space-separated `2>& 1` strip cleanly.
    redir_doc = (
        "```bash\n"
        "phase-loop dry-run 2>&1 --phase-scheduler concurrent --json\n"
        "phase-loop status --json>/dev/null\n"
        "phase-loop status --json 2>& 1\n"
        "phase-loop status --json <in>out\n"
        "```\n"
    )
    redir_hits = list(_extract_phase_loop_invocations(redir_doc))
    assert redir_hits == [
        (2, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (3, ["status", "--json"]),
        (4, ["status", "--json"]),
        (5, ["status", "--json"]),
    ]
    redir_err = _parse_phase_loop_argv(parser, redir_hits[0][1])
    assert redir_err is not None and "--phase-scheduler" in redir_err
    for _, argv in redir_hits[1:]:
        assert _parse_phase_loop_argv(parser, argv) is None

    # Here-document data bodies must NOT be parsed as shell commands, while indented
    # fences dedent per CommonMark §4.5, `#` after `;` does not queue a phantom here-doc,
    # and fenced shell blocks inside blockquotes are also scanned.
    heredoc_doc = (
        "```bash\n"
        "cat <<'EOF'\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        "phase-loop --closeout-mode manual status --json\n"
        "```\n"
    )
    heredoc_hits = list(_extract_phase_loop_invocations(heredoc_doc))
    assert heredoc_hits == [(5, ["--closeout-mode", "manual", "status", "--json"])]
    assert _parse_phase_loop_argv(parser, heredoc_hits[0][1]) is None

    indented_heredoc_and_comment_doc = (
        "  ```bash\n"
        "  cat <<'EOF'\n"
        "  phase-loop status --json --closeout-mode manual\n"
        "  EOF\n"
        "  cat \\;#literal <<EOF\n"
        "  phase-loop status --json --closeout-mode manual\n"
        "  EOF\n"
        "  echo ready;# <<EOF\n"
        "  phase-loop status --json --closeout-mode manual\n"
        "  ```\n"
        "\n"
        "```inline code```\n"
        "\n"
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "\n"
        "10. Run this command:\n"
        "\n"
        "    ```bash\n"
        "    phase-loop status --json --closeout-mode manual\n"
        "    ```\n"
        "\n"
        "10. Run quoted inside ordered list:\n"
        "\n"
        "    > ```bash\n"
        "    > phase-loop status --json --closeout-mode manual\n"
        "    > ```\n"
        "\n"
        "> ```bash\n"
        "> phase-loop status --json --closeout-mode manual\n"
        "> ```\n"
        "\n"
        "```bash\n"
        'cat <<"A\\B"\n'
        "phase-loop status --json --closeout-mode manual\n"
        "A\\B\n"
        "phase-\\\n"
        "loop status --json --close\\\n"
        "out-mode manual\n"
        "echo ready # comment\\\n"
        "phase-loop status --json --closeout-mode manual\n"
        "(cat <<EOF)\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        "phase-loop status --json --closeout-mode manual\n"
        "cat <<''\n"
        "phase-loop status --json --closeout-mode manual\n"
        "\n"
        "phase-loop status --json --closeout-mode manual\n"
        'phase-loop dry-run --allow-cross-phase-dirty "a\\\n'
        "#tag\\\n"
        'b" --phase-scheduler concurrent\n'
        "(phase-loop status --json --closeout-mode manual)\n"
        "phase-loop status --json > >(cat) --closeout-mode manual\n"
        "if phase-loop status --json --closeout-mode manual; then :; fi\n"
        "echo $(phase-loop status --json --closeout-mode manual)\n"
        "phase-loop status --json > >(cat\n"
        ") --closeout-mode manual\n"
        "phase-loop status --json > >(echo $(date)\n"
        ") --closeout-mode manual\n"
        "echo $(\n"
        "cat <<'EOF'\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        ")\n"
        "phase-loop status --json --closeout-mode manual\n"
        "echo $(\n"
        "phase-loop status --json > >(cat\n"
        ") --closeout-mode manual\n"
        ")\n"
        "phase-loop status --json > >(cat <<'EOF'\n"
        ")\n"
        "EOF\n"
        ") --closeout-mode manual\n"
        'echo "$(printf %s "a <<EOF b")"\n'
        "phase-loop status --json --closeout-mode manual\n"
        'echo "$((1 << 2\n'
        '))"\n'
        "phase-loop status --json --closeout-mode manual\n"
        "phase-loop status --json > >(cat <<OUTER $(cat <<INNER\n"
        "inner body\n"
        "INNER\n"
        ")\n"
        "outer body\n"
        "OUTER\n"
        ") --closeout-mode manual\n"
        "phase-loop status --json > >(cat <<'EOF'\n"
        "literal\\\n"
        "EOF\n"
        ") --closeout-mode manual\n"
        "```\n"
    )
    nested_fence_hits = list(_extract_phase_loop_invocations(indented_heredoc_and_comment_doc))
    assert nested_fence_hits == [
        (9, ["status", "--json", "--closeout-mode", "manual"]),
        (15, ["status", "--json", "--closeout-mode", "manual"]),
        (21, ["status", "--json", "--closeout-mode", "manual"]),
        (27, ["status", "--json", "--closeout-mode", "manual"]),
        (31, ["status", "--json", "--closeout-mode", "manual"]),
        (38, ["status", "--json", "--closeout-mode", "manual"]),
        (42, ["status", "--json", "--closeout-mode", "manual"]),
        (46, ["status", "--json", "--closeout-mode", "manual"]),
        (50, ["status", "--json", "--closeout-mode", "manual"]),
        (51, ["dry-run", "--allow-cross-phase-dirty", "a#tagb", "--phase-scheduler", "concurrent"]),
        (54, ["status", "--json", "--closeout-mode", "manual"]),
        (55, ["status", "--json", "--closeout-mode", "manual"]),
        (56, ["status", "--json", "--closeout-mode", "manual"]),
        (57, ["status", "--json", "--closeout-mode", "manual"]),
        (58, ["status", "--json", "--closeout-mode", "manual"]),
        (60, ["status", "--json", "--closeout-mode", "manual"]),
        (67, ["status", "--json", "--closeout-mode", "manual"]),
        (69, ["status", "--json", "--closeout-mode", "manual"]),
        (72, ["status", "--json", "--closeout-mode", "manual"]),
        (77, ["status", "--json", "--closeout-mode", "manual"]),
        (80, ["status", "--json", "--closeout-mode", "manual"]),
        (81, ["status", "--json", "--closeout-mode", "manual"]),
        (88, ["status", "--json", "--closeout-mode", "manual"]),
    ]
    for _, argv in nested_fence_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None

    # Unquoted redirect operator with quoted target (`>"out.json"`) is removed, while
    # a quoted literal (`">draft"`) and double-quoted nested substitution
    # (`"$(printf %s "a b")"`) stay single intact arguments.
    quoted_redir_doc = (
        "```bash\n"
        'phase-loop --closeout-mode manual status --json >"out.json"\n'
        'phase-loop --phase-scheduler concurrent dry-run --allow-cross-phase-dirty ">draft" --json\n'
        'phase-loop --phase-scheduler concurrent dry-run --allow-cross-phase-dirty "$(printf %s "a b")" --json\n'
        "```\n"
    )
    quoted_redir_hits = list(_extract_phase_loop_invocations(quoted_redir_doc))
    assert quoted_redir_hits == [
        (2, ["--closeout-mode", "manual", "status", "--json"]),
        (
            3,
            [
                "--phase-scheduler",
                "concurrent",
                "dry-run",
                "--allow-cross-phase-dirty",
                ">draft",
                "--json",
            ],
        ),
        (
            4,
            [
                "--phase-scheduler",
                "concurrent",
                "dry-run",
                "--allow-cross-phase-dirty",
                '$(printf %s "a b")',
                "--json",
            ],
        ),
    ]
    for _, argv in quoted_redir_hits:
        assert _parse_phase_loop_argv(parser, argv) is None

    # Command-position matching: `command phase-loop ...`, `exec -a worker phase-loop ...`,
    # and quoted `"phase-loop"` ARE invocations; `command -v` and `echo -n "phase-loop"` are not.
    command_doc = (
        "```bash\n"
        "command -v phase-loop\n"
        'echo -n "phase-loop" status --json --closeout-mode manual\n'
        "command phase-loop dry-run --phase-scheduler concurrent --json\n"
        'exec -a worker phase-loop status --json --closeout-mode manual\n'
        '"phase-loop" status --json --closeout-mode manual\n'
        "```\n"
    )
    command_hits = list(_extract_phase_loop_invocations(command_doc))
    assert command_hits == [
        (4, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (5, ["status", "--json", "--closeout-mode", "manual"]),
        (6, ["status", "--json", "--closeout-mode", "manual"]),
    ]
    for _, argv in command_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None

    # Quoted `"|"` stays intact as an argument value (never split as a shell pipeline).
    quoted_doc = (
        "```bash\n"
        "$ uv run --quiet --with-editable ./phase-loop-runtime \\\n"
        '  phase-loop --phase-scheduler concurrent dry-run --allow-cross-phase-dirty "|" --json > /tmp/out.json\n'
        "```\n"
    )
    quoted_hits = list(_extract_phase_loop_invocations(quoted_doc))
    assert quoted_hits == [
        (
            2,
            [
                "--phase-scheduler",
                "concurrent",
                "dry-run",
                "--allow-cross-phase-dirty",
                "|",
                "--json",
            ],
        ),
    ]
    assert _parse_phase_loop_argv(parser, quoted_hits[0][1]) is None

    # Quoted `"ci|dev"` must NOT be skipped as an abstract `a|b` choice template.
    quoted_choice_doc = (
        "```bash\n"
        'phase-loop dry-run --allow-cross-phase-dirty "ci|dev" --phase-scheduler concurrent\n'
        "```\n"
    )
    quoted_choice_hits = list(_extract_phase_loop_invocations(quoted_choice_doc))
    assert quoted_choice_hits == [
        (
            2,
            [
                "dry-run",
                "--allow-cross-phase-dirty",
                "ci|dev",
                "--phase-scheduler",
                "concurrent",
            ],
        )
    ]
    assert _parse_phase_loop_argv(parser, quoted_choice_hits[0][1]) is not None

    # Parenthesized bitshifts inside `$((...))` (`1<<(2<<1`) and standalone Bash `((...))`
    # arithmetic commands (`(( mask = 1 << 3 ))`) are arithmetic, never process
    # substitutions `<(` or heredoc openers `<<`, while nested subshells `((echo a); ...)`
    # still scan their inner commands.
    nested_arith_shift_doc = (
        "```bash\n"
        'echo "$((1<<(2<<1\n'
        ')))"\n'
        "phase-loop status --json --closeout-mode manual\n"
        "(( mask = 1 << 3 ))\n"
        "phase-loop status --json --closeout-mode manual\n"
        "(( mask = 1 << (2 << 1\n"
        ") )) && phase-loop dry-run --phase-scheduler concurrent --json\n"
        "((echo ok); phase-loop status --json --closeout-mode manual)\n"
        "(( mask = 1 << $(phase-loop status --json --closeout-mode manual) ))\n"
        'echo "$(( 1 << $(phase-loop dry-run --phase-scheduler concurrent --json) ))"\n'
        'echo "$(( phase-loop status --json --closeout-mode manual); :)"\n'
        'echo "$(( # ))\n'
        "phase-loop status --json --closeout-mode manual\n"
        '); :)"\n'
        'echo "$(( \\\n'
        "# ))\n"
        "phase-loop status --json --closeout-mode manual\n"
        '); :)"\n'
        "phase-loop status --json <in> /tmp/out\n"
        "phase-loop status --json <in>/dev/null\n"
        "phase-loop status --json <in> --closeout-mode\n"
        "phase-loop status --json <2>out\n"
        "phase-loop status --json >--source <in>/dev/null\n"
        "phase-loop advisor-board <in>/dev/null --json artifact.md\n"
        "phase-loop advisor-board <in>/dev/null --json\n"
        "phase-loop advisor-board <in>/var/tmp/out --json\n"
        "phase-loop advisor-board <path>/home/user/out --json\n"
        "phase-loop advisor-board --json <path-to>/out\n"
        "phase-loop advisor-board -- <path-to>/out\n"
        "phase-loop advisor-board --json <artifact> --closeout-mode manual\n"
        "phase-loop advisor-board --json <artifact> --closeout-mode=manual\n"
        "phase-loop status --json --closeout-mode manual <in>/dev/null\n"
        "echo `phase-loop status --json --closeout-mode manual`\n"
        'echo "`phase-loop status --json --closeout-mode manual`"\n'
        "phase-loop dry-run --roadmap [ab].md --phase-scheduler concurrent\n"
        "phase-loop dry-run --roadmap [file] --phase-scheduler concurrent\n"
        "phase-loop --repo [options] advisor-board artifact.md --closeout-mode manual\n"
        "phase-loop advisor-board [options] --closeout-mode manual\n"
        "args=(phase-loop status --json --closeout-mode manual)\n"
        "args=(foo phase-loop status --json --closeout-mode manual)\n"
        "args=(\n"
        "  # $(phase-loop status --json --closeout-mode manual)\n"
        "  phase-loop status --json --closeout-mode manual\n"
        ")\n"
        "args=( $(phase-loop status --json --closeout-mode manual) )\n"
        "phase-loop --closeout-mode {manual|supervised} status --json\n"
        "phase-loop --closeout-mode={manual|supervised} status --json\n"
        "phase-loop status --json --closeout-mode manual | cat\n"
        "```\n"
        "<!--\n"
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "-->\n"
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
    )
    nested_arith_shift_hits = list(_extract_phase_loop_invocations(nested_arith_shift_doc))
    assert nested_arith_shift_hits == [
        (4, ["status", "--json", "--closeout-mode", "manual"]),
        (6, ["status", "--json", "--closeout-mode", "manual"]),
        (7, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (9, ["status", "--json", "--closeout-mode", "manual"]),
        (10, ["status", "--json", "--closeout-mode", "manual"]),
        (11, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (12, ["status", "--json", "--closeout-mode", "manual"]),
        (14, ["status", "--json", "--closeout-mode", "manual"]),
        (18, ["status", "--json", "--closeout-mode", "manual"]),
        (20, ["status", "--json"]),
        (21, ["status", "--json"]),
        (22, ["status", "--json"]),
        (23, ["status", "--json"]),
        (24, ["status", "--json"]),
        (25, ["advisor-board", "--json", "artifact.md"]),
        (26, ["advisor-board", "--json"]),
        (27, ["advisor-board", "--json"]),
        (28, ["advisor-board", "--json"]),
        (29, ["advisor-board", "--json"]),
        (30, ["advisor-board", "--"]),
        (31, ["advisor-board", "--json", "<artifact>", "--closeout-mode", "manual"]),
        (32, ["advisor-board", "--json", "<artifact>", "--closeout-mode=manual"]),
        (33, ["status", "--json", "--closeout-mode", "manual"]),
        (34, ["status", "--json", "--closeout-mode", "manual"]),
        (35, ["status", "--json", "--closeout-mode", "manual"]),
        (36, ["dry-run", "--roadmap", "[ab].md", "--phase-scheduler", "concurrent"]),
        (37, ["dry-run", "--roadmap", "[file]", "--phase-scheduler", "concurrent"]),
        (
            38,
            [
                "--repo",
                "[options]",
                "advisor-board",
                "artifact.md",
                "--closeout-mode",
                "manual",
            ],
        ),
        (39, ["advisor-board", "[options]", "--closeout-mode", "manual"]),
        (46, ["status", "--json", "--closeout-mode", "manual"]),
        (49, ["status", "--json", "--closeout-mode", "manual"]),
        (57, ["status", "--json", "--closeout-mode", "manual"]),
    ]
    for lineno, argv in nested_arith_shift_hits:
        if lineno in (20, 21, 22, 23, 24, 25):
            assert _parse_phase_loop_argv(parser, argv) is None
        else:
            assert _parse_phase_loop_argv(parser, argv) is not None

    # ANSI-C quoting `$'...'`, line-continued `$\<newline>(...)` inside arrays, and
    # direct executable paths (`.venv/bin/phase-loop`, `~/.local/bin/phase-loop`) must
    # all be extracted accurately without swallowing subsequent commands or matching URLs.
    ansi_cont_path_doc = (
        "```bash\n"
        "args=( $'it\\'s' $(phase-loop status --json --closeout-mode manual) )\n"
        "args=( $'it\\'s' )\n"
        "phase-loop status --json --closeout-mode manual\n"
        "args=(\n"
        "  $\\\n"
        "(phase-loop status --json --closeout-mode manual)\n"
        '  "$\\\n'
        '(phase-loop dry-run --phase-scheduler concurrent --json)"\n'
        ")\n"
        ".venv/bin/phase-loop status --json --closeout-mode manual\n"
        "~/.local/bin/phase-loop status --json --closeout-mode manual\n"
        "echo .venv/bin/phase-loop status --json --closeout-mode manual\n"
        "https://example.com/phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "Run `.venv/bin/phase-loop status --json --closeout-mode manual` here.\n"
    )
    ansi_cont_path_hits = list(_extract_phase_loop_invocations(ansi_cont_path_doc))
    assert ansi_cont_path_hits == [
        (2, ["status", "--json", "--closeout-mode", "manual"]),
        (4, ["status", "--json", "--closeout-mode", "manual"]),
        (7, ["status", "--json", "--closeout-mode", "manual"]),
        (9, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (11, ["status", "--json", "--closeout-mode", "manual"]),
        (12, ["status", "--json", "--closeout-mode", "manual"]),
    ]
    for _, argv in ansi_cont_path_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None
    ansi_inline_hits = list(
        _extract_inline_global_option_invocations(ansi_cont_path_doc, parser)
    )
    assert ansi_inline_hits == [
        (16, ["status", "--json", "--closeout-mode", "manual"]),
    ]

    # ANSI-C quoted heredoc delimiters (`<<$'EOF'`, `<<$'EO\x46'`, `<<-$'EOF'`) close on
    # the decoded delimiter (so commands after the heredoc are still scanned), and ANSI-C
    # / locale-quoted CLI arguments (`$'m\x61nual'`, `$'\155\u0061nual'`, `$"manual"`)
    # decode identically to Bash so valid invocations parse cleanly.
    ansi_heredoc_and_decode_doc = (
        "```bash\n"
        "cat <<$'EOF'\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        "phase-loop status --json --closeout-mode manual\n"
        "cat <<$'EO\\x46'\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        "cat <<$'\\xc3\\xa9'\n"
        "phase-loop status --json --closeout-mode manual\n"
        "é\n"
        "phase-loop status --json --closeout-mode manual\n"
        "cat <<$'\\303\\251'\n"
        "phase-loop status --json --closeout-mode manual\n"
        "é\n"
        "phase-loop status --json --closeout-mode manual\n"
        "phase-loop --closeout-mode $'m\\x61nual' status --json\n"
        "phase-loop --closeout-mode $'\\155\\u0061nual' status --json\n"
        'phase-loop --closeout-mode $"manual" status --json\n'
        "```\n"
    )
    ansi_heredoc_hits = list(_extract_phase_loop_invocations(ansi_heredoc_and_decode_doc))
    assert ansi_heredoc_hits == [
        (5, ["status", "--json", "--closeout-mode", "manual"]),
        (12, ["status", "--json", "--closeout-mode", "manual"]),
        (16, ["status", "--json", "--closeout-mode", "manual"]),
        (17, ["--closeout-mode", "manual", "status", "--json"]),
        (18, ["--closeout-mode", "manual", "status", "--json"]),
        (19, ["--closeout-mode", "manual", "status", "--json"]),
    ]
    for _, argv in ansi_heredoc_hits[:3]:
        assert _parse_phase_loop_argv(parser, argv) is not None
    for _, argv in ansi_heredoc_hits[3:]:
        assert _parse_phase_loop_argv(parser, argv) is None

    # Bash `[[ ... ]]` conditional expressions (single- and multi-line) must not split
    # on `||`/`&&` inside `[[ ... ]]`, while still catching command substitutions inside
    # `[[ ... ]]` and commands chained after `]]`; raw HTML blocks (`<pre>...</pre>`,
    # `<div>...</div>` without a blank line) must not open Markdown fences or inline code
    # spans, while `<details>...</summary>` followed by a blank line resumes scanning.
    cond_and_html_doc = (
        "```bash\n"
        "[[ x == x || phase-loop == --closeout-mode ]]\n"
        "[[(x == x || phase-loop == --closeout-mode)]]\n"
        "[[ x == x ||\n"
        "   phase-loop == --closeout-mode ]]\n"
        "[[ x == y ]] && phase-loop status --json --closeout-mode manual\n"
        "[[ $(phase-loop status --json --closeout-mode manual) == ok ]]\n"
        "echo [[ x && phase-loop status --json --closeout-mode manual\n"
        "echo \\; [[ x && phase-loop status --json --closeout-mode manual\n"
        "echo [[ x\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "<pre>\n"
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "`phase-loop status --json --closeout-mode manual`\n"
        "</pre>\n"
        "<div>\n"
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "</div>\n"
        "\n"
        '<a href="foo">\n'
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "`phase-loop status --json --closeout-mode manual`\n"
        "</a>\n"
        "\n"
        "Paragraph text\n"
        '<a href="bar">\n'
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "\n"
        "- List paragraph\n"
        '<a href="baz">\n'
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "\n"
        "- List paragraph inline\n"
        '<a href="qux">\n'
        "Run `phase-loop status --json --closeout-mode manual`.\n"
        "\n"
        "<details>\n"
        "<summary>Example</summary>\n"
        "\n"
        "```bash\n"
        "phase-loop status --json --closeout-mode manual\n"
        "```\n"
        "Run `phase-loop status --json --closeout-mode manual`.\n"
        "</details>\n"
    )
    cond_and_html_hits = list(_extract_phase_loop_invocations(cond_and_html_doc))
    assert cond_and_html_hits == [
        (6, ["status", "--json", "--closeout-mode", "manual"]),
        (7, ["status", "--json", "--closeout-mode", "manual"]),
        (8, ["status", "--json", "--closeout-mode", "manual"]),
        (9, ["status", "--json", "--closeout-mode", "manual"]),
        (11, ["status", "--json", "--closeout-mode", "manual"]),
        (35, ["status", "--json", "--closeout-mode", "manual"]),
        (41, ["status", "--json", "--closeout-mode", "manual"]),
        (52, ["status", "--json", "--closeout-mode", "manual"]),
    ]
    for _, argv in cond_and_html_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None
    cond_and_html_inline = list(
        _extract_inline_global_option_invocations(cond_and_html_doc, parser)
    )
    assert cond_and_html_inline == [
        (46, ["status", "--json", "--closeout-mode", "manual"]),
        (54, ["status", "--json", "--closeout-mode", "manual"]),
    ]

    # Bash `case` arm `)` opens command position for `[[ ... ]]`; CommonMark §5.2
    # non-1 ordered list markers (`2.`) do not interrupt an open paragraph (preserving
    # multiline inline code spans); and list items with 5+ leading spaces before
    # ` ```bash` open an indented code block rather than a Markdown shell fence.
    case_and_list_doc = (
        "```bash\n"
        "case x in x) [[ x || phase-loop == --closeout-mode ]];; esac\n"
        "```\n"
        'Run `phase-loop --repo "folder\n'
        '2. copy" status --closeout-mode manual`.\n'
        "\n"
        "-     ```bash\n"
        "      phase-loop status --json --closeout-mode manual\n"
        "      ```\n"
        "\n"
        "-    ```bash\n"
        "     phase-loop status --json --closeout-mode manual\n"
        "     ```\n"
        "\n"
        "1. Introduction\n"
        "2. ```bash\n"
        "   phase-loop status --closeout-mode manual\n"
        "   ```\n"
        "\n"
        "> - \t```bash\n"
        ">       phase-loop status --json --closeout-mode manual\n"
        ">       ```\n"
        "\n"
        "> \t```bash\n"
        "> \tphase-loop status --closeout-mode manual\n"
        "> \t```\n"
        "\n"
        "> ```python\n"
        "> x = 1\n"
        "> \t```\n"
        "> ```bash\n"
        "> phase-loop status --closeout-mode manual\n"
        "> ```\n"
        "> Run `phase-loop status --closeout-mode manual`.\n"
        "\n"
        "> \t* * *\n"
        ">      `phase-loop status --closeout-mode manual`\n"
        "\n"
        "```bash\n"
        "cat <<EOF\n"
        "$(phase-loop status --closeout-mode manual)\n"
        "'$(phase-loop dry-run --phase-scheduler concurrent --json)'\n"
        "\\$(phase-loop status --closeout-mode manual)\n"
        "`phase-loop status --json --closeout-mode manual`\n"
        "$$(phase-loop status --closeout-mode manual)\n"
        "$$$(phase-loop status --closeout-mode manual)\n"
        "$('phase-\\\n"
        "loop' status --closeout-mode manual)\n"
        "EOF\n"
        'echo "$$(phase-loop status --closeout-mode manual)"\n'
        'echo "$$$(phase-loop status --closeout-mode manual)"\n'
        'echo "$(case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(case x in (x|y) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(case "$x" in\n'
        "  a) echo ok;;\n"
        "  b) (phase-loop status --closeout-mode manual);;\n"
        'esac)"\n'
        "cat <<'EOF'\n"
        "$(phase-loop status --closeout-mode manual)\n"
        "EOF\n"
        "```\n"
    )
    case_and_list_hits = list(_extract_phase_loop_invocations(case_and_list_doc))
    assert case_and_list_hits == [
        (12, ["status", "--json", "--closeout-mode", "manual"]),
        (17, ["status", "--closeout-mode", "manual"]),
        (25, ["status", "--closeout-mode", "manual"]),
        (32, ["status", "--closeout-mode", "manual"]),
        (41, ["status", "--closeout-mode", "manual"]),
        (42, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (44, ["status", "--json", "--closeout-mode", "manual"]),
        (46, ["status", "--closeout-mode", "manual"]),
        (47, ["status", "--closeout-mode", "manual"]),
        (51, ["status", "--closeout-mode", "manual"]),
        (52, ["status", "--closeout-mode", "manual"]),
        (53, ["status", "--closeout-mode", "manual"]),
        (56, ["status", "--closeout-mode", "manual"]),
    ]
    for _, argv in case_and_list_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None
    case_and_list_inline = list(
        _extract_inline_global_option_invocations(case_and_list_doc, parser)
    )
    assert case_and_list_inline == [
        (4, ["--repo", "folder 2. copy", "status", "--closeout-mode", "manual"]),
        (34, ["status", "--closeout-mode", "manual"]),
    ]
    for _, argv in case_and_list_inline:
        assert _parse_phase_loop_argv(parser, argv) is not None

    # Timed `case` statements (`time`, `time -p`, `time --`, `time -p --`, combined with
    # `!`) and `${...}` parameter expansions (containing `)`, bare `{`, nested `${...}`,
    # quoted `"}"`, or nested `$(...)`, while keeping literal `; phase-loop ...` inert).
    time_and_param_doc = (
        "```bash\n"
        'echo "$(time case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(time -p case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(time -- case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(time -p -- case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(ti\\\nme -\\\np case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(! time -p case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(time ! case x in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(case ${x:-)} in x) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(case ")" in ${p:-)}) phase-loop status --closeout-mode manual;; esac)"\n'
        'echo "$(echo ${x:-)} && phase-loop status --closeout-mode manual)"\n'
        'echo "$(echo ${x:-{} && phase-loop status --closeout-mode manual)"\n'
        'echo "$(echo ${x:-${y:-)}} && phase-loop status --closeout-mode manual)"\n'
        'echo "${x:-"}"}" && phase-loop status --closeout-mode manual\n'
        "echo ${x:-$(phase-loop status --closeout-mode manual)}\n"
        'echo "${x:-$(phase-loop status --closeout-mode manual)}"\n'
        "echo ${x:-; phase-loop status --closeout-mode manual}\n"
        "cat <<EOF\n"
        "${x:-$(phase-loop status --closeout-mode manual)}\n"
        "EOF\n"
        "```\n"
    )
    time_and_param_hits = list(_extract_phase_loop_invocations(time_and_param_doc))
    assert time_and_param_hits == [
        (2, ["status", "--closeout-mode", "manual"]),
        (3, ["status", "--closeout-mode", "manual"]),
        (4, ["status", "--closeout-mode", "manual"]),
        (5, ["status", "--closeout-mode", "manual"]),
        (6, ["status", "--closeout-mode", "manual"]),
        (9, ["status", "--closeout-mode", "manual"]),
        (10, ["status", "--closeout-mode", "manual"]),
        (11, ["status", "--closeout-mode", "manual"]),
        (12, ["status", "--closeout-mode", "manual"]),
        (13, ["status", "--closeout-mode", "manual"]),
        (14, ["status", "--closeout-mode", "manual"]),
        (15, ["status", "--closeout-mode", "manual"]),
        (16, ["status", "--closeout-mode", "manual"]),
        (17, ["status", "--closeout-mode", "manual"]),
        (18, ["status", "--closeout-mode", "manual"]),
        (21, ["status", "--closeout-mode", "manual"]),
    ]
    for _, argv in time_and_param_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None

    # Unquoted heredocs join a physical body line ending in an unescaped `\` to the next
    # line before matching the delimiter (both top-level and inside `$(...)`, including
    # split operators `<<\` + `-EOF`, split openers `<<EO\` + `F`, and split delimiters
    # `EO\` + `F`), whereas quoted delimiters (`<<"EOF"`) and even trailing backslashes
    # (`literal\\`) close at the first delimiter line.
    heredoc_bs_doc = (
        "```bash\n"
        "cat <<EOF\n"
        "literal\\\n"
        "EOF\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        "echo $(\n"
        "  cat <<EOF\n"
        "literal\\\n"
        "EOF\n"
        "phase-loop status --json --closeout-mode manual\n"
        "EOF\n"
        ")\n"
        "cat <<EOF\n"
        "EO\\\n"
        "F\n"
        "phase-loop status --json --closeout-mode manual\n"
        "echo $(\n"
        "  cat <<EO\\\n"
        "F\n"
        "body\n"
        "EO\\\n"
        "F\n"
        "  phase-loop dry-run --phase-scheduler concurrent --json\n"
        ")\n"
        'echo "$(\n'
        "cat <<\\\n"
        "-EOF\n"
        "data\n"
        "\tEOF\n"
        "phase-loop status --json --closeout-mode manual\n"
        ')"\n'
        'cat <<"EOF"\n'
        "literal\\\n"
        "EOF\n"
        "phase-loop status --json --closeout-mode manual\n"
        "cat <<EOF\n"
        "literal\\\\\n"
        "EOF\n"
        "phase-loop dry-run --phase-scheduler concurrent --json\n"
        "```\n"
    )
    heredoc_bs_hits = list(_extract_phase_loop_invocations(heredoc_bs_doc))
    assert heredoc_bs_hits == [
        (17, ["status", "--json", "--closeout-mode", "manual"]),
        (24, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (31, ["status", "--json", "--closeout-mode", "manual"]),
        (36, ["status", "--json", "--closeout-mode", "manual"]),
        (40, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
    ]
    for _, argv in heredoc_bs_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None

    # Multiline quoted strings stay buffered across newlines: a multiline quoted argument
    # preserves trailing misplaced options, while a `phase-loop` line inside a multiline
    # `printf` string is data rather than a shell invocation.
    multiline_quote_doc = (
        "```bash\n"
        'phase-loop dry-run --allow-cross-phase-dirty "ci\n'
        'dev" --phase-scheduler concurrent\n'
        "printf 'header\n"
        "phase-loop status --json --closeout-mode manual\n"
        "'\n"
        "```\n"
    )
    multiline_quote_hits = list(_extract_phase_loop_invocations(multiline_quote_doc))
    assert multiline_quote_hits == [
        (
            2,
            [
                "dry-run",
                "--allow-cross-phase-dirty",
                "ci\ndev",
                "--phase-scheduler",
                "concurrent",
            ],
        )
    ]
    assert _parse_phase_loop_argv(parser, multiline_quote_hits[0][1]) is not None

    # Inline scanner respects Markdown block boundaries (ATX headings, Setext headings,
    # wrapped blockquote code spans, and wrapped paragraph code spans) and resolves
    # global-only options against EACH span's own subcommand.
    drifted_inline = (
        "### Note about a stray backtick `\n"
        "### Run `phase-loop status --json --closeout-mode manual`\n"
        "\n"
        "Setext title with stray backtick `\n"
        "===\n"
        "Run `phase-loop status --json --closeout-mode manual`.\n"
        "\n"
        "> Run `phase-loop status --json\n"
        "> --closeout-mode manual` inside a quote.\n"
        "\n"
        "> Lazy `phase-loop status --json\n"
        "--closeout-mode manual` continuation.\n"
        "\n"
        "    `phase-loop status --json --closeout-mode manual`\n"
        "\n"
        "Intro.\n"
        ">     `phase-loop status --json --closeout-mode manual`\n"
        "\n"
        "Run `uv` to launch phase-loop with `phase-loop status --json --closeout-mode manual`.\n"
        "Or wrapped `phase-loop status --json\n"
        "--closeout-mode manual` across a soft break.\n"
        "Or `phase-loop dry-run --phase-scheduler concurrent --json`.\n"
        "Or `phase-loop advisor-board <artifact> --closeout-mode manual`.\n"
        "Or `phase-loop advisor-board --json <artifact> --closeout-mode manual`.\n"
        "Or `phase-loop advisor-board --json <artifact> --closeout-mode=manual`.\n"
        "Skip <!-- `phase-loop status --json --closeout-mode manual` --> and catch `phase-loop status --json --closeout-mode manual`.\n"
        "<!-- `phase-loop status --json --closeout-mode manual` -->\n"
        "After block comment `phase-loop dry-run --phase-scheduler concurrent --json`.\n"
    )
    inline_hits = list(_extract_inline_global_option_invocations(drifted_inline, parser))
    assert inline_hits == [
        (2, ["status", "--json", "--closeout-mode", "manual"]),
        (6, ["status", "--json", "--closeout-mode", "manual"]),
        (8, ["status", "--json", "--closeout-mode", "manual"]),
        (11, ["status", "--json", "--closeout-mode", "manual"]),
        (19, ["status", "--json", "--closeout-mode", "manual"]),
        (20, ["status", "--json", "--closeout-mode", "manual"]),
        (22, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
        (23, ["advisor-board", "<artifact>", "--closeout-mode", "manual"]),
        (24, ["advisor-board", "--json", "<artifact>", "--closeout-mode", "manual"]),
        (25, ["advisor-board", "--json", "<artifact>", "--closeout-mode=manual"]),
        (26, ["status", "--json", "--closeout-mode", "manual"]),
        (28, ["dry-run", "--phase-scheduler", "concurrent", "--json"]),
    ]
    for _, argv in inline_hits:
        assert _parse_phase_loop_argv(parser, argv) is not None


def test_v11_roadmap_verification_examples_parse_with_global_option_ordering() -> None:
    """Every concrete ``phase-loop`` command in ``specs/phase-plans-v11.md`` parses,
    including the ``--phase-scheduler concurrent`` verification example."""
    v11 = REPO_ROOT / "specs" / "phase-plans-v11.md"
    if not v11.is_file():
        pytest.skip("specs/phase-plans-v11.md absent outside repository/Gate A tree")

    parser = build_parser()
    text = v11.read_text(encoding="utf-8")
    invocations = list(_extract_phase_loop_invocations(text))
    assert invocations, "expected at least one concrete phase-loop example in specs/phase-plans-v11.md"

    saw_phase_scheduler = False
    failures: list[str] = []
    for lineno, argv in invocations:
        if any(t == "--phase-scheduler" or t.startswith("--phase-scheduler=") for t in argv):
            saw_phase_scheduler = True
        err = _parse_phase_loop_argv(parser, argv)
        if err is not None:
            failures.append(f"specs/phase-plans-v11.md:{lineno}: {argv} -> {err}")
    for lineno, argv in _extract_inline_global_option_invocations(text, parser):
        err = _parse_phase_loop_argv(parser, argv)
        if err is not None:
            failures.append(f"specs/phase-plans-v11.md:{lineno} (inline): {argv} -> {err}")

    assert saw_phase_scheduler, "specs/phase-plans-v11.md must keep its --phase-scheduler verification example"
    assert not failures, "\n".join(failures)


@pytest.mark.skipif(
    not _is_canonical_checkout(),
    reason="requires canonical monorepo checkout (README.md, docs/, phase-loop-skills/)",
)
def test_documented_phase_loop_cli_examples_parse_cleanly() -> None:
    """All concrete fenced ``phase-loop`` invocations (and inline global-option spans)
    in active docs & skills parse cleanly."""
    parser = build_parser()
    targets: list[Path] = [REPO_ROOT / "README.md"]
    targets.extend(sorted((REPO_ROOT / "docs").rglob("*.md")))
    targets.extend(sorted((REPO_ROOT / "phase-loop-skills").rglob("*.md")))

    checked = 0
    failures: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, argv in _extract_phase_loop_invocations(text):
            checked += 1
            err = _parse_phase_loop_argv(parser, argv)
            if err is not None:
                rel = path.relative_to(REPO_ROOT)
                failures.append(f"{rel}:{lineno}: {argv} -> {err}")
        for lineno, argv in _extract_inline_global_option_invocations(text, parser):
            checked += 1
            err = _parse_phase_loop_argv(parser, argv)
            if err is not None:
                rel = path.relative_to(REPO_ROOT)
                failures.append(f"{rel}:{lineno} (inline): {argv} -> {err}")

    assert checked >= 20, f"expected >=20 concrete documented phase-loop commands, saw {checked}"
    assert not failures, "\n".join(failures)
