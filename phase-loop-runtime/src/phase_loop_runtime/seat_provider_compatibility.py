"""Local command-surface observations for owned provider transports."""

from __future__ import annotations

import os
import re
import selectors
import subprocess
import time
from dataclasses import dataclass
from hashlib import sha256

from .seat_codex_cli_shape import codex_cli_shape_problem


class CompatibilityUnavailable(OSError):
    """A fixed diagnostic from local discovery."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class CompatibilityTimedOut(CompatibilityUnavailable, subprocess.TimeoutExpired):
    def __init__(self, timeout_s):
        CompatibilityUnavailable.__init__(self, "timed_out")
        subprocess.TimeoutExpired.__init__(self, "provider compatibility check", timeout_s)

    def __str__(self):
        return self.reason


@dataclass(frozen=True)
class Observation:
    text: str

    @property
    def sha256(self) -> str:
        return sha256(self.text.encode()).hexdigest()


class Discovery:
    """Spend one monotonic budget across all observations for a launch."""

    output_limit = 256 * 1024

    def __init__(self, *, deadline_at=None, cancel=None, timeout_s=15):
        started = time.monotonic()
        limit = started + timeout_s
        self.deadline_at = limit if deadline_at is None else min(limit, deadline_at)
        self.timeout_s = max(0, self.deadline_at - started)
        self.cancel = cancel

    def remaining(self) -> float:
        if self.cancel is not None and self.cancel.is_set():
            raise CompatibilityUnavailable("cancelled")
        left = self.deadline_at - time.monotonic()
        if left <= 0:
            raise CompatibilityTimedOut(self.timeout_s)
        return left

    def capture(self, process: "subprocess.Popen[bytes]") -> tuple[bytes, bytes]:
        """Drain both pipes without accumulating more than the observation cap."""
        stdout, stderr = bytearray(), bytearray()
        with selectors.DefaultSelector() as selector:
            for pipe, buffer in ((process.stdout, stdout), (process.stderr, stderr)):
                selector.register(pipe, selectors.EVENT_READ, buffer)
            while selector.get_map():
                for key, _ in selector.select(min(0.1, self.remaining())):
                    chunk = os.read(key.fd, min(8192, self.output_limit + 1 - len(stdout) - len(stderr)))
                    if not chunk:
                        selector.unregister(key.fd)
                        continue
                    key.data.extend(chunk)
                    if len(stdout) + len(stderr) > self.output_limit:
                        raise CompatibilityUnavailable("malformed")
        while process.poll() is None:
            wait_s = min(0.1, self.remaining())
            try:
                process.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                continue
        self.remaining()
        return bytes(stdout), bytes(stderr)


def observed_help(returncode: int, stdout: bytes | str, stderr: bytes | str = "") -> Observation:
    if returncode:
        raise CompatibilityUnavailable("transport")
    try:
        text = "".join(part.decode("utf-8") if isinstance(part, bytes) else part
                       for part in (stdout, stderr))
    except UnicodeError:
        raise CompatibilityUnavailable("malformed") from None
    if not text.strip() or "\0" in text or len(text.encode()) > Discovery.output_limit:
        raise CompatibilityUnavailable("malformed")
    return Observation(text)


def require_codex(exec_help: Observation, features: Observation) -> None:
    if codex_cli_shape_problem(exec_help.text, features.text):
        raise CompatibilityUnavailable("capability")


_OPTION_LINE = re.compile(r"^\s+(?:(-\w),?\s+)?(--[\w-]+(?:,\s*--[\w-]+)*)(?=\s|=|$)")


def _declaration_columns(matches) -> tuple[int, int]:
    """Return the deepest indents at which long-only and short-form declarations start.

    Wrapped prose can begin with an option reference, such as ``-c, --config``. Help
    layouts put it deeper than every declaration, so it cannot declare an option or alias.
    Long-only names start no deeper than the long names beside a short form.
    """
    found = [match for match in matches if match]
    short = min((match.start(1) for match in found if match[1]), default=None)
    beside = min((match.start(2) for match in found if match[1] and match.start(1) == short), default=None)
    long_only = min((match.start(2) for match in found if not match[1]), default=beside)
    if long_only is None:
        return 0, 0
    if short is None or short > long_only:
        return long_only, 0
    return min(long_only, beside), short


def require_stream_options(observation: Observation, options: dict[str, str | None], *,
                           alias: tuple[str, str] | None = None) -> None:
    """Check declarations in CLI help and the framing choices listed for each option."""
    lines = [line.expandtabs() for line in observation.text.splitlines()]
    matches = [_OPTION_LINE.match(line) for line in lines]
    long_column, short_column = _declaration_columns(matches)
    declarations: dict[str, list[str]] = {}
    current: list[str] = []
    alias_found = alias is None
    for line, match in zip(lines, matches):
        indent = len(line) - len(line.lstrip())
        if match and indent <= (short_column if match[1] else long_column):
            current = [line[match.end():].strip()]
            for name in re.split(r",\s*", match[2]):
                declarations.setdefault(name, current)
                if alias == (name, match[1]):
                    alias_found = True
        elif line and (indent == 0 or (line.lstrip().startswith("-") and indent <= long_column)):
            current = []
        elif current:
            current.append(line.strip())
    if not declarations:
        raise CompatibilityUnavailable("malformed")
    if not alias_found:
        raise CompatibilityUnavailable("capability")
    for option, value in options.items():
        if option not in declarations:
            raise CompatibilityUnavailable("capability")
        if value is None:
            continue
        block = " ".join(declarations[option])
        # Claude wraps choices, Codex labels possible values, and agy lists formats inline.
        choices = re.search(r"\(choices:|\[possible values:", block)
        if choices:
            end = block.find(")" if choices[0].startswith("(") else "]", choices.end())
            if end == -1:
                raise CompatibilityUnavailable("transport")
            values = block[choices.end():end]
        else:
            declaration = re.sub(r"^<[^>]+>\s*", "", declarations[option][0])
            inline = re.match(
                r"(?:(?:Input|Output) format(?: for print mode)?\s*)?"
                r"\(([\w-]+(?:\s*[,|]\s*[\w-]+)*)\)", declaration,
            )
            if inline:
                values = inline[1]
            elif re.fullmatch(r"[\w-]+(?:\s*[,|]\s*[\w-]+)*", declaration):
                values = declaration
            else:
                raise CompatibilityUnavailable("transport")
        if value not in {item.strip(' "') for item in re.split(r"[,|]", values)}:
            raise CompatibilityUnavailable("transport")


def _route_options(argv) -> dict[str, str | None]:
    options = {}
    for index, arg in enumerate(argv):
        if arg.startswith("--"):
            flag, equals, value = arg.partition("=")
            options[flag] = value if equals else next(iter(argv[index + 1:index + 2]), None)
    return options


def require_agy(observation: Observation, argv) -> None:
    framing = {"--input-format": "stream-json", "--output-format": "stream-json"}
    flags = ("--model", "--sandbox", "--mode", "--add-dir", "--disable-slash-commands",
             "--print", "--print-timeout", "--dangerously-skip-permissions")
    used = _route_options(argv)
    require_stream_options(observation, {
        **framing, **{flag: None for flag in flags if flag in used},
    })


def require_claude(observation: Observation, argv) -> None:
    flags = (
        "--no-chrome", "--model", "--effort", "--session-id", "--resume",
        "--setting-sources", "--settings", "--strict-mcp-config", "--mcp-config", "--agents",
        "--permission-mode", "--tools", "--allowedTools", "--disallowedTools",
        "--disable-slash-commands", "--name", "--verbose", "--no-session-persistence",
    )
    used = _route_options(argv)
    required = {option: None for option in flags if option in used}
    for option in ("--input-format", "--output-format"):
        if option in used:
            value = used[option]
            if value not in {"text", "json", "stream-json"}:
                raise CompatibilityUnavailable("transport")
            required[option] = value
    if "-p" in argv or "--print" in used:
        required["--print"] = None
    require_stream_options(observation, required, alias=("--print", "-p") if "-p" in argv else None)


ACTIONS = {
    "cancelled": "retry the cancelled provider compatibility check",
    "timed_out": "retry the provider compatibility check",
    "malformed": "check the selected provider transport's local discovery response",
    "transport": "check the selected provider transport",
    "capability": "report the missing capability in the current provider channel build",
    "subject_changed": "retry with the current provider executable",
}


def require_owned_codex(exec_help: Observation, features: Observation, argv) -> None:
    from .seat_codex_cli_shape import _features

    flags = ("--disable", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--json",
             "--cd", "--skip-git-repo-check", "--sandbox", "--model", "--output-last-message",
             "--output-schema")
    required = {flag: None for flag in flags if flag in argv}
    if "-c" in argv or "--config" in argv:
        required["--config"] = None
    if "--sandbox" in argv:
        required["--sandbox"] = argv[argv.index("--sandbox") + 1]
    require_stream_options(exec_help, required, alias=("--config", "-c") if "-c" in argv else None)
    disabled = {value for flag, value in zip(argv, argv[1:]) if flag == "--disable"}
    if not disabled.issubset(_features(features.text)):
        raise CompatibilityUnavailable("capability")


CODEX_COMMANDS = (("exec", "--help"), ("features", "list"))


def observe_commands(commands, *, discovery, invoke, revalidate):
    observations = {}
    for args in commands:
        discovery.remaining()
        revalidate()
        if args not in observations:
            process = invoke(args)
            discovery.remaining()
            observations[args] = observed_help(
                process.returncode, process.stdout, getattr(process, "stderr", "") or "",
            )
    revalidate()
    return [observations[args] for args in commands]
