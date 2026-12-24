"""Local command-surface observations for owned provider transports."""

from __future__ import annotations

import math
import os
import re
import selectors
import stat
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256

from .executable_dependency import checked_reads
from .seat_codex_cli_shape import _features, codex_cli_shape_problem, option_declarations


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


#: The events and the earliest deadline of the operations a launch belongs to.
_LAUNCH_LIMITS: ContextVar = ContextVar("_LAUNCH_LIMITS", default=((), math.inf))


@contextmanager
def launch_ended_by(event, *, deadline_at=None):
    """A check made here also ends when ``event`` is set, or at ``deadline_at``. A broker or
    president sets the event when it stops waiting for its seat, before it cancels the
    seat's latch: a launch holds the latch while its CLI is checked."""
    events, earliest = _LAUNCH_LIMITS.get()
    token = _LAUNCH_LIMITS.set((
        (*events, event), earliest if deadline_at is None else min(earliest, deadline_at)))
    try:
        yield
    finally:
        _LAUNCH_LIMITS.reset(token)


class _AnySet:
    def __init__(self, events):
        self.events = events

    def is_set(self) -> bool:
        return any(event.is_set() for event in self.events)


class Discovery:
    """Spend one monotonic budget across all observations for a launch."""

    output_limit = 256 * 1024

    def __init__(self, *, deadline_at=None, cancel=None, timeout_s=15):
        started = time.monotonic()
        events, launch_deadline_at = _LAUNCH_LIMITS.get()
        limit = min(started + timeout_s, launch_deadline_at)
        self.deadline_at = limit if deadline_at is None else min(limit, deadline_at)
        self.timeout_s = max(0, self.deadline_at - started)
        self.requested_cancel = cancel
        self.cancel = _AnySet([*events, *([] if cancel is None else [cancel])]) if events else cancel

    def remaining(self) -> float:
        # An operation that ended because its time ran out is reported as that.
        if self.requested_cancel is not None and self.requested_cancel.is_set():
            raise CompatibilityUnavailable("cancelled")
        left = self.deadline_at - time.monotonic()
        if left <= 0:
            raise CompatibilityTimedOut(self.timeout_s)
        if self.cancel is not None and self.cancel.is_set():
            raise CompatibilityUnavailable("cancelled")
        return left

    @contextmanager
    def covering(self):
        """Hold a whole check to this budget: its preparation, each read that verifies a
        dependency again, its commands and the parsing of what they print. However it ends,
        a spent budget or a cancellation is what is reported, and no further CLI starts. A
        short step already under way may finish first.

        One failure comes first: a provider process that could not be proven gone always
        reaches the launch, even from under a later cleanup error."""
        from .panel_invoker import unproven_teardown

        handled = sys.exception()
        with checked_reads(self.remaining):
            self.remaining()
            try:
                yield
            except Exception as exc:
                fatal = unproven_teardown(exc, handled)
                if fatal is not None:
                    raise fatal
                self.remaining()
                raise
            self.remaining()

    def capture(self, process: "subprocess.Popen[bytes]") -> tuple[bytes, bytes]:
        """Drain both pipes without accumulating more than the observation cap."""
        stdout, stderr = bytearray(), bytearray()
        with selectors.DefaultSelector() as selector:
            for pipe, buffer in ((process.stdout, stdout), (process.stderr, stderr)):
                selector.register(pipe, selectors.EVENT_READ, buffer)
            while selector.get_map():
                for key, _ in selector.select(min(0.1, self.remaining())):
                    self.remaining()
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


# Whether each option in a Claude or Codex review command is written with a value. agy's help
# does not say which of its options take one, so its commands are not checked for this.
_WITHOUT_VALUE = frozenset("""
    --print --verbose --dangerously-skip-permissions --ax-screen-reader --safe-mode --no-chrome
    --strict-mcp-config --disable-slash-commands --no-session-persistence
    --json --ephemeral --ignore-user-config --ignore-rules --strict-config --skip-git-repo-check
    --dangerously-bypass-approvals-and-sandbox
""".split())
_WITH_VALUE = frozenset("""
    --input-format --output-format --plugin-dir --settings --setting-sources --agents --mcp-config
    --tools --allowedTools --disallowedTools --permission-mode --permission-prompts --add-dir
    --model --effort --json-schema --session-id --name
    --cd --config --sandbox --output-schema --output-last-message --disable --enable
    --ask-for-approval
""".split())


def _choices(lines: list[str]) -> set[str] | None:
    """The values an option's help lists, or None when it lists none."""
    block = " ".join(lines)
    # Claude wraps labelled choices. Codex labels possible values, on one line or one per line.
    if label := re.search(r"\(choices:|\[possible values:", block):
        end = block.find(")" if label[0].startswith("(") else "]", label.end())
        if end == -1:
            raise CompatibilityUnavailable("transport")
        return {item.strip(' "') for item in re.split(r"[,|]", block[label.end():end])}
    if "Possible values:" in lines:
        listed = lines[lines.index("Possible values:") + 1:]
        return {item[1] for line in listed if (item := re.match(r"- ([\w-]+)(?::|$)", line))}
    return None


def _framing_choices(lines: list[str]) -> set[str]:
    if (choices := _choices(lines)) is not None:
        return choices
    # agy lists formats inline.
    declaration = re.sub(r"^<[^>]+>\s*", "", lines[0])
    inline = re.match(
        r"(?:(?:Input|Output) format(?: for print mode)?\s*)?"
        r"\(([\w-]+(?:\s*[,|]\s*[\w-]+)*)\)", declaration,
    )
    if inline:
        return set(re.split(r"\s*[,|]\s*", inline[1]))
    if re.fullmatch(r"[\w-]+(?:\s*[,|]\s*[\w-]+)*", declaration):
        return set(re.split(r"\s*[,|]\s*", declaration))
    raise CompatibilityUnavailable("transport")


def _control_choices(lines: list[str]) -> set[str] | None:
    if (choices := _choices(lines)) is not None:
        return choices
    # agy ends the description with them.
    inline = re.search(r"\(([\w-]+(?:\s*[,|]\s*[\w-]+)+)\)", " ".join(lines))
    return set(re.split(r"\s*[,|]\s*", inline[1])) if inline else None


def require_options(observation: Observation, options, *, framing=(), controls=(),
                    values=True, alias: tuple[str, str] | None = None) -> None:
    """Check the ``options`` a command passes against CLI help.

    Every long option, and ``alias``, must be declared. Unless ``values`` is false, each must
    take a value, or none, as the command writes it. The help must list the value of each
    ``framing`` option, and of each ``controls`` option if it lists any for that option."""
    declarations: dict[str, tuple[str, list[str]]] = {}
    shorts: dict[str, str] = {}
    for match, lines in option_declarations(observation.text, _OPTION_LINE):
        rest = lines[0][match.end():]
        declaration = rest, [rest.strip(), *(line.strip() for line in lines[1:])]
        for name in re.split(r",\s*", match[2]):
            declarations.setdefault(name, declaration)
            if match[1]:
                shorts.setdefault(match[1], name)
    if not declarations:
        raise CompatibilityUnavailable("malformed")
    if alias and shorts.get(alias[1]) != alias[0]:
        raise CompatibilityUnavailable("capability")
    options = [(shorts.get(option, option), value) for option, value in options]
    if any(option.startswith("--") and option not in declarations for option, _ in options):
        raise CompatibilityUnavailable("capability")
    for option, value in options:
        placeholder = re.match(r"[ =]?([<\[])", declarations[option][0]) if option in declarations else None
        if values and option in _WITH_VALUE and not placeholder:
            raise CompatibilityUnavailable("transport")
        # An optional value is harmless unless it would take the word that follows.
        if values and option in _WITHOUT_VALUE and placeholder and (
                placeholder[1] == "<" or value == "-" or (value and not value.startswith("-"))):
            raise CompatibilityUnavailable("transport")
        if option in framing and value not in _framing_choices(declarations[option][1]):
            raise CompatibilityUnavailable("transport")
        if option in controls and (choices := _control_choices(declarations[option][1])) is not None:
            if "manual" in choices:  # Claude still accepts its older name, but no longer lists it.
                choices.add("default")
            if option == "--effort" and value:  # Claude ignores its case and spacing.
                value = value.strip().lower()
            if value not in choices:
                raise CompatibilityUnavailable("transport")


def route_options(argv) -> list[tuple[str, str | None]]:
    """The options ``argv`` passes, in order, with their values. After ``--`` there are none."""
    argv = list(argv)
    if "--" in argv:
        argv = argv[:argv.index("--")]
    options = []
    for arg, following in zip(argv, [*argv[1:], None]):
        flag, equals, value = arg.partition("=")
        if re.fullmatch(r"--[\w-]+|-[A-Za-z]", flag):
            options.append((flag, value if equals else following))
        elif re.match(r"-[A-Za-z]", arg):  # A short option with its value attached.
            options.append((arg[:2], arg[2:]))
    return options


def require_agy(observation: Observation, argv) -> None:
    # agy's help does not say which options take a value.
    framing = ("--input-format", "--output-format")
    options = [(flag, value) for flag, value in route_options(argv)
               if flag.startswith("--") and flag not in framing]
    require_options(observation, [*options, *((flag, "stream-json") for flag in framing)],
                    framing=framing, controls=("--mode",), values=False)


def require_claude(observation: Observation, argv) -> None:
    options = route_options(argv)
    framing = ("--input-format", "--output-format")
    if any(flag in framing and value not in {"text", "json", "stream-json"} for flag, value in options):
        raise CompatibilityUnavailable("transport")
    require_options(observation, options, framing=framing,
                    controls=("--permission-mode", "--permission-prompts", "--effort"),
                    alias=("--print", "-p") if "-p" in dict(options) else None)


ACTIONS = {
    "cancelled": "retry the cancelled provider compatibility check",
    "timed_out": "retry the provider compatibility check",
    "malformed": "check the selected provider transport's local discovery response",
    "transport": "check the selected provider transport",
    "capability": "report the missing capability in the current provider channel build",
    "subject_changed": "retry with the current provider executable",
    "staging": "set PHASE_LOOP_SANDBOX_STAGING_DIR to a private directory with free space "
               "where programs may run",
}


def _named_features(options) -> set[str]:
    """The Codex features a command turns on or off. A name inside a feature's own table may
    be one of its settings, so it is not one of these."""
    named = {value for flag, value in options if flag in ("--enable", "--disable") and value}
    for flag, value in options:
        if flag in ("-c", "--config") and value:
            try:
                features = tomllib.loads(value).get("features")
            except tomllib.TOMLDecodeError:  # Codex reads such a value as plain text.
                continue
            if isinstance(features, dict):
                named.update(features)
    return named


def require_owned_codex(top_help: Observation, exec_help: Observation, features: Observation, argv) -> None:
    # ``codex`` and ``codex exec`` each declare the options written after them.
    argv = list(argv)
    split = argv.index("exec") if "exec" in argv else 0
    before, after = route_options(argv[:split]), route_options(argv[split:])
    for observation, options in ([(top_help, before)] if before else []) + [(exec_help, after)]:
        require_options(observation, options, framing=("--sandbox",), controls=("--ask-for-approval",),
                        alias=("--config", "-c") if "-c" in dict(options) else None)
    # Codex refuses a feature it does not list.
    if not _named_features(before + after) <= _features(features.text):
        raise CompatibilityUnavailable("capability")


_BINDS = frozenset({"--ro-bind", "--ro-bind-try", "--bind", "--bind-try"})


class PathSubject:
    """An executable a launch binds by path, and the private copy that is both checked and run.
    Calling it checks the path still names that file and the launch may continue:
    ``interrupted`` raises when it was cancelled or its deadline has passed. ``holder`` makes
    the private directory the copy goes in, which outlives the seat. ``sha256`` is the digest
    the copy must have, when the caller verified one."""

    def __init__(self, path, holder, interrupted=lambda: None, *, sha256=None):
        self.path = path
        self.holder = holder
        self.interrupted = interrupted
        self.sha256 = sha256
        self._held = None
        self._identity = self._identify()

    def _identify(self, fd=None):
        try:
            if not os.path.isabs(self.path):
                raise CompatibilityUnavailable("subject_changed")
            info = os.fstat(fd) if fd is not None else os.stat(self.path, follow_symlinks=False)
        except OSError as exc:
            raise CompatibilityUnavailable("subject_changed") from exc
        if not stat.S_ISREG(info.st_mode):
            raise CompatibilityUnavailable("subject_changed")
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def __call__(self, fd=None):
        try:
            if self._identify(fd) != self._identity:
                raise CompatibilityUnavailable("subject_changed")
        finally:
            self.interrupted()  # Reported over a change seen after the launch has ended.

    def copy(self) -> str:
        """The private copy of the file, which an update of the CLI does not reach."""
        if self._held is not None:
            return self._held
        try:
            source = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError as exc:
            raise CompatibilityUnavailable("subject_changed") from exc
        try:
            self(source)
            try:
                held = os.path.join(self.holder(), "provider")
                image = os.open(held, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o500)
                try:
                    while self.interrupted() or os.sendfile(image, source, None, 1 << 26):
                        pass
                    os.fchmod(image, 0o555)
                finally:
                    os.close(image)
            except CompatibilityUnavailable:  # Also an OSError.
                raise
            except OSError as exc:
                raise CompatibilityUnavailable("staging") from exc
            self(source)  # Unchanged while it was copied.
            if self.sha256 is not None:
                digest = sha256()
                with open(held, "rb") as image:
                    while chunk := self.interrupted() or image.read(1 << 24):
                        digest.update(chunk)
                if digest.hexdigest() != self.sha256:
                    raise CompatibilityUnavailable("subject_changed")
            self._held = held
            return held
        finally:
            os.close(source)


def _execution_mount(prefix, command, subject):
    """The mount ``command`` runs ``subject`` from: its index in ``prefix`` and the word that
    names it. Other mounts of the same file are inputs, not the program."""
    real = os.path.realpath(subject.path)
    for word in command:
        for index in range(len(prefix) - 3, -1, -1):  # the last mount over a path is the visible one
            flag, source, destination = prefix[index:index + 3]
            if flag not in _BINDS or not (word + "/").startswith(destination + "/"):
                continue
            if os.path.realpath(source + word[len(destination):]) == real:
                return index, word
            break
    if _BINDS.isdisjoint(prefix):
        return None  # No sandbox mounts to hold it in.
    raise CompatibilityUnavailable("subject_changed")


def held_prefix(prefix, command, subject):
    """``prefix`` with a :class:`PathSubject` mounted from its private copy.

    Discovery and the launch both run that copy. Bubblewrap opens its bind sources after the
    spawn, when an update could already have changed the file. The copy takes the program's
    own place, so the seat's mounts, and the path the program finds itself at, are those of a
    launch without it. A subject with its own held projection needs no copy."""
    mount = _execution_mount(prefix, command, subject) if isinstance(subject, PathSubject) else None
    if mount is None:
        return prefix
    index, word = mount
    # A program inside a mounted folder (vendored Codex) is covered there.
    end = index if prefix[index + 2] == word else index + 3
    return [*prefix[:end], "--ro-bind", subject.copy(), word, *prefix[index + 3:]]


# The jailed route keeps to these two: a qualification window allows it two starts.
CODEX_COMMANDS = (("exec", "--help"), ("features", "list"))
OWNED_CODEX_COMMANDS = (("--help",), *CODEX_COMMANDS)


def observe_commands(commands, *, discovery, invoke, revalidate):
    observations = {}
    for args in commands:
        discovery.remaining()
        revalidate()
        discovery.remaining()
        if args not in observations:
            process = invoke(args)
            discovery.remaining()
            observations[args] = observed_help(
                process.returncode, process.stdout, getattr(process, "stderr", "") or "",
            )
    discovery.remaining()
    revalidate()
    discovery.remaining()
    return [observations[args] for args in commands]
