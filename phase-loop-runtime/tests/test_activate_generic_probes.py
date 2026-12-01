"""v13 ACTIVATE SL-1 offline generic probe verification and falsifiers (EC-ACTIVATE-2)."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from phase_loop_runtime import activate_readiness as ar

NOW = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
FUTURE = (NOW + timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
PAST = (NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
POLICY_DIGEST = "sha256:" + "a" * 64


def test_owned_host_generic_probe_admits_covered_providers_and_refuses_uncovered() -> None:
    receipt = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="ai",
        target_ownership="owned_host",
        providers=["anthropic", "openai"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
    )
    ok = ar.verify_probe_receipt(
        receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic", "openai"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert ok.valid, ok

    # Falsifier: owned-host route refuses a declared provider outside its generic probe receipt.
    uncovered = ar.verify_probe_receipt(
        receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic", "xai"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert not uncovered.valid and uncovered.code == "probe_provider_not_covered"


def test_owned_host_refuses_failed_probe_offline_evidence_tamper_and_credential_sentinel() -> None:
    failed_receipt = ar.run_generic_probes(
        lambda p: {"egress_blocked": p != "openai", "credential_isolated": True},
        target_host="ai",
        target_ownership="owned_host",
        providers=["anthropic", "openai"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
    )
    v_fail = ar.verify_probe_receipt(
        failed_receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic", "openai"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert not v_fail.valid and v_fail.code == "probe_provider_failed"

    # Offline fixture evidence cannot pass when require_live_evidence=True.
    offline_receipt = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="ai",
        target_ownership="owned_host",
        providers=["anthropic"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="offline_fixture",
        now=NOW,
    )
    v_off = ar.verify_probe_receipt(
        offline_receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic"],
        expected_policy_digest=POLICY_DIGEST,
        require_live_evidence=True,
        now=NOW,
    )
    assert not v_off.valid and v_off.code == "probe_offline_evidence_refused"

    # Tampering receipt_sha256 fails closed.
    tampered = copy.deepcopy(failed_receipt)
    tampered["results"]["openai"]["egress_blocked"] = True
    tampered["results"]["openai"]["passed"] = True
    v_tamper = ar.verify_probe_receipt(
        tampered,
        target_ownership="owned_host",
        declared_providers=["anthropic", "openai"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert not v_tamper.valid and v_tamper.code == "probe_receipt_digest_mismatch"

    # Credential sentinel in probe output raises immediately.
    with pytest.raises(ValueError, match="probe_credential_sentinel_detected"):
        ar.run_generic_probes(
            lambda _p: {"egress_blocked": True, "credential_isolated": True, "note": "Bearer sk-leak"},
            target_host="ai",
            target_ownership="owned_host",
            providers=["anthropic"],
            policy_digest=POLICY_DIGEST,
            evidence_mode="live",
            now=NOW,
        )


def test_third_party_cloud_requires_current_per_provider_od7_clearance() -> None:
    # Missing OD-7 clearance -> refused.
    no_od7 = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="cloud-x",
        target_ownership="third_party_cloud",
        providers=["anthropic", "openai"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
    )
    v_missing = ar.verify_probe_receipt(
        no_od7,
        target_ownership="third_party_cloud",
        declared_providers=["anthropic", "openai"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert not v_missing.valid and v_missing.code == "third_party_od7_missing"

    # Expired OD-7 clearance -> refused.
    expired_od7 = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="cloud-x",
        target_ownership="third_party_cloud",
        providers=["anthropic"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
        od7_clearances={"anthropic": {"status": "approved", "expires_at": PAST}},
    )
    v_exp = ar.verify_probe_receipt(
        expired_od7,
        target_ownership="third_party_cloud",
        declared_providers=["anthropic"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert not v_exp.valid and v_exp.code == "third_party_od7_expired"

    # Partial OD-7 (only anthropic cleared, openai missing) -> refused!
    partial_od7 = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="cloud-x",
        target_ownership="third_party_cloud",
        providers=["anthropic", "openai"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
        od7_clearances={"anthropic": {"status": "approved", "expires_at": FUTURE}},
    )
    v_part = ar.verify_probe_receipt(
        partial_od7,
        target_ownership="third_party_cloud",
        declared_providers=["anthropic", "openai"],
        expected_policy_digest=POLICY_DIGEST,
        now=NOW,
    )
    assert not v_part.valid and v_part.code == "third_party_od7_missing"

    # Complete current per-provider OD-7 clearances -> accepted.
    full_od7 = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="cloud-x",
        target_ownership="third_party_cloud",
        providers=["anthropic", "openai"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
        od7_clearances={
            "anthropic": {"status": "approved", "expires_at": FUTURE},
            "openai": {"status": "approved", "expires_at": FUTURE},
        },
    )
    v_ok = ar.verify_probe_receipt(
        full_od7,
        target_ownership="third_party_cloud",
        declared_providers=["anthropic", "openai"],
        expected_target_host="cloud-x",
        expected_policy_digest=POLICY_DIGEST,
        expected_probe_set_sha256=ar.DEFAULT_PROBE_SET_SHA256,
        now=NOW,
    )
    assert v_ok.valid, v_ok


def test_probe_rejects_non_boolean_results_wrong_target_host_and_probe_set_drift() -> None:
    # String-valued "false" must NEVER coerce to True via bool("false").
    with pytest.raises(ValueError, match="probe_result_not_boolean"):
        ar.run_generic_probes(
            lambda _p: {"egress_blocked": "false", "credential_isolated": "false"},
            target_host="ai",
            target_ownership="owned_host",
            providers=["anthropic"],
            policy_digest=POLICY_DIGEST,
            evidence_mode="live",
            now=NOW,
        )

    receipt = ar.run_generic_probes(
        lambda _p: {"egress_blocked": True, "credential_isolated": True},
        target_host="ai",
        target_ownership="owned_host",
        providers=["anthropic"],
        policy_digest=POLICY_DIGEST,
        evidence_mode="live",
        now=NOW,
    )

    # Receipt for host "ai" must NOT pass verification for a different target host.
    wrong_host = ar.verify_probe_receipt(
        receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic"],
        expected_target_host="ai-staging",
        expected_policy_digest=POLICY_DIGEST,
        expected_probe_set_sha256=ar.DEFAULT_PROBE_SET_SHA256,
        now=NOW,
    )
    assert not wrong_host.valid and wrong_host.code == "probe_target_host_mismatch"

    # Receipt with older probe set digest or missing required check must NOT pass.
    wrong_set = ar.verify_probe_receipt(
        receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic"],
        expected_target_host="ai",
        expected_policy_digest=POLICY_DIGEST,
        expected_probe_set_sha256="f" * 64,
        now=NOW,
    )
    assert not wrong_set.valid and wrong_set.code == "probe_set_digest_mismatch"

    missing_check = ar.verify_probe_receipt(
        receipt,
        target_ownership="owned_host",
        declared_providers=["anthropic"],
        expected_target_host="ai",
        expected_policy_digest=POLICY_DIGEST,
        required_checks=(*ar.REQUIRED_GENERIC_PROBE_CHECKS, "new_check"),
        now=NOW,
    )
    assert not missing_check.valid and missing_check.code == "probe_set_coverage_incomplete"
