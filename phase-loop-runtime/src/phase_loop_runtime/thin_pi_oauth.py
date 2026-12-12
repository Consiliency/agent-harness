"""Run the pinned Pi credential relay over stock OpenShell's service forward."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import selectors
import signal
import subprocess
import tarfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .review_stage import trusted_host_executable

CREDENTIAL_ROUTES = {"openai", "xai"}
_ENTRY = Path(__file__).parent / "pi_oauth" / "relay.mjs"
_MANIFEST = _ENTRY.with_name("toolkit.lock.json")
_GUEST_RELAY = "/tmp/phase-loop-relay"
_GUEST_AGENT = "/tmp/phase-loop-pi/agent"
_LINK_PORT = 19581
_PROXY_PORT = 19582
_CALLER_REPLY_TIMEOUT_MS = 12_000
_FAILURE_CATEGORIES = {b"auth", b"route", b"link", b"exit", b"refused", b"quota"}
_MAX_RETRY_AFTER_SECONDS = 86400


class RelayFailure(ValueError):
    def __init__(self, category: str, retry_after_seconds: int | None = None):
        self.category = category
        self.retry_after_seconds = retry_after_seconds
        message = f"OpenShell Pi OAuth relay failed ({category})"
        if retry_after_seconds is not None:
            message += f". Upstream retry-after is {retry_after_seconds} seconds"
        super().__init__(message)


class ToolkitRefused(ValueError):
    pass


def stage_relay(toolkit: Path, scratch: Path) -> Path:
    modules = scratch / "toolkit"
    archive = scratch / "relay.tar"
    files = json.loads(_MANIFEST.read_bytes())["files"]
    with tarfile.open(archive, "w") as bundle:
        for name, digest in files.items():
            try:
                content = (toolkit / name).read_bytes()
            except OSError as error:
                raise ToolkitRefused("agent-toolkit relay files unavailable") from error
            if hashlib.sha256(content).hexdigest() != digest:
                raise ToolkitRefused("agent-toolkit relay digest mismatch")
            path = modules / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            if name != "cred-proxy.mjs":
                bundle.add(path, arcname=name)
        bundle.add(_ENTRY, arcname="phase-loop-oauth.mjs")
        key = scratch / "relay-key"
        with open(key, "xb", opener=_private_open) as stream:
            stream.write(secrets.token_bytes(32))
        bundle.add(key, arcname=key.name)
    archive.chmod(0o600)
    return archive


def _private_open(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


@contextmanager
def _child(argv: list[str], env: dict[str, str]):
    with subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            yield process
        finally:
            # A CLI child can leave a helper after its leader exits.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _ready(process, match, deadline: float, check_cancel):
    pending = b""
    with selectors.DefaultSelector() as watch:
        watch.register(process.stdout, selectors.EVENT_READ)
        while True:
            check_cancel()
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(process.args, 30)
            if not watch.select(timeout=0.1):
                continue
            data = os.read(process.stdout.fileno(), 4096)
            if not data:
                raise RelayFailure("link")
            pending += data
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                if result := match(line.rstrip(b"\r")):
                    return result
            if len(pending) > 16384:
                raise RelayFailure("refused")


def _run_caller(caller, forward, guest, deadline: float, check_cancel) -> None:
    output = bytearray()
    with selectors.DefaultSelector() as watch:
        for process in (caller, forward, guest):
            fd = process.stdout.fileno()
            os.set_blocking(fd, False)
            watch.register(fd, selectors.EVENT_READ, process)
        while True:
            check_cancel()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(caller.args, 0)
            for key, _ in watch.select(min(remaining, 0.1)):
                try:
                    data = os.read(key.fd, 4096)
                except BlockingIOError:
                    continue
                if not data:
                    watch.unregister(key.fd)
                elif key.data is caller and len(output) <= 64:
                    output.extend(data[:65 - len(output)])
            status = caller.poll()
            if status is not None and caller.stdout.fileno() not in watch.get_map():
                if status == 0:
                    return
                prefix, _, payload = bytes(output).rstrip(b"\n").partition(b":")
                category, separator, retry = payload.partition(b":")
                retry_after_seconds = None
                if prefix != b"PI_OAUTH_ERROR" or category not in _FAILURE_CATEGORIES:
                    category = b"refused"
                elif category == b"quota" and re.fullmatch(rb"[0-9]{1,5}", retry):
                    if int(retry) <= _MAX_RETRY_AFTER_SECONDS:
                        retry_after_seconds = int(retry)
                elif separator and category != b"quota":
                    category = b"refused"
                raise RelayFailure(category.decode("ascii"), retry_after_seconds)
            if forward.poll() is not None:
                raise RelayFailure("link")


def run(gateway, name: str, argv: list[str], scratch: Path, *, seconds: float, env, command, check_cancel) -> None:
    workdir = gateway.guest_workdir
    guest = (
        f'umask 077; mkdir -p "{_GUEST_RELAY}/scratch"; '
        f'tar -xf "$2/phase-loop-relay.tar" -C "{_GUEST_RELAY}"; '
        'rm "$2/phase-loop-relay.tar"; '
        f'exec node "{_GUEST_RELAY}/phase-loop-oauth.mjs" listen "{_GUEST_RELAY}" "{_LINK_PORT}" "$1"'
    )
    deadline = time.monotonic() + seconds
    exec_timeout = str(math.ceil(seconds))
    with ExitStack() as stack:
        guest_exec = stack.enter_context(_child(command(
            gateway, "sandbox", "exec", "-n", name, "--no-tty", "--no-login-shell",
            "--timeout", exec_timeout, "--workdir", workdir, "--",
            "sh", "-eu", "-c", guest, "phase-loop-relay", exec_timeout, workdir,
        ), env))
        _ready(guest_exec, re.compile(rb"^phase-loop OAuth: listening 127\.0\.0\.1:" + str(_LINK_PORT).encode() + rb"$").match,
               min(deadline, time.monotonic() + 30), check_cancel)
        forward = stack.enter_context(_child(command(
            gateway, "forward", "service", name, "--target-port", str(_LINK_PORT),
            "--local", "127.0.0.1:0", "--color", "never",
        ), env))
        ready = re.compile(
            rb"^.* Forwarding 127\.0\.0\.1:([0-9]+) -> 127\.0\.0\.1:"
            + str(_LINK_PORT).encode() + rb" in sandbox " + name.encode("ascii") + rb" via gRPC$",
        )
        port = int(_ready(forward, ready.fullmatch, min(deadline, time.monotonic() + 30), check_cancel).group(1))
        if not 0 < port <= 65535:
            raise RelayFailure("link")
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            raise subprocess.TimeoutExpired("OpenShell Pi OAuth relay", seconds)
        config = scratch / "relay.json"
        config.write_text(json.dumps({
            "port": port, "proxyPort": _PROXY_PORT, "toolkit": str(scratch / "toolkit"),
            "handshakeReplyTimeoutMs": min(_CALLER_REPLY_TIMEOUT_MS, remaining_ms),
            "scratch": str(scratch), "guestRelay": _GUEST_RELAY,
            "guestScratch": _GUEST_RELAY + "/scratch", "guestCwd": workdir,
            "route": gateway.oauth_route, "piPackageRoot": str(gateway.pi_package_root),
            "agentDir": str(gateway.pi_agent_dir), "argv": argv,
            "env": {"PATH": "/usr/local/bin:/usr/bin:/bin", "PI_CODING_AGENT_DIR": _GUEST_AGENT,
                    "HOME": "/tmp/phase-loop-pi", "TERM": "dumb"},
        }))
        # Only the local process resolves and refreshes OAuth. It inherits no
        # provider keys, package hooks, or model routing overrides.
        node_env = {"PATH": os.defpath, "HOME": str(Path.home()), "LANG": "C.UTF-8"}
        caller = stack.enter_context(_child(
            [trusted_host_executable("node"), str(_ENTRY), "caller", str(config)], node_env,
        ))
        _run_caller(caller, forward, guest_exec, deadline, check_cancel)
