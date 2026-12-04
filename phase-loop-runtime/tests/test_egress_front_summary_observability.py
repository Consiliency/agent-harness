"""Closed-vocabulary pre-request seat egress front_summary observability tests
(Consiliency/agent-harness#2473)."""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_egress_proxy as sep


def _zero_front_summary(**overrides: int) -> dict[str, int]:
    base = {key: 0 for key in sep.FRONT_SUMMARY_FIELDS}
    base.update(overrides)
    return base


def _make_stub_proxy(
    *,
    front_summary_enabled: bool = False,
    request_budget: int | None = None,
    request_accounting: bool = False,
) -> sep.SeatEgressProxy:
    proc = SimpleNamespace(stdin=None, stdout=None, poll=lambda: 0, returncode=0)
    return sep.SeatEgressProxy(
        socket="/tmp/stub.sock",
        proxy_url=sep.SEAT_PROXY_URL,
        ca_cert=Path("/tmp/ca.crt"),
        ca_sha256="0" * 64,
        inner_sni_check=True,
        process=proc,  # type: ignore[arg-type]
        allowlist_id="codex",
        allowlist_digest="1" * 64,
        allowlist_sha256="2" * 64,
        _rules=({"method": "POST", "host": "chatgpt.com", "port": 443, "path": "/backend-api/codex/responses"},),
        request_budget=request_budget,
        request_accounting=request_accounting,
        _front_summary_enabled=front_summary_enabled,
    )


def _client_hello(sni: bytes) -> bytes:
    ext = (
        b"\x00\x00"
        + (len(sni) + 5).to_bytes(2, "big")
        + (len(sni) + 3).to_bytes(2, "big")
        + b"\x00"
        + len(sni).to_bytes(2, "big")
        + sni
    )
    body = b"\x03\x03" + b"\x00" * 32 + b"\x00" + b"\x00\x02\x13\x01" + b"\x01\x00" + len(ext).to_bytes(2, "big") + ext
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x03" + len(hs).to_bytes(2, "big") + hs


def _wait_for_event_count(event_log: Path, event_name: str, count: int = 1, *, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if event_log.exists():
            lines = event_log.read_text(encoding="utf-8").splitlines()
            if lines.count(event_name) >= count:
                return
        time.sleep(0.01)
    actual = event_log.read_text(encoding="utf-8").splitlines() if event_log.exists() else []
    raise AssertionError(f"timed out waiting for {event_name!r} x{count}; observed {actual!r}")


def _send_fence(proc: subprocess.Popen[str], fence_id: str) -> list[dict[str, object]]:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps({"op": "fence", "id": fence_id}, separators=(",", ":")) + "\n")
    proc.stdin.flush()
    seen: list[dict[str, object]] = []
    while True:
        line = proc.stdout.readline()
        assert line, "proxy stdout closed before fence ack"
        doc = json.loads(line)
        seen.append(doc)
        if doc.get("event") == "fence" and doc.get("id") == fence_id:
            return seen


def _write_fake_srt(
    work_dir: Path,
    srt_socket_path: Path,
    event_log_path: Path,
    *,
    allow_half_open: bool = False,
) -> Path:
    fake_srt = work_dir / "fake-srt.mjs"
    fake_srt.write_text(
        "import { appendFileSync } from 'node:fs';\n"
        "import { createServer } from 'node:net';\n"
        "let server = null;\n"
        "const openSocks = new Set();\n"
        f"const SOCK = {json.dumps(str(srt_socket_path))};\n"
        f"const EVENTS = {json.dumps(str(event_log_path))};\n"
        f"const ALLOW_HALF_OPEN = {'true' if allow_half_open else 'false'};\n"
        "const note = ev => appendFileSync(EVENTS, ev + '\\n', 'utf8');\n"
        "export const SandboxManager = {\n"
        "  async initialize() {\n"
        "    server = createServer({ allowHalfOpen: ALLOW_HALF_OPEN }, sock => {\n"
        "      openSocks.add(sock);\n"
        "      let tag = 'unknown';\n"
        "      sock.on('end', () => note(`end:${tag}`));\n"
        "      sock.on('close', () => { openSocks.delete(sock); note(`close:${tag}`); });\n"
        "      sock.on('error', () => {});\n"
        "      let buf = Buffer.alloc(0);\n"
        "      let handled = false;\n"
        "      sock.on('data', chunk => {\n"
        "        if (handled) return;\n"
        "        buf = Buffer.concat([buf, chunk]);\n"
        "        const idx = buf.indexOf('\\r\\n\\r\\n');\n"
        "        if (idx === -1) return;\n"
        "        handled = true;\n"
        "        const line = buf.slice(0, idx).toString('latin1').split('\\r\\n')[0];\n"
        "        if (line.includes('non200.test')) {\n"
        "          tag = 'non200';\n"
        "          note('connect:non200');\n"
        "          sock.end('HTTP/1.1 502 Bad Gateway\\r\\n\\r\\n');\n"
        "        } else if (line.includes('partialeof.test')) {\n"
        "          tag = 'partialeof';\n"
        "          note('connect:partialeof');\n"
        "          sock.end('HTTP/1.1 200 Connection Estab');\n"
        "        } else if (line.includes('hold.test')) {\n"
        "          tag = 'hold';\n"
        "          note('connect:hold');\n"
        "        } else if (line.includes('halfopen.test')) {\n"
        "          tag = 'halfopen';\n"
        "          note('connect:halfopen');\n"
        "          sock.write('HTTP/1.1 200 Connection Established\\r\\n\\r\\n');\n"
        "          // Deliberately leave server side open on client FIN when allowHalfOpen is true.\n"
        "        } else if (line.includes('tlsdrop.test')) {\n"
        "          tag = 'tlsdrop';\n"
        "          note('connect:tlsdrop');\n"
        "          sock.write('HTTP/1.1 200 Connection Established\\r\\n\\r\\n');\n"
        "          setTimeout(() => sock.destroy(), 30);\n"
        "        }\n"
        "      });\n"
        "    });\n"
        "    await new Promise((resolve, reject) => {\n"
        "      server.once('error', reject);\n"
        "      server.listen(SOCK, resolve);\n"
        "    });\n"
        "  },\n"
        "  getMitmCA() { return { secureContexts: new Map() }; },\n"
        "  getLinuxHttpSocketPath() { return SOCK; },\n"
        "  getProxyAuthToken() { return 'fake-token-12345678'; },\n"
        "  async reset() {\n"
        "    for (const sock of [...openSocks]) sock.destroy();\n"
        "    if (server) await new Promise(resolve => server.close(() => resolve()));\n"
        "  },\n"
        "};\n",
        encoding="utf-8",
    )
    return fake_srt


@contextlib.contextmanager
def _start_real_proxy_mjs(
    tmp_path: Path,
    *,
    front_summary: bool,
    request_accounting: bool = False,
    front_idle_ms: int = 30000,
    allow_half_open: bool = False,
):
    # Keep the Unix domain socket path well below Linux's 108-byte sun_path limit
    # regardless of pytest's default tmp_path depth.
    with tempfile.TemporaryDirectory(prefix="pl-fs-", dir="/tmp") as sock_dir:
        srt_sock = Path(sock_dir) / "srt.sock"
        event_log = tmp_path / "srt-events.log"
        fake_srt = _write_fake_srt(
            tmp_path, srt_sock, event_log, allow_half_open=allow_half_open,
        )
        cfg = tmp_path / "proxy.json"
        cfg_doc: dict[str, object] = {
            "allow": [
                {"method": "POST", "host": "non200.test", "port": 443, "path": "/v1"},
                {"method": "POST", "host": "partialeof.test", "port": 443, "path": "/v1"},
                {"method": "POST", "host": "hold.test", "port": 443, "path": "/v1"},
                {"method": "POST", "host": "halfopen.test", "port": 443, "path": "/v1"},
                {"method": "POST", "host": "tlsdrop.test", "port": 443, "path": "/v1"},
            ],
            "ca_cert": str(tmp_path / "ca.pem"),
            "ca_key": str(tmp_path / "ca.key"),
            "inner_sni_check": True,
            "private_gemini": True,
            "front_idle_ms": front_idle_ms,
        }
        if front_summary:
            cfg_doc["front_summary"] = True
        if request_accounting:
            cfg_doc["request_accounting"] = True
        cfg.write_text(json.dumps(cfg_doc), encoding="utf-8")
        proc = subprocess.Popen(
            [shutil.which("node"), str(sep._data_path("proxy.mjs")), str(fake_srt), str(cfg)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            ready_line = proc.stdout.readline()
            assert ready_line, proc.stderr.read() if proc.stderr else "no ready line"
            yield proc, json.loads(ready_line), event_log
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def _uds_connect(sock_path: str) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(5.0)
    sock.connect(sock_path)
    return sock


# --- seat_egress_proxy._accept & egress_observation_summary unit tests -------


def test_accept_front_summary_preserves_items_completion_and_summary() -> None:
    proxy = _make_stub_proxy(front_summary_enabled=True, request_accounting=True)
    req_line = json.dumps({
        "event": "request",
        "method": "POST",
        "host": "chatgpt.com",
        "path": "/backend-api/codex/responses",
        "decision": "allow",
    }) + "\n"
    front_doc = _zero_front_summary(front_connections=2, front_auth_refused=1, front_connect_spliced=1, srt_connect_200=1)
    front_line = json.dumps({"event": "front_summary", **front_doc}) + "\n"
    end_line = json.dumps({"event": "end", "requests": 1, "counted": 1, "budget": None}) + "\n"

    sep._accept(proxy, req_line)
    sep._accept(proxy, front_line)
    sep._accept(proxy, end_line)
    proxy._eof = True
    proxy._exited = True
    proxy._returncode = 0

    assert not proxy._protocol_error
    assert len(proxy._items) == 1
    assert sep.completion(proxy).complete is True
    detail = sep.completion_detail(proxy)
    assert detail["last_record"] == "end"
    assert detail["records"] == 2
    obs = sep.egress_observation_summary(proxy)
    assert obs["requests_total"] == 1
    assert obs["front_summary"] == front_doc
    assert obs["protocol_error"] is False
    assert obs["final"] is True


def test_accept_rejects_front_summary_when_disabled_or_unterminated_or_followed_by_non_end() -> None:
    front_doc = _zero_front_summary(front_connections=1, front_auth_refused=1)
    valid_line = json.dumps({"event": "front_summary", **front_doc}) + "\n"

    # 1. Opt-out default rejects front_summary.
    disabled = _make_stub_proxy(front_summary_enabled=False)
    sep._accept(disabled, valid_line)
    assert disabled._protocol_error is True
    assert "front_summary" not in sep.egress_observation_summary(disabled)

    # 2. Unbudgeted stream still requires trailing newline on front_summary.
    unterminated = _make_stub_proxy(front_summary_enabled=True)
    sep._accept(unterminated, valid_line.rstrip("\n"))
    assert unterminated._protocol_error is True

    # 3. Duplicate front_summary rejected.
    dup = _make_stub_proxy(front_summary_enabled=True)
    sep._accept(dup, valid_line)
    assert not dup._protocol_error
    sep._accept(dup, valid_line)
    assert dup._protocol_error is True

    # 4. Request after front_summary rejected even on unaccounted stream.
    trailing_req = _make_stub_proxy(front_summary_enabled=True)
    sep._accept(trailing_req, valid_line)
    sep._accept(
        trailing_req,
        json.dumps({
            "event": "request",
            "method": "POST",
            "host": "chatgpt.com",
            "path": "/backend-api/codex/responses",
            "decision": "allow",
        }) + "\n",
    )
    assert trailing_req._protocol_error is True

    # 5. front_summary after end rejected.
    after_end = _make_stub_proxy(front_summary_enabled=True, request_accounting=True)
    sep._accept(after_end, json.dumps({"event": "end", "requests": 0, "counted": 0, "budget": None}) + "\n")
    sep._accept(after_end, valid_line)
    assert after_end._protocol_error is True

    # 6. Malformed payloads (bool, negative, missing/extra keys) rejected.
    for bad in (
        {**front_doc, "front_connections": True},
        {**front_doc, "front_connections": -1},
        {k: v for k, v in front_doc.items() if k != "front_shutdown_pending"},
        {**front_doc, "extra": 0},
    ):
        p = _make_stub_proxy(front_summary_enabled=True)
        sep._accept(p, json.dumps({"event": "front_summary", **bad}) + "\n")
        assert p._protocol_error is True


# --- panel_invoker validation, compaction, and opt-in scoping ----------------


def test_validated_egress_observation_handles_front_summary_and_rejects_malformed() -> None:
    base = {
        "requests_total": 0,
        "requests_allowed": 0,
        "requests_denied": 0,
        "denied_targets": {},
        "denied_targets_truncated": False,
        "allowed_targets": {},
        "allowed_targets_truncated": False,
        "denied_causes": {},
        "protocol_error": False,
        "final": True,
    }
    valid_front = _zero_front_summary(front_connections=2, front_auth_refused=1, front_connect_spliced=1, srt_connect_200=1)
    validated = pi._validated_egress_observation({**base, "front_summary": valid_front})
    assert validated is not None
    assert validated["front_summary"] == valid_front

    # Omitting front_summary stays valid (opt-out/legacy records).
    without_front = pi._validated_egress_observation(base)
    assert without_front is not None
    assert "front_summary" not in without_front

    # Rejects bool, negative, missing, or extra keys in front_summary.
    for bad in (
        {**valid_front, "srt_connect_200": True},
        {**valid_front, "srt_connect_200": -1},
        {k: v for k, v in valid_front.items() if k != "srt_client_early_close"},
        {**valid_front, "unexpected": 1},
        "not-a-mapping",
    ):
        assert pi._validated_egress_observation({**base, "front_summary": bad}) is None


@pytest.mark.parametrize(
    ("leg", "in_window", "expected_front_summary", "expected_accounting"),
    [
        ("codex", False, True, False),
        ("gemini", False, True, False),
        ("grok", False, False, False),
        ("codex", True, False, True),
        ("gemini", True, False, True),
        ("grok", True, False, True),
    ],
)
def test_default_spawn_opts_in_front_summary_only_for_non_window_codex_and_gemini(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    leg: str,
    in_window: bool,
    expected_front_summary: bool,
    expected_accounting: bool,
) -> None:
    class _StubBroker:
        def __init__(self, *_a, **_k) -> None:
            self.evidence: dict[str, object] = {}

        def run_credentialless_client(self, adapter, *, deadline_s, cancel_event=None):
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker_v1", "status": status, "text": text}, self.evidence

        def close(self) -> None:
            return None

    recorded: list[dict[str, object]] = []

    @contextlib.contextmanager
    def _capture_start_proxy(**kwargs):
        recorded.append(dict(kwargs))
        raise sep.EgressLayerUnavailable("seat_egress_proxy_unavailable")
        yield  # pragma: no cover

    monkeypatch.setattr(pi, "ParentUnixBroker", _StubBroker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(
        pi,
        "derive_review_leg_authorization",
        lambda *a, **k: SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12),
    )
    monkeypatch.setattr(pi, "harden_subscription_model", lambda _leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a: (False, "missing_claude_cli"))
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_gc_stale_panel_scratch", lambda: None)
    monkeypatch.setattr(
        pi,
        "_seat_route_for_spawn",
        lambda *a, **k: (SimpleNamespace(jailed=True, lease=SimpleNamespace(seat_id=7, release=lambda: None)), [], None),
    )
    monkeypatch.setattr(
        pi,
        "_registered_window_board",
        lambda _auth: SimpleNamespace(in_window=True) if in_window else None,
    )
    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_proxy", _capture_start_proxy)
    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_gemini_proxy", _capture_start_proxy)
    monkeypatch.setattr(
        pi._sandbox_policy,
        "select_sandbox_root",
        lambda **k: pi._sandbox_policy.SandboxRootChoice(host=None, path=k["fallback"], fell_back=False, reason=""),
    )
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)

    def _staged(repo, review):
        tree = Path(review) / "pl-panel-stage-fixture"
        (tree / ".git").mkdir(parents=True)
        (tree / ".git/phase-loop-source-commit").write_text("c" * 40, encoding="utf-8")
        return tree

    monkeypatch.setattr(pi._review_stage, "stage_review_tree", _staged)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    pi._default_spawn(
        leg,
        "ARTIFACT",
        mode="review",
        model="m",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )

    assert len(recorded) == 1
    call = recorded[0]
    assert call.get("front_summary", False) is expected_front_summary
    assert call.get("request_accounting", False) is expected_accounting


def test_private_record_bound_compaction_preserves_then_drops_front_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    front_doc = _zero_front_summary(
        front_connections=3,
        front_auth_refused=1,
        front_connect_spliced=2,
        srt_connect_200=2,
    )
    max_egress = {
        "requests_total": 320,
        "requests_allowed": 160,
        "requests_denied": 160,
        "denied_targets": {f"POST {'d' * 150}{i:02d}": 10 for i in range(16)},
        "denied_targets_truncated": True,
        "allowed_targets": {f"POST {'a' * 150}{i:02d}": 10 for i in range(16)},
        "allowed_targets_truncated": True,
        "denied_causes": {"budget": 80, "rules": 80},
        "front_summary": front_doc,
        "protocol_error": False,
        "final": True,
    }

    # 1. Target omission alone suffices -> front_summary preserved across all sinks.
    state1 = tmp_path / "state1"
    monkeypatch.setenv("XDG_STATE_HOME", str(state1))

    @pi._retained_leg_exec
    def fake_leg_keep_front(leg: str):
        obs = pi._EXEC_OBSERVATION.get()
        obs["scan_secrets"] = ()
        obs["egress_observation"] = max_egress
        obs["codex_run"] = {"provider_event_type_counts": {"k" * 12000: 1}}
        return pi._BrokeredSpawnResult("OK", "AGREE", evidence={"broker": True})

    res1 = fake_leg_keep_front("codex")
    assert res1[0] == "OK"
    raw1 = next((state1 / "agent-harness/seat-records").glob("leg-*.json")).read_bytes()
    assert len(raw1) <= pi._PRIVATE_RECORD_MAX_BYTES
    written1 = json.loads(raw1)
    assert written1["egress_observation"]["targets_omitted_for_bound"] is True
    assert written1["egress_observation"]["front_summary"] == front_doc
    assert res1.leg_exec_metadata["egress_observation"] == written1["egress_observation"]
    assert res1.harden_isolation_evidence["egress_observation"] == written1["egress_observation"]

    # 2. Target-omitted egress + front_summary exceeds 16 KiB, but dropping front_summary fits ->
    #    compacted egress_observation kept without front_summary across all sinks.
    base_without_front = {
        **max_egress,
        "denied_targets": {},
        "allowed_targets": {},
        "targets_omitted_for_bound": True,
    }
    base_without_front.pop("front_summary")
    sample_rec = pi.leg_exec_record("codex", 1, [], auth_state="healthy", scan_secrets=())
    sample_rec["egress_observation"] = base_without_front
    sample_rec["codex_run"] = {"provider_event_type_counts": {"": 1}}
    overhead = len((json.dumps(sample_rec, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode())
    filler_len = pi._PRIVATE_RECORD_MAX_BYTES - overhead - 150
    assert filler_len > 0

    state2 = tmp_path / "state2"
    monkeypatch.setenv("XDG_STATE_HOME", str(state2))

    @pi._retained_leg_exec
    def fake_leg_drop_front_only(leg: str):
        obs = pi._EXEC_OBSERVATION.get()
        obs["scan_secrets"] = ()
        obs["egress_observation"] = max_egress
        obs["codex_run"] = {"provider_event_type_counts": {"k" * filler_len: 1}}
        return pi._BrokeredSpawnResult("OK", "AGREE", evidence={"broker": True})

    res2 = fake_leg_drop_front_only("codex")
    assert res2[0] == "OK"
    raw2 = next((state2 / "agent-harness/seat-records").glob("leg-*.json")).read_bytes()
    assert len(raw2) <= pi._PRIVATE_RECORD_MAX_BYTES
    written2 = json.loads(raw2)
    assert "egress_observation" in written2
    assert written2["egress_observation"]["targets_omitted_for_bound"] is True
    assert "front_summary" not in written2["egress_observation"]
    assert res2.leg_exec_metadata["egress_observation"] == written2["egress_observation"]
    assert res2.harden_isolation_evidence["egress_observation"] == written2["egress_observation"]


# --- Real proxy.mjs end-to-end tests over stand-in srt -----------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary unavailable")
def test_proxy_mjs_opt_out_emits_no_front_summary_frame(tmp_path: Path) -> None:
    with _start_real_proxy_mjs(tmp_path, front_summary=False) as (proc, ready, _events):
        with _uds_connect(str(ready["socket"])) as s:
            s.sendall(b"CONNECT phase-loop-bridge-check.invalid:443 HTTP/1.1\r\n"
                      b"Host: phase-loop-bridge-check.invalid:443\r\n"
                      b"Proxy-Authorization: Basic c3J0Og==\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 407")
        assert proc.stdin is not None
        proc.stdin.close()
        out = proc.stdout.read() if proc.stdout else ""
        assert proc.wait(timeout=10) == 0
        assert out == ""


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary unavailable")
def test_proxy_mjs_opt_out_half_open_spliced_tunnel_still_acknowledges_fence(tmp_path: Path) -> None:
    """Regression guard: post-200 mutual socket teardown stays active so a half-open
    srt server cannot hold openSrt > 0 and stall FIRSTSEAT section 14 fence acks."""
    with _start_real_proxy_mjs(
        tmp_path, front_summary=False, allow_half_open=True,
    ) as (proc, ready, events):
        with _uds_connect(str(ready["socket"])) as s:
            s.sendall(b"CONNECT halfopen.test:443 HTTP/1.1\r\nHost: halfopen.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            s.sendall(_client_hello(b"halfopen.test"))
            _wait_for_event_count(events, "connect:halfopen")
        _wait_for_event_count(events, "end:halfopen")

        fence_id = "a" * 32
        frames = _send_fence(proc, fence_id)
        assert frames == [{"event": "fence", "id": fence_id}]

        assert proc.stdin is not None
        proc.stdin.close()
        out = proc.stdout.read() if proc.stdout else ""
        assert proc.wait(timeout=10) == 0
        assert out == ""


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary unavailable")
def test_proxy_mjs_front_summary_counts_every_pre_request_outcome(tmp_path: Path) -> None:
    with _start_real_proxy_mjs(tmp_path, front_summary=True, front_idle_ms=150) as (proc, ready, events):
        front_sock = str(ready["socket"])

        # 1. 407 auth refusal (like _proxy_bridge_confines).
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT phase-loop-bridge-check.invalid:443 HTTP/1.1\r\n"
                      b"Host: phase-loop-bridge-check.invalid:443\r\n"
                      b"Proxy-Authorization: Basic c3J0Og==\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 407")

        # 2. 403 unlisted host.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT unlisted.invalid:443 HTTP/1.1\r\nHost: unlisted.invalid:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 403")

        # 3. Bad SNI / non-ClientHello refusal.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT tlsdrop.test:443 HTTP/1.1\r\nHost: tlsdrop.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            s.sendall(b"NOT-A-TLS-CLIENTHELLO")
            s.recv(64)

        # 4. Early close in connect phase (client disconnects mid-header).
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT tlsdrop.test:443 HTTP/1.1\r\n")

        # 5. Idle timeout in connect phase.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT tlsdrop.test:443")
            assert s.recv(64) == b""

        # 6. Early close in firstflight phase (client closes right after 200).
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT tlsdrop.test:443 HTTP/1.1\r\nHost: tlsdrop.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")

        # 7. Idle timeout in firstflight phase.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT tlsdrop.test:443 HTTP/1.1\r\nHost: tlsdrop.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            assert s.recv(64) == b""

        # 8. srt non-200 response.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT non200.test:443 HTTP/1.1\r\nHost: non200.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            s.sendall(_client_hello(b"non200.test"))
            assert s.recv(64) == b""

        # 9. srt partial header followed by clean EOF -> srt_connect_errors.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT partialeof.test:443 HTTP/1.1\r\nHost: partialeof.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            s.sendall(_client_hello(b"partialeof.test"))
            assert s.recv(64) == b""

        # 10. Client disconnects while waiting for pending srt response -> srt_client_early_close.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT hold.test:443 HTTP/1.1\r\nHost: hold.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            s.sendall(_client_hello(b"hold.test"))
            _wait_for_event_count(events, "connect:hold")
        _wait_for_event_count(events, "close:hold")

        # 11. srt returns 200 and then drops TLS socket without any inner HTTP request -> srt_connect_200.
        with _uds_connect(front_sock) as s:
            s.sendall(b"CONNECT tlsdrop.test:443 HTTP/1.1\r\nHost: tlsdrop.test:443\r\n\r\n")
            assert s.recv(64).startswith(b"HTTP/1.1 200")
            s.sendall(_client_hello(b"tlsdrop.test"))
            assert s.recv(64) == b""
        _wait_for_event_count(events, "close:tlsdrop")

        # Fence deterministically guarantees openFront == 0 and openSrt == 0 before shutdown.
        _send_fence(proc, "b" * 32)
        assert proc.stdin is not None
        proc.stdin.close()
        out = proc.stdout.read() if proc.stdout else ""
        assert proc.wait(timeout=10) == 0

        raw_lines = [line for line in out.splitlines() if line.strip()]
        parsed = [json.loads(line) for line in raw_lines]
        assert len(parsed) == 1
        assert parsed[0]["event"] == "front_summary"
        summary = {k: parsed[0][k] for k in sep.FRONT_SUMMARY_FIELDS}
        assert summary == _zero_front_summary(
            front_connections=11,
            front_auth_refused=1,
            front_connect_refused=2,
            front_connect_early_close=2,
            front_firstflight_early_close=2,
            front_connect_spliced=4,
            srt_connect_errors=1,
            srt_non_200=1,
            srt_connect_200=1,
            srt_client_early_close=1,
            front_shutdown_pending=0,
        )


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary unavailable")
def test_proxy_mjs_shutdown_cutoff_and_accounted_end_ordering(tmp_path: Path) -> None:
    with _start_real_proxy_mjs(
        tmp_path, front_summary=True, request_accounting=True, front_idle_ms=30000,
    ) as (proc, ready, events):
        front_sock = str(ready["socket"])
        pending_firstflight = _uds_connect(front_sock)
        pending_srt = _uds_connect(front_sock)
        try:
            # Leave 1 socket waiting in firstflight at shutdown (200 proves proxy entered firstflight).
            pending_firstflight.sendall(b"CONNECT tlsdrop.test:443 HTTP/1.1\r\nHost: tlsdrop.test:443\r\n\r\n")
            assert pending_firstflight.recv(64).startswith(b"HTTP/1.1 200")
            pending_firstflight.sendall(b"\x16\x03\x03")

            # Leave 1 socket spliced and waiting for srt CONNECT response at shutdown.
            pending_srt.sendall(b"CONNECT hold.test:443 HTTP/1.1\r\nHost: hold.test:443\r\n\r\n")
            assert pending_srt.recv(64).startswith(b"HTTP/1.1 200")
            pending_srt.sendall(_client_hello(b"hold.test"))
            _wait_for_event_count(events, "connect:hold")

            assert proc.stdin is not None
            proc.stdin.close()
            out = proc.stdout.read() if proc.stdout else ""
            assert proc.wait(timeout=10) == 0

            lines = [json.loads(line) for line in out.splitlines() if line.strip()]
            assert len(lines) == 2
            assert lines[0]["event"] == "front_summary"
            assert lines[1] == {"event": "end", "requests": 0, "counted": 0, "budget": None}
            summary = {k: lines[0][k] for k in sep.FRONT_SUMMARY_FIELDS}
            assert summary == _zero_front_summary(
                front_connections=2,
                front_connect_spliced=1,
                front_shutdown_pending=2,
            )
        finally:
            pending_firstflight.close()
            pending_srt.close()
