"""Offline tests for Option A Stage 3A: canonical RFC 8785 JCS
``seat_qualification_receipt.v1``, Hybrid CI/OIDC + dev0 qualifier Ed25519
verification, cross-runtime ``compatibility_digest``, fresh rollback-resistant
revocations, and durable ``0700``/``0600`` outbox spool.

Uses ephemeral ``ssh-keygen -t ed25519`` keys created inside ``tmp_path``;
zero committed keys, zero network calls, zero live vendor requests.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from phase_loop_runtime import seat_qualification_receipt as sqr

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
HEX_D = "d" * 64


def _make_ed25519_signer(tmp_path: Path, name: str, principal: str) -> tuple[Path, Path]:
    ssh_keygen = shutil.which("ssh-keygen")
    assert ssh_keygen is not None, "ssh-keygen required for Ed25519 receipt tests"
    key_dir = tmp_path / f"keys-{name}"
    key_dir.mkdir(mode=0o700)
    priv = key_dir / "id_ed25519"
    subprocess.run(
        [ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", os.fspath(priv)],
        check=True,
    )
    os.chmod(priv, 0o600)
    pub_text = (key_dir / "id_ed25519.pub").read_text(encoding="utf-8").strip()
    key_parts = pub_text.split()[:2]
    allowed = key_dir / "allowed_signers"
    allowed.write_text(f"{principal} {' '.join(key_parts)}\n", encoding="utf-8")
    os.chmod(allowed, 0o600)
    return priv, allowed


def _build_valid_fixture(
    tmp_path: Path,
    *,
    now: int = 1_900_000_000,
    runtime_digest: str = "sha256:" + HEX_D,
    revoked_bins: list[str] | None = None,
    revoked_quals: list[str] | None = None,
    revocation_seq: int = 1,
) -> dict[str, Any]:
    ci_priv, ci_allowed = _make_ed25519_signer(tmp_path, "ci", "github-ci-portable")
    qual_priv, qual_allowed = _make_ed25519_signer(tmp_path, "qual", "dev0-qualifier-1")
    rev_priv, rev_allowed = _make_ed25519_signer(tmp_path, "rev", "consiliency-revocations")

    compat_digest = sqr.compute_compatibility_digest(
        policy_version="v1",
        policy_context_digest="sha256:" + HEX_A,
        launch_digest="sha256:" + HEX_B,
        argv_digest="sha256:" + HEX_C,
        probe_harness_digest="sha256:" + HEX_A,
        tool_extractor_digest="sha256:" + HEX_B,
        verifier_semantics_digest="sha256:" + HEX_C,
    )

    boundary_proof = {
        "checks": ["BA-J1", "BA-J5"],
        "passed": True,
        "skipped": 0,
        "arch": "linux-x64",
    }
    offline_preflight = {
        "binary_sha256": HEX_A,
        "run_nonce": "nonce-0123456789abcdef",
        "inference_request_reached": True,
        "settings_requested": True,
        "models_requested": True,
        "external_egress_attempted": False,
        "staged_unchanged": True,
    }
    boundary_digest = sqr.jcs_sha256(boundary_proof)
    preflight_digest = sqr.jcs_sha256(offline_preflight)

    portable_unsigned = {
        "schema": sqr.PORTABLE_BUNDLE_SCHEMA,
        "issuer": {
            "repository": sqr.PINNED_ISSUER_REPOSITORY,
            "workflow_path": sqr.PINNED_ISSUER_WORKFLOW_PATH,
            "workflow_ref": "refs/heads/main",
            "commit_sha": "1" * 40,
        },
        "vendor": "grok",
        "release_version": "1.0.97",
        "arch": "linux-x64",
        "upstream_artifact_sha256": HEX_B,
        "binary_sha256": HEX_A,
        "policy_version": "v1",
        "policy_context_digest": "sha256:" + HEX_A,
        "launch_digest": "sha256:" + HEX_B,
        "argv_digest": "sha256:" + HEX_C,
        "compatibility_digest": compat_digest,
        "boundary_proof": boundary_proof,
        "boundary_proof_digest": boundary_digest,
        "offline_preflight": offline_preflight,
        "offline_preflight_digest": preflight_digest,
    }
    portable_signed = sqr.sign_jcs_payload(
        portable_unsigned,
        key_path=ci_priv,
        principal="github-ci-portable",
        namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
    )

    tools = ["read_file", "grep", "list_dir"]
    live_unsigned = {
        "schema": sqr.TOOL_SURFACE_RECORD_SCHEMA,
        "vendor": "grok",
        "release_version": "1.0.97",
        "arch": "linux-x64",
        "route": "staged",
        "binary_sha256": HEX_A,
        "argv_digest": "sha256:" + HEX_C,
        "policy_version": "v1",
        "policy_context_digest": "sha256:" + HEX_A,
        "launch_digest": "sha256:" + HEX_B,
        "compatibility_digest": compat_digest,
        "runtime_digest": runtime_digest,
        "boundary_proof_digest": boundary_digest,
        "offline_preflight_digest": preflight_digest,
        "tools": tools,
        "surface_digest": sqr.compute_surface_digest(tools),
        "version_sha256": HEX_C,
        "requests_used": 3,
        "qualifier_id": "dev0-qualifier-1",
        "qualified_at": now - 60,
    }
    live_signed = sqr.sign_jcs_payload(
        live_unsigned,
        key_path=qual_priv,
        principal="dev0-qualifier-1",
        namespace=sqr.TOOL_SURFACE_SIGNATURE_NAMESPACE,
    )

    rev_unsigned = {
        "schema": sqr.REVOCATIONS_SCHEMA,
        "sequence": revocation_seq,
        "issued_at": now - 30,
        "expires_at": now + 3600,
        "revoked_binary_sha256s": list(revoked_bins or []),
        "revoked_qualifier_ids": list(revoked_quals or []),
    }
    rev_signed = sqr.sign_jcs_payload(
        rev_unsigned,
        key_path=rev_priv,
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )

    expected = sqr.ExpectedQualificationKey(
        vendor="grok",
        release_version="1.0.97",
        arch="linux-x64",
        route="staged",
        upstream_artifact_sha256=HEX_B,
        binary_sha256=HEX_A,
        argv_digest="sha256:" + HEX_C,
        policy_version="v1",
        policy_context_digest="sha256:" + HEX_A,
        launch_digest="sha256:" + HEX_B,
        compatibility_digest=compat_digest,
        pinned_workflow_ref="refs/heads/main",
        pinned_commit_sha="1" * 40,
    )

    return {
        "receipt": {
            "schema": sqr.QUALIFICATION_RECEIPT_SCHEMA,
            "portable_bundle": portable_signed,
            "tool_surface_record": live_signed,
        },
        "expected": expected,
        "revocation_doc": rev_signed,
        "ci_priv": ci_priv,
        "ci_allowed": ci_allowed,
        "qual_priv": qual_priv,
        "qual_allowed": qual_allowed,
        "rev_priv": rev_priv,
        "rev_allowed": rev_allowed,
        "now": now,
    }


def test_hybrid_receipt_verification_and_cross_runtime_compatibility_reuse(tmp_path: Path) -> None:
    fx = _build_valid_fixture(tmp_path, runtime_digest="sha256:old-wheel-digest-0.7.49")
    watermark = tmp_path / "state" / "revocation-watermark.json"

    # Valid Hybrid receipt verifies cleanly even when runtime_digest differs from current wheel
    # (cross-runtime portability holds when compatibility_digest is byte-equal).
    res = sqr.verify_qualification_receipt(
        fx["receipt"],
        expected=fx["expected"],
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res.valid is True
    assert res.reason == "ok"
    assert res.tools == ("grep", "list_dir", "read_file")
    assert res.revocation_sequence == 1

    # Changing verifier semantics changes compatibility_digest and invalidates reuse immediately.
    changed_compat = sqr.compute_compatibility_digest(
        policy_version="v1",
        policy_context_digest="sha256:" + HEX_A,
        launch_digest="sha256:" + HEX_B,
        argv_digest="sha256:" + HEX_C,
        probe_harness_digest="sha256:" + HEX_A,
        tool_extractor_digest="sha256:" + HEX_B,
        verifier_semantics_digest="sha256:" + HEX_D,
    )
    changed_expected = sqr.ExpectedQualificationKey(**{**fx["expected"].__dict__, "compatibility_digest": changed_compat})
    res_compat = sqr.verify_qualification_receipt(
        fx["receipt"],
        expected=changed_expected,
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_compat.valid is False
    assert res_compat.reason == "expected_compatibility_digest_mismatch"

    # Tampering with live record after signing fails Ed25519 signature verification.
    tampered_receipt = {
        **fx["receipt"],
        "tool_surface_record": {**fx["receipt"]["tool_surface_record"], "requests_used": 2},
    }
    res_tampered = sqr.verify_qualification_receipt(
        tampered_receipt,
        expected=fx["expected"],
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_tampered.valid is False
    assert res_tampered.reason == "tool_surface_signature_verification_failed"

    # Cross-binding check: dev0 root signing a different offline_preflight_digest fails closed.
    bad_live = sqr.sign_jcs_payload(
        {**fx["receipt"]["tool_surface_record"], "offline_preflight_digest": HEX_D},
        key_path=fx["qual_priv"],
        principal="dev0-qualifier-1",
        namespace=sqr.TOOL_SURFACE_SIGNATURE_NAMESPACE,
    )
    res_cross = sqr.verify_qualification_receipt(
        {**fx["receipt"], "tool_surface_record": bad_live},
        expected=fx["expected"],
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_cross.valid is False
    assert res_cross.reason == "portable_live_offline_preflight_digest_mismatch"


def test_revocation_freshness_rollback_equivocation_and_enforcement(tmp_path: Path) -> None:
    fx = _build_valid_fixture(tmp_path, revocation_seq=5)
    watermark = tmp_path / "state" / "rev-wm.json"

    # Missing revocation doc fails closed.
    r_none = sqr.verify_and_record_revocation_list(
        None,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=fx["now"],
    )
    assert not r_none.valid and r_none.reason == "revocation_freshness_unavailable"

    # Valid seq=5 advances watermark.
    r5 = sqr.verify_and_record_revocation_list(
        fx["revocation_doc"],
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=fx["now"],
    )
    assert r5.valid and r5.sequence == 5

    # Expired revocation fails closed.
    r_exp = sqr.verify_and_record_revocation_list(
        fx["revocation_doc"],
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=fx["now"] + 7200,
    )
    assert not r_exp.valid and r_exp.reason == "revocation_expired"

    # Rollback to seq=4 fails closed.
    rev4 = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 4,
            "issued_at": fx["now"] - 10,
            "expires_at": fx["now"] + 3600,
            "revoked_binary_sha256s": [],
            "revoked_qualifier_ids": [],
        },
        key_path=fx["rev_priv"],
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    r_rb = sqr.verify_and_record_revocation_list(
        rev4,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=fx["now"],
    )
    assert not r_rb.valid and r_rb.reason == "revocation_rollback_detected"

    # Same seq=5 with DIFFERENT payload fails closed as equivocation.
    rev5_equiv = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 5,
            "issued_at": fx["now"] - 10,
            "expires_at": fx["now"] + 3600,
            "revoked_binary_sha256s": [HEX_A],
            "revoked_qualifier_ids": [],
        },
        key_path=fx["rev_priv"],
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    r_eq = sqr.verify_and_record_revocation_list(
        rev5_equiv,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=fx["now"],
    )
    assert not r_eq.valid and r_eq.reason == "revocation_equivocation_detected"

    # Advancing to seq=6 revoking binary_sha256 rejects the previously valid receipt.
    rev6_bin = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 6,
            "issued_at": fx["now"],
            "expires_at": fx["now"] + 3600,
            "revoked_binary_sha256s": [HEX_A],
            "revoked_qualifier_ids": [],
        },
        key_path=fx["rev_priv"],
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    res_rev_bin = sqr.verify_qualification_receipt(
        fx["receipt"],
        expected=fx["expected"],
        revocation_doc=rev6_bin,
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_rev_bin.valid is False and res_rev_bin.reason == "binary_revoked"

    # Advancing to seq=7 revoking qualifier_id rejects the receipt uniformly.
    rev7_qual = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 7,
            "issued_at": fx["now"],
            "expires_at": fx["now"] + 3600,
            "revoked_binary_sha256s": [],
            "revoked_qualifier_ids": ["dev0-qualifier-1"],
        },
        key_path=fx["rev_priv"],
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    res_rev_qual = sqr.verify_qualification_receipt(
        fx["receipt"],
        expected=fx["expected"],
        revocation_doc=rev7_qual,
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_rev_qual.valid is False and res_rev_qual.reason == "qualifier_revoked"


def test_durable_outbox_spool_permissions_and_retry_until_acknowledged(tmp_path: Path) -> None:
    clock = [10_000]
    spool_dir = tmp_path / "outbox"
    spool = sqr.QualificationOutboxSpool(spool_dir, now_fn=lambda: clock[0])

    receipt = {"schema": sqr.QUALIFICATION_RECEIPT_SCHEMA, "id": "rec-1"}
    rid = spool.enqueue(receipt)
    assert stat.S_IMODE(spool_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((spool_dir / f"{rid}.json").stat().st_mode) == 0o600
    assert spool.pending_ids() == (rid,)

    # Transport exception retains entry and schedules backoff (never silently drops).
    def _fail_transport(_rid: str, _rec: Any) -> bool:
        raise RuntimeError("network_down")

    f1 = spool.flush(_fail_transport, base_backoff_s=30)
    assert f1["published"] == ()
    assert f1["failed"] == (rid,)
    assert f1["remaining"] == (rid,)

    # Immediate re-flush before backoff elapses defers without calling publish_fn.
    called = [0]

    def _succeed(_rid: str, _rec: Any) -> bool:
        called[0] += 1
        return True

    f2 = spool.flush(_succeed, base_backoff_s=30)
    assert f2["deferred"] == (rid,)
    assert called[0] == 0

    # Once backoff elapses and upstream acknowledges, spool entry is removed cleanly.
    clock[0] += 30
    f3 = spool.flush(_succeed, base_backoff_s=30)
    assert f3["published"] == (rid,)
    assert f3["remaining"] == ()
    assert called[0] == 1


def test_atomic_write_handles_short_writes_and_fsyncs_parent_dir(tmp_path: Path, monkeypatch: Any) -> None:
    import json

    target = tmp_path / "durable.json"
    real_write = os.write
    real_fsync = os.fsync
    write_calls = [0]
    fsync_calls = [0]

    def _chunked_write(fd: int, data: bytes | memoryview) -> int:
        write_calls[0] += 1
        return real_write(fd, bytes(data)[:7])

    def _counting_fsync(fd: int) -> None:
        fsync_calls[0] += 1
        real_fsync(fd)

    monkeypatch.setattr(os, "write", _chunked_write)
    monkeypatch.setattr(os, "fsync", _counting_fsync)
    sqr._atomic_write_private_json(target, {"key": "value-1234567890", "n": 42})
    assert write_calls[0] > 1
    assert fsync_calls[0] == 2  # file fsync + parent dir fsync
    assert json.loads(target.read_text(encoding="utf-8")) == {"key": "value-1234567890", "n": 42}

    # Zero-byte short write aborts without clobbering existing destination or leaving temp files.
    monkeypatch.setattr(os, "write", lambda fd, data: 0)
    try:
        sqr._atomic_write_private_json(target, {"key": "corrupt"})
        raise AssertionError("expected OSError on zero-byte short write")
    except OSError:
        pass
    assert json.loads(target.read_text(encoding="utf-8")) == {"key": "value-1234567890", "n": 42}
    assert list(tmp_path.glob(".*.tmp")) == []


def test_revocation_pre_expiry_freshness_alarm_thresholds(tmp_path: Path) -> None:
    """§5.2 pre-expiry alarming: remaining_ttl <= 2h warns; expired/missing is critical."""
    fx = _build_valid_fixture(tmp_path, revocation_seq=10)
    watermark = tmp_path / "state" / "rev-alarm-wm.json"
    issued = fx["now"]
    expires = issued + sqr.MAX_REVOCATION_TTL_S  # 6h TTL
    rev_doc = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 10,
            "issued_at": issued,
            "expires_at": expires,
            "revoked_binary_sha256s": [],
            "revoked_qualifier_ids": [],
        },
        key_path=fx["rev_priv"],
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )

    # Fresh (>2h remaining): valid, not expiring_soon, no alarm.
    res_fresh, alarm_fresh = sqr.check_revocation_freshness_for_alarm(
        rev_doc,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=expires - sqr.REVOCATION_PRE_EXPIRY_WARNING_S - 1,
    )
    assert res_fresh.valid is True
    assert res_fresh.remaining_ttl_s == sqr.REVOCATION_PRE_EXPIRY_WARNING_S + 1
    assert res_fresh.expiring_soon is False
    assert alarm_fresh is None

    # Exact 2h pre-expiry boundary: still valid, expiring_soon=True, warning alarm.
    res_warn, alarm_warn = sqr.check_revocation_freshness_for_alarm(
        rev_doc,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=expires - sqr.REVOCATION_PRE_EXPIRY_WARNING_S,
    )
    assert res_warn.valid is True
    assert res_warn.remaining_ttl_s == sqr.REVOCATION_PRE_EXPIRY_WARNING_S
    assert res_warn.expiring_soon is True
    assert alarm_warn is not None
    assert alarm_warn.cause == sqr.REVOCATION_FRESHNESS_ALARM_CAUSE
    assert alarm_warn.severity == "warning"
    assert alarm_warn.reason == "revocation_expiring_soon"
    assert alarm_warn.sequence == 10
    assert alarm_warn.expires_at == expires
    assert alarm_warn.remaining_ttl_s == sqr.REVOCATION_PRE_EXPIRY_WARNING_S

    # verify_qualification_receipt propagates pre-expiry metadata while still admitting.
    rcpt_warn = sqr.verify_qualification_receipt(
        fx["receipt"],
        expected=fx["expected"],
        revocation_doc=rev_doc,
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=expires - 1800,
    )
    assert rcpt_warn.valid is True
    assert rcpt_warn.revocation_sequence == 10
    assert rcpt_warn.revocation_expires_at == expires
    assert rcpt_warn.revocation_remaining_ttl_s == 1800
    assert rcpt_warn.revocation_expiring_soon is True

    # At expiry cliff: fails closed and raises critical alarm.
    res_exp, alarm_exp = sqr.check_revocation_freshness_for_alarm(
        rev_doc,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=expires,
    )
    assert res_exp.valid is False
    assert res_exp.reason == "revocation_expired"
    assert res_exp.remaining_ttl_s == 0
    assert res_exp.expiring_soon is True
    assert alarm_exp is not None
    assert alarm_exp.cause == sqr.REVOCATION_FRESHNESS_ALARM_CAUSE
    assert alarm_exp.severity == "critical"
    assert alarm_exp.reason == "revocation_expired"

    # Missing revocation list raises critical alarm.
    res_none, alarm_none = sqr.check_revocation_freshness_for_alarm(
        None,
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=issued,
    )
    assert res_none.valid is False
    assert alarm_none is not None
    assert alarm_none.cause == sqr.REVOCATION_FRESHNESS_ALARM_CAUSE
    assert alarm_none.severity == "critical"
    assert alarm_none.reason == "revocation_freshness_unavailable"

    # Invalid warning_threshold_s rejected.
    for bad in (-1, True):
        try:
            sqr.evaluate_revocation_freshness_alarm(res_fresh, warning_threshold_s=bad)  # type: ignore[arg-type]
            raise AssertionError(f"expected ValueError for warning_threshold_s={bad!r}")
        except ValueError:
            pass


def test_portable_bundle_rejects_bool_skipped_and_non_string_checks_without_crashing(
    tmp_path: Path,
) -> None:
    import copy

    fx = _build_valid_fixture(tmp_path)
    base_bundle = copy.deepcopy(fx["receipt"]["portable_bundle"])
    base_bundle.pop("signature", None)

    for bad_skipped in (False, 0.0):
        unsigned = copy.deepcopy(base_bundle)
        unsigned["boundary_proof"]["skipped"] = bad_skipped
        unsigned["boundary_proof_digest"] = sqr.jcs_sha256(unsigned["boundary_proof"])
        signed = sqr.sign_jcs_payload(
            unsigned,
            key_path=fx["ci_priv"],
            principal="github-ci-portable",
            namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
        )
        ok, reason = sqr.verify_portable_bundle(
            signed,
            portable_allowed_signers_path=fx["ci_allowed"],
        )
        assert (ok, reason) == (False, "portable_bundle_boundary_proof_not_clean")

    # Unhashable non-string check entry must return clean refusal, never TypeError.
    unsigned_checks = copy.deepcopy(base_bundle)
    unsigned_checks["boundary_proof"]["checks"] = ["BA-J1", "BA-J5", {"nested": 1}]
    unsigned_checks["boundary_proof_digest"] = sqr.jcs_sha256(unsigned_checks["boundary_proof"])
    signed_checks = sqr.sign_jcs_payload(
        unsigned_checks,
        key_path=fx["ci_priv"],
        principal="github-ci-portable",
        namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
    )
    ok_c, reason_c = sqr.verify_portable_bundle(
        signed_checks,
        portable_allowed_signers_path=fx["ci_allowed"],
    )
    assert (ok_c, reason_c) == (False, "portable_bundle_boundary_checks_incomplete")


def test_revocation_verifier_handles_non_utf8_watermark_and_missing_fcntl_fail_closed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    fx = _build_valid_fixture(tmp_path)
    watermark = tmp_path / "wm_corrupt.json"
    watermark.write_bytes(b"\xff\xfe\xfd")
    res_corrupt = sqr.verify_and_record_revocation_list(
        fx["revocation_doc"],
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=watermark,
        now_epoch=fx["now"],
    )
    assert res_corrupt.valid is False
    assert res_corrupt.reason == "revocation_watermark_corrupt"

    monkeypatch.setattr(sqr, "fcntl", None)
    res_nolock = sqr.verify_and_record_revocation_list(
        fx["revocation_doc"],
        allowed_signers_path=fx["rev_allowed"],
        watermark_path=tmp_path / "wm_nolock.json",
        now_epoch=fx["now"],
    )
    assert res_nolock.valid is False
    assert res_nolock.reason == "revocation_lock_unavailable"


def test_watermark_and_spool_reject_overflowing_floats_and_duplicate_keys(tmp_path: Path) -> None:
    fx = _build_valid_fixture(tmp_path)
    for bad in (
        b'{"schema":"seat_qualification_revocation_watermark.v1","highest_sequence":1,"highest_body_digest":"'
        + b"a" * 64
        + b'","updated_at":1e400}',
        b'{"schema":"seat_qualification_revocation_watermark.v1","highest_sequence":1,"highest_sequence":2,"highest_body_digest":"'
        + b"a" * 64
        + b'","updated_at":1}',
    ):
        watermark = tmp_path / "wm_bad.json"
        watermark.write_bytes(bad)
        watermark.chmod(0o600)
        res = sqr.verify_and_record_revocation_list(
            fx["revocation_doc"],
            allowed_signers_path=fx["rev_allowed"],
            watermark_path=watermark,
            now_epoch=fx["now"],
        )
        assert res.valid is False
        assert res.reason == "revocation_watermark_corrupt"

    spool_dir = tmp_path / "spool"
    spool = sqr.QualificationOutboxSpool(spool_dir)
    bad_entry = spool_dir / ("a" * 64 + ".json")
    bad_entry.write_bytes(b'{"receipt":{},"next_retry_at":1e400,"attempts":0}')
    bad_entry.chmod(0o600)
    with pytest.raises(ValueError, match="non-finite JSON float"):
        spool.flush(lambda _rid, _rcpt: True)

    with pytest.raises(ValueError):
        sqr._atomic_write_private_json(tmp_path / "nan.json", {"x": float("inf")})
