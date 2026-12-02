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


def test_production_hold_paths_enforce_newest_release_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production HOLD entrypoints (admit_held, _doctor_hold_fault, hold_status) refuse
    substituting an older held build when a newer tracked release is installed or declared."""
    import hashlib
    from phase_loop_runtime import agy_qualification as aq
    from phase_loop_runtime import gemini_heartbeat as gh

    monkeypatch.setattr(agy_hold, "_WALK_ROOT", tmp_path)
    monkeypatch.setattr(agy_hold, "hold_enabled", lambda: True)
    monkeypatch.setattr(agy_hold, "hold_deny", lambda: frozenset())
    monkeypatch.setattr(aq, "_host", lambda: "linux-x64")

    # Build an older release-qualified image (1.2.5) in VENDOR_STORES and a newer unqualified
    # subject (1.2.6) in a versioned vendor directory.
    vendor_root = tmp_path / "vendor"
    vendor_root.mkdir(mode=0o700)
    old_dir = vendor_root / "1.2.5-0123456789abcdef"
    old_dir.mkdir(mode=0o700)
    old_bin = old_dir / "agy"
    old_bytes = b"#!/bin/sh\necho old-1.2.5\n"
    old_bin.write_bytes(old_bytes)
    old_bin.chmod(0o755)
    old_sha = hashlib.sha256(old_bytes).hexdigest()

    new_dir = vendor_root / "1.2.6-fedcba9876543210"
    new_dir.mkdir(mode=0o700)
    new_bin = new_dir / "agy"
    new_bytes = b"#!/bin/sh\necho new-1.2.6\n"
    new_bin.write_bytes(new_bytes)
    new_bin.chmod(0o755)
    new_sha = hashlib.sha256(new_bytes).hexdigest()

    monkeypatch.setattr(agy_hold, "VENDOR_STORES", (vendor_root,))
    monkeypatch.setattr(gh, "QUALIFIED_IMAGES", {old_sha: "a" * 64})
    monkeypatch.setattr(
        gh,
        "catalog_members",
        lambda: [{"release_version": "1.2.5", "image_sha256": old_sha}],
    )

    store = aq.Store(tmp_path / "store")

    # 1. admit_held() with versioned newer subject_path refuses older 1.2.5.
    assert (
        aq.admit_held(
            {},
            reason="subject_unqualified",
            subject_sha256=new_sha,
            store=store,
            subject_path=new_bin,
        )
        is None
    )

    # 2. admit_held() with env PHASE_LOOP_AGY_NEWEST_RELEASE_VERSION=1.2.6 refuses older 1.2.5.
    assert (
        aq.admit_held(
            {agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.2.6"},
            reason="subject_unqualified",
            subject_sha256=new_sha,
            store=store,
        )
        is None
    )

    # 3. _doctor_hold_fault() passes subject_path & env through to agy_hold.search() cleanly.
    assert (
        aq._doctor_hold_fault(
            {agy_hold.NEWEST_RELEASE_VERSION_ENV: "1.2.6"},
            subject_sha256=new_sha,
            store=store,
            subject_path=new_bin,
        )
        is None
    )

    # 4. hold_status() reports candidate=None when subject is newer version 1.2.6.
    st = aq.hold_status({}, new_bin)
    assert st["candidate"] is None


def test_agy_watch_main_tick_publishes_option_a_receipt_via_outbox_without_catalog_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end agy_watch.main() -> _tick() -> build_option_a_receipt() -> QualificationOutboxSpool."""
    import hashlib
    import json
    import time
    from datetime import datetime, timezone
    from phase_loop_runtime import agy_attestation
    from phase_loop_runtime import agy_catalog_policy as policy
    from phase_loop_runtime import agy_intake
    from phase_loop_runtime import agy_provenance
    from phase_loop_runtime import gemini_heartbeat as gh

    now = int(time.time())
    binary_bytes = b"#!/bin/sh\necho agy-1.2.5\n"
    binary_sha = hashlib.sha256(binary_bytes).hexdigest()
    help_bytes = b"agy --output-format stream-json\n"
    help_sha = hashlib.sha256(help_bytes).hexdigest()

    fx = _signed_portable_and_revocation(
        tmp_path,
        release_version="1.2.5",
        upstream_sha256="a" * 64,
        binary_sha256=binary_sha,
        now_epoch=now,
    )

    host = agy_provenance.HostPlatform(os="linux", arch="x64", libc="glibc")
    asset = agy_provenance.ReleaseAsset(
        version="1.2.5",
        name="agy_cli_linux_x64.tar.gz",
        url="https://example.invalid/agy.tar.gz",
        digest="a" * 64,
    )

    monkeypatch.setattr(agy_watch, "renew_login", lambda _home: True)
    monkeypatch.setattr(agy_provenance, "stable_releases", lambda _tr, limit=None: [{"tag_name": "1.2.5"}])
    monkeypatch.setattr(agy_provenance, "release_asset", lambda _rel, _host: asset)
    monkeypatch.setattr(agy_attestation, "attestation_status", lambda _asset: "present_unverified")
    monkeypatch.setattr(agy_attestation, "second_channel_status", lambda _asset, _sha, host=None: "match")
    monkeypatch.setattr(
        agy_watch,
        "stream_image",
        lambda _tr, _asset, _wd=None: gh.VerifiedImage.from_bytes(binary_bytes, tmp_path / "agy"),
    )
    monkeypatch.setattr(agy_watch, "tree_identity", lambda _tree, python, runner: ("c" * 64, "0.7.49"))
    # Unseen binary absent from shipped wheel catalog; legacy catalog-bound paths MUST NOT run.
    monkeypatch.setattr(gh, "QUALIFIED_IMAGES", {})
    monkeypatch.setattr(agy_watch, "edit_catalog", lambda *a, **kw: pytest.fail("edit_catalog must not run"))
    monkeypatch.setattr(agy_watch, "_measure_help", lambda *a, **kw: pytest.fail("legacy _measure_help must not run"))
    monkeypatch.setattr(agy_watch, "run_series", lambda *a, **kw: pytest.fail("legacy run_series must not run"))
    monkeypatch.setattr(agy_intake, "preflight", lambda *a, **kw: pytest.fail("agy_intake.preflight must not run"))
    monkeypatch.setattr(agy_intake, "submit", lambda *a, **kw: pytest.fail("agy_intake.submit must not run"))

    def fake_runner(argv, **kwargs):
        if "worktree" in argv and "add" in argv:
            Path(argv[argv.index("--detach") + 1]).mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    published_receipts: list[tuple[str, dict[str, object]]] = []

    def publish_ok(receipt_id: str, doc: dict[str, object]) -> bool:
        published_receipts.append((receipt_id, dict(doc)))
        return True

    printed: list[str] = []
    outbox_dir = tmp_path / "outbox"
    tick_status_dir = tmp_path / "tick_state"
    tick_status_dir.mkdir(mode=0o700)
    env = {
        policy.SIGNING_KEY_ENV: str(fx["qual_key"]),
        "XDG_STATE_HOME": str(tick_status_dir),
    }

    # 1. With default disabled agy live authority, tick fails closed BEFORE invoking any probe.
    rc_disabled = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_disabled",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=outbox_dir,
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=lambda *_a: pytest.fail("probe must not execute while agy live grant is disabled"),
    )
    assert rc_disabled == 2
    assert json.loads(printed[-1])["agy_watch"] == "live_qualification_grant_disabled"

    # 2. With synthetic offline owner-signed vendor-specific standing grant & catalog-independent
    #    probe driver, unseen binary absent from gh.QUALIFIED_IMAGES qualifies and publishes via
    #    QualificationOutboxSpool.
    owner_key, owner_allowed = _keygen(tmp_path / "owner_keys", "owner", "owner@consiliency")

    def _sign_grant(body: dict[str, object]) -> dict[str, object]:
        return sqr.sign_jcs_payload(
            body,
            key_path=owner_key,
            principal="owner@consiliency",
            namespace=agy_watch.AGY_STANDING_GRANT_SIGNATURE_NAMESPACE,
        )

    rule_digests = {"policy_context_digest": "c" * 64}
    agy_grant_body = {
        "schema": agy_watch.AGY_STANDING_GRANT_SCHEMA,
        "vendor": "agy",
        "enabled": True,
        "owner_approval_id": "test-offline-agy-001",
        "authorized_hosts": ["dev0"],
        "activated_at": datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "max_requests_per_version": 3,
        "max_requests_per_utc_day": 3,
        "sandbox_rule_digests": rule_digests,
    }
    agy_grant = _sign_grant(agy_grant_body)
    usage_ledger = tmp_path / "ledger" / "agy_usage.json"
    probe_calls: list[str] = []

    def catalog_independent_probe(image, bundle, _wd):
        probe_calls.append(image.sha256)
        assert bundle["binary_sha256"] == image.sha256
        return help_sha, ("stream-json", "completion", "cancel", "owner-loss"), 3

    rc = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_ok",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=outbox_dir,
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=catalog_independent_probe,
        option_a_host_id="dev0",
        option_a_standing_grant=agy_grant,
        option_a_owner_allowed_signers_path=owner_allowed,
        option_a_expected_owner_principal="owner@consiliency",
        option_a_usage_ledger_path=usage_ledger,
        option_a_sandbox_rule_digests=rule_digests,
    )
    assert rc == 0
    assert probe_calls == [binary_sha]
    payload = json.loads(printed[-1])
    assert payload["agy_watch"] == "option_a_published"
    assert payload["remaining"] == []
    assert len(published_receipts) == 1

    # Published receipt verifies end-to-end against seat_qualification_receipt.
    expected = sqr.ExpectedQualificationKey(
        vendor="agy",
        release_version="1.2.5",
        arch=agy_watch.OPTION_A_RELEASE_ARCH,
        route=agy_watch.OPTION_A_ROUTE,
        upstream_artifact_sha256="a" * 64,
        binary_sha256=binary_sha,
        argv_digest="e" * 64,
        policy_version="agy-seat-policy.v1",
        policy_context_digest="c" * 64,
        launch_digest="d" * 64,
        compatibility_digest=str(fx["compat_digest"]),
    )
    verified = sqr.verify_qualification_receipt(
        published_receipts[0][1],
        expected=expected,
        revocation_doc=fx["revocation_doc"],  # type: ignore[arg-type]
        revocation_allowed_signers_path=fx["rev_allowed"],  # type: ignore[arg-type]
        revocation_watermark_path=fx["watermark_path"],  # type: ignore[arg-type]
        qualifier_allowed_signers_path=fx["qual_allowed"],  # type: ignore[arg-type]
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )
    assert verified.valid is True

    # 3. P1 verification: tick 1 atomically reserved the bounded probe budget in usage_ledger.
    assert usage_ledger.exists()
    usage_data = json.loads(usage_ledger.read_text(encoding="utf-8"))
    assert usage_data["by_version"]["agy:1.2.5"] == 3

    # A fresh outbox_dir (no completed record) against the exhausted usage_ledger fails closed
    # BEFORE calling probe_fn.
    rc_exhausted = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_exhausted",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=tmp_path / "fresh_outbox",
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=lambda *_a: pytest.fail("probe must not execute when cap is exhausted"),
        option_a_host_id="dev0",
        option_a_standing_grant=agy_grant,
        option_a_owner_allowed_signers_path=owner_allowed,
        option_a_usage_ledger_path=usage_ledger,
        option_a_sandbox_rule_digests=rule_digests,
    )
    assert rc_exhausted == 2
    assert json.loads(printed[-1])["agy_watch"] == "live_qualification_version_cap_exhausted"

    # 4. P2 verification: periodic re-tick on the SAME outbox_dir after flush cleared the spool
    #    deduplicates the already-qualified build with ZERO extra probes or spend, even under a
    #    generous grant cap.
    generous_grant = _sign_grant({
        **agy_grant_body,
        "max_requests_per_version": 99,
        "max_requests_per_utc_day": 99,
    })
    rc_dedup = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_dedup",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=outbox_dir,
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=lambda *_a: pytest.fail("probe must not re-run for already-qualified build"),
        option_a_host_id="dev0",
        option_a_standing_grant=generous_grant,
        option_a_owner_allowed_signers_path=owner_allowed,
        option_a_usage_ledger_path=usage_ledger,
        option_a_sandbox_rule_digests=rule_digests,
    )
    assert rc_dedup == 0
    dedup_payload = json.loads(printed[-1])
    assert dedup_payload["agy_watch"] == "option_a_already_qualified"
    assert dedup_payload["deduplicated"] is True
    assert len(published_receipts) == 1
    assert json.loads(usage_ledger.read_text(encoding="utf-8"))["by_version"]["agy:1.2.5"] == 3

    # 5. Direct reserve_usage=True enforces a 1-request cap strictly by canonical (vendor, release_version),
    #    so even a DIFFERENT binary_sha256 for the SAME release_version cannot bypass the per-version cap,
    #    and over-budget probe output fails closed without publishing a receipt.
    one_req_grant = _sign_grant({
        **agy_grant_body,
        "max_requests_per_version": 1,
        "max_requests_per_utc_day": 10,
    })
    one_ledger = tmp_path / "ledger" / "one_req.json"
    assert agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256=binary_sha,
        requested_count=1,
        reserve_usage=True,
        standing_grant=one_req_grant,
        owner_allowed_signers_path=owner_allowed,
        usage_ledger_path=one_ledger,
        current_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    ) == (True, "ok")
    ok2, reason2 = agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="9" * 64,
        requested_count=1,
        reserve_usage=True,
        standing_grant=one_req_grant,
        owner_allowed_signers_path=owner_allowed,
        usage_ledger_path=one_ledger,
        current_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert ok2 is False
    assert reason2 == "live_qualification_version_cap_exhausted"

    rc_over = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_over",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=tmp_path / "over_outbox",
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=lambda _img, _b, _wd: (help_sha, ("stream-json",), 5),
        option_a_host_id="dev0",
        option_a_standing_grant=generous_grant,
        option_a_owner_allowed_signers_path=owner_allowed,
        option_a_usage_ledger_path=tmp_path / "ledger" / "over_usage.json",
        option_a_sandbox_rule_digests=rule_digests,
        option_a_probe_request_budget=3,
    )
    assert rc_over == 2
    assert json.loads(printed[-1])["agy_watch"] == "option_a_probe_budget_exceeded"
    assert len(published_receipts) == 1

    # 6. Omitting option_a_host_id derives the real machine hostname (never defaults to dev0):
    #    on an unauthorized host like "ai", even an active dev0 grant fails closed before probing.
    import socket as _socket

    monkeypatch.setattr(_socket, "gethostname", lambda: "ai.internal")
    rc_ai = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_ai",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=tmp_path / "ai_outbox",
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=lambda *_a: pytest.fail("probe must never run on unauthorized host ai"),
        option_a_standing_grant=generous_grant,
        option_a_owner_allowed_signers_path=owner_allowed,
        option_a_usage_ledger_path=tmp_path / "ledger" / "ai_usage.json",
        option_a_sandbox_rule_digests=rule_digests,
    )
    assert rc_ai == 2
    assert json.loads(printed[-1])["agy_watch"] == "live_qualification_host_unauthorized"

    # 7. Bundle policy mismatch (e.g. policy_version v2 vs bundle's v1) fails closed BEFORE
    #    reserving any live request budget or calling probe_fn.
    mismatch_ledger = tmp_path / "ledger" / "mismatch_usage.json"
    rc_mismatch = agy_watch.main(
        repo=tmp_path,
        runner=fake_runner,
        host=host,
        transport=object(),
        workdir=tmp_path / "work_mismatch",
        out=printed.append,
        environ=env,
        home=tmp_path,
        option_a_outbox_dir=tmp_path / "mismatch_outbox",
        option_a_portable_bundle=fx["portable_bundle"],  # type: ignore[arg-type]
        option_a_portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        option_a_publish_fn=publish_ok,
        option_a_probe_fn=lambda *_a: pytest.fail("probe must not execute when bundle policy mismatches"),
        option_a_host_id="dev0",
        option_a_standing_grant=generous_grant,
        option_a_owner_allowed_signers_path=owner_allowed,
        option_a_usage_ledger_path=mismatch_ledger,
        option_a_sandbox_rule_digests=rule_digests,
        option_a_policy_version="agy-seat-policy.v2",
    )
    assert rc_mismatch == 2
    assert json.loads(printed[-1])["agy_watch"] == "option_a_portable_bundle_policy_version_mismatch"
    assert not mismatch_ledger.exists()


def test_agy_standing_grant_requires_owner_signature_and_defaults_disabled(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    now = 1_800_000_000
    owner_key, owner_allowed = _keygen(tmp_path / "keys", "owner", "owner@consiliency")
    rule_digests = {"policy_context_digest": "c" * 64}
    ledger = tmp_path / "ledger" / "sig_check.json"

    # Default standing grant is disabled by default even when validly signed by the owner.
    disabled_body = agy_watch.default_disabled_agy_standing_grant(
        sandbox_rule_digests=rule_digests,
        activated_at=datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        expires_at=datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
    )
    assert disabled_body["enabled"] is False
    disabled_signed = sqr.sign_jcs_payload(
        disabled_body,
        key_path=owner_key,
        principal="owner@consiliency",
        namespace=agy_watch.AGY_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    assert agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        standing_grant=disabled_signed,
        owner_allowed_signers_path=owner_allowed,
        usage_ledger_path=ledger,
        current_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    ) == (False, "live_qualification_grant_disabled")

    # Unsigned enabled grant fails closed before touching the usage ledger.
    enabled_unsigned = {**disabled_body, "enabled": True}
    ok_unsigned, reason_unsigned = agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        reserve_usage=True,
        standing_grant=enabled_unsigned,
        owner_allowed_signers_path=owner_allowed,
        usage_ledger_path=ledger,
        current_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert ok_unsigned is False
    assert reason_unsigned.startswith("agy_standing_grant_")
    assert not ledger.exists()

    # Validly signed grant without owner_allowed_signers_path fails closed.
    enabled_signed = sqr.sign_jcs_payload(
        enabled_unsigned,
        key_path=owner_key,
        principal="owner@consiliency",
        namespace=agy_watch.AGY_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    assert agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        reserve_usage=True,
        standing_grant=enabled_signed,
        owner_allowed_signers_path=None,
        usage_ledger_path=ledger,
        current_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    ) == (False, "agy_standing_grant_signers_missing")
    assert not ledger.exists()

    # Tampered signed grant fails closed.
    tampered = copy.deepcopy(enabled_signed)
    tampered["max_requests_per_version"] = 999
    ok_tampered, reason_tampered = agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        reserve_usage=True,
        standing_grant=tampered,
        owner_allowed_signers_path=owner_allowed,
        usage_ledger_path=ledger,
        current_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert ok_tampered is False
    assert reason_tampered.startswith("agy_standing_grant_")
    assert not ledger.exists()

    # Missing current_sandbox_rule_digests fails closed.
    assert agy_watch.require_agy_live_qualification_ready(
        host_id="dev0",
        release_version="1.2.5",
        binary_sha256="b" * 64,
        reserve_usage=True,
        standing_grant=enabled_signed,
        owner_allowed_signers_path=owner_allowed,
        usage_ledger_path=ledger,
        current_sandbox_rule_digests={},
        now_epoch=now,
    ) == (False, "agy_sandbox_rule_digests_missing")
    assert not ledger.exists()


def test_agy_watch_option_a_ledger_bundle_and_int_hardening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Completed ledger & portable bundle I/O fail closed on symlinks, foreign uid, loose mode,
    oversized reads, duplicate/non-finite/overflowing JSON, extra keys, corrupt entries, short
    write cleanup, and bool/out-of-range integer parameters."""
    import json
    import os
    from datetime import datetime, timezone

    outbox_dir = tmp_path / "outbox"
    agy_watch._record_completed_qualification(
        outbox_dir,
        "id-1",
        receipt_id="rcpt-1",
        release_version="1.5.10",
        binary_sha256="a" * 64,
        qualified_at=1_800_000_000,
    )
    ledger_path = outbox_dir / agy_watch._OPTION_A_STATE_SUBDIR / agy_watch._OPTION_A_COMPLETED_LEDGER_NAME

    # Short os.read reassembly succeeds cleanly.
    real_read = os.read
    monkeypatch.setattr(agy_watch.os, "read", lambda fd, n: real_read(fd, min(n, 7)))
    loaded = agy_watch._load_completed_qualifications(outbox_dir)
    monkeypatch.undo()
    assert loaded["id-1"]["receipt_id"] == "rcpt-1"

    # Loose mode (0644), foreign uid, and post-fstat oversized growth fail closed.
    os.chmod(ledger_path, 0o644)
    with pytest.raises(ValueError, match="mode 0600"):
        agy_watch._load_completed_qualifications(outbox_dir)
    os.chmod(ledger_path, 0o600)

    monkeypatch.setattr(agy_watch.os, "geteuid", lambda: ledger_path.stat().st_uid + 1)
    with pytest.raises(ValueError, match="owned by current user"):
        agy_watch._load_completed_qualifications(outbox_dir)
    monkeypatch.undo()

    monkeypatch.setattr(agy_watch, "_MAX_OPTION_A_JSON_BYTES", 32)
    with pytest.raises(ValueError, match="exceeds"):
        agy_watch._load_completed_qualifications(outbox_dir)
    monkeypatch.undo()

    # Duplicate keys, non-finite constants, overflowing float, extra keys, and corrupt entries fail closed.
    for bad_body in (
        '{"schema":"agy_option_a_completed_qualifications.v1","schema":"x","entries":{}}',
        '{"schema":"agy_option_a_completed_qualifications.v1","entries":{"k":{"x":NaN}}}',
        '{"schema":"agy_option_a_completed_qualifications.v1","entries":{"k":{"x":Infinity}}}',
        '{"schema":"agy_option_a_completed_qualifications.v1","entries":{"k":{"x":1e400}}}',
        '{"schema":"agy_option_a_completed_qualifications.v1","entries":{},"extra":1}',
        '{"schema":"agy_option_a_completed_qualifications.v1","entries":{"bad":"not-a-dict"}}',
    ):
        ledger_path.write_text(bad_body, encoding="utf-8")
        os.chmod(ledger_path, 0o600)
        with pytest.raises(ValueError):
            agy_watch._load_completed_qualifications(outbox_dir)

    # Symlinked ledger file, .state directory, and outbox directory all fail closed.
    real_ledger = tmp_path / "real_ledger.json"
    real_ledger.write_text(
        json.dumps({"schema": "agy_option_a_completed_qualifications.v1", "entries": {}}),
        encoding="utf-8",
    )
    os.chmod(real_ledger, 0o600)
    ledger_path.unlink()
    ledger_path.symlink_to(real_ledger)
    with pytest.raises(ValueError):
        agy_watch._load_completed_qualifications(outbox_dir)
    ledger_path.unlink()

    sym_outbox = tmp_path / "sym-outbox"
    sym_outbox.symlink_to(outbox_dir)
    with pytest.raises(ValueError, match="symlink"):
        agy_watch._load_completed_qualifications(sym_outbox)
    with pytest.raises(ValueError, match="symlink"):
        agy_watch._record_completed_qualification(
            sym_outbox,
            "id-2",
            receipt_id="rcpt-2",
            release_version="1.5.10",
            binary_sha256="a" * 64,
            qualified_at=1_800_000_000,
        )

    # Short os.write completes cleanly; mid-write error leaves zero .tmp residue.
    real_write = os.write
    write_calls: list[int] = []

    def short_write(fd: int, data: object) -> int:
        buf = bytes(data)  # type: ignore[arg-type]
        write_calls.append(len(buf))
        return real_write(fd, buf[:5])

    monkeypatch.setattr(agy_watch.os, "write", short_write)
    agy_watch._record_completed_qualification(
        outbox_dir,
        "id-2",
        receipt_id="rcpt-2",
        release_version="1.5.11",
        binary_sha256="b" * 64,
        qualified_at=1_800_000_001,
    )
    monkeypatch.undo()
    assert len(write_calls) > 1
    assert agy_watch._load_completed_qualifications(outbox_dir)["id-2"]["release_version"] == "1.5.11"

    def fail_write(_fd: int, _data: object) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(agy_watch.os, "write", fail_write)
    with pytest.raises(OSError, match="disk full"):
        agy_watch._record_completed_qualification(
            outbox_dir,
            "id-3",
            receipt_id="rcpt-3",
            release_version="1.5.12",
            binary_sha256="c" * 64,
            qualified_at=1_800_000_002,
        )
    monkeypatch.undo()
    state_dir = outbox_dir / agy_watch._OPTION_A_STATE_SUBDIR
    assert not [p for p in state_dir.iterdir() if p.name.endswith(".tmp")]

    # Portable bundle file reader allows 0644 regular files but rejects symlinks & non-finite JSON.
    bundle_file = tmp_path / "bundle.json"
    bundle_file.write_text('{"schema":"ok","n":1}', encoding="utf-8")
    os.chmod(bundle_file, 0o644)
    assert agy_watch._read_bounded_json_file(bundle_file, require_private=False, label="portable bundle") == {
        "schema": "ok",
        "n": 1,
    }
    bundle_link = tmp_path / "bundle-link.json"
    bundle_link.symlink_to(bundle_file)
    with pytest.raises(OSError):
        agy_watch._read_bounded_json_file(bundle_link, require_private=False, label="portable bundle")
    bundle_file.write_text('{"n":1e400}', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        agy_watch._read_bounded_json_file(bundle_file, require_private=False, label="portable bundle")

    # Strict int checks reject bool / non-positive / out-of-range values.
    with pytest.raises(ValueError, match="qualified_at"):
        agy_watch._record_completed_qualification(
            outbox_dir,
            "id-bool",
            receipt_id="rcpt-b",
            release_version="1.5.10",
            binary_sha256="a" * 64,
            qualified_at=True,
        )
    with pytest.raises(ValueError, match="max_requests_per_version"):
        agy_watch.default_disabled_agy_standing_grant(max_requests_per_version=True)
    with pytest.raises(ValueError, match="max_requests_per_utc_day"):
        agy_watch.default_disabled_agy_standing_grant(max_requests_per_utc_day=False)

    now = 1_800_000_000
    owner_key, owner_allowed = _keygen(tmp_path / "now_keys", "owner", "owner@consiliency")
    rule_digests = {"policy_context_digest": "c" * 64}
    signed_grant = sqr.sign_jcs_payload(
        agy_watch.default_disabled_agy_standing_grant(
            sandbox_rule_digests=rule_digests,
            activated_at=datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            expires_at=datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        ),
        key_path=owner_key,
        principal="owner@consiliency",
        namespace=agy_watch.AGY_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    for bad_now in (True, -1, 10**20):
        assert agy_watch.require_agy_live_qualification_ready(
            host_id="dev0",
            release_version="1.2.5",
            binary_sha256="b" * 64,
            standing_grant=signed_grant,
            owner_allowed_signers_path=owner_allowed,
            current_sandbox_rule_digests=rule_digests,
            now_epoch=bad_now,
        ) == (False, "invalid_now_epoch")
