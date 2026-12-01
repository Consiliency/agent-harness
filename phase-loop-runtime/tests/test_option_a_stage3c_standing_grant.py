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

    # 1. Default grant is strictly disabled (enabled=False) and verifies signature cleanly.
    disabled = ssg.default_disabled_grok_standing_grant(host_identity="dev0")
    assert disabled["enabled"] is False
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

    # 2. Enabling without §7.1 measurements or explicit waivers MUST fail closed.
    enabled_no_prereq = {**disabled, "enabled": True}
    signed_no_prereq = ssg.sign_standing_grant(enabled_no_prereq, key_path=priv, principal="owner@consiliency")
    res_no_prereq = ssg.verify_standing_grant(
        signed_no_prereq,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
    )
    assert res_no_prereq.active is False
    assert res_no_prereq.reason == "activation_missing_token_lifetime_measurement_or_waiver"

    # 3. Enabling with token lifetime measurement + board cost waiver (or measurement) activates!
    enabled_ok = {
        **disabled,
        "enabled": True,
        "activation_prerequisites": {
            "token_lifetime_measurement_sha256": "a" * 64,
            "token_lifetime_waiver": None,
            "board_post_measurement_sha256": None,
            "board_post_waiver": "Owner explicitly waived Measurement 2 (routine patches run 0 row-window starts).",
        },
    }
    signed_ok = ssg.sign_standing_grant(enabled_ok, key_path=priv, principal="owner@consiliency")
    res_ok = ssg.verify_standing_grant(
        signed_ok,
        allowed_signers_path=allowed,
        expected_host_identity="dev0",
    )
    assert res_ok.active is True
    assert res_ok.valid_signature is True
    assert res_ok.reason == "active"
    assert res_ok.max_requests_per_version == 4
    assert res_ok.max_requests_per_utc_day == 15

    # 4. Forbidden hosts (ai, display) and tampered payload fail closed!
    res_ai = ssg.verify_standing_grant(signed_ok, allowed_signers_path=allowed, expected_host_identity="ai")
    assert res_ai.active is False and res_ai.reason == "qualification_host_forbidden"

    tampered = {**signed_ok, "max_requests_per_utc_day": 99}
    res_tampered = ssg.verify_standing_grant(tampered, allowed_signers_path=allowed, expected_host_identity="dev0")
    assert res_tampered.active is False and res_tampered.valid_signature is False

    # 5. Exceeding hard caps even when signed is refused fail-closed!
    over_cap = {**enabled_ok, "max_requests_per_version": 5}
    signed_over_cap = ssg.sign_standing_grant(over_cap, key_path=priv, principal="owner@consiliency")
    res_over = ssg.verify_standing_grant(signed_over_cap, allowed_signers_path=allowed, expected_host_identity="dev0")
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

    # 5. Expired token fails closed!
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
