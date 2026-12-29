"""A configured token is asked for on every route of the Claude Channel sidecar."""
from __future__ import annotations

import contextlib
import http.client
import json
import socket
import threading
import time
from contextlib import contextmanager

import pytest

from phase_loop_runtime import claude_channel_sidecar as module
from phase_loop_runtime.claude_channel_sidecar import ChannelSidecar, ChannelSidecarClient, build_server

PERMISSION = {"tool_name": "Bash", "description": "echo", "input_preview": "echo ok", "risk_class": "low"}
WRITES = {
    "register": ({"adapter": "claude_channel", "cwd": "/repo"}, 201),
    "state": ({"state": "ready"}, 200),
    "hook": ({"hook": "Notification"}, 201),
    "message": ({"sender": "phase-loop", "content": "hello"}, 201),
    "reply": ({"event_id": "EVENT", "status": "working"}, 200),
    "status": ({"event_id": "EVENT", "status": "done", "final": True}, 200),
    "permission/request": (PERMISSION, 201),
    "permission/verdict": ({"request_id": "REQUEST", "verdict": "allow", "actor": "operator", "reason": "ok"}, 201),
}
READS = ("/sessions", "/sessions/s1", "/sessions/s1/events", "/sessions/s1/events?event_id=EVENT",
         "/sessions/s1/permission/requests", "/sessions/s1/permission/audit")
ROUTES = [("POST", f"/sessions/s1/{path}") for path in WRITES] + [("GET", path) for path in READS]


@contextmanager
def _served(token):
    """A running server, with one session that has a message and a permission request."""
    sidecar = ChannelSidecar(bearer_token=token)
    sidecar.register_session({"session_id": "s1", "adapter": "claude_channel", "cwd": "/repo", "state": "ready",
                              "channel_health": "ready"})
    ids = {"EVENT": sidecar.create_message("s1", sender="phase-loop", content="hello").event_id,
           "REQUEST": sidecar.create_permission_request("s1", PERMISSION).request_id}
    server = build_server("127.0.0.1", 0, sidecar)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def call(method, path, authorization=None, **headers):
        for name, value in ids.items():
            path = path.replace(name, value)
        body, expected = WRITES[path.removeprefix("/sessions/s1/")] if method == "POST" else (None, 200)
        if authorization is not None:
            headers["Authorization"] = authorization
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        connection.request(
            method, path, body and json.dumps({key: ids.get(value, value) for key, value in body.items()}), headers)
        response = connection.getresponse()
        text = response.read().decode("utf-8")
        connection.close()
        return response.status, expected, text

    def state():
        return json.dumps([
            sidecar.list_sessions(), sidecar.list_events("s1"), sidecar.list_permission_requests("s1"),
            sidecar.list_permission_audit("s1"), sidecar._hook_events_by_session])

    try:
        yield call, state, server
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_route_asks_for_the_token(method, path):
    with _served("local-token") as (call, state, _server):
        before = state()
        for authorization, refused in ((None, 401), ("Bearer wrong", 403), ("local-token", 403)):
            status, _expected, text = call(method, path, authorization)
            assert (status, json.loads(text)) == (refused, {"error": "authentication required"})
        assert state() == before
        status, expected, _text = call(method, path, "Bearer local-token")
        assert status == expected


@pytest.mark.parametrize("method,path", ROUTES)
def test_without_a_token_nothing_changes(method, path):
    with _served(None) as (call, _state, _server):
        status, expected, _text = call(method, path)
        assert status == expected


def test_the_event_stream_asks_for_the_token():
    with _served("local-token") as (call, _state, _server):
        assert call("GET", "/sessions/s1/events", Accept="text/event-stream")[0] == 401
        status, _expected, text = call("GET", "/sessions/s1/events", "Bearer local-token", Accept="text/event-stream")
        assert status == 200 and text.startswith("data: ")


def test_an_unknown_session_asks_for_the_token_first():
    with _served("local-token") as (call, _state, _server):
        assert call("GET", "/sessions/other")[0] == 401
        assert call("GET", "/sessions/other", "Bearer local-token")[0] == 404


BIG = 5 * 1024 * 1024  # more than the sidecar accepts, and more than the socket buffers hold
BODIES = {  # the header lines of the body, and the body
    "none": ([], b""),
    "right": (["Content-Length: 18"], b'{"state": "ready"}'),
    "not JSON": (["Content-Length: 8"], b"not json"),
    "not an object": (["Content-Length: 2"], b"[]"),
    "too large": ([f"Content-Length: {BIG}"], b"x" * BIG),
    "never sent": (["Content-Length: 18"], b""),
    "broken length": (["Content-Length: many"], b"not json"),
    "two lengths": (["Content-Length: 2", "Content-Length: 2"], b"{}"),
    "chunked": (["Transfer-Encoding: chunked"], b"2\r\n{}\r\n0\r\n\r\n"),
}


def _send(server, path, headers, body=b"", pause=0.0):
    """The whole answer to exactly this request, read after the body is sent."""
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=4) as connection:
        connection.sendall("\r\n".join([f"POST {path} HTTP/1.1", "Host: 127.0.0.1", *headers, "", ""]).encode())
        time.sleep(pause)
        connection.sendall(body)
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, text = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(text)


@pytest.mark.parametrize("path", ["/sessions/s1/state", "/sessions/s1/other", "/other"])
@pytest.mark.parametrize("body", BODIES)
def test_the_token_is_asked_for_before_the_body_is_looked_at(body, path, monkeypatch):
    parsed = []
    monkeypatch.setattr(module, "_loads_strict_json", lambda raw: parsed.append(raw) or json.loads(raw))
    headers, data = BODIES[body]
    with _served("local-token") as (_call, state, server):
        before = state()
        for authorization, refused in (([], 401), (["Authorization: Bearer wrong"], 403)):
            answer = _send(server, path, [*headers, *authorization], data)
            assert answer == (refused, {"error": "authentication required"})
        assert (state(), parsed) == (before, [])


def test_a_refused_client_gets_its_answer_although_it_is_still_sending():
    with _served("local-token") as (_call, _state, server):
        assert _send(server, "/sessions/s1/state", *BODIES["not JSON"], pause=0.2)[0] == 401


def test_with_the_token_the_body_is_checked_as_before():
    with _served("local-token") as (_call, _state, server):
        for body, expected in (("right", 200), ("not JSON", 400), ("not an object", 400), ("broken length", 400)):
            headers, data = BODIES[body]
            assert _send(server, "/sessions/s1/state", [*headers, "Authorization: Bearer local-token"], data)[0] == expected


@pytest.mark.parametrize("sends", [False, True], ids=["silent", "never stops sending"])
def test_a_refused_client_that_stays_connected_is_let_go(monkeypatch, sends):
    """The thread of the request ends, although the client neither closes nor sends the whole body."""
    monkeypatch.setattr(module, "_DROP_BODY_SECONDS", 0.3)
    with _served("local-token") as (_call, _state, server):
        ended, handle = threading.Event(), server.process_request_thread
        monkeypatch.setattr(server, "process_request_thread", lambda *request: (handle(*request), ended.set()))
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=4) as connection:
            connection.sendall(
                b"POST /sessions/s1/state HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 999999\r\n\r\n")
            deadline = time.monotonic() + 3
            while not ended.wait(0.05) and time.monotonic() < deadline:
                if sends:
                    with contextlib.suppress(OSError):
                        connection.sendall(b"x")
            assert ended.is_set()


def _started(monkeypatch, *arguments):
    """The server that the command line would run."""
    servers = []

    def build(*args, **kwargs):
        servers.append(build_server(args[0], 0, **kwargs))
        monkeypatch.setattr(servers[-1], "serve_forever", lambda: None)
        return servers[-1]

    monkeypatch.setattr(module, "build_server", build)
    assert module.main(list(arguments)) == 0
    return servers[0]


def _authenticate(server, authorization):
    handler = server.RequestHandlerClass
    sidecar = next(cell.cell_contents for cell in handler.do_GET.__closure__ or ()
                   if isinstance(cell.cell_contents, ChannelSidecar))
    return sidecar.authenticate(authorization)


def test_the_command_line_takes_a_token_from_a_file(tmp_path, monkeypatch, capsys):
    token = tmp_path / "token"
    token.write_text("local-token\n", encoding="utf-8")
    server = _started(monkeypatch, "--bearer-token-file", str(token))
    assert (_authenticate(server, None), _authenticate(server, "Bearer local-token")) == (401, None)
    assert "local-token" not in "".join(capsys.readouterr())


def test_the_command_line_asks_for_no_token_by_default(monkeypatch):
    monkeypatch.setenv("PHASE_LOOP_CLAUDE_CHANNEL_BEARER_TOKEN", "for-the-client")
    assert _authenticate(_started(monkeypatch), None) is None


@pytest.mark.parametrize("content", [None, b"", b" \n", b"one\ntwo\n", "t\u00f6ken".encode()])
def test_a_token_file_without_a_usable_token_starts_nothing(tmp_path, monkeypatch, capsys, content):
    token = tmp_path / "token"
    if content is not None:
        token.write_bytes(content)
    monkeypatch.setattr(module, "build_server", lambda *_args, **_kwargs: pytest.fail("a server was started"))
    with pytest.raises(SystemExit) as stopped:
        module.main(["--bearer-token-file", str(token)])
    assert stopped.value.code == 2
    assert "two" not in capsys.readouterr().err


def test_the_runtimes_own_client_works_with_a_token():
    with _served("local-token") as (_call, _state, server):
        client = ChannelSidecarClient(
            base_url=f"http://127.0.0.1:{server.server_port}", session_id="s1", bearer_token="local-token",
            timeout_seconds=0.2, poll_interval_seconds=0.05)
        assert client.send_and_wait("hello").status == "needs_permission"  # delivered and polled, no answer yet
