"""Offline tests for Option A Stage 3C foundation: disabled-by-default
``grok_standing_grant.v1`` and single-use owner-signed ``mode="board_cost_measurement"``
authorization + durable consumption store.

Zero live/credentialed vendor requests.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import seat_standing_grant as ssg

_HAS_SSH_KEYGEN = shutil.which("ssh-keygen") is not None


def _make_ed25519_signer(tmp_path: Path, principal: str = "owner@consiliency") -> tuple[Path, Path]:
    key_dir = tmp_path / "keys"
    key_dir.mkdir(mode=0o700, exist_ok=True)
    os.chmod(key_dir, 0o700)
    priv = key_dir / "owner_ed25519"
    subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", os.fspath(priv)],
        check=True,
        capture_output=True,
    )
    os.chmod(priv, 0o600)
    pub_line = (key_dir / "owner_ed25519.pub").read_text(encoding="utf-8").strip()
    allowed = key_dir / "allowed_signers"
    allowed.write_text(f"{principal} {pub_line}\n", encoding="utf-8")
    os.chmod(allowed, 0o600)
    return priv, allowed


@pytest.mark.skipif(not _HAS_SSH_KEYGEN, reason="ssh-keygen required for Ed25519 signing tests")
def test_standing_grant_disabled_by_default_and_enforces_activation_prerequisites(tmp_path: Path) -> None:
    priv, allowed = _make_ed25519_signer(tmp_path)
    now_epoch = 1_700_000_500
    sandbox_rules = {
        "policy_version": "grok_jail_policy.v1",
        "policy_context_digest": "1" * 64,
        "launch_digest": "2" * 64,
        "egress_allowlist_digest": "3" * 64,
    }
    expected_rules_kwargs = dict(
        expected_policy_version=sandbox_rules["policy_version"],
        expected_policy_context_digest=sandbox_rules["policy_context_digest"],
        expected_launch_digest=sandbox_rules["launch_digest"],
        expected_egress_allowlist_digest=sandbox_rules["egress_allowlist_digest"],
        now=now_epoch,
    )

    # 1. Default grant is strictly disabled (enabled=False) with unset lifetime/rules and verifies cleanly.
    disabled = ssg.default_disabled_grok_standing_grant(host_identity="dev0")
    assert disabled["enabled"] is False
    assert disabled["activated_at"] is None and disabled["expires_at"] is None
    assert disabled["display_grok_refused"] is True
    assert disabled["ai_qualification_host_refused"] is True
    signed_disabled = ssg.sign_standing_grant(disabled, key_path=priv, principal="owner@consiliency")
    res_disabled = ssg.verify_standing_grant(
        signed_disabled,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
    )
    assert res_disabled.valid_signature is True
    assert res_disabled.active is False
    assert res_disabled.reason == "standing_grant_disabled"

    # 2. Enabling with unset lifetime (expires_at=None / activated_at=None) MUST fail closed!
    enabled_permanent = {
        **disabled,
        "enabled": True,
        "approved_sandbox_rules": sandbox_rules,
        "activation_prerequisites": {
            "token_lifetime_measurement_sha256": "a" * 64,
            "token_lifetime_waiver": None,
            "board_post_measurement_sha256": None,
            "board_post_waiver": "Owner explicitly waived Measurement 2.",
        },
    }
    signed_perm = ssg.sign_standing_grant(enabled_permanent, key_path=priv, principal="owner@consiliency")
    res_perm = ssg.verify_standing_grant(
        signed_perm,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        **expected_rules_kwargs,
    )
    assert res_perm.active is False and res_perm.reason == "standing_grant_lifetime_required"

    # 3. Enabling with TTL > 30 days MUST fail closed!
    enabled_over_30d = {
        **enabled_permanent,
        "activated_at": now_epoch - 100,
        "expires_at": now_epoch - 100 + ssg.MAX_STANDING_GRANT_TTL_S + 1,
    }
    signed_over_30d = ssg.sign_standing_grant(enabled_over_30d, key_path=priv, principal="owner@consiliency")
    res_over_30d = ssg.verify_standing_grant(
        signed_over_30d,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        **expected_rules_kwargs,
    )
    assert res_over_30d.active is False and res_over_30d.reason == "standing_grant_ttl_exceeds_30d"

    # 4. Enabling without §7.1 measurements or explicit waivers MUST fail closed.
    enabled_no_prereq = {
        **disabled,
        "enabled": True,
        "activated_at": now_epoch - 100,
        "expires_at": now_epoch + 3600,
        "approved_sandbox_rules": sandbox_rules,
    }
    signed_no_prereq = ssg.sign_standing_grant(enabled_no_prereq, key_path=priv, principal="owner@consiliency")
    res_no_prereq = ssg.verify_standing_grant(
        signed_no_prereq,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        **expected_rules_kwargs,
    )
    assert res_no_prereq.active is False
    assert res_no_prereq.reason == "activation_missing_token_lifetime_measurement_or_waiver"

    # 5. Enabling with bounded <=30d lifetime, matching sandbox rules, and prerequisites activates!
    enabled_ok = {
        **enabled_permanent,
        "activated_at": now_epoch - 100,
        "expires_at": now_epoch - 100 + ssg.MAX_STANDING_GRANT_TTL_S,
    }
    signed_ok = ssg.sign_standing_grant(enabled_ok, key_path=priv, principal="owner@consiliency")
    res_ok = ssg.verify_standing_grant(
        signed_ok,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        **expected_rules_kwargs,
    )
    assert res_ok.active is True
    assert res_ok.valid_signature is True
    assert res_ok.reason == "active"
    assert res_ok.max_requests_per_version == 4
    assert res_ok.max_requests_per_utc_day == 15

    # 6. ANY sandbox-rule change automatically voids the standing grant!
    for field_name, changed in (
        ("expected_policy_version", "grok_jail_policy.v2"),
        ("expected_policy_context_digest", "9" * 64),
        ("expected_launch_digest", "8" * 64),
        ("expected_egress_allowlist_digest", "7" * 64),
    ):
        res_drift = ssg.verify_standing_grant(
            signed_ok,
            allowed_signers_path=allowed,
            expected_host_identity="dev0",
            **{**expected_rules_kwargs, field_name: changed},
        )
        assert res_drift.active is False and res_drift.reason == "sandbox_rules_changed", field_name

    # 7. Omitting current sandbox rules at verification time also fails closed!
    res_missing_rules = ssg.verify_standing_grant(
        signed_ok,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        now=now_epoch,
    )
    assert res_missing_rules.active is False and res_missing_rules.reason == "current_sandbox_rules_required"

    # 8. Forbidden hosts (ai, display), expired grant, and tampered payload fail closed!
    res_ai = ssg.verify_standing_grant(
        signed_ok, allowed_signers_path=allowed, expected_host_identity="ai", **expected_rules_kwargs
    )
    assert res_ai.active is False and res_ai.reason == "qualification_host_forbidden"

    res_expired = ssg.verify_standing_grant(
        signed_ok,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        **{**expected_rules_kwargs, "now": enabled_ok["expires_at"]},
    )
    assert res_expired.active is False and res_expired.reason == "standing_grant_expired"

    tampered = {**signed_ok, "max_requests_per_utc_day": 99}
    res_tampered = ssg.verify_standing_grant(
        tampered, allowed_signers_path=allowed, expected_host_identity="dev0", **expected_rules_kwargs
    )
    assert res_tampered.active is False and res_tampered.valid_signature is False

    # 9. Exceeding hard caps even when signed is refused fail-closed!
    over_cap = {**enabled_ok, "max_requests_per_version": 5}
    signed_over_cap = ssg.sign_standing_grant(over_cap, key_path=priv, principal="owner@consiliency")
    res_over = ssg.verify_standing_grant(
        signed_over_cap, allowed_signers_path=allowed, expected_host_identity="dev0", **expected_rules_kwargs
    )
    assert res_over.active is False and res_over.reason == "per_version_cap_invalid"


@pytest.mark.skipif(not _HAS_SSH_KEYGEN, reason="ssh-keygen required for Ed25519 signing tests")
def test_single_use_board_cost_measurement_token_bindings_gates_and_replay_refusal(tmp_path: Path) -> None:
    priv, allowed = _make_ed25519_signer(tmp_path)
    clock = [1_700_000_100]
    store = ssg.BoardCostMeasurementStore(tmp_path / "measurement-state", now_fn=lambda: clock[0])

    board_comp = {
        "grok": {"model": "grok-4.7", "effort": "high"},
        "claude": {"model": "claude-opus-5-5", "effort": "high"},
        "codex": {"model": "gpt-6.2-sol", "effort": "high"},
        "gemini": {"model": "gemini-3.1-pro", "effort": "high"},
    }
    subject_digests = {
        "grok": "1" * 64,
        "claude": "2" * 64,
        "codex": "3" * 64,
        "gemini": "4" * 64,
    }
    unsigned = ssg.build_board_cost_measurement_token(
        run_id="measure-run-0001",
        host_identity="dev0",
        board_composition=board_comp,
        subject_digests=subject_digests,
        policy_version="grok_jail_policy.v1",
        policy_context_digest="a" * 64,
        launch_digest="b" * 64,
        issued_at=1_700_000_000,
        expires_at=1_700_003_600,
        max_process_starts=13,
        max_http_posts=24,
    )
    signed = ssg.sign_board_cost_measurement_token(unsigned, key_path=priv, principal="owner@consiliency")

    common_kwargs = dict(
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
        expected_board_composition=board_comp,
        expected_subject_digests=subject_digests,
        expected_policy_version="grok_jail_policy.v1",
        expected_policy_context_digest="a" * 64,
        expected_launch_digest="b" * 64,
        open_fd_provenance_verified=True,
        approved_jail_projection_verified=True,
        fresh_non_revoked_verified=True,
        local_execfind_passed=True,
        sign_in_expiry_valid=True,
        ci_oidc_portable_proof_verified=True,
    )

    # 1. Missing any §6 safety gate (e.g., CI/OIDC portable proof) fails closed WITHOUT consuming token!
    denied_gate = store.authorize_and_consume_launch(
        signed, **{**common_kwargs, "ci_oidc_portable_proof_verified": False}
    )
    assert denied_gate.admitted is False
    assert denied_gate.reason == "ci_oidc_portable_proof_missing"

    # 2. Subject binary digest mismatch fails closed WITHOUT consuming token!
    denied_subj = store.authorize_and_consume_launch(
        signed,
        **{**common_kwargs, "expected_subject_digests": {**subject_digests, "grok": "9" * 64}},
    )
    assert denied_subj.admitted is False
    assert denied_subj.reason == "subject_digests_mismatch"

    # 3. Exact match with all §6 gates admits ONCE and emits zero receipt/admission!
    admitted = store.authorize_and_consume_launch(signed, **common_kwargs)
    assert admitted.admitted is True
    assert admitted.reason == "admitted_single_use_measurement_only"
    assert admitted.emits_qualification_receipt is False
    assert admitted.admits_build is False
    assert admitted.max_process_starts == 13
    assert admitted.max_http_posts == 24

    # 4. Replaying the same single-use token MUST fail closed!
    replayed = store.authorize_and_consume_launch(signed, **common_kwargs)
    assert replayed.admitted is False
    assert replayed.reason == "token_already_consumed"

    # 5. Future-issued token MUST be rejected without consuming it until clock >= issued_at!
    unsigned_future = ssg.build_board_cost_measurement_token(
        run_id="measure-run-future",
        host_identity="dev0",
        board_composition=board_comp,
        subject_digests=subject_digests,
        policy_version="grok_jail_policy.v1",
        policy_context_digest="a" * 64,
        launch_digest="b" * 64,
        issued_at=clock[0] + 600,
        expires_at=clock[0] + 3600,
    )
    signed_future = ssg.sign_board_cost_measurement_token(
        unsigned_future, key_path=priv, principal="owner@consiliency"
    )
    not_yet = store.authorize_and_consume_launch(signed_future, **common_kwargs)
    assert not_yet.admitted is False and not_yet.reason == "token_not_yet_valid"
    clock[0] += 600
    now_valid = store.authorize_and_consume_launch(signed_future, **common_kwargs)
    assert now_valid.admitted is True and now_valid.reason == "admitted_single_use_measurement_only"
    clock[0] -= 600

    # 6. Expired token fails closed!
    unsigned2 = ssg.build_board_cost_measurement_token(
        run_id="measure-run-0002",
        host_identity="dev0",
        board_composition=board_comp,
        subject_digests=subject_digests,
        policy_version="grok_jail_policy.v1",
        policy_context_digest="a" * 64,
        launch_digest="b" * 64,
        issued_at=1_700_000_000,
        expires_at=1_700_000_050,
    )
    signed2 = ssg.sign_board_cost_measurement_token(unsigned2, key_path=priv, principal="owner@consiliency")
    expired = store.authorize_and_consume_launch(signed2, **common_kwargs)
    assert expired.admitted is False
    assert expired.reason == "token_expired"

    # 6. Result builder flags interrupted observations incomplete and never admits/mints receipts.
    res_complete = ssg.build_board_cost_measurement_result(
        run_id="measure-run-0001",
        token_digest=admitted.token_digest or ("c" * 64),
        host_identity="dev0",
        max_process_starts=13,
        max_http_posts=24,
        per_start_observations=[
            {"leg": "grok", "complete": True, "counted_posts": 2, "reason": "complete"},
            {"leg": "claude", "complete": True, "counted_posts": 1, "reason": "complete"},
        ],
    )
    assert res_complete["complete"] is True
    assert res_complete["total_allowed_http_posts"] == 3
    assert res_complete["emits_qualification_receipt"] is False
    assert res_complete["admits_build"] is False

    res_partial = ssg.build_board_cost_measurement_result(
        run_id="measure-run-0001",
        token_digest=admitted.token_digest or ("c" * 64),
        host_identity="dev0",
        max_process_starts=13,
        max_http_posts=24,
        per_start_observations=[
            {"leg": "grok", "complete": False, "counted_posts": 1, "reason": "killed"},
        ],
    )
    assert res_partial["complete"] is False
    assert res_partial["incomplete_starts"] == 1


def test_board_cost_store_corrupt_schema_and_result_strict_int_validation(tmp_path: Path) -> None:
    # 1. Corrupt/non-UTF8 or wrong-schema consumption store fails closed as StandingGrantError.
    corrupt_dir = tmp_path / "corrupt_store"
    corrupt_dir.mkdir(mode=0o700)
    store = ssg.BoardCostMeasurementStore(corrupt_dir)
    store._store_path.write_bytes(b"\xff\xfe\xfd")
    store._store_path.chmod(0o600)
    with pytest.raises(ssg.StandingGrantError) as err_bytes:
        store._with_lock(lambda state: state)
    assert err_bytes.value.code == "consumption_store_corrupt"

    store._store_path.write_text('{"schema": "wrong.v1"}', encoding="utf-8")
    with pytest.raises(ssg.StandingGrantError) as err_schema:
        store._with_lock(lambda state: state)
    assert err_schema.value.code == "consumption_store_corrupt"

    # 2. Bool ceilings and bool counted_posts rejected strictly in build_board_cost_measurement_result.
    with pytest.raises(ssg.StandingGrantError) as err_starts:
        ssg.build_board_cost_measurement_result(
            run_id="measure-run-0002",
            token_digest="c" * 64,
            host_identity="dev0",
            max_process_starts=True,  # type: ignore[arg-type]
            max_http_posts=24,
            per_start_observations=[],
        )
    assert err_starts.value.code == "ceiling_invalid"

    with pytest.raises(ssg.StandingGrantError) as err_posts:
        ssg.build_board_cost_measurement_result(
            run_id="measure-run-0002",
            token_digest="c" * 64,
            host_identity="dev0",
            max_process_starts=13,
            max_http_posts=24,
            per_start_observations=[{"leg": "grok", "complete": True, "counted_posts": True}],
        )
    assert err_posts.value.code == "observation_invalid"
