"""Tests for Option A Stage 4A Codex qualification wiring:
- Authoritative npm:@openai/codex@latest channel + GitHub secondary advisory warning.
- Fixed-interface unified worker claim submission (refusing ai/display hosts).
- Disabled-by-default Codex standing-grant fence + hostname derivation (never hardcoded dev0).
- Portable-bundle validation BEFORE atomic live budget reservation.
- Signed seat_qualification_receipt.v1 build/verify, durable 0700/0600 outbox spool,
  .state/ completed-qualification dedup, and probe budget enforcement.

Zero live/credentialed Codex requests are performed.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Any

import pytest

from phase_loop_runtime import seat_codex_qualification as scq
from phase_loop_runtime import seat_qualification_receipt as sqr
from phase_loop_runtime import seat_qualify_worker as sqw

pytestmark = pytest.mark.skipif(
    shutil.which("ssh-keygen") is None,
    reason="ssh-keygen required for real Ed25519 SSH signature tests",
)

HEX_UPSTREAM = "1" * 64
HEX_BIN = "2" * 64
HEX_VER = "3" * 64
HEX_POLICY_CTX = "4" * 64
HEX_LAUNCH = "5" * 64
HEX_ARGV = "6" * 64
HEX_RUNTIME = "7" * 64


def _keygen(tmp_path: Path, name: str, principal: str) -> tuple[Path, Path]:
    priv = tmp_path / f"{name}_ed25519"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(priv)],
        check=True,
    )
    pub = Path(f"{priv}.pub").read_text(encoding="utf-8").strip()
    allowed = tmp_path / f"{name}_allowed_signers"
    allowed.write_text(f"{principal} {pub}\n", encoding="utf-8")
    return priv, allowed


def _build_codex_fixture(tmp_path: Path, *, now: int = 1_800_000_000) -> dict[str, Any]:
    ci_priv, ci_allowed = _keygen(tmp_path, "ci", "consiliency-ci-portable")
    qual_priv, qual_allowed = _keygen(tmp_path, "qual", "dev0-codex-qualifier")
    rev_priv, rev_allowed = _keygen(tmp_path, "rev", "consiliency-revocations")
    owner_priv, owner_allowed = _keygen(tmp_path, "owner", "owner-viperjuice")

    policy_version = "codex-policy-v1"
    compat_digest = scq.codex_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
    )
    boundary_proof = {
        "schema": "seat_boundary_proof.v1",
        "arch": scq.CODEX_OPTION_A_ARCH,
        "launch_digest": HEX_LAUNCH,
        "policy_context_digest": HEX_POLICY_CTX,
        "policy_version": policy_version,
        "checks": ["BA-J1", "BA-J5"],
        "passed": True,
        "skipped": 0,
    }
    offline_preflight = {
        "schema": "grok_jail_preflight.v1",
        "binary_sha256": HEX_BIN,
        "run_nonce": "codex-offline-nonce-0001",
        "external_egress_attempted": False,
        "staged_unchanged": True,
        "inference_request_reached": True,
    }
    portable_bundle = sqr.sign_jcs_payload(
        {
            "schema": sqr.PORTABLE_BUNDLE_SCHEMA,
            "issuer": {
                "repository": sqr.PINNED_ISSUER_REPOSITORY,
                "workflow_path": sqr.PINNED_ISSUER_WORKFLOW_PATH,
                "workflow_ref": "refs/heads/main",
                "commit_sha": "a" * 40,
            },
            "vendor": "codex",
            "release_version": "0.99.1",
            "arch": scq.CODEX_OPTION_A_ARCH,
            "upstream_artifact_sha256": HEX_UPSTREAM,
            "binary_sha256": HEX_BIN,
            "argv_digest": HEX_ARGV,
            "policy_version": policy_version,
            "policy_context_digest": HEX_POLICY_CTX,
            "launch_digest": HEX_LAUNCH,
            "compatibility_digest": compat_digest,
            "boundary_proof": boundary_proof,
            "boundary_proof_digest": sqr.jcs_sha256(boundary_proof),
            "offline_preflight": offline_preflight,
            "offline_preflight_digest": sqr.jcs_sha256(offline_preflight),
        },
        key_path=ci_priv,
        principal="consiliency-ci-portable",
        namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
    )
    revocation_doc = sqr.sign_jcs_payload(
        {
            "schema": sqr.REVOCATIONS_SCHEMA,
            "sequence": 1,
            "issued_at": now - 60,
            "expires_at": now + 18000,
            "revoked_binary_sha256s": [],
            "revoked_qualifier_ids": [],
        },
        key_path=rev_priv,
        principal="consiliency-revocations",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    rule_digests = {"policy_context_digest": HEX_POLICY_CTX}
    unsigned_grant = {
        "schema": scq.CODEX_STANDING_GRANT_SCHEMA,
        "vendor": "codex",
        "enabled": True,
        "owner_approval_id": "test-offline-codex-001",
        "authorized_hosts": ["dev0"],
        "activated_at": datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "max_requests_per_version": 3,
        "max_requests_per_utc_day": 5,
        "sandbox_rule_digests": rule_digests,
    }
    grant = sqr.sign_jcs_payload(
        unsigned_grant,
        key_path=owner_priv,
        principal="owner-viperjuice",
        namespace=scq.CODEX_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    return {
        "now": now,
        "policy_version": policy_version,
        "compat_digest": compat_digest,
        "portable_bundle": portable_bundle,
        "revocation_doc": revocation_doc,
        "ci_priv": ci_priv,
        "ci_allowed": ci_allowed,
        "qual_priv": qual_priv,
        "qual_allowed": qual_allowed,
        "rev_allowed": rev_allowed,
        "owner_priv": owner_priv,
        "owner_allowed": owner_allowed,
        "unsigned_grant": unsigned_grant,
        "grant": grant,
        "rule_digests": rule_digests,
        "boundary_proof": boundary_proof,
        "offline_preflight": offline_preflight,
    }


def test_codex_channel_resolution_and_worker_claim_boundary(tmp_path: Path) -> None:
    res = scq.resolve_codex_release(
        npm_latest_version="0.99.1",
        npm_signature_verified=True,
        github_release_version="0.99.0",
    )
    assert res.accepted is True
    assert res.release_version == "0.99.1"
    assert res.advisory_warning is not None

    bad_sig = scq.resolve_codex_release(
        npm_latest_version="0.99.1",
        npm_signature_verified=False,
    )
    assert bad_sig.accepted is False

    # Fixed-interface claim submission via enqueue_fn succeeds on dev0 and refuses ai/display.
    seen: list[sqw.ClaimSubmission] = []
    out = scq.submit_codex_qualification_claim(
        "0.99.1",
        enqueue_fn=lambda claim: (seen.append(claim) or {"status": "queued", "vendor": claim.vendor}),
        host_id="dev0",
    )
    assert out["status"] == "queued"
    assert len(seen) == 1 and seen[0].vendor == "codex"
    assert seen[0].release_version_or_selector_event_id == "0.99.1"

    for bad_host in ("ai", "display"):
        with pytest.raises(sqw.WorkerBoundaryError, match="live_qualification_host_unauthorized"):
            scq.submit_codex_qualification_claim("0.99.1", enqueue_fn=lambda _c: {}, host_id=bad_host)


def test_codex_disabled_by_default_fence_and_hostname_derivation(
    tmp_path: Path, monkeypatch: Any
) -> None:
    fx = _build_codex_fixture(tmp_path)
    outbox = tmp_path / "outbox"

    # Disabled by default (standing_grant=None): probe never runs.
    res_disabled = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=lambda: pytest.fail("probe must not execute when standing grant is disabled"),
        standing_grant=None,
        host_id="dev0",
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_disabled["status"] == "refused"
    assert res_disabled["live_probe_ran"] is False
    assert stat.S_IMODE(outbox.stat().st_mode) == 0o700

    # Unsigned grant or missing owner_allowed_signers_path MUST fail closed (never permit probe).
    perm_unsigned, reason_unsigned = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id="dev0",
        standing_grant=fx["unsigned_grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        current_sandbox_rule_digests=fx["rule_digests"],
        reserve_usage=False,
        now_epoch=fx["now"],
    )
    assert perm_unsigned is False
    assert reason_unsigned.startswith("codex_standing_grant_")

    perm_no_signers, reason_no_signers = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id="dev0",
        standing_grant=fx["grant"],
        owner_allowed_signers_path=None,
        current_sandbox_rule_digests=fx["rule_digests"],
        reserve_usage=False,
        now_epoch=fx["now"],
    )
    assert perm_no_signers is False
    assert reason_no_signers == "codex_standing_grant_signers_missing"

    # Missing or empty current_sandbox_rule_digests MUST fail closed (never skip drift enforcement).
    for bad_rules in (None, {}):
        perm_rules, reason_rules = scq.codex_live_qualification_permitted(
            release_version="0.99.1",
            binary_sha256=HEX_BIN,
            host_id="dev0",
            standing_grant=fx["grant"],
            owner_allowed_signers_path=fx["owner_allowed"],
            current_sandbox_rule_digests=bad_rules,
            reserve_usage=False,
            now_epoch=fx["now"],
        )
        assert perm_rules is False
        assert reason_rules == "codex_sandbox_rule_digests_missing"

    # Default host_id=None derives actual machine hostname (never hardcoded "dev0").
    monkeypatch.setattr(scq.socket, "gethostname", lambda: "ai")
    permitted_ai, reason_ai = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id=None,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        current_sandbox_rule_digests=fx["rule_digests"],
        reserve_usage=False,
        now_epoch=fx["now"],
    )
    assert permitted_ai is False
    assert reason_ai == "live_qualification_host_unauthorized"


def test_codex_validates_portable_bundle_before_reserving_budget(tmp_path: Path) -> None:
    fx = _build_codex_fixture(tmp_path)
    outbox = tmp_path / "outbox"
    ledger = tmp_path / "service-state" / "codex_usage.json"

    # Wrong policy_version must fail BEFORE reserving live budget in the authoritative usage ledger.
    with pytest.raises(ValueError, match="portable_bundle_policy_version_mismatch"):
        scq.qualify_and_publish_codex_release(
            release_version="0.99.1",
            upstream_artifact_sha256=HEX_UPSTREAM,
            binary_sha256=HEX_BIN,
            version_sha256=HEX_VER,
            portable_bundle=fx["portable_bundle"],
            qualifier_key_path=fx["qual_priv"],
            qualifier_principal="dev0-codex-qualifier",
            policy_version="codex-policy-v2-mismatch",
            policy_context_digest=HEX_POLICY_CTX,
            launch_digest=HEX_LAUNCH,
            argv_digest=HEX_ARGV,
            runtime_digest=HEX_RUNTIME,
            outbox_dir=outbox,
            probe_fn=lambda: pytest.fail("probe must not execute on mismatched portable bundle"),
            standing_grant=fx["grant"],
            owner_allowed_signers_path=fx["owner_allowed"],
            usage_ledger_path=ledger,
            host_id="dev0",
            current_sandbox_rule_digests=fx["rule_digests"],
            portable_allowed_signers_path=fx["ci_allowed"],
            now_epoch=fx["now"],
        )
    assert not ledger.exists()


def test_codex_end_to_end_receipt_outbox_dedup_and_budget_enforcement(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fx = _build_codex_fixture(tmp_path)
    outbox = tmp_path / "outbox"
    watermark = tmp_path / "state" / "rev-wm.json"
    published: list[tuple[str, dict[str, Any]]] = []
    probe_calls = [0]

    def _probe() -> tuple[list[str], int]:
        probe_calls[0] += 1
        return ["command_execution"], 1

    # First run with failing transport: receipt stays durably spooled in 0700/0600 outbox.
    res1 = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=_probe,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        publish_fn=lambda _rid, _rec: False,
        now_epoch=fx["now"],
    )
    assert res1["status"] == "qualified"
    assert res1["live_probe_ran"] is True
    assert probe_calls[0] == 1
    assert res1["remaining"] == (res1["receipt_id"],)
    assert stat.S_IMODE(outbox.stat().st_mode) == 0o700
    assert stat.S_IMODE((outbox / f"{res1['receipt_id']}.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((outbox / ".state").stat().st_mode) == 0o700
    # Auxiliary state lives strictly under .state/, never colliding with top-level *.json spool entries.
    assert [p.name for p in outbox.glob("*.json")] == [f"{res1['receipt_id']}.json"]

    # Signed receipt verifies end-to-end with exact-key + revocation binding.
    ver = scq.verify_codex_option_a_receipt(
        res1["receipt"],
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        argv_digest=HEX_ARGV,
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert ver.valid is True
    assert ver.vendor == "codex"
    assert ver.release_version == "0.99.1"
    assert ver.tools == ("command_execution",)

    # Second run for the same (release_version, binary_sha256, compatibility_digest) deduplicates at 0 live spend.
    res2 = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=lambda: pytest.fail("deduped qualification must not run live probe"),
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"] + 60,
    )
    assert res2 == {
        "status": "already_qualified",
        "receipt_id": res1["receipt_id"],
        "live_probe_ran": False,
    }
    assert probe_calls[0] == 1

    # Flush spooled receipt once upstream transport recovers.
    spool = sqr.QualificationOutboxSpool(outbox, now_fn=lambda: fx["now"] + 600)
    flushed = spool.flush(lambda rid, rec: (published.append((rid, dict(rec))) or True))
    assert flushed["published"] == (res1["receipt_id"],)
    assert flushed["remaining"] == ()
    assert len(published) == 1

    # Exceeding reserved probe budget raises option_a_probe_budget_exceeded cleanly.
    outbox2 = tmp_path / "outbox2"
    with pytest.raises(ValueError, match="option_a_probe_budget_exceeded"):
        scq.qualify_and_publish_codex_release(
            release_version="0.99.1",
            upstream_artifact_sha256=HEX_UPSTREAM,
            binary_sha256=HEX_BIN,
            version_sha256=HEX_VER,
            portable_bundle=fx["portable_bundle"],
            qualifier_key_path=fx["qual_priv"],
            qualifier_principal="dev0-codex-qualifier",
            policy_version=fx["policy_version"],
            policy_context_digest=HEX_POLICY_CTX,
            launch_digest=HEX_LAUNCH,
            argv_digest=HEX_ARGV,
            runtime_digest=HEX_RUNTIME,
            outbox_dir=outbox2,
            probe_fn=lambda: (["command_execution"], 2),
            requested_count=1,
            standing_grant=fx["grant"],
            owner_allowed_signers_path=fx["owner_allowed"],
            host_id="dev0",
            current_sandbox_rule_digests=fx["rule_digests"],
            portable_allowed_signers_path=fx["ci_allowed"],
            now_epoch=fx["now"],
        )

    # Corrupted or symlinked .state/ file fails closed.
    bad_outbox = tmp_path / "bad_outbox"
    (bad_outbox / ".state").mkdir(parents=True)
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"schema": scq.CODEX_COMPLETED_STATE_SCHEMA, "completed": {}}), encoding="utf-8")
    os.symlink(target, bad_outbox / ".state" / "codex_completed_qualifications.json")
    with pytest.raises(ValueError, match="completed_state_corrupt"):
        scq._load_completed_qualifications(bad_outbox)


def test_codex_per_version_spend_cap_shared_across_repackaged_binary_digests(tmp_path: Path) -> None:
    """Per-version spending counter is keyed strictly by canonical (vendor, release_version),
    so repackaging the same release with a different binary_sha256 cannot mint fresh budget."""
    fx = _build_codex_fixture(tmp_path)
    capped_grant = sqr.sign_jcs_payload(
        {
            **fx["unsigned_grant"],
            "max_requests_per_version": 1,
            "max_requests_per_utc_day": 5,
        },
        key_path=fx["owner_priv"],
        principal="owner-viperjuice",
        namespace=scq.CODEX_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    ledger = tmp_path / "ledger.json"

    ok1, reason1 = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id="dev0",
        standing_grant=capped_grant,
        owner_allowed_signers_path=fx["owner_allowed"],
        usage_ledger_path=ledger,
        requested_count=1,
        reserve_usage=True,
        current_sandbox_rule_digests=fx["rule_digests"],
        now_epoch=fx["now"],
    )
    assert ok1 is True and reason1 == "ok"

    # Same canonical release_version with a DIFFERENT binary_sha256 must hit the same per-version cap.
    ok2, reason2 = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256="8" * 64,
        host_id="dev0",
        standing_grant=capped_grant,
        owner_allowed_signers_path=fx["owner_allowed"],
        usage_ledger_path=ledger,
        requested_count=1,
        reserve_usage=True,
        current_sandbox_rule_digests=fx["rule_digests"],
        now_epoch=fx["now"] + 10,
    )
    assert ok2 is False
    assert "version" in reason2 or "cap" in reason2 or "budget" in reason2


def test_codex_completed_dedup_includes_upstream_artifact_sha256(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Repacking an upstream tarball without changing the native binary must NOT return a stale
    receipt ID that verify_codex_option_a_receipt would reject on upstream_artifact_sha256."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fx = _build_codex_fixture(tmp_path)
    outbox = tmp_path / "outbox"
    watermark = tmp_path / "state" / "rev-wm.json"
    probe_calls = [0]

    def _probe() -> tuple[list[str], int]:
        probe_calls[0] += 1
        return ["command_execution"], 1

    res1 = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=_probe,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res1["status"] == "qualified"

    # Build a new CI-signed portable bundle for the repacked upstream tarball (same binary_sha256).
    new_upstream = "9" * 64
    repacked_bundle = sqr.sign_jcs_payload(
        {
            "schema": sqr.PORTABLE_BUNDLE_SCHEMA,
            "issuer": {
                "repository": sqr.PINNED_ISSUER_REPOSITORY,
                "workflow_path": sqr.PINNED_ISSUER_WORKFLOW_PATH,
                "workflow_ref": "refs/heads/main",
                "commit_sha": "a" * 40,
            },
            "vendor": "codex",
            "release_version": "0.99.1",
            "arch": scq.CODEX_OPTION_A_ARCH,
            "upstream_artifact_sha256": new_upstream,
            "binary_sha256": HEX_BIN,
            "argv_digest": HEX_ARGV,
            "policy_version": fx["policy_version"],
            "policy_context_digest": HEX_POLICY_CTX,
            "launch_digest": HEX_LAUNCH,
            "compatibility_digest": fx["compat_digest"],
            "boundary_proof": fx["boundary_proof"],
            "boundary_proof_digest": sqr.jcs_sha256(fx["boundary_proof"]),
            "offline_preflight": fx["offline_preflight"],
            "offline_preflight_digest": sqr.jcs_sha256(fx["offline_preflight"]),
        },
        key_path=fx["ci_priv"],
        principal="consiliency-ci-portable",
        namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
    )
    res2 = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=new_upstream,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=repacked_bundle,
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=_probe,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"] + 60,
    )
    assert res2["status"] == "qualified"
    assert res2["receipt_id"] != res1["receipt_id"]
    assert probe_calls[0] == 2

    ver_new = scq.verify_codex_option_a_receipt(
        res2["receipt"],
        release_version="0.99.1",
        upstream_artifact_sha256=new_upstream,
        binary_sha256=HEX_BIN,
        argv_digest=HEX_ARGV,
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"] + 60,
    )
    assert ver_new.valid is True


def test_codex_authoritative_spending_ledger_shared_across_different_outbox_dirs(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Switching outbox_dir MUST NOT split or reset spending caps: qualify_and_publish_codex_release
    and codex_live_qualification_permitted share the single authoritative vendor-level ledger."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fx = _build_codex_fixture(tmp_path)
    capped_grant = sqr.sign_jcs_payload(
        {
            **fx["unsigned_grant"],
            "max_requests_per_version": 1,
            "max_requests_per_utc_day": 5,
        },
        key_path=fx["owner_priv"],
        principal="owner-viperjuice",
        namespace=scq.CODEX_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    probe_calls = [0]

    def _probe() -> tuple[list[str], int]:
        probe_calls[0] += 1
        return ["command_execution"], 1

    # First qualification via outbox_a spends 1/1 for codex:0.99.1 in the shared vendor ledger.
    res_a = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=tmp_path / "outbox_a",
        probe_fn=_probe,
        standing_grant=capped_grant,
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"],
    )
    assert res_a["status"] == "qualified"
    assert probe_calls[0] == 1

    # Second qualification via a DIFFERENT outbox_b must be REFUSED by the same shared vendor ledger.
    res_b = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=tmp_path / "outbox_b",
        probe_fn=lambda: pytest.fail("changing outbox_dir must not bypass authoritative spend ledger"),
        standing_grant=capped_grant,
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"] + 10,
    )
    assert res_b["status"] == "refused"
    assert res_b["live_probe_ran"] is False
    assert probe_calls[0] == 1

    # Direct codex_live_qualification_permitted sees the exact same exhausted ledger.
    ok_direct, _ = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id="dev0",
        standing_grant=capped_grant,
        owner_allowed_signers_path=fx["owner_allowed"],
        current_sandbox_rule_digests=fx["rule_digests"],
        reserve_usage=True,
        now_epoch=fx["now"] + 20,
    )
    assert ok_direct is False


def test_codex_completed_dedup_is_bound_to_route_and_arch(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Different requested route with identical binary/bundle/outbox must not collide on
    completed-qualification dedup and must produce a receipt valid for that route."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fx = _build_codex_fixture(tmp_path)
    outbox = tmp_path / "outbox"
    watermark = tmp_path / "state" / "rev-wm.json"
    probe_calls = [0]

    def _probe() -> tuple[list[str], int]:
        probe_calls[0] += 1
        return ["command_execution"], 1

    res_seat = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=_probe,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        route="seat",
        now_epoch=fx["now"],
    )
    assert res_seat["status"] == "qualified"

    res_staged = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=_probe,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        route="staged",
        now_epoch=fx["now"] + 60,
    )
    assert res_staged["status"] == "qualified"
    assert res_staged["receipt_id"] != res_seat["receipt_id"]
    assert probe_calls[0] == 2

    ver_staged = scq.verify_codex_option_a_receipt(
        res_staged["receipt"],
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        argv_digest=HEX_ARGV,
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        route="staged",
        revocation_doc=fx["revocation_doc"],
        revocation_allowed_signers_path=fx["rev_allowed"],
        revocation_watermark_path=watermark,
        qualifier_allowed_signers_path=fx["qual_allowed"],
        portable_allowed_signers_path=fx["ci_allowed"],
        now_epoch=fx["now"] + 60,
    )
    assert ver_staged.valid is True


def test_codex_completed_cache_enforces_issuer_pins_and_retries_pending_publication(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Completed cache hits MUST validate pinned_commit_sha/pinned_workflow_ref first AND
    retry flushing pending outbox publications when publish_fn is provided (at 0 live spend)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fx = _build_codex_fixture(tmp_path)
    outbox = tmp_path / "outbox"
    probe_calls = [0]
    published: list[str] = []

    def _probe() -> tuple[list[str], int]:
        probe_calls[0] += 1
        return ["command_execution"], 1

    # Initial qualification with failing publish_fn leaves receipt pending in outbox.
    res1 = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=_probe,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        pinned_workflow_ref="refs/heads/main",
        pinned_commit_sha="a" * 40,
        publish_fn=lambda _rid, _rec: False,
        now_epoch=fx["now"],
    )
    assert res1["status"] == "qualified"
    assert res1["remaining"] == (res1["receipt_id"],)
    assert probe_calls[0] == 1

    # Changing pinned_commit_sha MUST fail closed instead of returning the cached receipt.
    with pytest.raises(ValueError, match="portable_bundle_commit_sha_mismatch"):
        scq.qualify_and_publish_codex_release(
            release_version="0.99.1",
            upstream_artifact_sha256=HEX_UPSTREAM,
            binary_sha256=HEX_BIN,
            version_sha256=HEX_VER,
            portable_bundle=fx["portable_bundle"],
            qualifier_key_path=fx["qual_priv"],
            qualifier_principal="dev0-codex-qualifier",
            policy_version=fx["policy_version"],
            policy_context_digest=HEX_POLICY_CTX,
            launch_digest=HEX_LAUNCH,
            argv_digest=HEX_ARGV,
            runtime_digest=HEX_RUNTIME,
            outbox_dir=outbox,
            probe_fn=lambda: pytest.fail("probe must not run on mismatched issuer pin"),
            standing_grant=fx["grant"],
            owner_allowed_signers_path=fx["owner_allowed"],
            host_id="dev0",
            current_sandbox_rule_digests=fx["rule_digests"],
            portable_allowed_signers_path=fx["ci_allowed"],
            pinned_workflow_ref="refs/heads/main",
            pinned_commit_sha="b" * 40,
            now_epoch=fx["now"] + 60,
        )

    # Retrying with matching pins and a recovered publish_fn flushes the pending receipt at 0 live spend.
    res_retry = scq.qualify_and_publish_codex_release(
        release_version="0.99.1",
        upstream_artifact_sha256=HEX_UPSTREAM,
        binary_sha256=HEX_BIN,
        version_sha256=HEX_VER,
        portable_bundle=fx["portable_bundle"],
        qualifier_key_path=fx["qual_priv"],
        qualifier_principal="dev0-codex-qualifier",
        policy_version=fx["policy_version"],
        policy_context_digest=HEX_POLICY_CTX,
        launch_digest=HEX_LAUNCH,
        argv_digest=HEX_ARGV,
        runtime_digest=HEX_RUNTIME,
        outbox_dir=outbox,
        probe_fn=lambda: pytest.fail("retry must flush pending outbox without re-running live probe"),
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        host_id="dev0",
        current_sandbox_rule_digests=fx["rule_digests"],
        portable_allowed_signers_path=fx["ci_allowed"],
        pinned_workflow_ref="refs/heads/main",
        pinned_commit_sha="a" * 40,
        publish_fn=lambda rid, _rec: (published.append(rid) or True),
        now_epoch=fx["now"] + 600,
    )
    assert res_retry["status"] == "already_qualified"
    assert res_retry["live_probe_ran"] is False
    assert res_retry["published"] == (res1["receipt_id"],)
    assert res_retry["remaining"] == ()
    assert published == [res1["receipt_id"]]
    assert probe_calls[0] == 1


@pytest.mark.parametrize("bad_host", ["ai.internal", "AI.tailnet.ts.net", "display.local", "display-grok"])
def test_codex_fqdn_refused_hosts_blocked_before_socket_and_standing_grant(
    tmp_path: Path, bad_host: str
) -> None:
    fx = _build_codex_fixture(tmp_path)
    with pytest.raises(sqw.WorkerBoundaryError) as exc:
        scq.submit_codex_qualification_claim(
            "0.99.1",
            host_id=bad_host,
            enqueue_fn=lambda _c: pytest.fail("refused FQDN host must never reach worker"),
        )
    assert exc.value.code == "live_qualification_host_unauthorized"

    ok, reason = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id=bad_host,
        standing_grant=fx["grant"],
        owner_allowed_signers_path=fx["owner_allowed"],
        current_sandbox_rule_digests=fx["rule_digests"],
        now_epoch=fx["now"],
    )
    assert (ok, reason) == (False, "live_qualification_host_unauthorized")


def test_default_disabled_codex_standing_grant_fails_closed_even_when_signed(tmp_path: Path) -> None:
    fx = _build_codex_fixture(tmp_path)
    disabled_body = scq.default_disabled_codex_standing_grant(
        sandbox_rule_digests=fx["rule_digests"],
        activated_at="2026-12-01T00:00:00Z",
        expires_at="2026-12-31T00:00:00Z",
    )
    assert disabled_body["enabled"] is False
    assert disabled_body["schema"] == scq.CODEX_STANDING_GRANT_SCHEMA
    assert disabled_body["vendor"] == "codex"
    disabled_signed = sqr.sign_jcs_payload(
        disabled_body,
        key_path=fx["owner_priv"],
        principal="owner-viperjuice",
        namespace=scq.CODEX_STANDING_GRANT_SIGNATURE_NAMESPACE,
    )
    ok, reason = scq.codex_live_qualification_permitted(
        release_version="0.99.1",
        binary_sha256=HEX_BIN,
        host_id="dev0",
        standing_grant=disabled_signed,
        owner_allowed_signers_path=fx["owner_allowed"],
        current_sandbox_rule_digests=fx["rule_digests"],
        now_epoch=1_796_120_000,
    )
    assert (ok, reason) == (False, "live_qualification_grant_disabled")


def test_completed_state_io_strictness_bool_caps_and_umask_002(tmp_path: Path) -> None:
    import os

    # 1. Strict positive int caps on default_disabled_codex_standing_grant.
    for bad in (True, False, 0, -1, 1.5, "3"):
        with pytest.raises(ValueError, match="max_requests_per_version"):
            scq.default_disabled_codex_standing_grant(max_requests_per_version=bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="max_requests_per_utc_day"):
            scq.default_disabled_codex_standing_grant(max_requests_per_utc_day=bad)  # type: ignore[arg-type]

    # 2. Invalid now_epoch (bool / NaN / inf / <=0) fails closed.
    fx = _build_codex_fixture(tmp_path)
    for bad_now in (True, float("nan"), float("inf"), 0, -5):
        ok, reason = scq.codex_live_qualification_permitted(
            release_version="0.99.1",
            binary_sha256=HEX_BIN,
            host_id="dev0",
            standing_grant=fx["grant"],
            owner_allowed_signers_path=fx["owner_allowed"],
            current_sandbox_rule_digests=fx["rule_digests"],
            now_epoch=bad_now,  # type: ignore[arg-type]
        )
        assert (ok, reason) == (False, "codex_now_epoch_invalid")

    # 3. Completed state rejects 0644 perms, symlinks, non-UTF-8, duplicate keys, 1e400, non-str values, and >1 MiB.
    outbox = tmp_path / "outbox"
    state_path = scq._completed_state_path(outbox)
    state_path.parent.mkdir(parents=True, mode=0o700)

    state_path.write_bytes(b'{"schema":"codex_option_a_completed_qualifications.v1","completed":{"k":"v"}}')
    state_path.chmod(0o644)
    with pytest.raises(ValueError, match="completed_state_corrupt"):
        scq._load_completed_qualifications(outbox)

    for payload in (
        b"\xff\xfe\xfd",
        b'{"schema":"codex_option_a_completed_qualifications.v1","completed":{"k":"v"},"completed":{"k":"v2"}}',
        b'{"schema":"codex_option_a_completed_qualifications.v1","completed":{"k":"v"},"x":1e400}',
        b'{"schema":"codex_option_a_completed_qualifications.v1","completed":{"k":123}}',
        b" " * (scq._MAX_COMPLETED_STATE_BYTES + 1),
    ):
        state_path.write_bytes(payload)
        state_path.chmod(0o600)
        with pytest.raises(ValueError, match="completed_state_corrupt"):
            scq._load_completed_qualifications(outbox)

    state_path.unlink()
    state_path.symlink_to(tmp_path / "dangling.json")
    with pytest.raises(ValueError, match="completed_state_corrupt"):
        scq._load_completed_qualifications(outbox)

    # 4. Stepwise 0700 parent creation under umask 002, and tightening pre-existing 0775 dirs.
    old_umask = os.umask(0o002)
    try:
        nested_outbox = tmp_path / "umask-outbox" / "phase-loop" / "codex-outbox"
        scq._record_completed_qualification(nested_outbox, "dedup-k", "rcpt-1")
        assert (tmp_path / "umask-outbox").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "umask-outbox" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert nested_outbox.stat().st_mode & 0o777 == 0o700
        assert scq._load_completed_qualifications(nested_outbox) == {"dedup-k": "rcpt-1"}

        # Pre-existing permissive outbox & .state directories are tightened to 0700.
        permissive_outbox = tmp_path / "permissive-outbox"
        permissive_state = permissive_outbox / ".state"
        permissive_state.mkdir(parents=True)
        os.chmod(permissive_outbox, 0o775)
        os.chmod(permissive_state, 0o775)
        scq._record_completed_qualification(permissive_outbox, "dedup-k2", "rcpt-2")
        assert permissive_outbox.stat().st_mode & 0o777 == 0o700
        assert permissive_state.stat().st_mode & 0o777 == 0o700
    finally:
        os.umask(old_umask)
