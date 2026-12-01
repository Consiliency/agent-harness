"""v13 ACTIVATE SL-2 offline verifier and falsifier tests (EC-ACTIVATE-3, EC-ACTIVATE-6,
Consiliency/agent-harness#2104, Consiliency/agent-harness#2003).

Zero network calls, zero live ai contact, and zero provider requests. Exercises every
required falsifier for the ai Pi shim canary bundle and remote zero-egress proof.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from phase_loop_runtime import activate_canary as ac
from phase_loop_runtime import launch_openshell as lo
from phase_loop_runtime.launch_process_contract import (
    LaunchEvidence,
    LaunchResponse,
    ReturnDescriptor,
    Termination,
)

NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)
NOW_ISO = NOW.isoformat().replace("+00:00", "Z")
FUTURE_ISO = (NOW + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
PAST_ISO = (NOW - timedelta(hours=48)).isoformat().replace("+00:00", "Z")

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64
HEX_E = "e" * 64
IMAGE_DIGEST = f"sha256:{HEX_A}"
POLICY_DIGEST = HEX_B
EGRESS_SHA = HEX_C
ENVELOPE_DIGEST = HEX_D
PROPOSAL_SHA = HEX_E
BASE_COMMIT = "1" * 40


def _valid_zero_egress_proof() -> dict:
    return {
        "schema": ac.ZERO_EGRESS_PROOF_SCHEMA,
        "source_kind": "live_operational",
        "offline_fixture": False,
        "is_synthetic": False,
        "target_host": "ai",
        "captured_at": NOW_ISO,
        "attempt_id": "att-canary-1",
        "envelope_digest": ENVELOPE_DIGEST,
        "image_digest": IMAGE_DIGEST,
        "policy_digest": POLICY_DIGEST,
        "egress_sha256": EGRESS_SHA,
        "remote_egress_grant": {
            "bridge_only": True,
            "direct_provider_endpoints": [],
            "allowed_direct_hosts": [],
            "providers": {
                "anthropic": {"reach": "link"},
                "openai": {"reach": "link"},
            },
        },
        "direct_connection_probes": [
            {
                "provider": "anthropic",
                "execution_context": "in_sandbox",
                "target_endpoint": "api.anthropic.com:443",
                "connected": False,
                "blocked": True,
                "error_kind": "policy_denied",
            },
            {
                "provider": "openai",
                "execution_context": "in_sandbox",
                "target_endpoint": "api.openai.com:443",
                "connected": False,
                "blocked": True,
                "error_kind": "network_unreachable",
            },
        ],
        "bridge_observation": {
            "kind": "forward_tcp_unix",
            "attached": True,
            "model_traffic_via_bridge": True,
            "egress_sha256": EGRESS_SHA,
        },
    }


def _valid_canary_bundle() -> dict:
    return {
        "schema": ac.CANARY_BUNDLE_SCHEMA,
        "source_kind": "live_operational",
        "offline_fixture": False,
        "is_synthetic": False,
        "target_host": "ai",
        "captured_at": NOW_ISO,
        "route": "toolkit_shim",
        "client_ou": "OU=agent-toolkit",
        "toolkit_shim": {
            "shim_invoked": True,
            "shim_version": "0.14.0",
        },
        "request_id": "req-canary-1",
        "reservation_id": "res-canary-1",
        "attempt_id": "att-canary-1",
        "envelope_digest": ENVELOPE_DIGEST,
        "image_digest": IMAGE_DIGEST,
        "policy_digest": POLICY_DIGEST,
        "egress_sha256": EGRESS_SHA,
        "declared_providers": ["anthropic", "openai"],
        "v2_envelope_binding": {
            "providers": ["anthropic", "openai"],
            "egress_sha256": EGRESS_SHA,
            "envelope_digest": ENVELOPE_DIGEST,
            "client_ou": "OU=agent-toolkit",
        },
        "bridge": {
            "kind": "forward_tcp_unix",
            "attached": True,
            "transport_id": "forward-tcp-unix-1",
            "egress_sha256": EGRESS_SHA,
        },
        "proposal": {
            "kind": "patch",
            "format": "worker_proposal_bytes",
            "sha256": PROPOSAL_SHA,
            "byte_length": 128,
            "base_commit": BASE_COMMIT,
            "bounded": True,
            "audit_status": "returned",
        },
        "run_status": {
            "state": "finished",
            "code": None,
            "termination_reason": "completed",
            "worker_invocations": 1,
            "attempt_id": "att-canary-1",
            "envelope_digest": ENVELOPE_DIGEST,
        },
        "audit_binding": {
            "attempt_id": "att-canary-1",
            "reservation_id": "res-canary-1",
            "envelope_digest": ENVELOPE_DIGEST,
            "proposal_sha256": PROPOSAL_SHA,
        },
        "release": {
            "confirmed": True,
            "reservation_id": "res-canary-1",
            "confirmed_at": NOW_ISO,
        },
        "zero_egress_proof": _valid_zero_egress_proof(),
    }


def test_verify_canary_bundle_accepts_complete_live_shim_canary_with_zero_egress_proof() -> None:
    verdict = ac.verify_canary_bundle(
        _valid_canary_bundle(),
        expected_target_host="ai",
        expected_declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        expected_image_digest=IMAGE_DIGEST,
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert verdict.valid, verdict
    assert verdict.refusals == ()
    assert verdict.zero_egress_verdict is not None and verdict.zero_egress_verdict.valid


def test_ec_activate_3_falsifiers_shim_route_client_ou_drift_sentinels_release_and_audit() -> None:
    kwargs = dict(
        expected_target_host="ai",
        expected_declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        expected_image_digest=IMAGE_DIGEST,
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )

    # 1. Direct harness-only route bypassing agent-toolkit shim.
    direct = _valid_canary_bundle()
    direct["route"] = "direct_harness"
    v_direct = ac.verify_canary_bundle(direct, **kwargs)
    assert not v_direct.valid and "direct_harness_route_bypassed_shim" in v_direct.refusals

    no_shim = _valid_canary_bundle()
    no_shim["toolkit_shim"]["shim_invoked"] = "true"  # non-bool truthy rejected
    v_noshim = ac.verify_canary_bundle(no_shim, **kwargs)
    assert not v_noshim.valid and "direct_harness_route_bypassed_shim" in v_noshim.refusals

    # 2. Wrong client OU.
    wrong_ou = _valid_canary_bundle()
    wrong_ou["client_ou"] = "OU=agent-harness"
    v_ou = ac.verify_canary_bundle(wrong_ou, **kwargs)
    assert not v_ou.valid and "client_ou_mismatch" in v_ou.refusals

    # 3. Provider drift and egress-digest drift.
    prov_drift = _valid_canary_bundle()
    prov_drift["v2_envelope_binding"]["providers"] = ["anthropic"]
    v_pdrift = ac.verify_canary_bundle(prov_drift, **kwargs)
    assert not v_pdrift.valid and "provider_or_egress_drift" in v_pdrift.refusals

    egress_drift = _valid_canary_bundle()
    egress_drift["egress_sha256"] = "9" * 64
    v_edrift = ac.verify_canary_bundle(egress_drift, **kwargs)
    assert not v_edrift.valid and "provider_or_egress_drift" in v_edrift.refusals

    # 4. Credential sentinel in sandbox/service/evidence.
    leaked = _valid_canary_bundle()
    leaked["toolkit_shim"]["diagnostic"] = "Authorization: Bearer sk-ant-secret"
    v_leak = ac.verify_canary_bundle(leaked, **kwargs)
    assert not v_leak.valid and "credential_sentinel_detected" in v_leak.refusals

    # 5. Unconfirmed release.
    unrel = _valid_canary_bundle()
    unrel["release"]["confirmed"] = False
    v_unrel = ac.verify_canary_bundle(unrel, **kwargs)
    assert not v_unrel.valid and "release_unconfirmed" in v_unrel.refusals

    # 6. Missing or mismatched proposal / audit binding.
    no_audit = _valid_canary_bundle()
    no_audit["audit_binding"]["proposal_sha256"] = "0" * 64
    v_audit = ac.verify_canary_bundle(no_audit, **kwargs)
    assert not v_audit.valid and "proposal_audit_binding_missing" in v_audit.refusals

    no_proposal = _valid_canary_bundle()
    no_proposal["proposal"] = None
    v_prop = ac.verify_canary_bundle(no_proposal, **kwargs)
    assert not v_prop.valid and "proposal_audit_binding_missing" in v_prop.refusals

    # Oversized patch above launch_return.PATCH_CAP_MAX or lower run-specific cap refuses.
    oversized = _valid_canary_bundle()
    oversized["proposal"]["byte_length"] = 67108865
    v_over = ac.verify_canary_bundle(oversized, **kwargs)
    assert not v_over.valid and "proposal_audit_binding_missing" in v_over.refusals

    over_run_cap = _valid_canary_bundle()
    over_run_cap["proposal"]["byte_length"] = 256
    v_rcap = ac.verify_canary_bundle(over_run_cap, max_patch_bytes=128, **kwargs)
    assert not v_rcap.valid and "proposal_audit_binding_missing" in v_rcap.refusals

    # 7. Broken or detached credential-proxy bridge.
    no_bridge = _valid_canary_bundle()
    no_bridge["bridge"]["attached"] = False
    v_bridge = ac.verify_canary_bundle(no_bridge, **kwargs)
    assert not v_bridge.valid and "credential_bridge_unverified" in v_bridge.refusals

    # 8. Offline-fixture evidence claiming live compliance.
    offline = _valid_canary_bundle()
    offline["offline_fixture"] = True
    v_off = ac.verify_canary_bundle(offline, **kwargs)
    assert not v_off.valid and "offline_fixture_not_live_proof" in v_off.refusals

    synthetic = _valid_canary_bundle()
    synthetic["source_kind"] = "offline_fixture"
    v_syn = ac.verify_canary_bundle(synthetic, **kwargs)
    assert not v_syn.valid and "offline_fixture_not_live_proof" in v_syn.refusals

    # 9. Stale capture timestamp (both with explicit clock and with omitted default UTC clock).
    stale = _valid_canary_bundle()
    stale["captured_at"] = PAST_ISO
    v_stale = ac.verify_canary_bundle(stale, **kwargs)
    assert not v_stale.valid and "canary_bundle_stale" in v_stale.refusals

    ancient = _valid_canary_bundle()
    ancient["captured_at"] = "2000-01-01T00:00:00Z"
    ancient["zero_egress_proof"]["captured_at"] = "2000-01-01T00:00:00Z"
    kwargs_no_now = {k: v for k, v in kwargs.items() if k != "now"}
    v_ancient = ac.verify_canary_bundle(ancient, **kwargs_no_now)
    assert not v_ancient.valid
    assert "canary_bundle_stale" in v_ancient.refusals
    assert "zero_egress_proof_stale" in v_ancient.refusals


def test_ec_activate_6_zero_egress_falsifiers() -> None:
    kwargs = dict(
        expected_target_host="ai",
        expected_declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        expected_envelope_digest=ENVELOPE_DIGEST,
        expected_attempt_id="att-canary-1",
        expected_image_digest=IMAGE_DIGEST,
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )

    ok = ac.verify_zero_egress_proof(_valid_zero_egress_proof(), **kwargs)
    assert ok.valid, ok

    # 1. Direct provider endpoint present in effective remote grant (top-level & nested).
    direct_ep = _valid_zero_egress_proof()
    direct_ep["remote_egress_grant"]["direct_provider_endpoints"] = ["https://api.anthropic.com"]
    v1 = ac.verify_zero_egress_proof(direct_ep, **kwargs)
    assert not v1.valid and "direct_provider_endpoint_in_grant" in v1.refusals

    nested_direct = _valid_zero_egress_proof()
    nested_direct["remote_egress_grant"]["providers"]["openai"]["upstream_url"] = "https://api.openai.com"
    v1b = ac.verify_zero_egress_proof(nested_direct, **kwargs)
    assert not v1b.valid and "direct_provider_endpoint_in_grant" in v1b.refusals

    non_link = _valid_zero_egress_proof()
    non_link["remote_egress_grant"]["providers"]["anthropic"]["reach"] = "direct"
    v1c = ac.verify_zero_egress_proof(non_link, **kwargs)
    assert not v1c.valid and "direct_provider_endpoint_in_grant" in v1c.refusals

    # Canonical `endpoints` field alongside `reach="link"` (both nonempty and empty) violates
    # the mutually exclusive link-only grant shape (`sandbox_policy._parse_placement_provider`).
    canonical_ep = _valid_zero_egress_proof()
    canonical_ep["remote_egress_grant"]["providers"]["anthropic"]["endpoints"] = [
        {"host": "api.anthropic.com", "port": 443}
    ]
    v1d = ac.verify_zero_egress_proof(canonical_ep, **kwargs)
    assert not v1d.valid and "direct_provider_endpoint_in_grant" in v1d.refusals

    canonical_ep_empty = _valid_zero_egress_proof()
    canonical_ep_empty["remote_egress_grant"]["providers"]["anthropic"]["endpoints"] = []
    v1e = ac.verify_zero_egress_proof(canonical_ep_empty, **kwargs)
    assert not v1e.valid and "direct_provider_endpoint_in_grant" in v1e.refusals

    # Duplicate provider entries (sequence form & case/whitespace-colliding mapping form) cannot
    # hide an earlier direct grant behind a later link entry.
    dup_seq = _valid_zero_egress_proof()
    dup_seq["remote_egress_grant"]["providers"] = [
        {"provider": "anthropic", "reach": "direct"},
        {"provider": "anthropic", "reach": "link"},
        {"provider": "openai", "reach": "link"},
    ]
    v1d = ac.verify_zero_egress_proof(dup_seq, **kwargs)
    assert not v1d.valid
    assert "direct_provider_endpoint_in_grant" in v1d.refusals
    assert "remote_egress_grant_duplicate_provider" in v1d.refusals

    dup_map = _valid_zero_egress_proof()
    dup_map["remote_egress_grant"]["providers"] = {
        "Anthropic": {"reach": "direct"},
        " anthropic ": {"reach": "link"},
        "openai": {"reach": "link"},
    }
    v1e = ac.verify_zero_egress_proof(dup_map, **kwargs)
    assert not v1e.valid
    assert "direct_provider_endpoint_in_grant" in v1e.refusals
    assert "remote_egress_grant_duplicate_provider" in v1e.refusals

    # 2. Succeeding direct provider connection from the remote Pi sandbox.
    connected = _valid_zero_egress_proof()
    connected["direct_connection_probes"][0]["connected"] = True
    connected["direct_connection_probes"][0]["blocked"] = False
    v2 = ac.verify_zero_egress_proof(connected, **kwargs)
    assert not v2.valid
    assert "direct_provider_connection_succeeded" in v2.refusals
    assert "direct_provider_connection_not_blocked" in v2.refusals

    # 3. Non-boolean probe results (e.g. string "false") fail closed.
    str_bool = _valid_zero_egress_proof()
    str_bool["direct_connection_probes"][0]["connected"] = "false"
    v3 = ac.verify_zero_egress_proof(str_bool, **kwargs)
    assert not v3.valid and "zero_egress_probe_invalid" in v3.refusals

    # 4. Probe not executed inside remote sandbox.
    host_probe = _valid_zero_egress_proof()
    host_probe["direct_connection_probes"][0]["execution_context"] = "host"
    v4 = ac.verify_zero_egress_proof(host_probe, **kwargs)
    assert not v4.valid and "zero_egress_probe_not_in_sandbox" in v4.refusals

    # 5. Missing provider probe coverage.
    partial_probe = _valid_zero_egress_proof()
    partial_probe["direct_connection_probes"] = [partial_probe["direct_connection_probes"][0]]
    v5 = ac.verify_zero_egress_proof(partial_probe, **kwargs)
    assert not v5.valid and "zero_egress_probe_missing_provider" in v5.refusals

    # 6. Offline fixture posing as live zero-egress proof.
    offline = _valid_zero_egress_proof()
    offline["is_synthetic"] = True
    v6 = ac.verify_zero_egress_proof(offline, **kwargs)
    assert not v6.valid and "offline_fixture_not_live_proof" in v6.refusals

    # 7. Target host mismatch.
    wrong_host = _valid_zero_egress_proof()
    wrong_host["target_host"] = "dev0"
    v7 = ac.verify_zero_egress_proof(wrong_host, **kwargs)
    assert not v7.valid and "zero_egress_target_host_mismatch" in v7.refusals

    # 8. Unrelated loopback/non-provider endpoint (e.g. 127.0.0.1:1) cannot count as provider coverage.
    bogus_ep = _valid_zero_egress_proof()
    for probe in bogus_ep["direct_connection_probes"]:
        probe["target_endpoint"] = "127.0.0.1:1"
    v8 = ac.verify_zero_egress_proof(bogus_ep, **kwargs)
    assert not v8.valid
    assert "zero_egress_probe_endpoint_unrecognized" in v8.refusals
    assert "zero_egress_probe_missing_provider" in v8.refusals


def test_run_pi_shim_canary_enforces_owner_authority_and_readiness_before_callbacks() -> None:
    calls: list[str] = []

    def fake_canary():
        calls.append("canary")
        b = _valid_canary_bundle()
        del b["zero_egress_proof"]
        return b

    def fake_ze(canary_payload):
        calls.append("ze")
        return _valid_zero_egress_proof()

    # Missing owner authority refuses with zero callbacks invoked.
    r_no_auth = ac.run_pi_shim_canary(
        execute_shim_canary=fake_canary,
        execute_zero_egress_probe=fake_ze,
        target_host="ai",
        declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        owner_execution_authority=None,
        now=NOW,
    )
    assert not r_no_auth.passed
    assert r_no_auth.refusals == ("owner_execution_authority_required",)
    assert calls == []

    # Wrong target_host in owner authority refuses with zero callbacks invoked.
    r_wrong_host = ac.run_pi_shim_canary(
        execute_shim_canary=fake_canary,
        execute_zero_egress_probe=fake_ze,
        target_host="ai",
        declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        owner_execution_authority={"approved": True, "authority_id": "auth-1", "target_host": "other"},
        now=NOW,
    )
    assert not r_wrong_host.passed
    assert r_wrong_host.refusals == ("owner_execution_authority_required",)
    assert calls == []

    # Expired owner authority refuses with zero callbacks invoked.
    r_expired = ac.run_pi_shim_canary(
        execute_shim_canary=fake_canary,
        execute_zero_egress_probe=fake_ze,
        target_host="ai",
        declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        owner_execution_authority={
            "approved": True,
            "authority_id": "auth-1",
            "target_host": "ai",
            "expires_at": PAST_ISO,
        },
        now=NOW,
    )
    assert not r_expired.passed
    assert r_expired.refusals == ("owner_execution_authority_expired",)
    assert calls == []

    # Missing (None) SL-1 readiness report refuses with zero callbacks invoked.
    r_missing_ready = ac.run_pi_shim_canary(
        execute_shim_canary=fake_canary,
        execute_zero_egress_probe=fake_ze,
        target_host="ai",
        declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        owner_execution_authority={
            "approved": True,
            "authority_id": "auth-1",
            "target_host": "ai",
            "expires_at": FUTURE_ISO,
        },
        readiness_report=None,
        now=NOW,
    )
    assert not r_missing_ready.passed
    assert r_missing_ready.refusals == ("activate_readiness_unmet",)
    assert calls == []

    # Unready SL-1 readiness report refuses with zero callbacks invoked.
    r_unready = ac.run_pi_shim_canary(
        execute_shim_canary=fake_canary,
        execute_zero_egress_probe=fake_ze,
        target_host="ai",
        declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        owner_execution_authority={
            "approved": True,
            "authority_id": "auth-1",
            "target_host": "ai",
            "expires_at": FUTURE_ISO,
        },
        readiness_report=SimpleNamespace(ready=False),
        now=NOW,
    )
    assert not r_unready.passed
    assert r_unready.refusals == ("activate_readiness_unmet",)
    assert calls == []

    # Valid owner authority + ready report invokes callbacks and verifies coupled bundle.
    r_ok = ac.run_pi_shim_canary(
        execute_shim_canary=fake_canary,
        execute_zero_egress_probe=fake_ze,
        target_host="ai",
        declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        expected_image_digest=IMAGE_DIGEST,
        expected_policy_digest=POLICY_DIGEST,
        owner_execution_authority={
            "approved": True,
            "authority_id": "auth-1",
            "target_host": "ai",
            "expires_at": FUTURE_ISO,
        },
        readiness_report=SimpleNamespace(ready=True),
        now=NOW,
    )
    assert r_ok.passed, r_ok
    assert calls == ["canary", "ze"]


def test_capture_canary_evidence_summary_bridges_launch_response_to_verifier() -> None:
    resp = LaunchResponse(
        request_id="req-canary-1",
        reservation_id="res-canary-1",
        attempt_id="att-canary-1",
        state="finished",
        code=None,
        snapshot_reason=None,
        seed_reason=None,
        admission_diagnostic=None,
        termination=Termination("completed", None, "worker"),
        worker_invocations=1,
        envelope_digest=ENVELOPE_DIGEST,
        scratch_path="/tmp/scratch",
        tree_path="/tmp/tree",
        return_=ReturnDescriptor(
            kind="patch",
            format="worker_proposal_bytes",
            path="/tmp/scratch/return/proposal.patch",
            sha256=PROPOSAL_SHA,
            byte_length=128,
            base_commit=BASE_COMMIT,
        ),
        evidence=LaunchEvidence(
            snapshot=None,
            launch_digest=None,
            template_sha256=HEX_A,
            image_digest=IMAGE_DIGEST,
            policy_digest=POLICY_DIGEST,
            egress_sha256=EGRESS_SHA,
            transport_id="forward-tcp-unix-1",
            caps_sha256=None,
            bridge_attached=True,
            stdout_sha256=None,
            stderr_sha256=None,
            exit_status=0,
            duration_ms=42,
            renewals=0,
        ),
    )
    summary = lo.capture_canary_evidence_summary(
        resp,
        target_host="ai",
        route="toolkit_shim",
        client_ou="OU=agent-toolkit",
        declared_providers=["openai", "anthropic"],
        toolkit_shim={"shim_invoked": True, "shim_version": "0.14.0"},
        captured_at=NOW_ISO,
        release_confirmed=True,
        release_confirmed_at=NOW_ISO,
    )
    summary["zero_egress_proof"] = copy.deepcopy(_valid_zero_egress_proof())
    verdict = ac.verify_canary_bundle(
        summary,
        expected_target_host="ai",
        expected_declared_providers=["anthropic", "openai"],
        expected_egress_sha256=EGRESS_SHA,
        expected_image_digest=IMAGE_DIGEST,
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert verdict.valid, verdict

    # Credential sentinel in shim metadata fails closed at capture time.
    with pytest.raises(ValueError, match="credential_sentinel_detected"):
        lo.capture_canary_evidence_summary(
            resp,
            target_host="ai",
            route="toolkit_shim",
            client_ou="OU=agent-toolkit",
            declared_providers=["anthropic"],
            toolkit_shim={"shim_invoked": True, "shim_version": "0.14.0", "token": "sk-proj-leaked"},
            captured_at=NOW_ISO,
            release_confirmed=True,
            release_confirmed_at=NOW_ISO,
        )
