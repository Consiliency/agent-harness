"""The Claude Channel sidecar answers local clients only, on every route, with and without a token.

``Host`` must be a loopback name or address, and there must be no ``Origin`` header.
"""
from __future__ import annotations

import json
import socket
import time

import pytest
from test_channel_sidecar_token import READS, ROUTES, WRITES, _served

from phase_loop_runtime.claude_channel_sidecar import ChannelSidecarClient, build_server

TOKEN = "local-token"
OTHER = {
    "origin": ["Host: 127.0.0.1:8765", "Origin: https://other.example"],
    "host": ["Host: other.example:8765"],
}


def _ask(server, request, headers=(), body=b"", pause=0.0):
    """Send exactly these lines, and return the status and the text of the answer.

    ``pause``: send the body in two parts, each after a pause, as a slow client does."""
    lines = [request, *headers, *([f"Content-Length: {len(body)}"] if body else [])]
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as connection:
        connection.sendall("\r\n".join([*lines, "", ""]).encode("latin-1"))
        half = len(body) // 2
        for part in filter(None, (body[:half], body[half:])):
            time.sleep(pause)
            connection.sendall(part)
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, text = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode("latin-1"), text.decode("utf-8")


def _body(path):
    values = WRITES[path.removeprefix("/sessions/s1/")][0]
    return json.dumps(values).encode("utf-8")


@pytest.mark.parametrize("token", [None, TOKEN], ids=["no token", "right token"])
@pytest.mark.parametrize("sign", OTHER)
@pytest.mark.parametrize("method,path", ROUTES)
def test_every_route_answers_local_clients_only(method, path, sign, token):
    with _served(token) as (_call, state, server):
        before = state()
        headers = [*OTHER[sign], "Content-Type: text/plain", *([f"Authorization: Bearer {token}"] if token else [])]
        status, _head, text = _ask(
            server, f"{method} {path} HTTP/1.1", headers, _body(path) if method == "POST" else b"")
        assert (status, list(json.loads(text))) == (403, ["error"])
        assert state() == before


@pytest.mark.parametrize("header", [
    "Origin: null", "Origin:", "origin: http://127.0.0.1:8765", "ORIGIN: http://localhost:3000",
])
def test_every_origin_is_refused(header):
    """The sidecar serves no web page, so no value is the right one."""
    with _served(None) as (_call, _state, server):
        assert _ask(server, "GET /sessions HTTP/1.1", ["Host: 127.0.0.1", header])[0] == 403


@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.0.0.1:8765", "localhost:1", "LocalHost:65535", "127.0.0.2:8765", "[::1]", "[::1]:8765",
])
def test_a_loopback_host_is_answered_on_any_port(host):
    with _served(None) as (_call, _state, server):
        assert _ask(server, "GET /sessions HTTP/1.1", [f"Host: {host}"])[0] == 200


@pytest.mark.parametrize("headers", [
    [], ["Host:"], ["Host: 127.0.0.1", "Host: other.example"], ["Host: other.example", "Host: 127.0.0.1"],
    ["Host: 127.0.0.1", "Host: 127.0.0.1"],
    *([f"Host: {host}"] for host in (
        "other.example", "localhost.", "localhost.other.example", "127.0.0.1.other.example:8765", "app.localhost",
        "localhost, other.example", "127.0.0.1@other.example", "other.example:127.0.0.1", "127.0.0.1:port",
        "127.0.0.1:1:2", "127.0.0.1:", "0.0.0.0:8765", "192.168.1.10:8765", "127.1", "2130706433", "::1", "[::1",
        "[localhost]", "[::1]other.example", "[2001:db8::1]:8765", "host.docker.internal:8765")),
], ids=str)
def test_any_other_host_is_refused(headers):
    with _served(None) as (_call, _state, server):
        status, _head, text = _ask(server, "GET /sessions HTTP/1.1", headers)
        assert status == 403 and "http://127.0.0.1" in text


@pytest.mark.parametrize("sign", OTHER)
@pytest.mark.parametrize("method", ["OPTIONS", "PUT", "DELETE", "BREW"])
def test_every_method_is_refused(method, sign):
    with _served(None) as (_call, _state, server):
        assert _ask(server, f"{method} /sessions HTTP/1.1", OTHER[sign])[0] == 403


@pytest.mark.parametrize("headers", [["Host: 127.0.0.1"], ["Host: 127.0.0.1", "Origin: https://other.example"]])
def test_no_answer_has_an_access_control_header(headers):
    preflight = ["Access-Control-Request-Method: POST", "Access-Control-Request-Headers: content-type"]
    with _served(None) as (_call, _state, server):
        for request in ("OPTIONS /sessions/s1/message HTTP/1.1", "GET /sessions HTTP/1.1"):
            assert "access-control-" not in _ask(server, request, [*headers, *preflight])[1].lower()


def test_an_old_http_version_needs_the_host_too():
    with _served(None) as (_call, _state, server):
        assert _ask(server, "GET /sessions HTTP/1.0", ["Host: localhost"])[0] == 200
        assert _ask(server, "GET /sessions HTTP/1.0")[0] == 403


def test_a_refused_write_still_gets_its_answer():
    """If the body were not read, the connection would close while the client is still sending."""
    with _served(None) as (_call, _state, server):
        for body in (_body("/sessions/s1/message"), b"not json", b"x" * 5 * 1024 * 1024):
            assert _ask(server, "POST /sessions/s1/message HTTP/1.1", OTHER["origin"], body, pause=0.2)[0] == 403


def test_a_read_changes_nothing():
    with _served(None) as (_call, state, server):
        before = state()
        for path in READS:
            assert _ask(server, f"GET {path} HTTP/1.1", ["Host: 127.0.0.1"])[0] == 200
        assert state() == before


@pytest.mark.parametrize("name", ["127.0.0.1", "localhost"])
@pytest.mark.parametrize("token", [None, TOKEN])
def test_the_runtimes_own_client_is_answered(token, name):
    with _served(token) as (_call, _state, server):
        client = ChannelSidecarClient(
            base_url=f"http://{name}:{server.server_port}", session_id="s1", bearer_token=token)
        assert client.preflight()["session_id"] == "s1"
        assert client._request_json("POST", "/sessions/s1/message", {"sender": "phase-loop", "content": "hello"})


@pytest.mark.parametrize("address", ["0.0.0.0", "192.168.1.10", "sidecar.example"])
def test_the_server_still_listens_on_loopback_only(address):
    with pytest.raises(ValueError, match="loopback"):
        build_server(address, 0)
