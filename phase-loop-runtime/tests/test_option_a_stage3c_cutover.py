"""Option A Stage 3C atomic cutover tests (K6, K7, K8, K12, K16 & disabled standing grant)."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import grok_jail_surface as gjs
from phase_loop_runtime import grok_tool_surface as gts
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_grok_credential as cred
from phase_loop_runtime import seat_qualification_ledger as sqledger
from phase_loop_runtime import seat_qualification_receipt as sqr
from phase_loop_runtime import seat_standing_grant as ssg
from phase_loop_runtime.seat_jail import host_arch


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


def _write_auth_store(home: Path, *, expires_at: int) -> Path:
    store = home / cred.STORE_DIRNAME
    store.mkdir(parents=True, exist_ok=True)
    store.chmod(0o700)
    auth = store / cred.AUTH_FILE_NAME
    auth.write_text(
        json.dumps({
            cred.SIGN_IN_SCOPE: {"key": "session-bearer-stage3c-valid", "expires_at": expires_at},
        }),
        encoding="utf-8",
    )
    auth.chmod(0o600)
    agent_id = store / cred.AGENT_ID_FILE_NAME
    agent_id.write_text("agent-stage3c\n", encoding="utf-8")
    agent_id.chmod(0o600)
    return store


def _build_signed_option_a_fixture(
    tmp_path: Path,
    *,
    binary_sha256: str = "1" * 64,
    release_version: str = "1.0.99",
    launch_digest: str = "2" * 64,
    upstream_sha256: str = "3" * 64,
    tools: list[str] | None = None,
    revoked_binaries: list[str] | None = None,
    now_epoch: int = 1_800_000_000,
) -> dict[str, object]:
    arch = host_arch()
    admitted_tools = sorted(pi._grok_allowed_tools(list(gjs.production_command()))) if tools is None else list(tools)
    compat = gjs.grok_compatibility_digest(launch_digest)
    pctx = gjs.policy_context_digest()
    argv_digest = gjs.staged_argv_digest()

    ci_key, ci_allowed = _keygen(tmp_path, "ci", "ci-bot@consiliency")
    qual_key, qual_allowed = _keygen(tmp_path, "qual", "qualifier@dev0")
    rev_key, rev_allowed = _keygen(tmp_path, "rev", "revoker@consiliency")
    owner_key, owner_allowed = _keygen(tmp_path, "owner", "owner@consiliency")

    boundary_proof = {
        "schema": "grok_jail_boundary_proof.v1",
        "passed": True,
        "checks": ["BA-J1", "BA-J5"],
        "skipped": 0,
        "arch": arch,
        "launch_digest": launch_digest,
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": pctx,
    }
    offline_preflight = {
        "schema": "grok_jail_preflight.v1",
        "binary_sha256": binary_sha256,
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
        "vendor": "grok",
        "release_version": release_version,
        "arch": arch,
        "upstream_artifact_sha256": upstream_sha256,
        "binary_sha256": binary_sha256,
        "argv_digest": argv_digest,
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": pctx,
        "launch_digest": launch_digest,
        "compatibility_digest": compat,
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
    live_unsigned = {
        "schema": sqr.TOOL_SURFACE_RECORD_SCHEMA,
        "qualifier_id": "qualifier@dev0",
        "vendor": "grok",
        "release_version": release_version,
        "arch": arch,
        "route": "jailed",
        "binary_sha256": binary_sha256,
        "argv_digest": argv_digest,
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": pctx,
        "launch_digest": launch_digest,
        "compatibility_digest": compat,
        "boundary_proof_digest": portable_unsigned["boundary_proof_digest"],
        "offline_preflight_digest": portable_unsigned["offline_preflight_digest"],
        "runtime_digest": "4" * 64,
        "version_sha256": "5" * 64,
        "qualified_at": now_epoch - 60,
        "tools": admitted_tools,
        "surface_digest": sqr.compute_surface_digest(admitted_tools),
        "requests_used": 2,
    }
    live_signed = sqr.sign_jcs_payload(
        live_unsigned,
        key_path=qual_key,
        principal="qualifier@dev0",
        namespace=sqr.TOOL_SURFACE_SIGNATURE_NAMESPACE,
    )
    receipt = {
        "schema": sqr.QUALIFICATION_RECEIPT_SCHEMA,
        "portable_bundle": portable_signed,
        "tool_surface_record": live_signed,
    }
    revocation_unsigned = {
        "schema": sqr.REVOCATIONS_SCHEMA,
        "sequence": 1,
        "issued_at": now_epoch - 30,
        "expires_at": now_epoch + 3600,
        "revoked_binary_sha256s": list(revoked_binaries or []),
        "revoked_qualifier_ids": [],
    }
    revocation_signed = sqr.sign_jcs_payload(
        revocation_unsigned,
        key_path=rev_key,
        principal="revoker@consiliency",
        namespace=sqr.REVOCATION_SIGNATURE_NAMESPACE,
    )
    return {
        "binary_sha256": binary_sha256,
        "release_version": release_version,
        "launch_digest": launch_digest,
        "upstream_sha256": upstream_sha256,
        "receipt": receipt,
        "portable_bundle": portable_signed,
        "revocation_doc": revocation_signed,
        "ci_allowed": ci_allowed,
        "qual_allowed": qual_allowed,
        "rev_allowed": rev_allowed,
        "owner_key": owner_key,
        "owner_allowed": owner_allowed,
        "watermark_path": tmp_path / "revocation-watermark.json",
        "now_epoch": now_epoch,
    }


def test_k8_catalog_fallback_removed_from_grok_jail_surface() -> None:
    assert not hasattr(gjs, "load_catalog")
    assert not hasattr(gjs, "CATALOG_NAME")
    assert not hasattr(gjs, "CATALOG_SCHEMA")
    source = Path(gjs.__file__).read_text(encoding="utf-8")
    assert "grok_jail_tool_surfaces.json" not in source


def test_k7_policy_bound_boundary_record_requires_no_hosted_run_or_head() -> None:
    launch = "a" * 64
    image = "b" * 64
    doc = {
        "schema": gjs.BOUNDARY_SCHEMA,
        "arch": host_arch(),
        "launch_digest": launch,
        "policy_context_digest": gjs.policy_context_digest(),
        "policy_version": gjs.POLICY_VERSION,
        "ba_j5": "passed",
        "skipped": 0,
    }
    gjs.check_boundary(doc, launch, image)

    bad_policy = {**doc, "policy_context_digest": "0" * 64}
    with pytest.raises(gjs.JailRefused):
        gjs.check_boundary(bad_policy, launch, image)

    bad_skipped = {**doc, "skipped": 1}
    with pytest.raises(gjs.JailRefused):
        gjs.check_boundary(bad_skipped, launch, image)


def test_k6_policy_bound_confirmation_record_requires_no_approval_id_or_date() -> None:
    launch = "a" * 64
    image = "b" * 64
    doc = {
        "schema": gjs.CONFIRMATION_SCHEMA,
        "image_sha256": image,
        "launch_digest": {host_arch(): launch},
        "policy_context_digest": gjs.policy_context_digest(),
        "policy_version": gjs.POLICY_VERSION,
        "offline_preflight_digest": "c" * 64,
        "outcome": dict(gjs._CONFIRMATION_OUTCOME),
    }
    gjs.check_confirmation(doc, image)

    with pytest.raises(gjs.JailRefused):
        gjs.check_confirmation({**doc, "policy_context_digest": "0" * 64}, image)
    with pytest.raises(gjs.JailRefused):
        gjs.check_confirmation({**doc, "offline_preflight_digest": "not-hex"}, image)
    with pytest.raises(gjs.JailRefused):
        gjs.check_confirmation({**doc, "outcome": {"probe": "failed"}}, image)


def test_k6_k7_k8_k16_option_a_receipt_opens_l6_and_fails_closed_on_revocation_or_expiry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_800_000_000
    fx = _build_signed_option_a_fixture(tmp_path, now_epoch=now)
    home = tmp_path / "home"
    _write_auth_store(home, expires_at=now + 7200)
    monkeypatch.setattr(cred, "_operator_home", lambda: home)

    subject = gjs.JailedSubject(path="/opt/grok/bin/grok", sha256=str(fx["binary_sha256"]))
    monkeypatch.setattr(gjs, "resolve_subject", lambda env=None: subject)

    ctx = gjs.OptionAReceiptContext(
        release_version=str(fx["release_version"]),
        upstream_artifact_sha256=str(fx["upstream_sha256"]),
        launch_digest=str(fx["launch_digest"]),
        receipt=fx["receipt"],  # type: ignore[arg-type]
        revocation_doc=fx["revocation_doc"],  # type: ignore[arg-type]
        revocation_allowed_signers_path=fx["rev_allowed"],  # type: ignore[arg-type]
        revocation_watermark_path=fx["watermark_path"],  # type: ignore[arg-type]
        qualifier_allowed_signers_path=fx["qual_allowed"],  # type: ignore[arg-type]
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )

    with gjs.option_a_receipt_context(ctx):
        assert gjs.precondition_code() is None
        assert gjs.eligibility(subject.sha256) is None
        resolved = gjs.resolve_record(subject.sha256, gjs.staged_argv_digest())
        assert resolved is not None
        assert resolved.source == "qualification_receipt"
        # Final spawn verifier path (jail_receipt_matches) consumes Option A receipt directly
        # without requiring any legacy tool_probe.v1 file on disk.
        matched = gjs.jail_receipt_matches(subject.sha256, str(fx["launch_digest"]))
        assert matched is not None
        assert matched.source == "qualification_receipt"
        assert matched.surface_digest == resolved.surface_digest

    # Expired auth.json fails closed at L6 and at jail_receipt_matches (K12 + K16).
    _write_auth_store(home, expires_at=now - 10)
    with gjs.option_a_receipt_context(ctx):
        ok, reason = gjs.evaluate_grok_l6_gate(subject=subject)
        assert (ok, reason) == (False, cred.TOKEN_EXPIRED)
        assert gjs.precondition_code() == gjs.REFUSED
        assert gjs.jail_receipt_matches(subject.sha256, str(fx["launch_digest"])) is None

    # Restore valid auth, revoke binary -> fails closed at L6.
    _write_auth_store(home, expires_at=now + 7200)
    fx_rev = _build_signed_option_a_fixture(
        tmp_path / "rev",
        binary_sha256=subject.sha256,
        revoked_binaries=[subject.sha256],
        now_epoch=now,
    )
    rev_ctx = gjs.OptionAReceiptContext(
        release_version=str(fx_rev["release_version"]),
        upstream_artifact_sha256=str(fx_rev["upstream_sha256"]),
        launch_digest=str(fx_rev["launch_digest"]),
        receipt=fx_rev["receipt"],  # type: ignore[arg-type]
        revocation_doc=fx_rev["revocation_doc"],  # type: ignore[arg-type]
        revocation_allowed_signers_path=fx_rev["rev_allowed"],  # type: ignore[arg-type]
        revocation_watermark_path=fx_rev["watermark_path"],  # type: ignore[arg-type]
        qualifier_allowed_signers_path=fx_rev["qual_allowed"],  # type: ignore[arg-type]
        portable_allowed_signers_path=fx_rev["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )
    with gjs.option_a_receipt_context(rev_ctx):
        ok, reason = gjs.evaluate_grok_l6_gate(subject=subject)
        assert (ok, reason) == (False, "binary_revoked")
        assert gjs.precondition_code() == gjs.REFUSED

    # Unadmitted extra tool fails closed.
    fx_bad_tools = _build_signed_option_a_fixture(
        tmp_path / "bad_tools",
        binary_sha256=subject.sha256,
        tools=[*pi._grok_allowed_tools(list(gjs.production_command())), "exec_shell_tool"],
        now_epoch=now,
    )
    bad_tools_ctx = gjs.OptionAReceiptContext(
        release_version=str(fx_bad_tools["release_version"]),
        upstream_artifact_sha256=str(fx_bad_tools["upstream_sha256"]),
        launch_digest=str(fx_bad_tools["launch_digest"]),
        receipt=fx_bad_tools["receipt"],  # type: ignore[arg-type]
        revocation_doc=fx_bad_tools["revocation_doc"],  # type: ignore[arg-type]
        revocation_allowed_signers_path=fx_bad_tools["rev_allowed"],  # type: ignore[arg-type]
        revocation_watermark_path=fx_bad_tools["watermark_path"],  # type: ignore[arg-type]
        qualifier_allowed_signers_path=fx_bad_tools["qual_allowed"],  # type: ignore[arg-type]
        portable_allowed_signers_path=fx_bad_tools["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )
    with gjs.option_a_receipt_context(bad_tools_ctx):
        ok, reason = gjs.evaluate_grok_l6_gate(subject=subject)
        assert (ok, reason) == (False, "tool_surface_unadmitted_tools")
        assert gjs.precondition_code() == gjs.REFUSED


def test_k12_direct_auth_expiry_and_durable_expiry_deduplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_800_000_000
    home = tmp_path / "home"
    dedup_path = tmp_path / "dedup" / "signin-notices.json"
    monkeypatch.setattr(cred, "_operator_home", lambda: home)

    # Expired auth.json emits notice ONCE across repeated checks.
    _write_auth_store(home, expires_at=now - 5)
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now
    ) == (False, now - 5, True)
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now + 60
    ) == (False, now - 5, False)

    # Fresh sign-in is valid and emits no notice.
    _write_auth_store(home, expires_at=now + 7200)
    assert gts.jail_credential_expiry() == now + 7200
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now + 120
    ) == (True, now + 7200, False)

    # Later near-expiry of the new sign-in emits one new notice.
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now + 7100
    ) == (False, now + 7200, True)
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now + 7150
    ) == (False, now + 7200, False)


def test_stage3c_live_qualification_fails_closed_while_standing_grant_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from phase_loop_runtime import live_qualification_fence as lqf

    now = 1_800_000_000
    fx = _build_signed_option_a_fixture(tmp_path, now_epoch=now)
    home = tmp_path / "home"
    _write_auth_store(home, expires_at=now + 7200)
    monkeypatch.setattr(cred, "_operator_home", lambda: home)

    owner_key, owner_allowed = _keygen(tmp_path / "owner", "owner", "owner@consiliency")
    disabled_grant = ssg.sign_standing_grant(
        ssg.default_disabled_grok_standing_grant(host_identity="dev0"),
        key_path=owner_key,
        principal="owner@consiliency",
    )
    ledger = sqledger.QualificationSpendLedger(
        tmp_path / "ledger" / "spend.json",
        now_fn=lambda: now,
    )

    ok, reason = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=disabled_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=ledger,
        host_id="dev0",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )
    assert (ok, reason) == (False, "standing_grant_disabled")

    # Even with an owner-signed active grant, the live qualification fence still blocks unless
    # explicitly authorized, and once all five gates pass it returns (True, "ok").
    active_unsigned = ssg.default_disabled_grok_standing_grant(host_identity="dev0")
    active_unsigned["enabled"] = True
    active_unsigned["activated_at"] = now - 60
    active_unsigned["expires_at"] = now + 3600
    active_unsigned["approved_sandbox_rules"] = {
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": gjs.policy_context_digest(),
        "launch_digest": str(fx["launch_digest"]),
        "egress_allowlist_digest": "e" * 64,
    }
    active_unsigned["activation_prerequisites"] = {
        "token_lifetime_measurement_sha256": "1" * 64,
        "token_lifetime_waiver": None,
        "board_post_measurement_sha256": "2" * 64,
        "board_post_waiver": None,
    }
    active_grant = ssg.sign_standing_grant(
        active_unsigned,
        key_path=owner_key,
        principal="owner@consiliency",
    )

    # Without live fence authority -> blocked at step 2.
    ok_fenced, reason_fenced = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=ledger,
        host_id="dev0",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        now_epoch=now,
    )
    assert ok_fenced is False
    assert reason_fenced != "ok"

    # Synthetic offline fence grant -> all 5 gates pass.
    from datetime import datetime, timezone

    rule_digests = {"policy_context_digest": gjs.policy_context_digest()}
    fence_grant = {
        "schema": lqf.GROK_STANDING_GRANT_SCHEMA,
        "vendor": "grok",
        "enabled": True,
        "owner_approval_id": "test-offline-synthetic-001",
        "authorized_hosts": ["dev0"],
        "activated_at": datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "max_requests_per_version": 4,
        "max_requests_per_utc_day": 15,
        "sandbox_rule_digests": rule_digests,
    }
    fence_ledger_path = tmp_path / "ledger" / "fence_usage.json"
    ok_all, reason_all = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=ledger,
        host_id="dev0",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=fence_ledger_path,
        fence_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert (ok_all, reason_all) == (True, "ok")

    # Forbidden host 'ai' is always refused even with active grant & fence.
    ok_ai, reason_ai = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=ledger,
        host_id="ai",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=fence_ledger_path,
        fence_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert (ok_ai, reason_ai) == (False, "qualification_host_forbidden")

    # Missing spend ledger MUST fail closed (never skip fleet budget checks).
    ok_no_ledger, reason_no_ledger = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=None,
        host_id="dev0",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=fence_ledger_path,
        fence_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert (ok_no_ledger, reason_no_ledger) == (False, "spend_ledger_missing")

    # Fresh release with 13/15 daily charges used lacks 3 planned probes -> daily_cap_deferred.
    from datetime import datetime, timezone

    utc_day = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    daily_tight_path = tmp_path / "ledger" / "spend_daily_13.json"
    daily_tight = sqledger.QualificationSpendLedger(daily_tight_path, now_fn=lambda: now)
    daily_tight_path.write_text(
        json.dumps({
            "schema": sqledger.SPEND_LEDGER_SCHEMA,
            "version_charges": {},
            "version_state": {},
            "daily_charges": {f"grok:{utc_day}": 13},
            "progress": {},
            "reservations": {},
            "emitted_notices": [],
        }),
        encoding="utf-8",
    )
    ok_daily, reason_daily = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=daily_tight,
        host_id="dev0",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=fence_ledger_path,
        fence_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert (ok_daily, reason_daily) == (False, "daily_cap_deferred")

    # Partially charged version with only 2 remaining units (< 3 remaining probes) -> version_budget_exhausted.
    ver_tight_path = tmp_path / "ledger" / "spend_ver_2.json"
    ver_tight = sqledger.QualificationSpendLedger(ver_tight_path, now_fn=lambda: now)
    ver_tight_path.write_text(
        json.dumps({
            "schema": sqledger.SPEND_LEDGER_SCHEMA,
            "version_charges": {f"grok:{fx['release_version']}": 2},
            "version_state": {
                f"grok:{fx['release_version']}": {
                    "planned_charges": 2,
                    "retries_used": 0,
                    "non_retryable_failures": [],
                }
            },
            "daily_charges": {f"grok:{utc_day}": 2},
            "progress": {},
            "reservations": {},
            "emitted_notices": [],
        }),
        encoding="utf-8",
    )
    ok_ver, reason_ver = gjs.require_live_grok_qualification_ready(
        binary_sha256=str(fx["binary_sha256"]),
        release_version=str(fx["release_version"]),
        launch=str(fx["launch_digest"]),
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        spend_ledger=ver_tight,
        host_id="dev0",
        egress_allowlist_digest="e" * 64,
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=fence_ledger_path,
        fence_sandbox_rule_digests=rule_digests,
        now_epoch=now,
    )
    assert (ok_ver, reason_ver) == (False, "version_budget_exhausted")


def test_k12_malformed_auth_dedup_key_tracks_auth_file_inode_and_mtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    home = tmp_path / "home"
    store = home / cred.STORE_DIRNAME
    store.mkdir(parents=True, mode=0o700)
    auth = store / cred.AUTH_FILE_NAME
    auth.write_text("{corrupt-json-1", encoding="utf-8")
    auth.chmod(0o600)
    os.utime(auth, ns=(1_800_000_000_000_000_000, 1_800_000_000_000_000_000))
    monkeypatch.setattr(cred, "_operator_home", lambda: home)
    dedup_path = tmp_path / "dedup" / "expiry.json"
    now = 1_800_000_000

    # First malformed auth file emits one notice; repeat on same file is deduplicated.
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now
    ) == (False, None, True)
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now + 30
    ) == (False, None, False)

    # Replacing auth.json with a distinct malformed file (new inode/mtime) emits a fresh repair notice.
    auth.unlink()
    auth.write_text("{corrupt-json-2", encoding="utf-8")
    auth.chmod(0o600)
    os.utime(auth, ns=(1_800_000_100_000_000_000, 1_800_000_100_000_000_000))
    assert cred.check_grok_sign_in_expiry(
        dedup_store_path=dedup_path, host_id="dev0", margin_s=300.0, now_epoch=now + 120
    ) == (False, None, True)


def test_live_grok_gate_binds_spend_ledger_release_to_authenticated_portable_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A valid portable bundle for an exhausted release_version (1.0.99) cannot be authorized
    against another release_version's (1.0.100) unused spend-ledger bucket."""
    from datetime import datetime, timezone

    now = 1_800_000_000
    fx = _build_signed_option_a_fixture(tmp_path, now_epoch=now)
    home = tmp_path / "home"
    _write_auth_store(home, expires_at=now + 7200)
    monkeypatch.setattr(cred, "_operator_home", lambda: home)
    owner_key, owner_allowed = _keygen(tmp_path / "owner", "owner", "owner@consiliency")
    active_unsigned = ssg.default_disabled_grok_standing_grant(host_identity="dev0")
    active_unsigned["enabled"] = True
    active_unsigned["activated_at"] = now - 60
    active_unsigned["expires_at"] = now + 3600
    active_unsigned["approved_sandbox_rules"] = {
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": gjs.policy_context_digest(),
        "launch_digest": str(fx["launch_digest"]),
        "egress_allowlist_digest": "e" * 64,
    }
    active_unsigned["activation_prerequisites"] = {
        "token_lifetime_measurement_sha256": "1" * 64,
        "token_lifetime_waiver": None,
        "board_post_measurement_sha256": "2" * 64,
        "board_post_waiver": None,
    }
    active_grant = ssg.sign_standing_grant(
        active_unsigned,
        key_path=owner_key,
        principal="owner@consiliency",
    )
    ledger = sqledger.QualificationSpendLedger(tmp_path / "spend_ledger.json", now_fn=lambda: now)

    rule_digests = {"policy_context_digest": gjs.policy_context_digest()}
    fence_grant = {
        "schema": "grok_standing_grant.v1",
        "vendor": "grok",
        "enabled": True,
        "owner_approval_id": "test-offline-release-binding",
        "authorized_hosts": ["dev0"],
        "activated_at": datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "max_requests_per_version": 4,
        "max_requests_per_utc_day": 12,
        "sandbox_rule_digests": rule_digests,
    }

    # Matching release_version (from fixture) succeeds.
    ok_match, reason_match = gjs.require_live_grok_qualification_ready(
        host_id="dev0",
        release_version=str(fx["release_version"]),
        binary_sha256=str(fx["binary_sha256"]),
        launch=str(fx["launch_digest"]),
        egress_allowlist_digest="e" * 64,
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=tmp_path / "fence_usage.json",
        fence_sandbox_rule_digests=rule_digests,
        spend_ledger=ledger,
        now_epoch=now,
    )
    assert (ok_match, reason_match) == (True, "ok")

    # Mismatched release_version ("9.9.9" vs bundle's release_version) fails closed BEFORE spend check.
    ok_mismatch, reason_mismatch = gjs.require_live_grok_qualification_ready(
        host_id="dev0",
        release_version="9.9.9",
        binary_sha256=str(fx["binary_sha256"]),
        launch=str(fx["launch_digest"]),
        egress_allowlist_digest="e" * 64,
        standing_grant_doc=active_grant,
        owner_allowed_signers_path=owner_allowed,
        portable_bundle=copy.deepcopy(fx["portable_bundle"]),  # type: ignore[arg-type]
        portable_allowed_signers_path=fx["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=fence_grant,
        fence_usage_ledger_path=tmp_path / "fence_usage.json",
        fence_sandbox_rule_digests=rule_digests,
        spend_ledger=ledger,
        now_epoch=now,
    )
    assert ok_mismatch is False
    assert reason_mismatch == "portable_release_version_mismatch"


def test_require_live_grok_qualification_ready_enforces_canonical_fence_version_key_and_cap_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fence spend-cap check keys strictly by canonical grok:<release_version> (blocking
    cross-binary cap bypass) and refuses fence grants wider than the owner-signed standing grant."""
    from datetime import datetime, timezone

    from phase_loop_runtime import live_qualification_fence as lqf

    now = 1_800_000_000
    home = tmp_path / "home"
    home.mkdir(parents=True)
    home.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    _write_auth_store(home, expires_at=now + 7200)

    fx_a = _build_signed_option_a_fixture(
        tmp_path / "a",
        binary_sha256="1" * 64,
        release_version="1.0.99",
        now_epoch=now,
    )
    fx_b = _build_signed_option_a_fixture(
        tmp_path / "b",
        binary_sha256="9" * 64,
        release_version="1.0.99",
        now_epoch=now,
    )
    owner_key, owner_allowed = _keygen(tmp_path / "owner", "owner", "owner@consiliency")
    active_unsigned = ssg.default_disabled_grok_standing_grant(host_identity="dev0")
    active_unsigned["enabled"] = True
    active_unsigned["activated_at"] = now - 60
    active_unsigned["expires_at"] = now + 3600
    active_unsigned["max_requests_per_version"] = 2
    active_unsigned["max_requests_per_utc_day"] = 6
    active_unsigned["approved_sandbox_rules"] = {
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": gjs.policy_context_digest(),
        "launch_digest": str(fx_a["launch_digest"]),
        "egress_allowlist_digest": "e" * 64,
    }
    active_unsigned["activation_prerequisites"] = {
        "token_lifetime_measurement_sha256": "1" * 64,
        "token_lifetime_waiver": None,
        "board_post_measurement_sha256": "2" * 64,
        "board_post_waiver": None,
    }
    signed_grant = ssg.sign_standing_grant(
        active_unsigned,
        key_path=owner_key,
        principal="owner@consiliency",
    )
    rule_digests = {"policy_context_digest": gjs.policy_context_digest()}
    base_fence_grant = {
        "schema": lqf.GROK_STANDING_GRANT_SCHEMA,
        "vendor": "grok",
        "enabled": True,
        "owner_approval_id": "owner-approval-grok-canonical-01",
        "authorized_hosts": ["dev0"],
        "activated_at": datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "expires_at": datetime.fromtimestamp(now + 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        "max_requests_per_version": 2,
        "max_requests_per_utc_day": 6,
        "sandbox_rule_digests": rule_digests,
    }
    spend_ledger = sqledger.QualificationSpendLedger(tmp_path / "spend.json", now_fn=lambda: now)
    fence_ledger_path = tmp_path / "fence_usage.json"

    # 1. Fence standing grant widening caps beyond owner-signed standing_grant_doc fails closed.
    for field, wider in (("max_requests_per_version", 4), ("max_requests_per_utc_day", 10)):
        wider_grant = {**base_fence_grant, field: wider}
        ok_wide, reason_wide = gjs.require_live_grok_qualification_ready(
            host_id="dev0",
            release_version="1.0.99",
            binary_sha256=str(fx_a["binary_sha256"]),
            launch=str(fx_a["launch_digest"]),
            egress_allowlist_digest="e" * 64,
            standing_grant_doc=signed_grant,
            owner_allowed_signers_path=owner_allowed,
            portable_bundle=copy.deepcopy(fx_a["portable_bundle"]),  # type: ignore[arg-type]
            portable_allowed_signers_path=fx_a["ci_allowed"],  # type: ignore[arg-type]
            fence_standing_grant=wider_grant,
            fence_usage_ledger_path=fence_ledger_path,
            fence_sandbox_rule_digests=rule_digests,
            spend_ledger=spend_ledger,
            now_epoch=now,
        )
        assert (ok_wide, reason_wide) == (False, "fence_standing_grant_cap_exceeds_signed_grant")

    # 2. Exhausting the canonical grok:1.0.99 fence cap blocks EVEN a repackaged binary (9*64).
    lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        kind="grok_option_a_live_qualification",
        version_key="grok:1.0.99",
        requested_count=2,
        reserve_usage=True,
        standing_grant=base_fence_grant,
        usage_ledger_path=fence_ledger_path,
        current_sandbox_rule_digests=rule_digests,
        now=datetime.fromtimestamp(now, tz=timezone.utc),
    )
    ok_b, reason_b = gjs.require_live_grok_qualification_ready(
        host_id="dev0",
        release_version="1.0.99",
        binary_sha256=str(fx_b["binary_sha256"]),
        launch=str(fx_b["launch_digest"]),
        egress_allowlist_digest="e" * 64,
        standing_grant_doc=signed_grant,
        owner_allowed_signers_path=owner_allowed,
        portable_bundle=copy.deepcopy(fx_b["portable_bundle"]),  # type: ignore[arg-type]
        portable_allowed_signers_path=fx_b["ci_allowed"],  # type: ignore[arg-type]
        fence_standing_grant=base_fence_grant,
        fence_usage_ledger_path=fence_ledger_path,
        fence_sandbox_rule_digests=rule_digests,
        spend_ledger=spend_ledger,
        now_epoch=now,
    )
    assert ok_b is False
    assert reason_b == "live_qualification_version_cap_exhausted"
