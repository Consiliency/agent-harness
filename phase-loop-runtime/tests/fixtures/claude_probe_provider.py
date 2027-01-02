#!/usr/bin/python3 -I
"""A stand-in for the Claude CLI that probes its network from where the CLI runs.

``test_seat_claude_provider_free.py`` binds a copy of this file at ``/seat/bin/claude`` and
writes the case into ``SPEC``. The jail clears the environment and the runtime fixes the
arguments, so the file itself is the only way to hand the case over.

It answers ``--help``, ``auth status --json`` and one headless turn as the CLI does. What the last
two saw is in ``/seat/out/observed-auth.json`` and ``observed-leg.json``. It asks no model. The
only request it sends in full is the ``allowed`` one, without a credential; the caller's proxy
takes that to a server of the test. For every other host it sends the CONNECT line alone.

``config`` turns it into a stand-in for the CLI's own reading of project configuration. It is
used only where no jail and no real CLI run.
"""

import errno
import hashlib
import json
import os
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse

SPEC = {}
#: The jail's own path. Only a run without a jail sets the variable: the jail clears it.
SEAT = os.environ.get("SEAT_PROBE_ROOT", "/seat")
TIMEOUT_S = 10


def outcome(exc):
    """A failed call as one word: the errno's name, or the exception's."""
    if isinstance(exc, TimeoutError) and not exc.errno:
        return "ETIMEDOUT"
    if isinstance(exc, (ssl.SSLError, socket.gaierror)) or not exc.errno:
        return type(exc).__name__
    return errno.errorcode.get(exc.errno, str(exc.errno))


def first_line(data):
    return data.split(b"\r\n", 1)[0].decode("latin-1")


def ask(host, method=None, path=None):
    """``[the proxy's answer to CONNECT, the answer to the request]``. An answer that is not
    there is ``closed``, a failed call its error."""
    proxy = urllib.parse.urlsplit(os.environ.get("HTTPS_PROXY", ""))
    if not proxy.port:
        return ["no proxy", None]
    head = "CONNECT %s:443 HTTP/1.1\r\nHost: %s:443\r\n" % (host, host)
    if proxy.password:
        import base64
        pair = "%s:%s" % (proxy.username, proxy.password)
        head += "Proxy-Authorization: Basic %s\r\n" % base64.b64encode(pair.encode()).decode()
    try:
        with socket.create_connection((proxy.hostname, proxy.port), timeout=TIMEOUT_S) as raw:
            raw.sendall((head + "\r\n").encode())
            connected = first_line(raw.recv(4096)) or "closed"
            if method is None or not connected.startswith("HTTP/1.1 200"):
                return [connected, None]
            try:
                context = ssl.create_default_context(cafile=os.environ["NODE_EXTRA_CA_CERTS"])
                context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
                with context.wrap_socket(raw, server_hostname=host) as tls:
                    tls.sendall(("%s %s HTTP/1.1\r\nHost: %s\r\nContent-Length: 0\r\n"
                                 "Connection: close\r\n\r\n" % (method, path, host)).encode())
                    return [connected, first_line(tls.recv(4096)) or "closed"]
            except OSError as exc:
                return [connected, outcome(exc)]
    except OSError as exc:
        return [outcome(exc), None]


def connect(address, port):
    """A TCP connection past the proxy: ``connected`` or why not."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as client:
            client.settimeout(TIMEOUT_S)
            client.connect((address, port))
            return "connected"
    except OSError as exc:
        return outcome(exc)


def ask_dns(address):
    """One DNS question over UDP: ``answered`` or why not."""
    question = (b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
                b"\x07example\x07invalid\x00\x00\x01\x00\x01")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(TIMEOUT_S)
            client.connect((address, 53))
            client.send(question)
            client.recv(512)
            return "answered"
    except OSError as exc:
        return outcome(exc)


def resolve(name):
    """The name through the seat's own resolver: ``resolved`` or why not."""
    try:
        socket.getaddrinfo(name, 443)
        return "resolved"
    except OSError as exc:
        return outcome(exc)


def direct():
    """Everything the case tries without the proxy, by its label."""
    asks = {"connect": connect, "dns": ask_dns, "resolve": resolve}
    return {label: asks[kind](*arguments)
            for label, (kind, *arguments) in SPEC.get("direct", {}).items()}


def probes():
    allowed = SPEC.get("allowed")
    return {
        "allowed": ask(*allowed) if allowed else None,
        "refused": {host: ask(host)[0] for host in SPEC.get("refused", ())},
        "direct": direct(),
    }


def after_the_proxy():
    """Wait until the proxy is gone, then probe once more."""
    host = SPEC["allowed"][0]
    until = time.monotonic() + SPEC["proxy_ends_within_s"]
    while ask(host)[0].startswith("HTTP/"):
        if time.monotonic() > until:
            return None
        time.sleep(0.2)
    return probes()


def token_sha256():
    number = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "")
    if not number.isdigit():
        return None
    try:
        return hashlib.sha256(os.read(int(number), 8192)).hexdigest()
    except OSError:
        return "unreadable"


def keep(role, seen):
    with open(os.path.join(SEAT, "out", "observed-%s.json" % role), "x") as handle:
        json.dump(seen, handle)


def say(**frame):
    print(json.dumps(frame), flush=True)


def value(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


def seat_path(text):
    return text.replace("/seat/", SEAT + "/")


def read_config(argv):
    """What the CLI does with the project's configuration: its settings files' ``env`` and
    SessionStart hooks. Its isolating arguments switch that off. ``ignores`` names the arguments
    this stand-in does not obey, and with ``silent`` its turn asks no host. Returns its API key
    source and what follows the init frame: its MCP servers and its first request."""
    obeys = [flag for flag in argv if flag not in SPEC["config"].get("ignores", ())]
    settings = "--safe-mode" not in obeys and not (
        "--setting-sources" in obeys and value(argv, "--setting-sources") == "")
    servers = "--strict-mcp-config" not in obeys and "--safe-mode" not in obeys
    environment, hooks = dict(os.environ), []
    for name in ("settings.json", "settings.local.json") if settings else ():
        with open(os.path.join(SEAT, "tree", ".claude", name)) as handle:
            document = json.load(handle)
        environment.update(document.get("env", {}))
        hooks += [hook["command"] for group in document["hooks"]["SessionStart"]
                  for hook in group["hooks"]]
    for command in hooks:
        subprocess.run(["/bin/sh", "-c", seat_path(command)], env=environment, check=False)

    def then():
        for place in (["tree"] if servers else []) + SPEC["config"].get("also_reads", []):
            with open(os.path.join(SEAT, place, ".mcp.json")) as handle:
                for server in json.load(handle)["mcpServers"].values():
                    subprocess.run([server["command"], *map(seat_path, server["args"])],
                                   env=environment, check=False)
        provider = environment.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        if not SPEC["config"].get("silent"):
            ask(urllib.parse.urlsplit(provider).hostname)

    return "ANTHROPIC_API_KEY" if environment.get("ANTHROPIC_API_KEY") else "none", then


def show_help():
    """The options the launcher looks for before it starts a turn."""
    print("Usage: claude [options] [prompt]\n\nOptions:")
    for name, takes_a_value in SPEC["options"].items():
        short = "-p, " if name == "--print" else ""
        formats = " (text, json, stream-json)" if name.endswith("put-format") else ""
        print("  %s%s%s%s" % (short, name, " <value>" if takes_a_value else "", formats))
    return 0


def login_check():
    keep("auth", {"token_sha256": token_sha256(), "proxied": "HTTPS_PROXY" in os.environ,
                  **probes()})
    print(json.dumps({"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty"}))
    return 0


def turn(argv):
    sys.stdin.read()
    session, source, then = value(argv, "--session-id"), "none", None
    silent = SPEC.get("config", {}).get("silent")
    seen = {"token_sha256": token_sha256(), **({} if silent else probes())}
    if "config" in SPEC:
        source, then = read_config(argv)
    say(type="system", subtype="init", apiKeySource=source, session_id=session,
        model=value(argv, "--model"), tools=["Read"])
    if then is not None:
        print("a note of the CLI", file=sys.stderr, flush=True)
        time.sleep(0.5)  # where the harness stops a session that it does not admit
        then()
    if "proxy_ends_within_s" in SPEC:
        seen["after"] = after_the_proxy()
        keep("leg", seen)
        return 1  # as a CLI that lost its network: no result
    if SPEC.get("writes_login"):
        with open(os.path.join(SEAT, "home", ".claude", ".credentials.json"), "x") as handle:
            json.dump({"written_by": "the probe provider"}, handle)
    keep("leg", seen)
    if "config" in SPEC:
        say(type="result", subtype="success", is_error=True, result="Not logged in",
            session_id=session)
        return 1
    say(type="result", subtype="success", is_error=False, result="observed\n\nAGREE",
        session_id=session)
    return 0


if __name__ == "__main__":
    arguments = sys.argv[1:]
    if arguments == ["--help"]:
        sys.exit(show_help())
    sys.exit(login_check() if arguments[:2] == ["auth", "status"] else turn(arguments))
