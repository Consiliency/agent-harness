"""Regression tests for cleaning up ``/tmp/pl-seat-front-*`` directories and
cancellable stdout reader teardown in ``seat_egress_proxy`` (Refs Consiliency/agent-harness#2473).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from phase_loop_runtime import seat_egress_proxy


def _stub_proxy_inputs(monkeypatch, tmp_path: Path, script_path: Path) -> None:
    cert = tmp_path / "ca.pem"
    key = tmp_path / "ca.key"
    cert.write_text("dummy-cert", encoding="utf-8")
    key.write_text("dummy-key", encoding="utf-8")
    srt = tmp_path / "srt-index.js"
    srt.write_text("", encoding="utf-8")

    orig_data_path = seat_egress_proxy._data_path
    monkeypatch.setattr(seat_egress_proxy, "_node", lambda: sys.executable)
    monkeypatch.setattr(seat_egress_proxy, "_require_srt_host_tools", lambda _node: None)
    monkeypatch.setattr(seat_egress_proxy, "verify_install", lambda: srt)
    monkeypatch.setattr(seat_egress_proxy, "ensure_ca", lambda _srt, _node: (cert, key))
    monkeypatch.setattr(
        seat_egress_proxy,
        "_data_path",
        lambda name: script_path if name == "proxy.mjs" else orig_data_path(name),
    )
    monkeypatch.setattr(seat_egress_proxy, "ca_fingerprint", lambda _cert: "0" * 64)


def _make_unix_socket(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(os.fspath(path))
    sock.listen(1)
    return sock


def test_start_proxy_cleans_up_front_dir_on_normal_exit_and_preserves_coalesced_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal proxy shutdown (which unlinks front.sock only) removes /tmp/pl-seat-front-*,
    and coalesced ready + observation + end frames in one write are preserved intact."""
    front_dir = Path(tempfile.mkdtemp(prefix="pl-seat-front-", dir="/tmp"))
    os.chmod(front_dir, 0o700)
    front_sock = front_dir / "front.sock"
    script = tmp_path / "good_proxy.py"
    script.write_text(
        "import json, os, socket, sys\n"
        f"sock_path = {os.fspath(front_sock)!r}\n"
        "srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "srv.bind(sock_path)\n"
        "srv.listen(1)\n"
        "ready = json.dumps({'socket': sock_path, 'token': 'tok-123', 'tls_inspection': True, "
        "'inner_sni_check': True, 'fail_closed_front': True, 'request_accounting': True})\n"
        "req = json.dumps({'event': 'request', 'method': 'POST', 'host': 'cli-chat-proxy.grok.com', "
        "'path': '/v1/chat/completions', 'decision': 'allow'})\n"
        "end = json.dumps({'event': 'end', 'requests': 1, 'counted': 1, 'budget': None})\n"
        "os.write(1, (ready + '\\n' + req + '\\n').encode('utf-8'))\n"
        "sys.stdin.read()\n"
        "srv.close()\n"
        "os.unlink(sock_path)\n"
        "os.write(1, (end + '\\n').encode('utf-8'))\n",
        encoding="utf-8",
    )
    _stub_proxy_inputs(monkeypatch, tmp_path, script)
    try:
        with seat_egress_proxy.start_proxy(
            allowlist_id="grok-review", request_accounting=True,
        ) as proxy:
            assert proxy.socket == os.fspath(front_sock)
            assert front_dir.is_dir()
        assert not front_dir.exists()
        comp = seat_egress_proxy.completion(proxy)
        assert comp.complete is True
        assert comp.requests == 1
        assert comp.counted == 1
    finally:
        if front_sock.exists():
            front_sock.unlink(missing_ok=True)
        if front_dir.exists():
            front_dir.rmdir()


def test_start_proxy_cleans_up_front_dir_on_attestation_and_invalid_token_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both post-_read_ready attestation refusal and _read_ready missing-token refusal clean up
    the created /tmp/pl-seat-front-* directory without leaking secrets or internal attributes."""
    # 1. Attestation refusal (tls_inspection=False) with secret token redaction.
    dir_attest = Path(tempfile.mkdtemp(prefix="pl-seat-front-", dir="/tmp"))
    os.chmod(dir_attest, 0o700)
    sock_attest = dir_attest / "front.sock"
    secret_tok = "tok_secret_attest_cleanup_42"
    script_attest = tmp_path / "bad_attest.py"
    script_attest.write_text(
        "import json, os, socket, sys\n"
        f"sock_path = {os.fspath(sock_attest)!r}\n"
        "srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "srv.bind(sock_path)\n"
        "srv.listen(1)\n"
        f"tok = {secret_tok!r}\n"
        "sys.stderr.write(f'startup err {tok}\\n')\n"
        "sys.stderr.flush()\n"
        "os.write(1, (json.dumps({'socket': sock_path, 'token': tok, 'tls_inspection': False}) + '\\n').encode())\n"
        "srv.close()\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    _stub_proxy_inputs(monkeypatch, tmp_path, script_attest)
    try:
        with pytest.raises(seat_egress_proxy.EgressLayerUnavailable) as caught:
            with seat_egress_proxy.start_proxy(allowlist_id="grok-review"):
                pytest.fail("unattested proxy must not yield")
        assert caught.value.code == seat_egress_proxy.TLS_UNTERMINATED_CODE
        assert secret_tok not in str(caught.value)
        assert not hasattr(caught.value, "_observed_socket")
        assert not dir_attest.exists()
    finally:
        if sock_attest.exists():
            sock_attest.unlink(missing_ok=True)
        if dir_attest.exists():
            dir_attest.rmdir()

    # 2. _read_ready rejection where socket is valid but token is empty.
    dir_notok = Path(tempfile.mkdtemp(prefix="pl-seat-front-", dir="/tmp"))
    os.chmod(dir_notok, 0o700)
    sock_notok = dir_notok / "front.sock"
    script_notok = tmp_path / "missing_tok.py"
    script_notok.write_text(
        "import json, os, socket, sys\n"
        f"sock_path = {os.fspath(sock_notok)!r}\n"
        "srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "srv.bind(sock_path)\n"
        "srv.listen(1)\n"
        "os.write(1, (json.dumps({'socket': sock_path, 'token': ''}) + '\\n').encode())\n"
        "srv.close()\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    _stub_proxy_inputs(monkeypatch, tmp_path, script_notok)
    try:
        with pytest.raises(seat_egress_proxy.EgressLayerUnavailable) as caught2:
            with seat_egress_proxy.start_proxy(allowlist_id="grok-review"):
                pytest.fail("tokenless proxy must not yield")
        assert caught2.value.code == seat_egress_proxy.START_FAILED_CODE
        assert not hasattr(caught2.value, "_observed_socket")
        assert not dir_notok.exists()
    finally:
        if sock_notok.exists():
            sock_notok.unlink(missing_ok=True)
        if dir_notok.exists():
            dir_notok.rmdir()


def test_start_proxy_cleans_up_leftover_socket_and_dir_after_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a proxy hangs on shutdown and must be SIGKILLed, leftover front.sock + dir are removed."""
    front_dir = Path(tempfile.mkdtemp(prefix="pl-seat-front-", dir="/tmp"))
    os.chmod(front_dir, 0o700)
    front_sock = front_dir / "front.sock"
    script = tmp_path / "hang_proxy.py"
    script.write_text(
        "import json, os, socket, time\n"
        f"sock_path = {os.fspath(front_sock)!r}\n"
        "srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "srv.bind(sock_path)\n"
        "srv.listen(1)\n"
        "ready = json.dumps({'socket': sock_path, 'token': 'tok-kill', 'tls_inspection': True, "
        "'inner_sni_check': True, 'fail_closed_front': True})\n"
        "os.write(1, (ready + '\\n').encode('utf-8'))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    _stub_proxy_inputs(monkeypatch, tmp_path, script)
    monkeypatch.setattr(seat_egress_proxy, "_SHUTDOWN_TIMEOUT_S", 0.2)
    try:
        with seat_egress_proxy.start_proxy(allowlist_id="grok-review") as proxy:
            assert front_sock.exists()
        assert proxy._killed is True
        assert proxy._exited is True
        assert not front_dir.exists()
    finally:
        if front_sock.exists():
            front_sock.unlink(missing_ok=True)
        if front_dir.exists():
            front_dir.rmdir()


def test_unconfirmed_exit_with_open_stdout_pipe_cancels_reader_preserves_error_and_skips_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real OS pipe whose writer remains open when exit is unconfirmed must not deadlock teardown,
    must propagate the primary caller exception, mark _exited=False and _protocol_error=True,
    and skip deleting the front socket directory."""
    front_dir = Path(tempfile.mkdtemp(prefix="pl-seat-front-", dir="/tmp"))
    os.chmod(front_dir, 0o700)
    front_sock = front_dir / "front.sock"
    srv = _make_unix_socket(front_sock)

    stdout_r, stdout_w = os.pipe()
    stderr_r, stderr_w = os.pipe()
    stdin_r, stdin_w = os.pipe()
    ready = json.dumps({
        "socket": os.fspath(front_sock),
        "token": "tok-unconfirmed",
        "tls_inspection": True,
        "inner_sni_check": True,
        "fail_closed_front": True,
        "request_accounting": True,
    })
    os.write(stdout_w, (ready + "\n").encode("utf-8"))

    class _StubbornProcess:
        pid = 999999
        returncode = None

        def __init__(self) -> None:
            self.stdin = os.fdopen(stdin_w, "w", encoding="utf-8")
            self.stdout = os.fdopen(stdout_r, "r", encoding="utf-8")
            self.stderr = os.fdopen(stderr_r, "r", encoding="utf-8")
            self.killed = False

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd=["fake"], timeout=timeout or 0.1)

        def kill(self):
            self.killed = True

    proc = _StubbornProcess()
    _stub_proxy_inputs(monkeypatch, tmp_path, tmp_path / "unused.py")
    monkeypatch.setattr(seat_egress_proxy.subprocess, "Popen", lambda *_a, **_k: proc)

    captured_proxy = None
    t0 = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match="caller primary error"):
            with seat_egress_proxy.start_proxy(
                allowlist_id="grok-review", request_accounting=True,
            ) as proxy:
                captured_proxy = proxy
                raise RuntimeError("caller primary error")
        elapsed = time.monotonic() - t0
        assert elapsed < 3.0, f"teardown hung on open stdout pipe ({elapsed:.2f}s)"
        assert proc.killed is True
        assert captured_proxy is not None
        assert captured_proxy._exited is False
        assert captured_proxy._killed is True
        assert captured_proxy._protocol_error is True
        assert captured_proxy._reader is not None and not captured_proxy._reader.is_alive()
        assert seat_egress_proxy.completion(captured_proxy).complete is False
        # Unconfirmed exit MUST NOT delete the live socket directory.
        assert front_dir.is_dir()
        assert front_sock.exists()
    finally:
        for fd in (stdout_w, stderr_w, stdin_r):
            try:
                os.close(fd)
            except OSError:
                pass
        srv.close()
        front_sock.unlink(missing_ok=True)
        if front_dir.exists():
            front_dir.rmdir()


def test_stream_reader_fails_closed_on_truncated_utf8_and_oserror_after_end_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Truncated multi-byte UTF-8 at EOF or OSError after a valid end marker must set
    _protocol_error=True so completion() never reports complete=True."""
    # 1. Truncated UTF-8 sequence at EOF after a valid end marker.
    r_fd, w_fd = os.pipe()
    end_line = json.dumps({"event": "end", "requests": 0, "counted": 0, "budget": None}).encode("utf-8") + b"\n"
    os.write(w_fd, end_line + b"\xe2\x82")  # incomplete 3-byte UTF-8 sequence
    os.close(w_fd)

    class _FakeProc:
        def __init__(self, stdout):
            self.stdout = stdout
            self.returncode = 0

    stdout_obj = os.fdopen(r_fd, "r", encoding="utf-8")
    proxy = seat_egress_proxy.SeatEgressProxy(
        socket="/tmp/pl-seat-front-fake/front.sock",
        proxy_url="http://127.0.0.1:1",
        ca_cert=tmp_path / "ca.pem",
        ca_sha256="0" * 64,
        inner_sni_check=True,
        process=_FakeProc(stdout_obj),
        allowlist_id="grok-review",
        allowlist_digest="0" * 64,
        allowlist_sha256="0" * 64,
        _rules=(),
        request_accounting=True,
    )
    reader = seat_egress_proxy._StreamReader(proxy)
    reader.join(timeout=3.0)
    assert not reader.is_alive()
    with proxy._cond:
        proxy._exited = True
        proxy._returncode = 0
    assert proxy._protocol_error is True
    assert seat_egress_proxy.completion(proxy).complete is False

    # 2. OSError during os.read after a valid end marker.
    r2_fd, w2_fd = os.pipe()
    os.write(w2_fd, end_line)
    stdout2 = os.fdopen(r2_fd, "r", encoding="utf-8")
    proxy2 = seat_egress_proxy.SeatEgressProxy(
        socket="/tmp/pl-seat-front-fake/front.sock",
        proxy_url="http://127.0.0.1:1",
        ca_cert=tmp_path / "ca.pem",
        ca_sha256="0" * 64,
        inner_sni_check=True,
        process=_FakeProc(stdout2),
        allowlist_id="grok-review",
        allowlist_digest="0" * 64,
        allowlist_sha256="0" * 64,
        _rules=(),
        request_accounting=True,
    )
    real_os_read = os.read
    read_calls = {"n": 0}
    second_ready = threading.Event()

    def _flaky_read(fd: int, n: int) -> bytes:
        if fd == r2_fd:
            read_calls["n"] += 1
            if read_calls["n"] == 1:
                chunk = real_os_read(fd, n)
                second_ready.set()
                return chunk
            raise OSError("simulated pipe read failure")
        return real_os_read(fd, n)

    monkeypatch.setattr(seat_egress_proxy.os, "read", _flaky_read)
    try:
        reader2 = seat_egress_proxy._StreamReader(proxy2)
        assert second_ready.wait(timeout=2.0)
        os.write(w2_fd, b"x")
        reader2.join(timeout=3.0)
        assert not reader2.is_alive()
        with proxy2._cond:
            proxy2._exited = True
            proxy2._returncode = 0
        assert proxy2._protocol_error is True
        assert seat_egress_proxy.completion(proxy2).complete is False
    finally:
        os.close(w2_fd)


def test_cleanup_front_socket_dir_defensive_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify every refusal boundary: unexpected sibling alongside real socket, regular file,
    symlink dir, non-0700 mode, wrong prefix, traversal, NUL byte, symlink loop, operator TMPDIR."""
    # Use a short /tmp-rooted directory so AF_UNIX bind stays well under sun_path's 108-byte cap.
    with tempfile.TemporaryDirectory(prefix="pl-ft-", dir="/tmp") as short_root:
        root = Path(short_root)
        os.chmod(root, 0o700)

        # 1. Unexpected sibling alongside a real Unix socket -> leaves BOTH sibling and socket untouched.
        d_sib = root / "pl-seat-front-sib1"
        d_sib.mkdir(mode=0o700)
        os.chmod(d_sib, 0o700)
        sock_sib = d_sib / "front.sock"
        srv_sib = _make_unix_socket(sock_sib)
        sibling = d_sib / "keep.txt"
        sibling.write_text("keep", encoding="utf-8")
        try:
            assert seat_egress_proxy._cleanup_front_socket_dir(os.fspath(sock_sib), trusted_root=root) is False
            assert d_sib.is_dir()
            assert sock_sib.exists()
            assert sibling.read_text(encoding="utf-8") == "keep"
        finally:
            srv_sib.close()

        # 2. Regular file named front.sock (not a socket) -> untouched.
        d_reg = root / "pl-seat-front-reg1"
        d_reg.mkdir(mode=0o700)
        os.chmod(d_reg, 0o700)
        reg_file = d_reg / "front.sock"
        reg_file.write_text("not a socket", encoding="utf-8")
        assert seat_egress_proxy._cleanup_front_socket_dir(os.fspath(reg_file), trusted_root=root) is False
        assert reg_file.is_file()
        assert d_reg.is_dir()

        # 3. Symlink front_dir -> untouched (both symlink and target).
        target_dir = tmp_path / "target-real"
        target_dir.mkdir(mode=0o700)
        os.chmod(target_dir, 0o700)
        link_dir = root / "pl-seat-front-link1"
        link_dir.symlink_to(target_dir)
        assert seat_egress_proxy._cleanup_front_socket_dir(
            os.fspath(link_dir / "front.sock"), trusted_root=root,
        ) is False
        assert link_dir.is_symlink()
        assert target_dir.is_dir()

        # 4. Non-0700 mode (0755) -> untouched.
        d_mode = root / "pl-seat-front-mode1"
        d_mode.mkdir(mode=0o755)
        os.chmod(d_mode, 0o755)
        assert seat_egress_proxy._cleanup_front_socket_dir(
            os.fspath(d_mode / "front.sock"), trusted_root=root,
        ) is False
        assert d_mode.is_dir()

        # 5. Wrong prefix, empty suffix, traversal, embedded NUL.
        d_wrong = root / "other-prefix-123"
        d_wrong.mkdir(mode=0o700)
        os.chmod(d_wrong, 0o700)
        assert seat_egress_proxy._cleanup_front_socket_dir(
            os.fspath(d_wrong / "front.sock"), trusted_root=root,
        ) is False
        assert d_wrong.is_dir()
        assert seat_egress_proxy._cleanup_front_socket_dir(
            os.fspath(root / "pl-seat-front-" / "front.sock"), trusted_root=root,
        ) is False
        assert seat_egress_proxy._cleanup_front_socket_dir(
            f"{root}/../{root.name}/pl-seat-front-abc/front.sock", trusted_root=root,
        ) is False
        assert seat_egress_proxy._cleanup_front_socket_dir(
            f"{root}/pl-seat-front-abc\x00/front.sock", trusted_root=root,
        ) is False

        # 6. Symlink loop in reported grandparent -> returns False cleanly without RuntimeError.
        loop_a = tmp_path / "loop_a"
        loop_b = tmp_path / "loop_b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
        assert seat_egress_proxy._cleanup_front_socket_dir(
            os.fspath(loop_a / "pl-seat-front-loop1" / "front.sock"), trusted_root=root,
        ) is False

        # 7. Default trusted_root ignores operator TMPDIR outside /tmp.
        op_tmp = tmp_path / "operator-tmpdir"
        op_tmp.mkdir(mode=0o700)
        op_dir = op_tmp / "pl-seat-front-op1"
        op_dir.mkdir(mode=0o700)
        os.chmod(op_dir, 0o700)
        monkeypatch.setenv("TMPDIR", os.fspath(op_tmp))
        assert seat_egress_proxy._cleanup_front_socket_dir(os.fspath(op_dir / "front.sock")) is False
        assert op_dir.is_dir()


def test_read_ready_rejects_unterminated_json_when_writer_stays_open_past_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real pipe carrying a complete JSON ready object without a trailing newline must be
    rejected when the writer stays open past _READY_TIMEOUT_S (and still extract secrets for redaction)."""
    r_fd, w_fd = os.pipe()
    secret_tok = "tok_unterminated_ready_secret_99"
    payload = json.dumps({
        "socket": "/tmp/pl-seat-front-unterm/front.sock",
        "token": secret_tok,
        "tls_inspection": True,
        "inner_sni_check": True,
        "fail_closed_front": True,
    }).encode("utf-8")  # intentionally NO trailing newline
    os.write(w_fd, payload)

    class _PipeProc:
        def __init__(self, stdout):
            self.stdout = stdout

    stdout_obj = os.fdopen(r_fd, "r", encoding="utf-8")
    monkeypatch.setattr(seat_egress_proxy, "_READY_TIMEOUT_S", 0.15)
    try:
        with pytest.raises(seat_egress_proxy.EgressLayerUnavailable) as caught:
            seat_egress_proxy._read_ready(_PipeProc(stdout_obj))
        assert caught.value.code == seat_egress_proxy.START_FAILED_CODE
        assert secret_tok in getattr(caught.value, "_observed_secrets", ())
    finally:
        stdout_obj.close()
        os.close(w_fd)
