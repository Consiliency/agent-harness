"""Local command-surface observations for owned provider transports."""

from __future__ import annotations

import os
import re
import selectors
import stat
import subprocess
import time
from dataclasses import dataclass
from hashlib import sha256

from .seat_codex_cli_shape import codex_cli_shape_problem, option_declarations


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


def require_stream_options(observation: Observation, options: dict[str, str | None], *,
                           alias: tuple[str, str] | None = None) -> None:
    """Check declarations in CLI help and the framing choices listed for each option."""
    declarations: dict[str, list[str]] = {}
    alias_found = alias is None
    for match, lines in option_declarations(observation.text, _OPTION_LINE):
        block = [lines[0][match.end():].strip(), *(line.strip() for line in lines[1:])]
        for name in re.split(r",\s*", match[2]):
            declarations.setdefault(name, block)
            if alias == (name, match[1]):
                alias_found = True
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
    return options


def _declared(options) -> dict[str, None]:
    """Every long option a command passes must be declared in the CLI's help."""
    return dict.fromkeys(flag for flag, _ in options if flag.startswith("--"))


def require_agy(observation: Observation, argv) -> None:
    framing = {"--input-format": "stream-json", "--output-format": "stream-json"}
    require_stream_options(observation, {**_declared(route_options(argv)), **framing})


def require_claude(observation: Observation, argv) -> None:
    options = route_options(argv)
    used = dict(options)
    required = _declared(options)
    for option in ("--input-format", "--output-format"):
        if option in used:
            value = used[option]
            if value not in {"text", "json", "stream-json"}:
                raise CompatibilityUnavailable("transport")
            required[option] = value
    if "-p" in used:
        required["--print"] = None
    require_stream_options(observation, required, alias=("--print", "-p") if "-p" in used else None)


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


def require_owned_codex(exec_help: Observation, features: Observation, argv) -> None:
    from .seat_codex_cli_shape import _features

    options = route_options(argv)
    used = dict(options)
    required = _declared(options)
    # A top-level option, which ``codex exec --help`` does not list.
    required.pop("--ask-for-approval", None)
    if "-c" in used:
        required["--config"] = None
    if "--sandbox" in used:
        required["--sandbox"] = used["--sandbox"]
    require_stream_options(exec_help, required, alias=("--config", "-c") if "-c" in used else None)
    disabled = {value for flag, value in options if flag == "--disable"}
    if not disabled.issubset(_features(features.text)):
        raise CompatibilityUnavailable("capability")


_BINDS = frozenset({"--ro-bind", "--ro-bind-try", "--bind", "--bind-try"})


class PathSubject:
    """An executable a launch binds by path. Calling it checks the path still names that file
    and the launch may continue: ``interrupted`` raises when it was cancelled or its deadline
    has passed. ``holder`` makes the private directory a copy goes in, which outlives the seat."""

    def __init__(self, path, holder, interrupted=lambda: None):
        self.path = path
        self.holder = holder
        self.interrupted = interrupted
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
        if self._identify(fd) != self._identity:
            raise CompatibilityUnavailable("subject_changed")
        self.interrupted()

    def copy(self) -> str:
        """A private copy of the checked file, which an update of the CLI does not reach."""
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
                    while os.sendfile(image, source, None, 1 << 26):
                        self.interrupted()
                    os.fchmod(image, 0o555)
                finally:
                    os.close(image)
            except CompatibilityUnavailable:  # Also an OSError.
                raise
            except OSError as exc:
                raise CompatibilityUnavailable("staging") from exc
            self(source)  # Unchanged since the check, so this copy is the checked file.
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
    """``prefix`` with a :class:`PathSubject` mounted from a private copy of the checked file.

    Bubblewrap opens its bind sources after the spawn, when an update could already have
    changed the file. The copy takes the program's own place, so the seat's mounts, and the
    path the program finds itself at, are those of a launch without it. A subject with its
    own held projection needs no copy."""
    mount = _execution_mount(prefix, command, subject) if isinstance(subject, PathSubject) else None
    if mount is None:
        return prefix
    index, word = mount
    # A program inside a mounted folder (vendored Codex) is covered there.
    end = index if prefix[index + 2] == word else index + 3
    return [*prefix[:end], "--ro-bind", subject.copy(), word, *prefix[index + 3:]]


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
