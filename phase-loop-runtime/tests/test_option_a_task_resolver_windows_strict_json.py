"""Strict JSON regression tests for task_message_resolver and windows_process."""

from __future__ import annotations

import io
import sys

import pytest

from phase_loop_runtime import task_message_resolver as tmr
from phase_loop_runtime import windows_process as wp


class _FakeSocket:
    def __init__(self, reply: bytes | str) -> None:
        self._reply = reply
        self.sent: list[str] = []

    def send(self, data: str) -> None:
        self.sent.append(data)

    def recv(self, timeout: float | None = None) -> bytes | str:
        return self._reply

    def close(self) -> None:
        return None


def test_task_message_resolver_decode_strict_json_and_jsonrpc_hardening() -> None:
    for bad in (
        b'{"a": 1, "a": 2}',
        b'{"n": NaN}',
        b'{"n": Infinity}',
        b'{"n": 1e500}',
        b'{"a":' * 200 + b"1" + b"}" * 200,
        b"\xff\xfe",
    ):
        with pytest.raises(ValueError):
            tmr._decode_strict_json(bad)

        for cls in (tmr._WebSocketJsonRpcConnection, tmr._ControlSocketJsonRpcConnection):
            conn = object.__new__(cls)
            conn._socket = _FakeSocket(bad)
            conn._timeout_seconds = 1.0
            conn._next_id = 1
            with pytest.raises(tmr._JsonRpcFailure):
                conn.request("thread/read", {"threadId": "t-1"})

    for cls in (tmr._WebSocketJsonRpcConnection, tmr._ControlSocketJsonRpcConnection):
        conn = object.__new__(cls)
        conn._socket = _FakeSocket(b'{"id": 1, "result": {}}')
        conn._timeout_seconds = 1.0
        conn._next_id = 1
        with pytest.raises(ValueError):
            conn.request("thread/read", {"bad": float("nan")})
        with pytest.raises(ValueError):
            conn.notify("initialized", {"bad": float("inf")})

    proof = tmr.TaskMessageProof(
        authority="codex",
        thread_id="t",
        turn_id="turn",
        approval_turn_id="aturn",
        message_id="m",
        approval_message_id="am",
        source_item_id="si",
        approval_item_id="ai",
        source_turn_index=0,
        source_item_index=0,
        approval_turn_index=1,
        approval_item_index=0,
        message_bytes=b"hello",
        approval_body_bytes=b'{"x": 1, "x": 2}',
        source_started_at=1,
        approval_started_at=2,
        resolved_at=3,
    )
    with pytest.raises(ValueError):
        _ = proof.approval_canonical_sha256


def test_windows_process_strict_json_and_admitted_child_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    invalid_json = (
        b'{"command": ["a"], "command": ["b"]}\n',
        b'{"command": ["a"], "n": NaN}\n',
        b'{"command": ["a"], "n": 1e500}\n',
        b'{"a":' * 200 + b"1" + b"}" * 200 + b"\n",
        b"\xff\xfe\n",
    )
    for bad in invalid_json:
        with pytest.raises(ValueError):
            wp._loads_strict_json(bad)

    for bad in (*invalid_json, b'["not-an-object"]\n'):
        fake_stdin = io.TextIOWrapper(io.BytesIO(bad), encoding="utf-8", errors="replace")
        monkeypatch.setattr(sys, "stdin", fake_stdin)
        with pytest.raises(SystemExit) as excinfo:
            wp._admitted_child()
        assert excinfo.value.code == 2
