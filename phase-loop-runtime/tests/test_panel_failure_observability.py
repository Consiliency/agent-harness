"""Closed-vocabulary post-launch failure observability for jailed Codex & Gemini seats.

Refs: Consiliency/agent-harness#2473, Consiliency/agent-harness#1823,
Consiliency/agent-harness#1929.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    panel_invoker as pi,
    seat_codex_evidence as codex_ev,
    seat_egress_proxy as egress_proxy,
)
from phase_loop_runtime.agy_qualification import ProviderErrorClass
from test_seat_codex_evidence import stream
from test_seat_codex_leg import local_reads, prepare
from test_seat_profile_codex import codex_profile as _codex_profile

codex_profile = _codex_profile


def _fake_proxy(
    tmp_path: Path,
    *,
    rules: tuple[dict[str, object], ...],
    items: list[tuple[str, object]],
    eof: bool = True,
    exited: bool = True,
    protocol_error: bool = False,
    allowlist_id: str = "codex",
) -> egress_proxy.SeatEgressProxy:
    ca = tmp_path / "ca.pem"
    tmp_path.mkdir(parents=True, exist_ok=True)
    if not ca.exists():
        ca.write_bytes(b"certificate")
    proc = SimpleNamespace(stdin=None, stdout=None, returncode=0)
    return egress_proxy.SeatEgressProxy(
        socket=str(tmp_path / "proxy.sock"),
        proxy_url="http://127.0.0.1:3128",
        ca_cert=ca,
        ca_sha256="a" * 64,
        inner_sni_check=True,
        process=proc,
        allowlist_id=allowlist_id,
        allowlist_digest="b" * 64,
        allowlist_sha256="c" * 64,
        _rules=rules,
        _items=list(items),
        _protocol_error=protocol_error,
        _eof=eof,
        _exited=exited,
    )


def test_egress_observation_summary_normalizes_canary_and_named_targets(tmp_path):
    rules = (
        {"host": "chatgpt.com", "port": 443, "method": "POST", "path": "/backend-api/codex/responses"},
        {"host": "chatgpt.com", "port": 443, "method": "GET", "path": "/backend-api/wham/accounts/check"},
    )
    canary_a = "deadbeef" * 4 + ".invalid"
    canary_b = "01234567" * 4 + ".invalid"
    items = [
        ("request", egress_proxy.RequestEvent(
            method="POST", host="chatgpt.com", path="/backend-api/codex/responses",
            decision="allow",
        )),
        ("request", egress_proxy.RequestEvent(
            method="POST", host="chatgpt.com", path="<other>",
            decision="deny", cause="rules",
        )),
        ("request", egress_proxy.RequestEvent(
            method="CONNECT", host=canary_a, path=None,
            decision="deny", cause="front",
        )),
        ("request", egress_proxy.RequestEvent(
            method="CONNECT", host=canary_b, path=None,
            decision="deny", cause="front",
        )),
        ("request", egress_proxy.RequestEvent(
            method="GET", host="attacker-named.example.com", path="/secret/token/path",
            decision="deny", cause="rules",
        )),
        ("request", egress_proxy.RequestEvent(
            method="POST", host="chatgpt.com", path="/named/private/leak",
            decision="deny", cause="budget",
        )),
        ("request", egress_proxy.RequestEvent(
            method="CONNECT", host="oauth2.googleapis.com", path=None,
            decision="deny", cause="front",
        )),
        ("fence", "f" * 32),
    ]
    proxy = _fake_proxy(tmp_path, rules=rules, items=items, eof=True, exited=True, protocol_error=False)
    summary = egress_proxy.egress_observation_summary(proxy)
    raw = json.dumps(summary, sort_keys=True)

    assert summary["requests_total"] == 7
    assert summary["requests_allowed"] == 1
    assert summary["requests_denied"] == 6
    assert summary["allowed_targets"] == {"POST chatgpt.com/backend-api/codex/responses": 1}
    assert summary["denied_targets"] == {
        "CONNECT <canary>": 2,
        "POST chatgpt.com <other>": 2,
        "CONNECT oauth2.googleapis.com": 1,
        "GET <other> <other>": 1,
    }
    assert summary["denied_causes"] == {"budget": 1, "front": 3, "rules": 2}
    assert summary["denied_targets_truncated"] is False
    assert summary["allowed_targets_truncated"] is False
    assert summary["final"] is True
    assert summary["protocol_error"] is False
    for forbidden in (canary_a, canary_b, "attacker-named.example.com", "/secret/token/path", "/named/private/leak"):
        assert forbidden not in raw


def test_egress_observation_summary_deterministic_truncation_and_final_flag(tmp_path):
    rules = tuple(
        {"host": f"h{i:02d}.example.test", "port": 443, "method": "POST", "path": f"/p/{i:02d}"}
        for i in range(20)
    )
    items = []
    # Give h00..h02 count=3, h03..h19 count=1 -> deterministic tiebreak by key name.
    for i in range(20):
        count = 3 if i < 3 else 1
        for _ in range(count):
            items.append(("request", egress_proxy.RequestEvent(
                method="POST", host=f"h{i:02d}.example.test", path=f"/p/{i:02d}",
                decision="deny",
            )))
    proxy = _fake_proxy(tmp_path, rules=rules, items=items, eof=False, exited=False, protocol_error=True)
    summary = egress_proxy.egress_observation_summary(proxy)

    assert summary["requests_total"] == 26
    assert summary["requests_denied"] == 26
    assert summary["denied_targets_truncated"] is True
    assert len(summary["denied_targets"]) == 16
    assert list(summary["denied_targets"].keys()) == [
        f"POST h{i:02d}.example.test/p/{i:02d}" for i in range(16)
    ]
    assert summary["final"] is False
    assert summary["protocol_error"] is True


@pytest.mark.parametrize(
    ("events", "stderr", "expected"),
    [
        (
            ({"type": "turn.failed", "error": {"message": "HTTP 429 rate limit exceeded PRIVATE"}},),
            "",
            "quota_exhausted",
        ),
        (
            ({"type": "turn.failed", "error": {"message": "proxy connect failed: 403 PRIVATE"}},),
            "",
            "network",
        ),
        (
            ({"type": "turn.failed", "error": {"code": 401, "message": "unauthenticated PRIVATE"}},),
            "",
            "auth_missing",
        ),
        (
            ({"type": "turn.failed", "error": {"message": "access token has expired PRIVATE"}},),
            "",
            "auth_expired",
        ),
        (
            ({"type": "turn.failed", "error": {"message": "HTTP 403 permission_denied PRIVATE"}},),
            "",
            "permission_denied",
        ),
        (
            ({"type": "turn.failed", "error": {"message": "model_not_found PRIVATE"}},),
            "",
            "model_error",
        ),
        (
            # Unrecognized turn.failed falls through to error event.
            (
                {"type": "error", "message": "connection reset by peer PRIVATE"},
                {"type": "turn.failed", "error": {"message": "opaque wrapper PRIVATE"}},
            ),
            "",
            "network",
        ),
        (
            # Malformed/unrecognized turn.failed + error fall through to bounded stderr.
            (
                {"type": "error", "message": "opaque event PRIVATE"},
                {"type": "turn.failed", "error": {"nested": [123, True]}},
            ),
            "Error: ETIMEDOUT while contacting upstream PRIVATE\n",
            "timeout",
        ),
        (
            # Unrecognized everywhere -> unknown only at the end.
            ({"type": "turn.failed", "error": {"message": "opaque private failure"}},),
            "opaque private stderr",
            "unknown",
        ),
    ],
)
def test_codex_stream_diagnostics_classifies_without_leaking_text(events, stderr, expected):
    data = stream(command=False, complete=False, extra=events)
    record = codex_ev.empty_run_diagnostics()
    record["native_exit_code"] = 1
    diag = codex_ev.CodexStreamDiagnostics()
    diag.feed(data)
    diag.finish(record, native_stderr=stderr)
    assert record["provider_error_class"] == expected
    assert "PRIVATE" not in json.dumps(record)
    assert "opaque" not in json.dumps(record)


def test_codex_stream_diagnostics_precedence_and_omission():
    # Healthy completed turn omits provider_error_class even after transient reconnect error.
    healthy_record = codex_ev.empty_run_diagnostics()
    healthy_record["native_exit_code"] = 0
    diag = codex_ev.CodexStreamDiagnostics()
    diag.feed(stream(extra=({"type": "error", "message": "Reconnecting: connection reset"},)))
    diag.finish(healthy_record)
    assert "provider_error_class" not in healthy_record

    # Expiry takes precedence over exit 124 on a completed process.
    exp_record = codex_ev.empty_run_diagnostics()
    exp_record["native_exit_code"] = 124
    diag_exp = codex_ev.CodexStreamDiagnostics()
    diag_exp.finish(exp_record, auth_expired=True)
    assert exp_record["provider_error_class"] == "auth_expired"

    # Exit 124 without expiry classifies as timeout.
    rc124_record = codex_ev.empty_run_diagnostics()
    rc124_record["native_exit_code"] = 124
    diag_124 = codex_ev.CodexStreamDiagnostics()
    diag_124.finish(rc124_record)
    assert rc124_record["provider_error_class"] == "timeout"

    # Cancelled omits provider_error_class even if exit code was nonzero.
    cancel_record = codex_ev.empty_run_diagnostics()
    cancel_record["native_exit_code"] = 1
    diag_cancel = codex_ev.CodexStreamDiagnostics()
    diag_cancel.feed(stream(command=False, complete=False, extra=({"type": "turn.failed", "error": {"message": "HTTP 429"}},)))
    diag_cancel.finish(cancel_record, cancelled=True)
    assert "provider_error_class" not in cancel_record

    # Signalled without turn.failed omits provider_error_class.
    sig_record = codex_ev.empty_run_diagnostics()
    sig_record["native_exit_code"] = None
    sig_record["native_signal"] = signal.SIGTERM
    diag_sig = codex_ev.CodexStreamDiagnostics()
    diag_sig.feed(b'{"type":"thread.started"}\n')
    diag_sig.finish(sig_record, native_stderr="connection refused")
    assert "provider_error_class" not in sig_record


def test_validated_agy_run_fields_rejects_bools_preserves_class_only_and_scan_omission(tmp_path):
    bad = {
        "native_exit_code": True,
        "native_stdout_bytes": False,
        "native_duration_ms": True,
        "provider_stage_reached": "bogus",
        "provider_stream_outcome": "bogus",
        "provider_error_class": "empty_response",
    }
    validated = pi._validated_agy_run_fields(bad, scan_secrets=())
    assert validated == {"provider_error_class": "empty_response"}

    # Unavailable scan assurance omits everything.
    assert pi._validated_agy_run_fields(bad, scan_secrets=None) == {}

    # Class-only failure projects through _write_incremental_verdict even without provider_stage_reached.
    leg = pi.PanelLegResult("gemini", "DEGRADED", "")
    object.__setattr__(leg, "_harden_isolation_evidence", {"provider_error_class": "empty_response"})
    verdicts_dir = tmp_path / "verdicts"
    pi._write_incremental_verdict(verdicts_dir, 0, leg)
    written = json.loads((verdicts_dir / "leg-0000-gemini.verdict.json").read_text())
    assert written["provider_error_class"] == "empty_response"


class _EvidenceBroker:
    def __init__(self, *_a, **_k):
        self.evidence: dict[str, object] = {}

    def run_credentialless_client(self, adapter, *, deadline_s, cancel_event=None):
        status, text = adapter.invoke()
        return {"schema": "parent_unix_broker_v1", "status": status, "text": text}, self.evidence

    def close(self):
        return None


def _brokered_with_evidence(monkeypatch, tmp_path: Path, leg: str, staged: str | None):
    import time

    monkeypatch.setattr(pi, "ParentUnixBroker", _EvidenceBroker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(
        pi,
        "derive_review_leg_authorization",
        lambda *a, **k: SimpleNamespace(expires_monotonic_ns=time.monotonic_ns() + 10**12),
    )
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda _p: tmp_path)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a: (False, "missing_claude_cli"))
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    return pi._default_spawn(
        leg,
        "ARTIFACT",
        mode="review",
        model="m",
        review_authorization=SimpleNamespace(staged_tree_sha256=staged),
        canonical_repo_authority=tmp_path,
    )


def _install_codex_spawn_route(monkeypatch, proxy, *, proxy_exit_error=None):
    monkeypatch.setattr(pi, "_gc_stale_panel_scratch", lambda: None)
    released = []
    lease = SimpleNamespace(seat_id=7, release=lambda: released.append(True))
    route = SimpleNamespace(jailed=True, lease=lease)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (route, [], None))
    monkeypatch.setattr(pi._seat_uid, "holder_pid_from_prefix", lambda _: 42)

    @contextlib.contextmanager
    def _proxy_cm(**kwargs):
        try:
            yield proxy
        finally:
            if proxy_exit_error is not None:
                proxy._eof = False
                proxy._exited = False
                raise proxy_exit_error
            proxy._eof = True
            proxy._exited = True

    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_proxy", _proxy_cm)
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network", lambda **k: contextlib.nullcontext(("fixture",)))
    monkeypatch.setattr(pi._sandbox_egress, "enforcement_report", lambda **k: {})
    monkeypatch.setattr(pi._sandbox_egress, "egress_required", lambda: False)

    def staged(repo, review):
        tree = Path(review) / "pl-panel-stage-fixture"
        (tree / ".git").mkdir(parents=True)
        (tree / ".git/phase-loop-source-commit").write_text("c" * 40)
        return tree

    monkeypatch.setattr(pi._review_stage, "stage_review_tree", staged)
    monkeypatch.setattr(
        pi._sandbox_policy,
        "select_sandbox_root",
        lambda **k: pi._sandbox_policy.SandboxRootChoice(host=None, path=k["fallback"], fell_back=False, reason=""),
    )
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_bind_route_qualification", lambda s, r: s)
    return released


def _setup_codex_spawn_harness(
    tmp_path: Path,
    monkeypatch,
    *,
    stdout: bytes,
    stderr: bytes,
    exit_code: int,
    proxy: egress_proxy.SeatEgressProxy,
    proxy_exit_error: BaseException | None = None,
    expires_at: int | None = None,
    cancel_after_launch: bool = False,
):
    seat = prepare(tmp_path, monkeypatch)
    local_reads(monkeypatch)
    if expires_at is not None:
        seat.codex_copy = replace(seat.codex_copy, expires_at=expires_at)
    (seat.seat_dir / "seat-out/panel-codex.txt").write_text("Fixture read.\n\nAGREE")

    child = (
        "import sys; sys.stdin.read(); "
        f"sys.stdout.buffer.write({stdout!r}); sys.stderr.buffer.write({stderr!r}); "
        f"sys.stdout.flush(); sys.stderr.flush(); sys.exit({exit_code})"
    )
    released = _install_codex_spawn_route(monkeypatch, proxy, proxy_exit_error=proxy_exit_error)
    monkeypatch.setattr(pi, "_prepare_jailed_codex", lambda *a, **k: seat)

    cancel_event = threading.Event()
    token = pi._BOARD_CANCEL.set(cancel_event) if cancel_after_launch else None

    def launch(argv, **kwargs):
        if cancel_after_launch:
            cancel_event.set()
        return subprocess.Popen(
            [sys.executable, "-c", child],
            stdin=kwargs["stdin"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            start_new_session=True,
        )

    monkeypatch.setattr(pi, "launch_provider", launch)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    try:
        spawned = _brokered_with_evidence(monkeypatch, tmp_path, "codex", "a" * 64)
    finally:
        if token is not None:
            pi._BOARD_CANCEL.reset(token)
    return spawned, state, released


def test_codex_spawn_to_verdict_handoff_failure_and_egress_observation(tmp_path, monkeypatch, codex_profile):
    rules = (
        {"host": "chatgpt.com", "port": 443, "method": "POST", "path": "/backend-api/codex/responses"},
    )
    proxy = _fake_proxy(
        tmp_path,
        rules=rules,
        items=[
            ("request", egress_proxy.RequestEvent(
                method="POST", host="chatgpt.com", path="<other>", decision="deny",
            )),
            ("request", egress_proxy.RequestEvent(
                method="CONNECT", host="a" * 32 + ".invalid", path=None, decision="deny",
            )),
        ],
        eof=False,
        exited=False,
    )
    stdout = stream(
        command=False,
        complete=False,
        extra=({"type": "turn.failed", "error": {"message": "proxy connect failed: 403 PRIVATE_SECRET_TEXT"}},),
    )
    spawned, state, released = _setup_codex_spawn_harness(
        tmp_path,
        monkeypatch,
        stdout=stdout,
        stderr=b"PRIVATE_STDERR_TEXT",
        exit_code=1,
        proxy=proxy,
    )
    assert released == [True]
    assert tuple(spawned)[0] == "DEGRADED"

    # Independent verification of returned evidence, returned metadata, private leg_exec.v1, and streamed verdict.
    leg = pi.PanelLegResult("codex", spawned[0], spawned[1])
    object.__setattr__(leg, "_harden_isolation_evidence", spawned.harden_isolation_evidence)
    object.__setattr__(leg, "_leg_exec_metadata", spawned.leg_exec_metadata)
    pi._write_incremental_verdict(tmp_path / "verdicts", 0, leg)

    retained_text = next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text()
    verdict_text = next((tmp_path / "verdicts").glob("*.verdict.json")).read_text()
    retained = json.loads(retained_text)
    verdict = json.loads(verdict_text)

    expected_egress = {
        "requests_total": 2,
        "requests_allowed": 0,
        "requests_denied": 2,
        "denied_targets": {"CONNECT <canary>": 1, "POST chatgpt.com <other>": 1},
        "denied_targets_truncated": False,
        "allowed_targets": {},
        "allowed_targets_truncated": False,
        "denied_causes": {},
        "protocol_error": False,
        "final": True,
    }
    assert spawned.harden_isolation_evidence["provider_error_class"] == "network"
    assert spawned.harden_isolation_evidence["egress_observation"] == expected_egress
    assert spawned.leg_exec_metadata["codex_run"]["provider_error_class"] == "network"
    assert spawned.leg_exec_metadata["egress_observation"] == expected_egress
    assert retained["provider_error_class"] == "network"
    assert retained["egress_observation"] == expected_egress
    assert verdict["provider_error_class"] == "network"
    assert verdict["egress_observation"] == expected_egress

    for raw in (retained_text, verdict_text, json.dumps(spawned.harden_isolation_evidence)):
        assert "PRIVATE_SECRET_TEXT" not in raw
        assert "PRIVATE_STDERR_TEXT" not in raw
        assert ("a" * 32 + ".invalid") not in raw


def test_codex_spawn_to_verdict_success_omits_error_class_and_keeps_egress(tmp_path, monkeypatch, codex_profile):
    rules = (
        {"host": "chatgpt.com", "port": 443, "method": "POST", "path": "/backend-api/codex/responses"},
    )
    proxy = _fake_proxy(
        tmp_path,
        rules=rules,
        items=[
            ("request", egress_proxy.RequestEvent(
                method="POST", host="chatgpt.com", path="/backend-api/codex/responses", decision="allow",
            )),
        ],
        eof=False,
        exited=False,
    )
    spawned, state, released = _setup_codex_spawn_harness(
        tmp_path,
        monkeypatch,
        stdout=stream(command=True, complete=True),
        stderr=b"",
        exit_code=0,
        proxy=proxy,
    )
    assert released == [True]
    assert tuple(spawned)[0] == "OK"
    leg = pi.PanelLegResult("codex", spawned[0], spawned[1])
    object.__setattr__(leg, "_harden_isolation_evidence", spawned.harden_isolation_evidence)
    object.__setattr__(leg, "_leg_exec_metadata", spawned.leg_exec_metadata)
    pi._write_incremental_verdict(tmp_path / "verdicts", 0, leg)
    retained = json.loads(next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text())
    verdict = json.loads(next((tmp_path / "verdicts").glob("*.verdict.json")).read_text())

    for sink in (spawned.harden_isolation_evidence, retained, verdict):
        assert "provider_error_class" not in sink
        assert sink["egress_observation"]["requests_allowed"] == 1
        assert sink["egress_observation"]["requests_denied"] == 0
        assert sink["egress_observation"]["allowed_targets"] == {
            "POST chatgpt.com/backend-api/codex/responses": 1
        }
        assert sink["egress_observation"]["final"] is True


def test_codex_expiry_and_exit_124_precedence_across_all_sinks(tmp_path, monkeypatch, codex_profile):
    proxy = _fake_proxy(tmp_path, rules=(), items=[], eof=False, exited=False)
    spawned, state, _ = _setup_codex_spawn_harness(
        tmp_path,
        monkeypatch,
        stdout=stream(command=False, complete=False),
        stderr=b"timeout waiting for response",
        exit_code=124,
        proxy=proxy,
        expires_at=0,
    )
    assert tuple(spawned)[0] == "DEGRADED"
    leg = pi.PanelLegResult("codex", spawned[0], spawned[1])
    object.__setattr__(leg, "_harden_isolation_evidence", spawned.harden_isolation_evidence)
    object.__setattr__(leg, "_leg_exec_metadata", spawned.leg_exec_metadata)
    pi._write_incremental_verdict(tmp_path / "verdicts", 0, leg)
    retained = json.loads(next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text())
    verdict = json.loads(next((tmp_path / "verdicts").glob("*.verdict.json")).read_text())

    assert spawned.harden_isolation_evidence["provider_error_class"] == "auth_expired"
    assert spawned.leg_exec_metadata["codex_run"]["provider_error_class"] == "auth_expired"
    assert retained["provider_error_class"] == "auth_expired"
    assert verdict["provider_error_class"] == "auth_expired"


def test_codex_cancellation_omits_error_class_and_keeps_egress(tmp_path, monkeypatch, codex_profile):
    proxy = _fake_proxy(
        tmp_path,
        rules=(),
        items=[("request", egress_proxy.RequestEvent(method="CONNECT", host="<other>", path=None, decision="deny"))],
        eof=False,
        exited=False,
    )
    spawned, state, _ = _setup_codex_spawn_harness(
        tmp_path,
        monkeypatch,
        stdout=stream(command=False, complete=False),
        stderr=b"connection refused",
        exit_code=1,
        proxy=proxy,
        cancel_after_launch=True,
    )
    assert tuple(spawned)[0] == "UNAVAILABLE"
    retained = json.loads(next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text())
    assert "provider_error_class" not in retained
    assert "provider_error_class" not in spawned.harden_isolation_evidence
    assert retained["egress_observation"]["requests_denied"] == 1
    assert retained["egress_observation"]["final"] is True


def test_codex_teardown_error_still_captures_egress_observation(tmp_path, monkeypatch, codex_profile):
    proxy = _fake_proxy(
        tmp_path,
        rules=(),
        items=[("request", egress_proxy.RequestEvent(method="CONNECT", host="<other>", path=None, decision="deny"))],
        eof=False,
        exited=False,
    )
    with pytest.raises(RuntimeError, match="teardown-boom") as exc_info:
        _setup_codex_spawn_harness(
            tmp_path,
            monkeypatch,
            stdout=stream(command=True, complete=True),
            stderr=b"",
            exit_code=0,
            proxy=proxy,
            proxy_exit_error=RuntimeError("teardown-boom"),
        )
    # Teardown error is preserved as primary exception AND egress observation was captured in nested finally.
    state = tmp_path / "state"
    retained = json.loads(next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text())
    assert retained["egress_observation"]["requests_denied"] == 1
    assert retained["egress_observation"]["final"] is False
    err_meta = getattr(exc_info.value, "_leg_exec_metadata", {})
    assert err_meta["egress_observation"]["requests_denied"] == 1
    assert err_meta["egress_observation"]["final"] is False


def test_gemini_spawn_to_verdict_retains_agy_run_and_egress_and_respects_scan_omission(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(pi, "_gc_stale_panel_scratch", lambda: None)
    rules = (
        {"host": "daily-cloudcode-pa.googleapis.com", "port": 443, "method": "POST", "path_prefix": "/v1internal:"},
    )

    def _run_gemini_case(case_dir: Path, *, disable_scan: bool):
        proxy = _fake_proxy(
            case_dir,
            rules=rules,
            items=[
                ("request", egress_proxy.RequestEvent(
                    method="POST", host="daily-cloudcode-pa.googleapis.com", path="/v1internal:*", decision="allow",
                )),
                ("request", egress_proxy.RequestEvent(
                    method="CONNECT", host="<other>", path=None, decision="deny",
                )),
            ],
            eof=False,
            exited=False,
            allowlist_id="gemini",
        )
        lease = SimpleNamespace(seat_id=9, release=lambda: None)
        route = SimpleNamespace(jailed=True, lease=lease)
        monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (route, [], None))
        monkeypatch.setattr(pi._seat_uid, "holder_pid_from_prefix", lambda _: 42)

        @contextlib.contextmanager
        def _proxy_cm(**kwargs):
            try:
                yield proxy
            finally:
                proxy._eof = True
                proxy._exited = True

        monkeypatch.setattr(pi._seat_egress_proxy, "start_private_gemini_proxy", _proxy_cm)
        monkeypatch.setattr(pi._sandbox_egress, "isolated_network", lambda **k: contextlib.nullcontext(("fixture",)))
        monkeypatch.setattr(pi._sandbox_egress, "enforcement_report", lambda **k: {})
        monkeypatch.setattr(pi._sandbox_egress, "egress_required", lambda: False)

        def staged(repo, review):
            tree = Path(review) / "pl-panel-stage-fixture"
            (tree / ".git").mkdir(parents=True)
            (tree / ".git/phase-loop-source-commit").write_text("c" * 40)
            return tree

        monkeypatch.setattr(pi._review_stage, "stage_review_tree", staged)
        monkeypatch.setattr(
            pi._sandbox_policy,
            "select_sandbox_root",
            lambda **k: pi._sandbox_policy.SandboxRootChoice(host=None, path=k["fallback"], fell_back=False, reason=""),
        )
        monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
        monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)
        monkeypatch.setattr(pi, "_prepare_jailed_gemini", lambda *a, **k: SimpleNamespace(notices=[]))
        monkeypatch.setattr(pi, "_bind_route_qualification", lambda s, r: s)

        def fake_exec_gemini(seat, **kwargs):
            obs = pi._EXEC_OBSERVATION.get()
            if obs is not None:
                obs["scan_secrets"] = None if disable_scan else (b"secret-gemini-token",)
            ev = kwargs["broker_evidence"]
            ev.update({
                "native_exit_code": 1,
                "native_signal": None,
                "native_duration_ms": 420,
                "native_stdout_bytes": 12,
                "native_stderr_bytes": 88,
                "provider_stage_reached": "launch",
                "provider_stream_incoming_event_count": 0,
                "provider_stream_result_count": 0,
                "provider_stream_output_bytes": 12,
                "provider_stream_outcome": "session_reset",
                "provider_error_class": ProviderErrorClass.QUOTA_EXHAUSTED.value,
            })
            kwargs["failure_detail_sink"].append(
                pi._LegFailure(template="Gemini broker native exit without an accepted review")
            )
            return "DEGRADED", ""

        monkeypatch.setattr(pi, "_exec_jailed_gemini_leg", fake_exec_gemini)
        state = case_dir / "state"
        monkeypatch.setenv("XDG_STATE_HOME", str(state))
        spawned = _brokered_with_evidence(monkeypatch, case_dir, "gemini", "a" * 64)
        leg = pi.PanelLegResult("gemini", spawned[0], spawned[1])
        object.__setattr__(leg, "_harden_isolation_evidence", spawned.harden_isolation_evidence)
        object.__setattr__(leg, "_leg_exec_metadata", spawned.leg_exec_metadata)
        pi._write_incremental_verdict(case_dir / "verdicts", 0, leg)
        retained = json.loads(next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text())
        verdict = json.loads(next((case_dir / "verdicts").glob("*.verdict.json")).read_text())
        return spawned, retained, verdict

    # Normal scan assurance: all 3 sinks retain validated Gemini diagnostics + final egress_observation.
    spawned, retained, verdict = _run_gemini_case(tmp_path / "scanned", disable_scan=False)
    for sink in (spawned.harden_isolation_evidence, retained, verdict):
        assert sink["provider_error_class"] == "quota_exhausted"
        assert sink["provider_stage_reached"] == "launch"
        assert sink["provider_stream_outcome"] == "session_reset"
        assert sink["native_exit_code"] == 1
        assert sink["egress_observation"]["requests_allowed"] == 1
        assert sink["egress_observation"]["requests_denied"] == 1
        assert sink["egress_observation"]["denied_targets"] == {"CONNECT <other>": 1}
        assert sink["egress_observation"]["final"] is True

    # Unavailable scan assurance: omits provider_error_class, gemini_run, and egress_observation across all sinks.
    spawned_ns, retained_ns, verdict_ns = _run_gemini_case(tmp_path / "unscanned", disable_scan=True)
    for sink in (spawned_ns.harden_isolation_evidence, retained_ns, verdict_ns):
        assert "provider_error_class" not in sink
        assert "provider_stage_reached" not in sink
        assert "egress_observation" not in sink


def test_private_record_maximum_size_and_bound_compaction(tmp_path, monkeypatch):
    # 1. A real max-size 16-allowed + 16-denied summary with 160-char keys stays well below 16 KiB.
    max_egress = {
        "requests_total": 320,
        "requests_allowed": 160,
        "requests_denied": 160,
        "denied_targets": {f"POST {'d' * 150}{i:02d}": 10 for i in range(16)},
        "denied_targets_truncated": True,
        "allowed_targets": {f"POST {'a' * 150}{i:02d}": 10 for i in range(16)},
        "allowed_targets_truncated": True,
        "denied_causes": {"budget": 80, "rules": 80},
        "protocol_error": False,
        "final": True,
    }
    record = pi.leg_exec_record("codex", 1, [], auth_state="healthy", scan_secrets=())
    record["egress_observation"] = max_egress
    encoded = (json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    assert len(encoded) < pi._PRIVATE_RECORD_MAX_BYTES

    # 2. If another field pushes the complete record over 16 KiB, _retained_leg_exec compacts
    # egress_observation rather than turning the leg into leg_exec_record_unavailable.
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))

    @pi._retained_leg_exec
    def fake_leg(leg):
        obs = pi._EXEC_OBSERVATION.get()
        obs["scan_secrets"] = ()
        obs["egress_observation"] = max_egress
        # Simulate a large codex_run pushing total size over 16 KiB with targets included.
        obs["codex_run"] = {"provider_event_type_counts": {"k" * 12000: 1}}
        return pi._BrokeredSpawnResult("OK", "AGREE", evidence={"broker": True})

    res = fake_leg("codex")
    assert res[0] == "OK"
    written_path = next((state / "agent-harness/seat-records").glob("leg-*.json"))
    raw = written_path.read_bytes()
    assert len(raw) <= pi._PRIVATE_RECORD_MAX_BYTES
    written = json.loads(raw)
    assert written["egress_observation"]["targets_omitted_for_bound"] is True
    assert written["egress_observation"]["requests_denied"] == 160
    assert written["egress_observation"]["denied_targets"] == {}
    # Metadata and returned evidence snapshot agree with the compacted private record.
    assert res.leg_exec_metadata["egress_observation"] == written["egress_observation"]
    assert res.harden_isolation_evidence["egress_observation"] == written["egress_observation"]

    # 3. If even compacted egress_observation exceeds 16 KiB, all sinks omit it consistently.
    state2 = tmp_path / "state2"
    monkeypatch.setenv("XDG_STATE_HOME", str(state2))

    @pi._retained_leg_exec
    def fake_leg_full_drop(leg):
        obs = pi._EXEC_OBSERVATION.get()
        obs["scan_secrets"] = ()
        obs["egress_observation"] = max_egress
        obs["codex_run"] = {"provider_event_type_counts": {"k" * 15900: 1}}
        return pi._BrokeredSpawnResult("OK", "AGREE", evidence={"broker": True})

    res2 = fake_leg_full_drop("codex")
    assert res2[0] == "OK"
    written2 = json.loads(next((state2 / "agent-harness/seat-records").glob("leg-*.json")).read_text())
    assert "egress_observation" not in written2
    assert "egress_observation" not in res2.leg_exec_metadata
    assert "egress_observation" not in res2.harden_isolation_evidence


@pytest.mark.parametrize("leg_name", ["claude", "grok"])
def test_non_gemini_non_codex_verdicts_do_not_project_agy_run_fields(tmp_path, leg_name):
    leg = pi.PanelLegResult(leg_name, "DEGRADED", "")
    object.__setattr__(leg, "_harden_isolation_evidence", {"provider_error_class": "network"})
    pi._write_incremental_verdict(tmp_path / "verdicts", 0, leg)
    written = json.loads((tmp_path / "verdicts" / f"leg-0000-{leg_name}.verdict.json").read_text())
    assert "provider_error_class" not in written
