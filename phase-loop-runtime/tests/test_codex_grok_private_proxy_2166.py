"""Regression tests for Consiliency/agent-harness#2166: credential-free loopback
egress proxy for jailed Codex and jailed Grok seats."""

from __future__ import annotations

import contextlib
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    grok_jail_surface,
    grok_tool_surface,
    leg_detail_vocabulary,
    panel_invoker as pi,
    seat_codex_credential as codex_cred,
    seat_egress_proxy,
    seat_jail,
    seat_profile_codex,
    seat_profile_grok,
    seat_profiles,
    seat_route_contract,
    seat_window,
    seat_window_supply_codex,
)

PROXY_URL = "http://127.0.0.1:3128"


def test_start_private_proxy_allowlists_and_forward_arguments(monkeypatch):
    seen: list[dict[str, object]] = []

    @contextlib.contextmanager
    def fake_start_proxy(**kwargs):
        seen.append(kwargs)
        yield SimpleNamespace(proxy_url=PROXY_URL, private_proxy_token=b"tok")

    monkeypatch.setattr(seat_egress_proxy, "_start_proxy", fake_start_proxy)
    named = (("CONNECT", "auth.openai.com", None),)
    for allowlist_id in ("gemini", "codex", "grok", "grok-review"):
        with seat_egress_proxy.start_private_proxy(
            allowlist_id=allowlist_id, refuse_all=True, request_budget=1, named=named,
        ) as proxy:
            assert proxy.proxy_url == PROXY_URL
    assert len(seen) == 4
    for call, allowlist_id in zip(seen, ("gemini", "codex", "grok", "grok-review")):
        assert call["allowlist_id"] == allowlist_id
        assert call["refuse_all"] is True
        assert call["request_budget"] == 1
        assert call["named"] == named
        assert call["front_config"] == {"inner_sni_check": True, "private_gemini": True}

    with pytest.raises(ValueError):
        seat_egress_proxy.start_private_proxy(allowlist_id="unlisted")
    with pytest.raises(ValueError):
        seat_egress_proxy.start_private_gemini_proxy(allowlist_id="codex")
    with pytest.raises(ValueError):
        seat_egress_proxy.start_private_gemini_proxy(allowlist_id="grok-review")


@pytest.mark.parametrize(
    "leg,subcode,empty_on_none",
    [
        ("codex", "codex_proxy_url_invalid", False),
        ("grok", "grok_proxy_url_invalid", True),
    ],
)
def test_profile_env_hooks_validate_literal_loopback_url(leg, subcode, empty_on_none):
    profile = seat_profiles.profile_for(leg)
    assert profile is not None

    none_env = dict(profile.env(seat_route_contract.EnvInputs(None, egress_proxy=None)))
    if empty_on_none:
        assert none_env == {}
    else:
        assert none_env["HTTPS_PROXY"] == ""

    for accepted in (PROXY_URL, "<egress-proxy>"):
        env = dict(profile.env(seat_route_contract.EnvInputs(None, egress_proxy=accepted)))
        assert env["HTTPS_PROXY"] == PROXY_URL

    for bad in ("", "http://srt:tok@127.0.0.1:3128", "http://127.0.0.1:9999", "https://127.0.0.1:3128"):
        with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
            profile.env(seat_route_contract.EnvInputs(None, egress_proxy=bad))
        assert exc.value.code == f"seat_sandbox_refused:{subcode}"


def test_codex_and_grok_raw_owner_argv_and_env_are_credential_free(tmp_path, monkeypatch):
    from test_seat_codex_leg import prepare as prepare_codex

    codex_seat = prepare_codex(tmp_path / "codex", monkeypatch)
    try:
        token = codex_seat.private_proxy_token
        assert token == b"synthetic-proxy-password"
        for jail in (codex_seat.jail, codex_seat.probe_jail):
            assert jail.env["HTTPS_PROXY"] == PROXY_URL
            raw_owner = "\0".join(jail.process_owner)
            assert PROXY_URL in raw_owner
            assert token.decode() not in raw_owner
            assert "srt:" not in raw_owner
            assert "@" not in jail.env["HTTPS_PROXY"]
            assert seat_jail.actual_profile_digest(jail) == seat_jail.jail_profile_digest("codex")
    finally:
        for jail in (codex_seat.jail, codex_seat.probe_jail):
            seat_jail.close_jail_fds(jail)
            for attr in ("standalone_runtime", "dependency"):
                held = getattr(jail, attr, None)
                if held is not None and callable(getattr(held, "close", None)):
                    held.close()

    from test_grok_seat_profile import _built as build_grok

    grok_jail = build_grok(tmp_path / "grok")
    try:
        assert grok_jail.env["HTTPS_PROXY"] == PROXY_URL
        raw_owner = "\0".join(grok_jail.process_owner)
        assert PROXY_URL in raw_owner
        assert "srt:" not in raw_owner
        assert "@" not in grok_jail.env["HTTPS_PROXY"]
        assert seat_jail.actual_profile_digest(grok_jail) == seat_jail.jail_profile_digest("grok")
    finally:
        seat_jail.close_jail_fds(grok_jail)


@pytest.mark.parametrize(
    "proxy_url,proxy_token,expected",
    [
        (PROXY_URL, b"", "seat_sandbox_refused:codex_proxy_token_missing"),
        ("http://srt:tok@127.0.0.1:3128", b"tok", "seat_sandbox_refused:codex_proxy_url_invalid"),
        ("<egress-proxy>", b"tok", "seat_sandbox_refused:codex_proxy_url_invalid"),
    ],
)
def test_prepare_jailed_codex_refuses_bad_proxy_before_creating_seat_dir(
    tmp_path, monkeypatch, proxy_url, proxy_token, expected
):
    from test_seat_window_vendor_neutral import _codex_prepare_stubs

    _codex_prepare_stubs(monkeypatch, tmp_path)
    seat_dir = tmp_path / "seat-refused"
    egress = SimpleNamespace(ca_cert=b"ca", proxy_url=proxy_url, private_proxy_token=proxy_token)
    with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
        pi._prepare_jailed_codex(
            tmp_path / "review", seat_dir, SimpleNamespace(staged_tree_sha256="c" * 64),
            1, 2, ("artifact", "instructions"), egress,
        )
    assert exc.value.code == expected
    assert not seat_dir.exists()


@pytest.mark.parametrize(
    "proxy_url,proxy_token,expected",
    [
        (PROXY_URL, b"", "seat_sandbox_refused:grok_proxy_token_missing"),
        ("http://srt:tok@127.0.0.1:3128", b"tok", "seat_sandbox_refused:grok_proxy_url_invalid"),
        ("<egress-proxy>", b"tok", "seat_sandbox_refused:grok_proxy_url_invalid"),
    ],
)
def test_prepare_jailed_grok_refuses_bad_proxy_before_creating_seat_dir(
    tmp_path, monkeypatch, proxy_url, proxy_token, expected
):
    monkeypatch.setattr(pi, "_approved_stage_or_refuse", lambda review_dir, auth: review_dir)
    monkeypatch.setattr(grok_jail_surface, "staged_config_bytes", lambda: b"cfg")
    monkeypatch.setattr(
        grok_jail_surface, "resolve_subject",
        lambda env=None: SimpleNamespace(path="/usr/bin/true", sha256="a" * 64),
    )
    seat_dir = tmp_path / "grok-seat-refused"
    egress = SimpleNamespace(ca_cert=b"ca", proxy_url=proxy_url, private_proxy_token=proxy_token)
    with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
        pi._prepare_jailed_grok(
            tmp_path / "review", seat_dir, SimpleNamespace(staged_tree_sha256="c" * 64),
            1, 2, ("artifact", "instructions"), egress, deadline_s=60.0,
        )
    assert exc.value.code == expected
    assert not seat_dir.exists()


def test_prepare_jailed_grok_without_the_certificate_cannot_build_its_jail(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_grok_credential

    monkeypatch.setattr(pi, "_approved_stage_or_refuse", lambda review_dir, auth: review_dir)
    monkeypatch.setattr(grok_jail_surface, "staged_config_bytes", lambda: b"cfg")
    monkeypatch.setattr(
        grok_jail_surface, "resolve_subject",
        lambda env=None: SimpleNamespace(path="/usr/bin/true", sha256="a" * 64),
    )
    monkeypatch.setattr(seat_grok_credential, "stage_grok_seat_credential", lambda *a, **k: None)
    egress = SimpleNamespace(
        ca_cert=tmp_path / "gone.pem", proxy_url=PROXY_URL, private_proxy_token=b"tok")
    with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
        pi._prepare_jailed_grok(
            tmp_path / "review", tmp_path / "seat", SimpleNamespace(staged_tree_sha256="c" * 64),
            1, 2, ("artifact", "instructions"), egress, deadline_s=60.0,
        )
    assert exc.value.code == "seat_sandbox_refused:jail_build"


@pytest.mark.parametrize(
    "proxy_url,proxy_token,expected",
    [
        (PROXY_URL, b"", "seat_sandbox_refused:codex_proxy_token_missing"),
        ("http://srt:tok@127.0.0.1:3128", b"tok", "seat_sandbox_refused:codex_proxy_url_invalid"),
    ],
)
def test_exec_jailed_codex_refuses_early_preserves_primary_and_skips_window_board(
    tmp_path, monkeypatch, proxy_url, proxy_token, expected
):
    cleaned: list[tuple[object, object]] = []
    window_events: list[str] = []

    def fake_cleanup(seat, *, primary=None, **_kwargs):
        cleaned.append((seat, getattr(primary, "code", None)))

    monkeypatch.setattr(pi, "_cleanup_jailed_seat", fake_cleanup)
    monkeypatch.setattr(
        pi, "_run_leg_with_liveness",
        lambda *a, **k: pytest.fail("spawn must not run after proxy refusal"),
    )
    copy = codex_cred.CodexSeatCopy(
        data=b"{}", secrets=(b"bearer-secret-123456",), tokens_sha256="0" * 64,
        expires_at=int(time.time()) + 3600,
    )
    jail = SimpleNamespace(provider_argv0="/seat/bin/codex", env={"HTTPS_PROXY": proxy_url})
    seat = SimpleNamespace(
        codex_copy=copy, jail=jail, probe_jail=jail, holder_pid=1, seat_dir=tmp_path,
        notices=[], private_proxy_token=proxy_token,
    )
    board = SimpleNamespace(
        proxy=object(),
        start=lambda *a, **k: window_events.append("start") or True,
        finish=lambda *a, **k: window_events.append("finish"),
    )
    with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
        pi._exec_jailed_codex_leg(
            seat, deadline_s=30, model="m", prompt="p", broker_evidence=None,
            window_board=board, quiescence_latch=object(), review_authorization=object(),
        )
    assert exc.value.code == expected
    assert cleaned == [(seat, expected)]
    assert window_events == []


@pytest.mark.parametrize(
    "proxy_url,proxy_token,expected",
    [
        (PROXY_URL, b"", "seat_sandbox_refused:grok_proxy_token_missing"),
        ("http://srt:tok@127.0.0.1:3128", b"tok", "seat_sandbox_refused:grok_proxy_url_invalid"),
    ],
)
def test_exec_jailed_grok_refuses_early_preserves_primary_across_recursion_error(
    tmp_path, monkeypatch, proxy_url, proxy_token, expected
):
    cleaned: list[tuple[object, object]] = []
    removed: list[Path] = []
    window_events: list[str] = []

    def fake_cleanup(seat, *, primary=None, **_kwargs):
        cleaned.append((seat, getattr(primary, "code", None)))

    def exploding_remove(path):
        removed.append(path)
        raise RecursionError("synthetic deep staged tree")

    monkeypatch.setattr(pi, "_cleanup_jailed_seat", fake_cleanup)
    monkeypatch.setattr(pi, "_remove_grok_staged", exploding_remove)
    monkeypatch.setattr(
        pi, "_run_leg_with_liveness",
        lambda *a, **k: pytest.fail("spawn must not run after proxy refusal"),
    )
    jail = SimpleNamespace(provider_argv0="/seat/bin/grok", env={"HTTPS_PROXY": proxy_url})
    seat = SimpleNamespace(
        jail=jail, probe_jail=jail, holder_pid=1, seat_dir=tmp_path,
        expires_at=None, private_proxy_token=proxy_token,
    )
    grok_seat = SimpleNamespace(
        seat=seat, jail=jail, credential=SimpleNamespace(scan_values=(b"grok-bearer-123456",)),
    )
    board = SimpleNamespace(
        proxy=object(),
        start=lambda *a, **k: window_events.append("start") or True,
        finish=lambda *a, **k: window_events.append("finish"),
    )
    with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
        pi._exec_jailed_grok_leg(
            grok_seat, deadline_s=30, model="m", prompt="p", broker_evidence=None,
            window_board=board, quiescence_latch=object(), review_authorization=object(),
        )
    assert exc.value.code == expected
    assert cleaned == [(seat, expected)]
    assert removed == [tmp_path]
    assert window_events == []


def test_exec_jailed_codex_and_grok_output_guards_scan_parent_token(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_remove_grok_staged", lambda _p: None)
    monkeypatch.setattr(pi, "_parent_auth_state", lambda *a: "unavailable")
    monkeypatch.setattr(pi, "_record_executable_dependency_evidence", lambda *a, **k: None)
    monkeypatch.setattr(seat_profile_codex, "jailed_codex_command", lambda _i: ["codex", "exec"])
    monkeypatch.setattr(seat_profile_grok, "jailed_grok_command", lambda _i: ["grok"])
    monkeypatch.setattr(grok_jail_surface, "after_check_in_h", lambda *a: None)

    codex_token = b"codex-parent-proxy-secret-2166"
    copy = codex_cred.CodexSeatCopy(
        data=b"{}", secrets=(b"codex-bearer-secret-2166",), tokens_sha256="0" * 64,
        expires_at=int(time.time()) + 3600,
    )
    monkeypatch.setattr(
        pi._seat_uid, "read_in_h",
        lambda pid, root, rel, cap: b"AGREE" if rel == "panel-codex.txt" else copy.data,
    )

    def leak_run(_cmd, *, stdout_guard, **_kw):
        chunk = b"leaked " + codex_token + b"\n"
        stdout_guard(chunk)
        return SimpleNamespace(returncode=0, stdout=chunk.decode(), stderr="")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", leak_run)
    codex_jail = SimpleNamespace(
        provider_argv0="/seat/bin/codex", profile_digest="d", profile_id="p",
        filter_digest="f", env={"HTTPS_PROXY": PROXY_URL},
    )
    codex_seat = SimpleNamespace(
        codex_copy=copy, jail=codex_jail, probe_jail=codex_jail, holder_pid=1,
        seat_dir=tmp_path / "c", notices=[], private_proxy_token=codex_token,
    )
    codex_sink: list = []

    @pi._retained_leg_exec
    def run_codex(_leg):
        return pi._exec_jailed_codex_leg(
            codex_seat, deadline_s=30, model="m", prompt="p", broker_evidence={},
            failure_detail_sink=codex_sink,
        )

    codex_status, codex_text = run_codex("codex")
    assert codex_status == "DEGRADED" and codex_text == ""
    assert any(f.template == "codex_seat_token_in_output" for f in codex_sink)
    codex_records = sorted((tmp_path / "state").rglob("leg-*.json"))
    assert json.loads(codex_records[-1].read_text())["secret_match"]["secret_kind"] == "proxy_credential"

    grok_token = b"grok-parent-proxy-secret-2166"

    def leak_grok(_cmd, *, stdout_guard, **_kw):
        chunk = b"leaked " + grok_token + b"\n"
        stdout_guard(chunk)
        return SimpleNamespace(returncode=0, stdout=chunk.decode(), stderr="")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", leak_grok)
    grok_jail = SimpleNamespace(
        provider_argv0="/seat/bin/grok", profile_digest="d", profile_id="p",
        filter_digest="f", env={"HTTPS_PROXY": PROXY_URL},
    )
    grok_inner = SimpleNamespace(
        jail=grok_jail, probe_jail=grok_jail, holder_pid=1, seat_dir=tmp_path / "g",
        expires_at=None, private_proxy_token=grok_token,
    )
    grok_seat = SimpleNamespace(
        seat=grok_inner, jail=grok_jail,
        credential=SimpleNamespace(scan_values=(b"grok-bearer-secret-2166",)),
    )
    grok_sink: list = []

    @pi._retained_leg_exec
    def run_grok(_leg):
        return pi._exec_jailed_grok_leg(
            grok_seat, deadline_s=30, model="m", prompt="p", broker_evidence={},
            failure_detail_sink=grok_sink,
        )

    grok_status, grok_text = run_grok("grok")
    assert grok_status == "DEGRADED" and grok_text == ""
    assert any(f.template == "grok_seat_token_in_output" for f in grok_sink)
    grok_records = sorted((tmp_path / "state").rglob("leg-*.json"))
    assert json.loads(grok_records[-1].read_text())["secret_match"]["secret_kind"] == "proxy_credential"

    # SL-3 measurement secret scan also scans parent-held proxy token + 12-char suffix.
    measured_secrets = grok_tool_surface._jail_secrets(
        grok_seat, SimpleNamespace(scan_values=(b"grok-bearer-secret-2166",)),
    )
    assert grok_token in measured_secrets and grok_token[-12:] in measured_secrets
    missing_seat = SimpleNamespace(
        seat=SimpleNamespace(private_proxy_token=b""), jail=grok_jail,
    )
    with pytest.raises(seat_jail.SeatSandboxRefused) as missing_exc:
        grok_tool_surface._jail_secrets(missing_seat, SimpleNamespace(scan_values=()))
    assert missing_exc.value.code == "seat_sandbox_refused:grok_proxy_token_missing"


def test_codex_window_scanner_and_header_free_bracket():
    # Window scanner preserves credential-free codex_copy=None and requires private_proxy_token.
    token = b"window-proxy-token-2166"
    cred_free_seat = SimpleNamespace(
        codex_copy=None, private_proxy_token=token,
        jail=SimpleNamespace(env={"HTTPS_PROXY": PROXY_URL}),
    )
    assert seat_window_supply_codex.scan_secrets(cred_free_seat) == (token,)

    missing = SimpleNamespace(
        codex_copy=None, private_proxy_token=b"",
        jail=SimpleNamespace(env={"HTTPS_PROXY": PROXY_URL}),
    )
    with pytest.raises(seat_jail.SeatSandboxRefused) as exc:
        seat_window_supply_codex.scan_secrets(missing)
    assert exc.value.code == "seat_sandbox_refused:codex_proxy_token_missing"

    # Bracket script rejects credentialed HTTPS_PROXY before opening any socket.
    bad = subprocess.run(
        [sys.executable, "-I", "-c", seat_window_supply_codex._FAIL_CLOSED_FRONT],
        env={"HTTPS_PROXY": "http://srt:tok@127.0.0.1:3128"},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert bad.returncode == 2

    # Bracket script sends header-free CONNECT chatgpt.com:443 and counts extra + reply bytes.
    requests_seen: list[bytes] = []
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    port = server.getsockname()[1]
    server.listen(4)

    def serve():
        for _ in range(2):
            conn, _ = server.accept()
            with conn:
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                requests_seen.append(head)
                conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                conn.recv(4096)  # read mismatched ClientHello, then close with 0 upstream bytes

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        patched_script = seat_window_supply_codex._FAIL_CLOSED_FRONT.replace(
            '("127.0.0.1", 3128)', f'("127.0.0.1", {port})',
        )
        ok = subprocess.run(
            [sys.executable, "-I", "-c", patched_script],
            env={"HTTPS_PROXY": PROXY_URL},
            capture_output=True, text=True, timeout=15, check=False,
        )
        thread.join(timeout=5)
    finally:
        server.close()
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.strip() == "UPSTREAM_BYTES 0 0"
    assert len(requests_seen) == 2
    for req in requests_seen:
        assert req.startswith(b"CONNECT chatgpt.com:443 HTTP/1.1\r\n")
        assert b"Proxy-Authorization" not in req


def test_claude_gemini_digests_legacy_w1_pins_and_od10_notice_closure(monkeypatch):
    # Gemini's jail profile digests remain byte-identical to pre-#2166 pins. Claude's moved
    # once, when its profile took the allowlist (agent-harness#1820).
    monkeypatch.setattr(seat_jail, "_system_mounts", lambda: [
        "--ro-bind", "/fixed/usr", "/usr", "--perms", "0755", "--dir", "/etc",
        "--ro-bind", "/fixed/etc/hosts", "/etc/hosts",
    ])
    assert seat_jail.jail_profile_digest("claude", "aarch64") == (
        "04c932ea4e91f8ac1ffdea2063872881d59bdfae420ae75d3278a5a2432b5ec7"
    )
    assert seat_jail.jail_profile_digest("claude", "x86_64") == (
        "b855dcdbb5bf7add8e02976b49637591c2e9b7e97ec3d36d2a974f473ea743f1"
    )
    assert seat_jail.jail_profile_digest("gemini", "aarch64") == (
        "262aacde561264ceb8690673e14722163a624cb736bd5261f2cf4d8d5454e63f"
    )
    assert seat_jail.jail_profile_digest("gemini", "x86_64") == (
        "af2d9d58bc0e63f1b15c183301e40e106f4d5b7bab710245d1f5a1c318b91d5f"
    )

    # Legacy Gemini W1 pins remain untouched.
    assert seat_window.OWNER_W1_GRANT_SHA256 == (
        "6145c5c47aa724133622ca8cd19f461fd21ae798a57521bd89f9c642ef9c0041"
    )
    assert seat_window.OWNER_W1_PACKET_SHA256 == (
        "bfc7b22c3cf60cc41a9a400397ffdf23d46f2154001554046b23410fd097e361"
    )

    # The 4 new launch-time proxy refusals are in NOTICES and HARNESS_DETAIL_CODES,
    # while remaining excluded from OD-10 NOTICE_CODES.
    new_codes = {
        "seat_sandbox_refused:codex_proxy_token_missing",
        "seat_sandbox_refused:codex_proxy_url_invalid",
        "seat_sandbox_refused:grok_proxy_token_missing",
        "seat_sandbox_refused:grok_proxy_url_invalid",
    }
    assert new_codes <= set(seat_jail.NOTICES)
    assert new_codes <= set(leg_detail_vocabulary.HARNESS_DETAIL_CODES)
    assert new_codes.isdisjoint(seat_jail.NOTICE_CODES)
