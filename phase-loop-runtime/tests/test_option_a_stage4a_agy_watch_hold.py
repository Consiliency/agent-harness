"""Option A Stage 4A tests: agy_hold newest-version alignment & agy_watch receipt/outbox/worker migration."""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import agy_hold
from phase_loop_runtime import agy_watch
from phase_loop_runtime import seat_qualification_receipt as sqr


def _keygen(tmp_path: Path, name: str, principal: str) -> tuple[Path, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    key_path = tmp_path / f"{name}_ed25519"
    done = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert done.returncode == 0, done.stderr
    key_path.chmod(0o600)
    pub = Path(f"{key_path}.pub").read_text(encoding="ascii").strip()
    allowed = tmp_path / f"{name}_allowed_signers"
    allowed.write_text(f"{principal} {pub}\n", encoding="ascii")
    allowed.chmod(0o600)
    return key_path, allowed


def _signed_portable_and_revocation(
    tmp_path: Path,
    *,
    release_version: str = "1.2.5",
    upstream_sha256: str = "a" * 64,
    binary_sha256: str = "b" * 64,
    policy_version: str = "agy-seat-policy.v1",
    policy_context_digest: str = "c" * 64,
    launch_digest: str = "d" * 64,
    argv_digest: str = "e" * 64,
    now_epoch: int = 1_800_000_000,
) -> dict[str, object]:
    ci_key, ci_allowed = _keygen(tmp_path / "keys", "ci", "ci-bot@consiliency")
    qual_key, qual_allowed = _keygen(tmp_path / "keys", "qual", "qualifier-dev0@consiliency")
    rev_key, rev_allowed = _keygen(tmp_path / "keys", "rev", "revoker@consiliency")

    compat_digest = agy_watch.agy_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
    )
    boundary_proof = {
        "schema": "seat_boundary_proof.v1",
        "checks": ["BA-J1", "BA-J5"],
        "passed": True,
        "skipped": 0,
        "arch": agy_watch.OPTION_A_RELEASE_ARCH,
        "launch_digest": launch_digest,
        "policy_context_digest": policy_context_digest,
        "policy_version": policy_version,
    }
    offline_preflight = {
        "schema": "seat_offline_preflight.v1",
        "mode": "offline_preflight",
        "external_egress_attempted": False,
        "staged_unchanged": True,
        "inference_request_reached": True,
        "binary_sha256": binary_sha256,
        "run_nonce": "nonce-stage4a-agy-watch-0001",
        "passed": True,
    }
    portable_unsigned = {
        "schema": sqr.PORTABLE_BUNDLE_SCHEMA,
        "vendor": "agy",
        "release_version": release_version,
        "arch": agy_watch.OPTION_A_RELEASE_ARCH,
        "upstream_artifact_sha256": upstream_sha256,
        "binary_sha256": binary_sha256,
        "argv_digest": argv_digest,
        "policy_version": policy_version,
        "policy_context_digest": policy_context_digest,
        "launch_digest": launch_digest,
        "compatibility_digest": compat_digest,
        "issuer": {
            "repository": sqr.PINNED_ISSUER_REPOSITORY,
            "workflow_path": sqr.PINNED_ISSUER_WORKFLOW_PATH,
            "workflow_ref": "refs/heads/main",
            "commit_sha": "9" * 40,
            "run_id": 424242,
        },
        "boundary_proof": boundary_proof,
        "boundary_proof_digest": sqr.jcs_sha256(boundary_proof),
        "offline_preflight": offline_preflight,
        "offline_preflight_digest": sqr.jcs_sha256(offline_preflight),
    }
    portable_signed = sqr.sign_jcs_payload(
        portable_unsigned,
        key_path=ci_key,
        principal="ci-bot@consiliency",
        namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
    )
    revocation_unsigned = {
        "schema": sqr.REVOCATIONS_SCHEMA,
        "sequence": 1,
        "issued_at": now_epoch - 30,
        "expires_at": now_epoch + 3600,
        "revoked_binary_sha256s": [],
        "revoked_qualifier_ids": [],
    }
    revocation_signed = sqr.sign_jcs_payload(
        revocation_unsigned,
        key_path=rev_key,
        principal="revoker@consiliency",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    return {
        "ci_allowed": ci_allowed,
        "qual_key": qual_key,
        "qual_allowed": qual_allowed,
        "rev_allowed": rev_allowed,
        "watermark_path": tmp_path / "watermark.json",
        "compat_digest": compat_digest,
        "portable_bundle": portable_signed,
        "revocation_doc": revocation_signed,
    }


def test_agy_hold_newest_version_policy_and_candidate_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert agy_hold.NEWEST_VERSION_POLICY == "newest_only"
    assert agy_hold.hold_permitted_for_release("1.2.5", newest_release_version="1.2.5") is True
    assert agy_hold.hold_permitted_for_release("1.2.6", newest_release_version="1.2.5") is True
    assert agy_hold.hold_permitted_for_release("1.2.4", newest_release_version="1.2.5") is False
    assert agy_hold.hold_permitted_for_release(None, newest_release_version="1.2.5") is False
    assert agy_hold.hold_permitted_for_release("1.2.5", newest_release_version="not-a-semver") is False
    # Non-ASCII digits must fail closed.
    assert agy_hold.parse_version("١.٢.٥") is None
    assert agy_hold.hold_permitted_for_release("١.٢.٥", newest_release_version="1.2.5") is False

    # Prepare anchored vendor store with an older build (1.2.4) and current build (1.2.5).
    monkeypatch.setattr(agy_hold, "_WALK_ROOT", tmp_path)
    vendor_root = tmp_path / "vendor"
    vendor_root.mkdir(mode=0o700)
    (vendor_root / "1.2.4-0123456789abcdef").mkdir(mode=0o700)
    (vendor_root / "1.2.5-fedcba9876543210").mkdir(mode=0o700)

    members = [
        {"release_version": "1.2.4", "image_sha256": "1" * 64},
        {"release_version": "1.2.5", "image_sha256": "2" * 64},
    ]
    anchor = agy_hold.open_anchor(vendor_root)
    try:
        unfiltered = agy_hold.candidates(
            members=members,
            cache=None,
            store_anchor=None,
            cache_version=lambda _d, mv: mv,
            vendor=[(0, anchor)],
        )
        assert [c.version for c, _ in unfiltered] == [(1, 2, 5), (1, 2, 4)]

        # Explicit floor drops older 1.2.4.
        floored = agy_hold.candidates(
            members=members,
            cache=None,
            store_anchor=None,
            cache_version=lambda _d, mv: mv,
            vendor=[(0, anchor)],
            newest_release_version="1.2.5",
        )
        assert [c.version for c, _ in floored] == [(1, 2, 5)]

        # Newer tracked release 1.2.6 excludes all older builds -> empty list (refused, never held).
        with agy_hold.enforce_newest_version_hold("1.2.6"):
            empty = agy_hold.candidates(
                members=members,
                cache=None,
                store_anchor=None,
                cache_version=lambda _d, mv: mv,
                vendor=[(0, anchor)],
            )
            assert empty == []

        # Malformed floor fails closed.
        assert (
            agy_hold.candidates(
                members=members,
                cache=None,
                store_anchor=None,
                cache_version=lambda _d, mv: mv,
                vendor=[(0, anchor)],
                newest_release_version="1.2.5-rc1",
            )
            == []
        )
    finally:
        import os

        os.close(anchor)

    # search() with a newer floor returns None instead of substituting an older build.
    monkeypatch.setattr(agy_hold, "VENDOR_STORES", (vendor_root,))
    assert (
        agy_hold.search(
            members=members,
            store_dir=None,
            cache_version=lambda _d, mv: mv,
            predicate=lambda _img, _cand: pytest.fail("older candidate should not be read"),
            newest_release_version="1.2.6",
        )
        is None
    )
    assert (
        agy_hold.search(
            members=members,
            store_dir=None,
            cache_version=lambda _d, mv: mv,
            predicate=lambda _img, _cand: pytest.fail("malformed floor must fail closed"),
            newest_release_version="invalid",
        )
        is None
    )


def test_agy_watch_worker_submission_and_disabled_live_caps() -> None:
    sub = agy_watch.build_worker_claim_submission("1.2.5")
    assert sub.to_payload() == {
        "schema": "seat_qualify_claim_submission.v1",
        "vendor": "agy",
        "release_version_or_selector_event_id": "1.2.5",
        "mode": "offline_preflight",
    }
    with pytest.raises(ValueError, match="invalid canonical release_version"):
        agy_watch.build_worker_claim_submission("1.2.5-beta.1")
    with pytest.raises(ValueError, match="unsupported worker launch mode"):
        agy_watch.build_worker_claim_submission("1.2.5", mode="arbitrary_mode")

    # Non-Grok live standing caps remain disabled until vendor-specific owner approval.
    ok, reason = agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        now_epoch=1_800_000_000,
    )
    assert ok is False
    assert reason == "live_qualification_grant_disabled"

    # Forbidden host 'ai' is unconditionally refused.
    ok_ai, reason_ai = agy_watch.require_agy_live_qualification_ready(
        host_id="ai",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        now_epoch=1_800_000_000,
    )
    assert ok_ai is False
    assert reason_ai == "live_qualification_host_unauthorized"


def test_agy_watch_option_a_receipt_verifies_and_publishes_via_durable_outbox(tmp_path: Path) -> None:
    now = 1_800_000_000
    fx = _signed_portable_and_revocation(tmp_path, now_epoch=now)

    receipt = agy_watch.build_option_a_receipt(
        release_version="1.2.5",
        upstream_artifact_sha256="a" * 64,
        binary_sha256="b" * 64,
        help_sha256="f" * 64,
        portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        qualifier_key_path=fx["qual_key"],  # type: ignore[arg-type]
        qualifier_principal="qualifier-dev0@consiliency",
        policy_version="agy-seat-policy.v1",
        policy_context_digest="c" * 64,
        launch_digest="d" * 64,
        argv_digest="e" * 64,
        runtime_digest="phase-loop-runtime-0.7.49",
        tools=["stream-json", "completion", "cancel", "owner-loss"],
        requests_used=3,
        qualified_at=now - 10,
        attestation="present_unverified",
        second_channel="match",
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
    )

    assert receipt["schema"] == sqr.QUALIFICATION_RECEIPT_SCHEMA
    assert receipt["tool_surface_record"]["upstream"]["second_channel"] == "match"

    # End-to-end verification against seat_qualification_receipt.verify_qualification_receipt.
    expected = sqr.ExpectedQualificationKey(
        vendor="agy",
        release_version="1.2.5",
        arch=agy_watch.OPTION_A_RELEASE_ARCH,
        route=agy_watch.OPTION_A_ROUTE,
        upstream_artifact_sha256="a" * 64,
        binary_sha256="b" * 64,
        argv_digest="e" * 64,
        policy_version="agy-seat-policy.v1",
        policy_context_digest="c" * 64,
        launch_digest="d" * 64,
        compatibility_digest=str(fx["compat_digest"]),
    )
    verified = sqr.verify_qualification_receipt(
        receipt,
        expected=expected,
        revocation_doc=fx["revocation_doc"],  # type: ignore[arg-type]
        revocation_allowed_signers_path=fx["rev_allowed"],  # type: ignore[arg-type]
        revocation_watermark_path=fx["watermark_path"],  # type: ignore[arg-type]
        qualifier_allowed_signers_path=fx["qual_allowed"],  # type: ignore[arg-type]
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )
    assert verified.valid is True
    assert verified.vendor == "agy"
    assert verified.release_version == "1.2.5"
    assert verified.binary_sha256 == "b" * 64

    # Fails closed on unchecked second_channel or tampered portable bundle.
    with pytest.raises(ValueError, match="second_channel"):
        agy_watch.build_option_a_receipt(
            release_version="1.2.5",
            upstream_artifact_sha256="a" * 64,
            binary_sha256="b" * 64,
            help_sha256="f" * 64,
            portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
            qualifier_key_path=fx["qual_key"],  # type: ignore[arg-type]
            qualifier_principal="qualifier-dev0@consiliency",
            policy_version="agy-seat-policy.v1",
            policy_context_digest="c" * 64,
            launch_digest="d" * 64,
            argv_digest="e" * 64,
            runtime_digest="phase-loop-runtime-0.7.49",
            tools=["stream-json"],
            requests_used=1,
            qualified_at=now - 10,
            attestation="present_unverified",
            second_channel="not_checked",
            portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        )

    tampered = copy.deepcopy(fx["portable_bundle"])
    tampered["binary_sha256"] = "0" * 64  # type: ignore[index]
    with pytest.raises(ValueError, match="portable_bundle_invalid"):
        agy_watch.build_option_a_receipt(
            release_version="1.2.5",
            upstream_artifact_sha256="a" * 64,
            binary_sha256="b" * 64,
            help_sha256="f" * 64,
            portable_bundle=tampered,  # type: ignore[arg-type]
            qualifier_key_path=fx["qual_key"],  # type: ignore[arg-type]
            qualifier_principal="qualifier-dev0@consiliency",
            policy_version="agy-seat-policy.v1",
            policy_context_digest="c" * 64,
            launch_digest="d" * 64,
            argv_digest="e" * 64,
            runtime_digest="phase-loop-runtime-0.7.49",
            tools=["stream-json"],
            requests_used=1,
            qualified_at=now - 10,
            attestation="present_unverified",
            second_channel="match",
            portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        )

    # Durable outbox spool: unacknowledged publication stays queued; acknowledged clears it.
    spool_dir = tmp_path / "outbox"
    first = agy_watch.publish_option_a_receipt(
        receipt,
        spool_dir=spool_dir,
        publish_fn=lambda _rid, _doc: False,
        now_fn=lambda: now,
    )
    assert len(first["failed"]) == 1
    assert len(first["remaining"]) == 1

    # Advance past retry backoff and acknowledge.
    second = agy_watch.publish_option_a_receipt(
        receipt,
        spool_dir=spool_dir,
        publish_fn=lambda _rid, _doc: True,
        now_fn=lambda: now + 120,
    )
    assert second["published"] == (first["receipt_id"],)
    assert second["remaining"] == ()
