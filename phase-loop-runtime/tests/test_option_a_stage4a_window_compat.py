"""Option A Stage 4A (W3/W4/W5): compatibility_digest decoupling & signed receipt verification for seat_window."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import seat_qualification_receipt as sqr
from phase_loop_runtime import seat_window as sw


def _generate_ssh_key(tmp_path: Path, name: str) -> tuple[Path, str]:
    key_path = tmp_path / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
        check=True,
    )
    pub = key_path.with_suffix(".pub").read_text(encoding="utf-8").strip()
    return key_path, pub


def _write_allowed_signers(path: Path, entries: list[tuple[str, str]]) -> Path:
    lines = [f"{principal} {pub}\n" for principal, pub in entries]
    path.write_text("".join(lines), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_window_compatibility_digest_decoupled_from_unrelated_package_edits(tmp_path: Path) -> None:
    """W4: editing an unrelated *.py module changes legacy release_identity() but NEVER
    changes window_compatibility_digest()."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "unrelated.py").write_text("VALUE = 1\n", encoding="utf-8")
    rel_before = sw.release_identity(pkg)

    kwargs = dict(
        vendor="codex",
        policy_version="policy.v1",
        policy_context_digest="1" * 64,
        launch_digest="2" * 64,
        argv_digest="3" * 64,
        probe_harness_digest="4" * 64,
        tool_extractor_digest="5" * 64,
        verifier_semantics_digest="6" * 64,
    )
    compat_before = sw.window_compatibility_digest(**kwargs)

    # Editing an unrelated Python module churns release_identity() but preserves compatibility_digest.
    (pkg / "unrelated.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert sw.release_identity(pkg) != rel_before
    assert sw.window_compatibility_digest(**kwargs) == compat_before

    # Any security-relevant field change moves compatibility_digest immediately.
    for field_name, alt_val in (
        ("policy_version", "policy.v2"),
        ("policy_context_digest", "a" * 64),
        ("launch_digest", "b" * 64),
        ("argv_digest", "c" * 64),
        ("probe_harness_digest", "d" * 64),
        ("tool_extractor_digest", "e" * 64),
        ("verifier_semantics_digest", "f" * 64),
    ):
        assert sw.window_compatibility_digest(**{**kwargs, field_name: alt_val}) != compat_before

    # Interoperability with receipt producers: window_compatibility_digest() preserves
    # unmodified policy_version so it matches codex_compatibility_digest() byte-for-byte.
    from phase_loop_runtime import seat_codex_qualification as scq

    codex_compat = scq.codex_compatibility_digest(
        policy_version="policy.v1",
        policy_context_digest="1" * 64,
        launch_digest="2" * 64,
        argv_digest="3" * 64,
    )
    assert (
        sw.window_compatibility_digest(
            vendor="codex",
            policy_version="policy.v1",
            policy_context_digest="1" * 64,
            launch_digest="2" * 64,
            argv_digest="3" * 64,
            probe_harness_digest=scq._sha256_text(scq._CODEX_PROBE_HARNESS_SEMANTICS),
            tool_extractor_digest=scq._sha256_text(scq._CODEX_TOOL_EXTRACTOR_SEMANTICS),
            verifier_semantics_digest=scq._sha256_text(scq._CODEX_VERIFIER_SEMANTICS),
        )
        == codex_compat
    )

    with pytest.raises(ValueError, match="unsupported Option A window vendor"):
        sw.window_compatibility_digest(**{**kwargs, "vendor": "unknown-vendor"})


def test_verify_option_a_row_receipt_without_row_grants_or_release_identity(tmp_path: Path) -> None:
    """W3/W4/W5: signed seat_qualification_receipt.v1 + fresh revocation verifies cleanly
    against window_compatibility_digest() with no manual ROW_GRANTS entry, failing closed on
    compatibility drift, revocation, or invalid expected key; legacy W1 pins stay untouched."""
    now = 1_800_000_000
    qual_key, qual_pub = _generate_ssh_key(tmp_path, "qual")
    rev_key, rev_pub = _generate_ssh_key(tmp_path, "rev")
    qual_allowed = _write_allowed_signers(tmp_path / "qual.allowed", [("qual@dev0", qual_pub)])
    rev_allowed = _write_allowed_signers(tmp_path / "rev.allowed", [("rev@ci", rev_pub)])
    watermark = tmp_path / "rev.watermark.json"

    from phase_loop_runtime import seat_codex_qualification as scq

    # Produce the receipt using codex_compatibility_digest() directly and verify it using
    # seat_window.window_compatibility_digest() to prove producer/verifier interoperability.
    producer_compat = scq.codex_compatibility_digest(
        policy_version="policy.v1",
        policy_context_digest="1" * 64,
        launch_digest="2" * 64,
        argv_digest="3" * 64,
    )
    compat = sw.window_compatibility_digest(
        vendor="codex",
        policy_version="policy.v1",
        policy_context_digest="1" * 64,
        launch_digest="2" * 64,
        argv_digest="3" * 64,
        probe_harness_digest=scq._sha256_text(scq._CODEX_PROBE_HARNESS_SEMANTICS),
        tool_extractor_digest=scq._sha256_text(scq._CODEX_TOOL_EXTRACTOR_SEMANTICS),
        verifier_semantics_digest=scq._sha256_text(scq._CODEX_VERIFIER_SEMANTICS),
    )
    assert compat == producer_compat
    binary_sha = "7" * 64
    upstream_sha = "8" * 64
    boundary_proof = {
        "schema": "codex_jail_boundary_proof.v1",
        "passed": True,
        "checks": ["BA-J1", "BA-J5"],
        "skipped": 0,
        "arch": "linux-x64",
        "launch_digest": "2" * 64,
        "policy_version": "policy.v1",
        "policy_context_digest": "1" * 64,
    }
    offline_preflight = {
        "schema": "codex_jail_preflight.v1",
        "binary_sha256": binary_sha,
        "external_egress_attempted": False,
        "staged_unchanged": True,
        "inference_request_reached": True,
        "run_nonce": "a" * 32,
    }
    portable_unsigned = {
        "schema": sqr.PORTABLE_BUNDLE_SCHEMA,
        "issuer": {
            "repository": sqr.PINNED_ISSUER_REPOSITORY,
            "workflow_path": sqr.PINNED_ISSUER_WORKFLOW_PATH,
            "workflow_ref": "refs/heads/main",
            "commit_sha": "a" * 40,
        },
        "vendor": "codex",
        "release_version": "0.99.0",
        "arch": "linux-x64",
        "upstream_artifact_sha256": upstream_sha,
        "binary_sha256": binary_sha,
        "argv_digest": "3" * 64,
        "policy_version": "policy.v1",
        "policy_context_digest": "1" * 64,
        "launch_digest": "2" * 64,
        "compatibility_digest": compat,
        "boundary_proof": boundary_proof,
        "boundary_proof_digest": sqr.jcs_sha256(boundary_proof),
        "offline_preflight": offline_preflight,
        "offline_preflight_digest": sqr.jcs_sha256(offline_preflight),
    }
    portable_bundle = sqr.sign_jcs_payload(
        portable_unsigned,
        namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
        principal="qual@dev0",
        key_path=qual_key,
    )
    admitted_tools = ["read_file"]
    live_unsigned = {
        "schema": sqr.TOOL_SURFACE_RECORD_SCHEMA,
        "qualifier_id": "qual@dev0",
        "vendor": "codex",
        "release_version": "0.99.0",
        "arch": "linux-x64",
        "route": "staged",
        "binary_sha256": binary_sha,
        "argv_digest": "3" * 64,
        "policy_version": "policy.v1",
        "policy_context_digest": "1" * 64,
        "launch_digest": "2" * 64,
        "compatibility_digest": compat,
        "boundary_proof_digest": portable_unsigned["boundary_proof_digest"],
        "offline_preflight_digest": portable_unsigned["offline_preflight_digest"],
        "runtime_digest": "4" * 64,
        "version_sha256": "5" * 64,
        "qualified_at": now - 30,
        "tools": admitted_tools,
        "surface_digest": sqr.compute_surface_digest(admitted_tools),
        "requests_used": 1,
    }
    live_signed = sqr.sign_jcs_payload(
        live_unsigned,
        namespace=sqr.TOOL_SURFACE_SIGNATURE_NAMESPACE,
        principal="qual@dev0",
        key_path=qual_key,
    )
    receipt = {
        "schema": sqr.QUALIFICATION_RECEIPT_SCHEMA,
        "portable_bundle": portable_bundle,
        "tool_surface_record": live_signed,
    }
    rev_doc = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 1,
            "issued_at": now - 60,
            "expires_at": now + 3600,
            "revoked_binary_sha256s": [],
            "revoked_qualifier_ids": [],
        },
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
        principal="rev@ci",
        key_path=rev_key,
    )

    expected = sqr.ExpectedQualificationKey(
        vendor="codex",
        release_version="0.99.0",
        arch="linux-x64",
        route="staged",
        upstream_artifact_sha256=upstream_sha,
        binary_sha256=binary_sha,
        policy_version="policy.v1",
        policy_context_digest="1" * 64,
        launch_digest="2" * 64,
        argv_digest="3" * 64,
        compatibility_digest=compat,
    )

    ok = sw.verify_option_a_row_receipt(
        receipt,
        expected=expected,
        revocation_doc=rev_doc,
        revocation_allowed_signers_path=rev_allowed,
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=qual_allowed,
        portable_allowed_signers_path=qual_allowed,
        now_epoch=now,
    )
    assert ok["passed"] is True
    assert ok["code"] == "ok"
    assert ok["vendor"] == "codex"
    assert ok["release_version"] == "0.99.0"
    assert ok["compatibility_digest"] == compat

    # Compatibility digest drift fails closed.
    drifted = sqr.ExpectedQualificationKey(**{**expected.__dict__, "compatibility_digest": "0" * 64})
    bad_compat = sw.verify_option_a_row_receipt(
        receipt,
        expected=drifted,
        revocation_doc=rev_doc,
        revocation_allowed_signers_path=rev_allowed,
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=qual_allowed,
        portable_allowed_signers_path=qual_allowed,
        now_epoch=now,
    )
    assert bad_compat["passed"] is False

    # Revoked binary fails closed.
    revoked_doc = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 2,
            "issued_at": now,
            "expires_at": now + 3600,
            "revoked_binary_sha256s": [binary_sha],
            "revoked_qualifier_ids": [],
        },
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
        principal="rev@ci",
        key_path=rev_key,
    )
    revoked_res = sw.verify_option_a_row_receipt(
        receipt,
        expected=expected,
        revocation_doc=revoked_doc,
        revocation_allowed_signers_path=rev_allowed,
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=qual_allowed,
        portable_allowed_signers_path=qual_allowed,
        now_epoch=now,
    )
    assert revoked_res["passed"] is False
    assert "revoked" in str(revoked_res["code"])

    # Invalid expected type fails closed.
    assert sw.verify_option_a_row_receipt(
        receipt,
        expected="not-a-key",
        revocation_doc=rev_doc,
        revocation_allowed_signers_path=rev_allowed,
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=qual_allowed,
        now_epoch=now,
    ) == {"passed": False, "code": "expected_qualification_key_invalid"}

    # Legacy Gemini Display W1 pins remain completely preserved while D2 is deferred.
    assert sw.OWNER_W1_GRANT_SHA256 is not None
    assert sw.OWNER_W1_PACKET_SHA256 is not None
    assert sw.OWNER_W1_APPROVED_UNTIL is not None
