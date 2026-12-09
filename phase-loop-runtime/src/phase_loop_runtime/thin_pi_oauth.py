"""Run the pinned Pi credential relay over stock OpenShell's service forward."""

from __future__ import annotations

import hashlib
import json
import os
import re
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


def stage_relay(toolkit: Path, scratch: Path) -> Path:
    modules = scratch / "toolkit"
    archive = scratch / "relay.tar"
    files = json.loads(_MANIFEST.read_bytes())["files"]
    with tarfile.open(archive, "w") as bundle:
        for name, digest in files.items():
            content = (toolkit / name).read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("agent-toolkit relay digest mismatch")
            path = modules / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            if name != "cred-proxy.mjs":
                bundle.add(path, arcname=name)
        bundle.add(_ENTRY, arcname="phase-loop-oauth.mjs")
    return archive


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
                raise ValueError("OpenShell relay process ended before readiness")
            pending += data
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                if result := match(line.rstrip(b"\r")):
                    return result
            if len(pending) > 16384:
                raise ValueError("OpenShell relay readiness output exceeded its limit")


def run(gateway, name: str, argv: list[str], scratch: Path, *, seconds: int, env, command, check_cancel) -> int:
    guest = (
        f'umask 077; mkdir -p "{_GUEST_RELAY}/scratch"; '
        f'tar -xf /work/phase-loop-relay.tar -C "{_GUEST_RELAY}"; '
        f'node "{_GUEST_RELAY}/phase-loop-oauth.mjs" guest "{_GUEST_RELAY}" "$1" "{_PROXY_PORT}" "{_GUEST_AGENT}"; '
        f'exec node "{_GUEST_RELAY}/remote-inner.mjs" --listen 127.0.0.1:{_LINK_PORT}'
    )
    deadline = time.monotonic() + seconds
    with ExitStack() as stack:
        guest_exec = stack.enter_context(_child(command(
            gateway, "sandbox", "exec", "-n", name, "--no-tty", "--no-login-shell",
            "--timeout", str(seconds), "--workdir", "/work", "--",
            "sh", "-eu", "-c", guest, "phase-loop-relay", gateway.oauth_route,
        ), env))
        _ready(guest_exec, re.compile(rb"^remote-inner: listening 127\.0\.0\.1:" + str(_LINK_PORT).encode() + rb"$").match,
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
            raise ValueError("OpenShell relay did not report a valid local port")
        config = scratch / "relay.json"
        config.write_text(json.dumps({
            "port": port, "proxyPort": _PROXY_PORT, "toolkit": str(scratch / "toolkit"),
            "scratch": str(scratch), "guestScratch": _GUEST_RELAY + "/scratch", "guestCwd": "/work",
            "route": gateway.oauth_route, "piPackageRoot": str(gateway.pi_package_root),
            "agentDir": str(gateway.pi_agent_dir), "argv": argv,
            "env": {"PATH": "/usr/local/bin:/usr/bin:/bin", "PI_CODING_AGENT_DIR": _GUEST_AGENT,
                    "HOME": "/tmp/phase-loop-pi", "TERM": "dumb"},
        }))
        # Resolve and refresh only in this local process. Inherited environment
        # credentials, package hooks, and model routing overrides are excluded.
        node_env = {"PATH": os.defpath, "HOME": str(Path.home()), "LANG": "C.UTF-8"}
        caller = stack.enter_context(_child(
            [trusted_host_executable("node"), str(_ENTRY), "caller", str(config)], node_env,
        ))
        while True:
            check_cancel()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(caller.args, seconds)
            try:
                status = caller.wait(timeout=min(remaining, 0.1))
            except subprocess.TimeoutExpired:
                continue
            return status if status >= 0 else 1
