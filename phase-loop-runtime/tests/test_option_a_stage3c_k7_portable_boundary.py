"""Option A Stage 3C K7 portable boundary recording and policy-bound jail grants."""

from __future__ import annotations

import copy
import json
import subprocess
import time
from pathlib import Path

import pytest

from phase_loop_runtime import grok_jail_surface as gjs
from phase_loop_runtime import grok_tool_surface as gts
from phase_loop_runtime import president_adapter as pa
from phase_loop_runtime import seat_qualification_receipt as sqr
from phase_loop_runtime.seat_jail import host_arch

from test_option_a_stage3c_cutover import _build_signed_option_a_fixture, _write_auth_store


def _setup_private_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    _write_auth_store(home, expires_at=int(time.time()) + 7200)
    root = tmp_path / "private"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    monkeypatch.setattr(pa, "private_record_root", lambda: root)
    monkeypatch.delenv("GROK_INSTALLED_HEAD", raising=False)
    return root


def _write_policy_confirmation(binary_sha256: str, launch: str) -> None:
    doc = {
        "schema": gjs.CONFIRMATION_SCHEMA,
        "image_sha256": binary_sha256,
        "launch_digest": {host_arch(): launch},
        "policy_context_digest": gjs.policy_context_digest(),
        "policy_version": gjs.POLICY_VERSION,
        "offline_preflight_digest": "f" * 64,
        "outcome": dict(gjs._CONFIRMATION_OUTCOME),
    }
    gjs.check_confirmation(doc, binary_sha256)
    gjs.write_private(gjs.confirmation_name(binary_sha256), doc)


def test_record_option_a_boundary_writes_policy_bound_record_without_gh_or_installed_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    fixture = _build_signed_option_a_fixture(
        tmp_path / "keys",
        binary_sha256=binary_sha256,
        launch_digest=launch,
    )
    _write_policy_confirmation(binary_sha256, launch)
    assert gjs.eligibility(binary_sha256, through=4) == "boundary"

    real_run = subprocess.run

    def _no_gh(argv, *args, **kwargs):
        assert argv and argv[0] != "gh", f"unexpected gh invocation: {argv}"
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _no_gh)
    document = gjs.record_option_a_boundary(
        binary_sha256,
        portable_bundle=fixture["portable_bundle"],
        expected_release_version="1.0.99",
        portable_allowed_signers_path=fixture["ci_allowed"],
        runner=_no_gh,
    )
    assert document == {
        "schema": gjs.BOUNDARY_SCHEMA,
        "arch": host_arch(),
        "launch_digest": launch,
        "policy_context_digest": gjs.policy_context_digest(),
        "policy_version": gjs.POLICY_VERSION,
        "ba_j5": "passed",
        "skipped": 0,
    }
    saved_path = root / gjs.boundary_name(launch)
    assert saved_path.exists()
    assert saved_path.stat().st_mode & 0o777 == 0o600
    assert gjs.eligibility(binary_sha256, through=4) is None
    assert gjs.boundary_is_policy_bound(binary_sha256, launch) is True


def test_record_option_a_boundary_refuses_missing_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    fixture = _build_signed_option_a_fixture(
        tmp_path / "keys",
        binary_sha256=binary_sha256,
        launch_digest=launch,
    )
    with pytest.raises(gjs.JailRefused, match="owner_confirmation_required"):
        gjs.record_option_a_boundary(
            binary_sha256,
            portable_bundle=fixture["portable_bundle"],
            portable_allowed_signers_path=fixture["ci_allowed"],
        )
    assert not (root / gjs.boundary_name(launch)).exists()


def test_record_option_a_boundary_refuses_protection_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    fixture = _build_signed_option_a_fixture(
        tmp_path / "keys",
        binary_sha256=binary_sha256,
        launch_digest=launch,
    )
    _write_policy_confirmation(binary_sha256, launch)
    monkeypatch.setattr(gjs, "protection_drift", lambda _digest=None: "seccomp_drifted")
    with pytest.raises(gjs.JailRefused, match="jail_ineligible"):
        gjs.record_option_a_boundary(
            binary_sha256,
            portable_bundle=fixture["portable_bundle"],
            portable_allowed_signers_path=fixture["ci_allowed"],
        )
    assert not (root / gjs.boundary_name(launch)).exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "bad_sig",
        "wrong_launch",
        "wrong_policy_context",
        "wrong_inner_arch",
        "bool_skipped",
        "missing_ba_j5",
    ],
)
def test_record_option_a_boundary_fails_closed_on_invalid_portable_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    root = _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    fixture = _build_signed_option_a_fixture(
        tmp_path / "keys",
        binary_sha256=binary_sha256,
        launch_digest=launch,
    )
    _write_policy_confirmation(binary_sha256, launch)
    bundle = copy.deepcopy(fixture["portable_bundle"])
    ci_key = tmp_path / "keys" / "ci_ed25519"
    if mutation == "bad_sig":
        bundle["release_version"] = "9.9.9"
    else:
        unsigned = {k: v for k, v in bundle.items() if k != "signature"}
        if mutation == "wrong_launch":
            unsigned["launch_digest"] = "0" * 64
        elif mutation == "wrong_policy_context":
            unsigned["policy_context_digest"] = "0" * 64
        elif mutation == "wrong_inner_arch":
            unsigned["boundary_proof"]["arch"] = "arm64" if host_arch() != "arm64" else "x86_64"
            unsigned["boundary_proof_digest"] = sqr.jcs_sha256(unsigned["boundary_proof"])
        elif mutation == "bool_skipped":
            unsigned["boundary_proof"]["skipped"] = False
            unsigned["boundary_proof_digest"] = sqr.jcs_sha256(unsigned["boundary_proof"])
        elif mutation == "missing_ba_j5":
            unsigned["boundary_proof"]["checks"] = ["BA-J1"]
            unsigned["boundary_proof_digest"] = sqr.jcs_sha256(unsigned["boundary_proof"])
        bundle = sqr.sign_jcs_payload(
            unsigned,
            key_path=ci_key,
            principal="ci-bot@consiliency",
            namespace=sqr.PORTABLE_SIGNATURE_NAMESPACE,
        )

    with pytest.raises(gjs.JailRefused, match="portable_boundary_unverified"):
        gjs.record_option_a_boundary(
            binary_sha256,
            portable_bundle=bundle,
            portable_allowed_signers_path=fixture["ci_allowed"],
        )
    assert not (root / gjs.boundary_name(launch)).exists()


def test_new_jail_grant_accepts_policy_bound_boundary_without_hosted_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    fixture = _build_signed_option_a_fixture(
        tmp_path / "keys",
        binary_sha256=binary_sha256,
        launch_digest=launch,
    )
    _write_policy_confirmation(binary_sha256, launch)
    gjs.record_option_a_boundary(
        binary_sha256,
        portable_bundle=fixture["portable_bundle"],
        portable_allowed_signers_path=fixture["ci_allowed"],
    )

    grant = gts.new_grant(
        "option-a-policy-grant",
        binary_sha256=binary_sha256,
        planned=gts.JAIL_LABELS,
        retries=1,
        hosted_check=None,
    )
    expected_tag = f"policy:{gjs.policy_context_digest()}"
    assert grant.jailed is True
    assert grant.hosted_check == expected_tag
    assert gts._parse_grant(grant.document(), grant.id) == grant

    # Explicit mismatched --hosted-check must still fail closed.
    with pytest.raises(gts.MeasurementRefused) as exc:
        gts.new_grant(
            "option-a-mismatch-grant",
            binary_sha256=binary_sha256,
            planned=gts.JAIL_LABELS,
            retries=0,
            hosted_check="123456",
        )
    assert exc.value.code == "hosted_check_mismatch"


def test_new_jail_grant_still_requires_hosted_check_for_legacy_or_missing_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    _write_policy_confirmation(binary_sha256, launch)

    # No boundary record -> hosted_check_required.
    with pytest.raises(gts.MeasurementRefused) as missing:
        gts.new_grant(
            "missing-boundary",
            binary_sha256=binary_sha256,
            planned=gts.JAIL_LABELS,
            retries=0,
            hosted_check=None,
        )
    assert missing.value.code == "hosted_check_required"

    # Legacy boundary record (with hosted_run) -> hosted_check still required.
    legacy = {
        "schema": gjs.BOUNDARY_SCHEMA,
        "hosted_run": "42",
        "head": "a" * 40,
        "launch_digest": launch,
        "jail_context_digest": gjs.jail_context_digest(binary_sha256),
        "ba_j5": "passed",
        "skipped": 0,
    }
    gjs.check_boundary(legacy, launch, binary_sha256)
    gjs.write_private(gjs.boundary_name(launch), legacy)
    assert gjs.boundary_is_policy_bound(binary_sha256, launch) is False
    with pytest.raises(gts.MeasurementRefused) as legacy_err:
        gts.new_grant(
            "legacy-boundary",
            binary_sha256=binary_sha256,
            planned=gts.JAIL_LABELS,
            retries=0,
            hosted_check=None,
        )
    assert legacy_err.value.code == "hosted_check_required"


def test_new_jail_grant_accepts_active_option_a_receipt_context_without_private_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_private_root(tmp_path, monkeypatch)
    binary_sha256 = "1" * 64
    launch = gjs.production_launch_digest(host_arch())
    fixture = _build_signed_option_a_fixture(
        tmp_path / "keys",
        binary_sha256=binary_sha256,
        launch_digest=launch,
    )
    ctx = gjs.OptionAReceiptContext(
        release_version="1.0.99",
        upstream_artifact_sha256="3" * 64,
        launch_digest=launch,
        receipt=fixture["receipt"],
        revocation_doc=fixture["revocation_doc"],
        revocation_allowed_signers_path=fixture["rev_allowed"],
        revocation_watermark_path=tmp_path / "watermark.json",
        qualifier_allowed_signers_path=fixture["qual_allowed"],
        portable_allowed_signers_path=fixture["ci_allowed"],
        now_epoch=fixture["now_epoch"],
    )
    with gjs.option_a_receipt_context(ctx):
        assert gjs.boundary_is_policy_bound(binary_sha256, launch) is True
        grant = gts.new_grant(
            "option-a-ctx-grant",
            binary_sha256=binary_sha256,
            planned=gts.JAIL_LABELS,
            retries=0,
            hosted_check=None,
        )
    assert grant.hosted_check == f"policy:{gjs.policy_context_digest()}"
    assert json.loads(json.dumps(grant.document()))["hosted_check"] == grant.hosted_check
