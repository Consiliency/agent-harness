"""Whether this codex CLI accepts the jailed Codex seat's argv (SEATS CODEX, IF-0-CODEX-1).

The jailed argv uses a fixed set of ``codex exec`` options, one ``--sandbox`` value and a
list of ``--disable`` features. :func:`codex_cli_shape_problem` reads the CLI's own
``codex exec --help`` and ``codex features list`` text and names every part of that argv
this CLI does not accept. ``None`` means the CLI accepts all of it.

On the jailed route this check replaces the ``codex sandbox`` shape binding
(agent-harness#1472). The Codex admission gate reports a miss as ``codex_seat_cli_shape``
(IF-0-CODEX-5); the non-brokered route keeps the agent-harness#1469 probe. Nothing here
runs the CLI: the caller supplies both texts.
"""

from __future__ import annotations

import re

__all__ = [
    "CLI_SHAPE_CODE",
    "JAILED_CODEX_DISABLED_FEATURES",
    "JAILED_CODEX_EXEC_OPTIONS",
    "JAILED_CODEX_SANDBOX",
    "codex_cli_shape_problem",
]

#: The IF-0-CODEX-5 code a shape miss refuses with.
CLI_SHAPE_CODE = "codex_seat_cli_shape"

#: Every ``codex exec`` option the jailed argv passes, in argv order, as
#: ``(long name, short alias or None, takes a value)``. The argv writes ``-c`` in its short
#: form, so that alias must be declared too.
JAILED_CODEX_EXEC_OPTIONS: tuple[tuple[str, str | None, bool], ...] = (
    ("--disable", None, True),
    ("--ignore-user-config", None, False),
    ("--ignore-rules", None, False),
    ("--ephemeral", None, False),
    ("--json", None, False),
    ("--cd", None, True),
    ("--skip-git-repo-check", None, False),
    ("--sandbox", None, True),
    ("--config", "-c", True),
    ("--model", None, True),
    ("--output-last-message", None, True),
)
#: The options the jailed argv passes right before ``exec`` and before ``-``, the prompt. One
#: that took several values would take that word too.
_BEFORE_A_WORD = ("--disable", "--output-last-message")

#: The one ``--sandbox`` value the jailed argv passes: the codex inner sandbox is off and
#: the seat jail is the boundary (OD-4).
JAILED_CODEX_SANDBOX = "danger-full-access"

#: IF-0-CODEX-1: ``panel_invoker._BROKER_CODEX_DISABLED_FEATURES`` minus ``shell_tool`` and
#: ``code_mode_host``, plus ``daemon_auto_start`` and ``plugin_discovery_prefetch``. A
#: feature this CLI does not list makes it exit before the turn (``Unknown feature flag``).
JAILED_CODEX_DISABLED_FEATURES: tuple[str, ...] = (
    "auth_elicitation",
    "apps",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "image_generation",
    "computer_use",
    "in_app_browser",
    "in_app_local_automation",
    "goals",
    "guardian_approval",
    "memories",
    "multi_agent",
    "hooks",
    "plugins",
    "plugin_sharing",
    "remote_plugin",
    "shell_snapshot",
    "skill_mcp_dependency_install",
    "skill_search",
    "tool_call_mcp_elicitation",
    "tool_suggest",
    "unified_exec",
    "view_image",
    "workspace_dependencies",
    "daemon_auto_start",
    "plugin_discovery_prefetch",
)

# An option's line in CLI help: an optional short alias, then its long names.
_OPTION = re.compile(r"^\s+(?:(-\w),?\s+)?(--[\w-]+(?:,\s*--[\w-]+)*)(?=\s|=|\[=|$)")
# One value after the names: ``<X>``, ``=<X>``, ``[X]`` or ``[=<X>]``, with ``...`` for several.
_VALUE = re.compile(r" *(=?(?:<[^<>\n]*>|\[[^\[\]\s:]*\])(?:\.\.\.)?)")
# What may come after the values: the end of the line; a remark, such as ``(beta)`` or
# ``[default: none]``; or, after two spaces, a description. A bracket that never closes is neither.
_CLOSED = r"(?:[^\[\]]|\[[^\[\]]*\])*+\]"  # The rest of a bracket, which may hold others.
_VALUES_END = re.compile(
    rf" *(?:$|\(|\[[^\[\]\s:]*(?::| (?! )){_CLOSED})|  +(?! |[<=]|\[(?!{_CLOSED}))", re.MULTILINE)
# One ``codex features list`` row: name, stage (one or two words), enabled.
_FEATURE = re.compile(r"^(?P<name>[a-z0-9][a-z0-9_.]*)[ \t]+\S(?:.*\S)?[ \t]+(?:true|false)$")


def _declaration_columns(matches) -> tuple[int, int]:
    """Return the deepest indents at which long-only and short-form declarations start.

    Wrapped prose can begin with an option reference, such as ``-c, --config``. Help
    layouts put it deeper than every declaration, so it cannot declare an option or alias.
    Long-only names start no deeper than the long names beside a short form, which begin after
    a comma and a space, even where help leaves the comma out.
    """
    found = [match for match in matches if match]
    short = min((match.start(1) for match in found if match[1]), default=None)
    beside = max((max(match.start(2), match.end(1) + 2) for match in found
                  if match[1] and match.start(1) == short), default=None)
    long_only = min((match.start(2) for match in found if not match[1]), default=beside)
    if long_only is None:
        return 0, 0
    if short is None or short > long_only:
        return long_only, 0
    return min(long_only, beside), short


def option_declarations(text: str, pattern: re.Pattern[str]) -> list[tuple[re.Match[str], list[str]]]:
    """Return each option declaration in CLI help with its lines.

    ``pattern`` matches a declaration line: group 1 is the short alias, group 2 the long
    name. An unindented line or another option ends a declaration. Deeper lines describe it.
    """
    lines = [line.expandtabs() for line in text.splitlines()]
    matches = [pattern.match(line) for line in lines]
    long_column, short_column = _declaration_columns(matches)
    declarations: list[tuple[re.Match[str], list[str]]] = []
    current: list[str] | None = None
    for line, match in zip(lines, matches):
        indent = len(line) - len(line.lstrip())
        if match and indent <= (short_column if match[1] else long_column):
            current = [line]
            declarations.append((match, current))
        elif line and (indent == 0 or (line.lstrip().startswith("-") and indent <= long_column)):
            current = None
        elif current is not None:
            current.append(line)
    return declarations


def _with_bullet(line: str) -> str:
    """``line`` with the number it begins with, as in ``1. low``, written as a bullet."""
    number = _NUMBER.match(line, len(line) - len(line.lstrip()))
    return line if number is None else line[:number.start()] + "-".ljust(len(number[0])) + line[number.end():]


def declared_options(text: str) -> tuple[dict[str, tuple[str, list[str]]], dict[str, str]]:
    """Each long option in CLI help, with what follows its name and the lines of its description;
    and the long name of each short alias."""
    declarations: dict[str, tuple[str, list[str]]] = {}
    shorts: dict[str, str] = {}
    for match, lines in option_declarations(text, _OPTION):
        lines = [lines[0][match.end():], *lines[1:]]
        declaration = "\n".join(lines), [_with_bullet(line.rstrip()) for line in lines]
        for name in re.split(r",\s*", match[2]):
            declarations.setdefault(name, declaration)
            if match[1]:
                shorts.setdefault(match[1], name)
    return declarations, shorts


_REFERENCE = re.compile(r"(?<![\w-])(?:--[\w-]++|-\w(?![\w-]))(?:(?:=|\s++)[\"'`]?\w[\w-]*+)?")
_WORD = re.compile(r"(?<![\w-])(?!default\s*+:)[\w-]++", re.IGNORECASE)
_LABEL = re.compile(r"(?:([(\[])\s*+)?\b(?:choices|possible\s++values)\s*+:", re.IGNORECASE)
MARK = "[-*+•‣▪◦·–—] "  # A bullet. ``declared_options`` writes a list's numbers as one.
_NUMBER = re.compile(r"(?<!\S)(\d\d?[.)]|[a-z]\))(?= +[\"'`]?[a-z])")
_BULLET = re.compile(rf"\s*{MARK} *[\"'`]?([\w-]+)")
# Where a sentence ends: at its mark, at a blank line, or before a capitalised word or a heading that
# follows a parenthesis and two spaces or begins a line. After a comma the sentence goes on.
# These patterns read text whose brackets are masked: see ``_masked``.
_HEADING = r"[A-Z](?:[^\n:\0]|\0++){0,100}+:"
_BEGINS = rf"(?=[A-Z][a-z ]|{_HEADING})"
_SENTENCE = re.compile(
    rf"(?<!e\.g)(?<!i\.e)[.?!](?=\s|$)|(?<=\))  ++{_BEGINS}|(?<!,)\n *+{_BEGINS}|\n *\n")
_BULLET_LINE = re.compile(rf"\n *+(?={MARK})")
_LIST_ENDS = re.compile(rf"\s*+(?:{MARK} *)?{_HEADING}")


def without_references(text: str) -> str:
    """``text`` without the other options it refers to and their values."""
    return _REFERENCE.sub(" ", text)


def choice_words(text: str) -> list[str]:
    """The words that help could mean as choices: not the label ``default:``, nor another
    option it refers to, with its value."""
    return _WORD.findall(without_references(text))


def _masked(text: str) -> str:
    """``text``, as long as before, with NULs for what is inside brackets that close."""
    opened, pairs = [], []
    for mark in re.finditer(r"[()\[\]]", text):
        if mark[0] in "([":
            opened.append(mark.end())
        elif opened:
            start = opened.pop()
            while pairs and pairs[-1][0] > start:
                pairs.pop()
            pairs.append((start, mark.start()))
    parts, end = [], 0
    for start, close in pairs:
        parts += text[end:start], "\0" * (close - start)
        end = close
    return "".join([*parts, text[end:]])


def _split(pattern: re.Pattern[str], text: str) -> list[str]:
    """``text`` split where ``pattern`` matches outside brackets."""
    parts, begin = [], 0
    for end in pattern.finditer(_masked(text)):
        parts.append(text[begin:end.start()])
        begin = end.end()
    return [*parts, text[begin:]]


def sentences(text: str) -> list[str]:
    return _split(_SENTENCE, text.strip())


def _bulleted_words(text: str) -> set[str]:
    """What each bullet of a list begins with. The bullets of one list are indented alike. It ends
    at a heading, or at a new paragraph or a bullet that is not indented further. A bullet that
    ends with a colon is a heading unless an indented description follows."""
    words, indent, after_blank, start, masked = set(), None, False, 0, _masked(text)
    lines = text.split("\n")
    columns = [len(line) - len(line.lstrip()) for line in lines]
    for number, (line, column) in enumerate(zip(lines, columns)):
        in_brackets = start and masked[start - 1] == "\0"
        outside = masked[start:start + len(line)]
        start += len(line) + 1
        bullet, ends = _BULLET.match(line), _LIST_ENDS.match(outside)
        if outside.endswith(":") and not (bullet and max(columns[number + 1:number + 2], default=0) > column):
            ends = True
        if not line or in_brackets or (indent is not None and column > indent):
            pass  # It describes a bullet.
        elif bullet and column == (column if indent is None else indent) and not ends:
            words.add(bullet[1])
            indent = column if number else None  # The label's own line does not show it.
        elif bullet or ends or after_blank:
            break
        after_blank = not line
    return words


def labelled_choices(lines: list[str]) -> set[str] | None:
    """The words an option's help lists under a label, or None when it has no label. A list in
    brackets that never ends has none."""
    block = "\n".join(lines)
    label = _LABEL.search(block)
    if label is None:
        return None
    listed = block[label.end():]
    if label[1]:
        depth, close = 1, {"(": ")", "[": "]"}[label[1]]
        for mark in re.finditer(r"[()]" if close == ")" else r"[\[\]]", listed):
            depth += -1 if mark[0] == close else 1
            if not depth:
                break
        else:
            return set()
        listed = listed[:mark.start()]
    if _BULLET.match(listed):
        return _bulleted_words(listed)
    # A list that is not bulleted ends where bullets begin.
    return set(choice_words(listed if label[1] else _split(_BULLET_LINE, sentences(listed)[0])[0]))


def value_problem(declaration: str, *, takes_value: bool, before_a_word: bool, joined: bool = False) -> str | None:
    """How help declares an option otherwise than a command writes it, or None. ``declaration``
    is what follows its name. The command writes it with one value or none (``takes_value``),
    after a space or ``joined`` by ``=``, and ``before_a_word`` when what comes next is not an
    option: an optional or a further value would take that word."""
    values, end = [], 0
    while match := _VALUE.match(declaration, end):
        values.append(match[1])
        end = match.end()
    if not _VALUES_END.match(declaration, end):
        return "with a value that cannot be read"
    if not takes_value:
        takes_a_word = any(not value.startswith("[=") for value in values)
        required = any(not value.startswith("[") for value in values)
        return "with a value" if required or (takes_a_word and before_a_word) else None
    if not values:
        return "without a value"
    first, *more = values
    if any(not value.startswith("[") for value in more):
        return "with several values"
    if joined:
        return None
    if first.startswith(("=", "[=")):
        return "with a value only after ="
    return "with several values" if (more or "..." in first) and before_a_word else None


def _features(features: str) -> frozenset[str]:
    return frozenset(
        match["name"] for line in features.splitlines()
        if (match := _FEATURE.match(line.strip())) is not None
    )


def codex_cli_shape_problem(exec_help: str, features: str) -> str | None:
    """``None`` when ``codex exec --help`` (``exec_help``) and ``codex features list``
    (``features``) accept the jailed argv; otherwise every missing option, alias, value
    or feature, named, in argv order."""
    options, shorts = declared_options(exec_help if isinstance(exec_help, str) else "")
    listed = _features(features if isinstance(features, str) else "")
    if not options:
        return "codex exec --help lists no options"
    problems: list[str] = []
    for long, short, takes_value in JAILED_CODEX_EXEC_OPTIONS:
        declared = options.get(long)
        if declared is None:
            problems.append(f"codex exec --help lists no {long} option")
            continue
        if short is not None and shorts.get(short) != long:
            problems.append(f"codex exec --help lists no {short} alias for {long}")
        problem = value_problem(declared[0], takes_value=takes_value, before_a_word=long in _BEFORE_A_WORD)
        if problem is not None:
            problems.append(f"codex exec --help lists {long} {problem}")
    sandbox = options.get("--sandbox")
    if sandbox is not None:
        if JAILED_CODEX_SANDBOX not in (labelled_choices(sandbox[1]) or ()):
            problems.append(f"codex exec --help lists no --sandbox value {JAILED_CODEX_SANDBOX}")
    if not listed:
        problems.append("codex features list lists no features")
    else:
        problems.extend(
            f"codex features list lists no {name} feature"
            for name in JAILED_CODEX_DISABLED_FEATURES if name not in listed)
    return "; ".join(problems) if problems else None
