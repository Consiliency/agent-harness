"""Option A Stage 4A (G2): agy_integrity explicit context, receipt admission & no-hold executor/canary paths."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from phase_loop_runtime import agy_integrity, agy_qualification, gemini_heartbeat
from phase_loop_runtime.seat_qualification_receipt import ReceiptVerificationResult

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(os, "memfd_create"),
    reason="Linux sealed-memfd image-admission contract",
)


def _open_fds() -> list[str]:
    return sorted(os.listdir("/proc/self/fd"))


def _write_script(path: Path, body: bytes = b"#!/bin/sh\nprintf 'ok-agy\\n'\n") -> tuple[Path, str]:
    path.write_bytes(body)
    path.chmod(0o700)
    return path, hashlib.sha256(body).hexdigest()


def _valid_receipt(digest: str, *, vendor: str = "agy", version: str = "1.2.0") -> ReceiptVerificationResult:
    return ReceiptVerificationResult(
        valid=True,
        reason="ok",
        vendor=vendor,
        release_version=version,
        binary_sha256=digest,
        qualifier_id="qualifier@dev0",
        tools=("read_file",),
        surface_digest="a" * 64,
        revocation_sequence=1,
    )


@pytest.mark.parametrize("context", ["seat", "executor", "canary", "release_only", None])
def test_verified_receipt_admits_unlisted_agy_without_wheel_membership(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    context: str | None,
) -> None:
    monkeypatch.setattr(gemini_heartbeat, "QUALIFIED_IMAGES", {})
    monkeypatch.setattr(
        agy_qualification,
        "lookup",
        lambda *a, **k: pytest.fail("verified receipt must not consult local store"),
    )
    monkeypatch.setattr(
        agy_qualification,
        "admit_seat",
        lambda *a, **k: pytest.fail("verified receipt must not invoke admit_seat/hold"),
    )
    image_path, digest = _write_script(tmp_path / "agy")
    receipt = _valid_receipt(digest)
    evidence: dict[str, object] = {}

    before = _open_fds()
    admitted = agy_integrity.check(
        image_path,
        env={"HOME": str(tmp_path)} if context == "seat" else None,
        evidence=evidence,
        context=context,
        qualification_receipt=receipt,
    )
    try:
        assert admitted.sha256 == digest
        assert evidence["provider_admission_class"] == "receipt_qualified"
        assert evidence["provider_image_sha256"] == digest
        assert evidence["provider_admission_source"] == "subject"
        assert evidence["provider_qualifier_id"] == "qualifier@dev0"
        assert evidence["provider_release_version"] == "1.2.0"
        expected_ctx = context if context is not None else "release_only"
        assert evidence["provider_admission_context"] == expected_ctx
    finally:
        admitted.close()
    assert _open_fds() == before


@pytest.mark.parametrize(
    ("bad_receipt", "expected_reason"),
    [
        ("not-a-receipt", "receipt_invalid_type"),
        (
            ReceiptVerificationResult(valid=False, reason="binary_revoked", vendor="agy", binary_sha256="0" * 64),
            "binary_revoked",
        ),
        (_valid_receipt("0" * 64, vendor="grok"), "receipt_vendor_mismatch"),
        (_valid_receipt("f" * 64, vendor="agy"), "receipt_binary_sha256_mismatch"),
        (
            ReceiptVerificationResult(
                valid=True,
                reason="ok",
                vendor="agy",
                release_version="",
                binary_sha256="PLACEHOLDER",
                qualifier_id="qualifier@dev0",
                surface_digest="a" * 64,
                revocation_sequence=1,
            ),
            "receipt_metadata_invalid",
        ),
        (
            ReceiptVerificationResult(
                valid=True,
                reason="ok",
                vendor="agy",
                release_version="1.2.0",
                binary_sha256="PLACEHOLDER",
                qualifier_id="qualifier@dev0",
                surface_digest="a" * 64,
                revocation_sequence=None,
            ),
            "receipt_revocation_unverified",
        ),
        (
            ReceiptVerificationResult(
                valid=True,
                reason="ok",
                vendor="agy",
                release_version="1.2.0",
                binary_sha256="PLACEHOLDER",
                qualifier_id="qualifier@dev0",
                surface_digest="a" * 64,
                revocation_sequence=True,  # type: ignore[arg-type]
            ),
            "receipt_revocation_unverified",
        ),
        (
            ReceiptVerificationResult(
                valid=True,
                reason="ok",
                vendor="agy",
                release_version="1.2.0",
                binary_sha256="PLACEHOLDER",
                qualifier_id="qualifier@dev0",
                surface_digest="not-64-hex",
                revocation_sequence=1,
            ),
            "receipt_surface_digest_invalid",
        ),
    ],
)
def test_invalid_or_mismatched_receipt_fails_closed_even_if_in_wheel_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_receipt: object,
    expected_reason: str,
) -> None:
    image_path, digest = _write_script(tmp_path / "agy")
    # Even if the binary IS listed in QUALIFIED_IMAGES, an invalid/revoked/mismatched
    # receipt must fail closed rather than falling back to wheel membership.
    monkeypatch.setitem(gemini_heartbeat.QUALIFIED_IMAGES, digest, "synthetic-help")
    if isinstance(bad_receipt, ReceiptVerificationResult) and bad_receipt.binary_sha256 == "PLACEHOLDER":
        bad_receipt = ReceiptVerificationResult(
            valid=bad_receipt.valid,
            reason=bad_receipt.reason,
            vendor=bad_receipt.vendor,
            release_version=bad_receipt.release_version,
            binary_sha256=digest,
            qualifier_id=bad_receipt.qualifier_id,
            surface_digest=bad_receipt.surface_digest,
            revocation_sequence=bad_receipt.revocation_sequence,
        )

    before = _open_fds()
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified") as exc_info:
        agy_integrity.check(
            image_path,
            env={"HOME": str(tmp_path)},
            context="executor",
            qualification_receipt=bad_receipt,
        )
    assert exc_info.value.reason == expected_reason
    assert _open_fds() == before


def test_trusted_and_admitted_command_accept_verified_receipt_for_unlisted_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_heartbeat, "QUALIFIED_IMAGES", {})
    image_path, digest = _write_script(tmp_path / "agy")
    receipt = _valid_receipt(digest)

    resolved = agy_integrity.trusted_command([str(image_path), "--version"], {}, qualification_receipt=receipt)
    assert resolved == [str(image_path.resolve()), "--version"]

    before = _open_fds()
    with agy_integrity.admitted_command([str(image_path)], qualification_receipt=receipt) as (cmd, fds):
        image_path.write_bytes(b"#!/bin/sh\nprintf 'mutated\\n'\n")
        done = subprocess.run(cmd, pass_fds=fds, capture_output=True, check=True)
        assert done.stdout == b"ok-agy\n"
    assert _open_fds() == before


@pytest.mark.parametrize("context", ["executor", "canary"])
def test_executor_and_canary_reject_lkg_or_held_substitution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    context: str,
) -> None:
    monkeypatch.setattr(gemini_heartbeat, "QUALIFIED_IMAGES", {})
    image_path, _digest = _write_script(tmp_path / "agy")
    older_path, older_digest = _write_script(tmp_path / "agy-old", b"#!/bin/sh\nprintf 'old\\n'\n")
    closed = {"flag": False}

    class FakeOldImage:
        sha256 = older_digest
        path = older_path

        def close(self) -> None:
            closed["flag"] = True

    seen_allow_lkg: list[bool] = []

    def fake_lookup(env, data, path, *, store=None, allow_lkg=True, help_measure=None):
        seen_allow_lkg.append(allow_lkg)
        data.close()
        return gemini_heartbeat.Admission(FakeOldImage(), "h" * 64, "locally_qualified", older_path, source="lkg")

    monkeypatch.setattr(agy_qualification, "lookup", fake_lookup)

    before = _open_fds()
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        agy_integrity.check(image_path, {"HOME": str(tmp_path)}, context=context)
    assert seen_allow_lkg == [False]
    assert closed["flag"] is True
    assert _open_fds() == before


def test_admit_for_canary_admits_exact_subject_locally_qualified_without_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gemini_heartbeat, "QUALIFIED_IMAGES", {})
    image_path, digest = _write_script(tmp_path / "agy")

    def fake_lookup(env, data, path, *, store=None, allow_lkg=True, help_measure=None):
        assert allow_lkg is False
        assert data.sha256 == digest
        return gemini_heartbeat.Admission(data, "b" * 64, "locally_qualified", Path(path), source="subject")

    monkeypatch.setattr(agy_qualification, "lookup", fake_lookup)
    evidence: dict[str, object] = {}
    before = _open_fds()
    admitted = agy_integrity.admit_for_canary(image_path, {"HOME": str(tmp_path)}, evidence=evidence)
    try:
        assert admitted.sha256 == digest
        assert evidence["provider_admission_class"] == "locally_qualified"
        assert evidence["provider_admission_context"] == "canary"
    finally:
        admitted.close()
    assert _open_fds() == before


def test_unknown_admission_context_fails_closed(tmp_path: Path) -> None:
    image_path, _digest = _write_script(tmp_path / "agy")
    with pytest.raises(ValueError, match="unknown agy admission context"):
        agy_integrity.check(image_path, context="ambient")


def test_seat_context_without_env_or_receipt_fails_closed(tmp_path: Path) -> None:
    image_path, _digest = _write_script(tmp_path / "agy")
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        agy_integrity.check(image_path, env=None, context="seat")


def test_trusted_provider_runtime_admits_receipt_and_uses_account_home_for_canary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from phase_loop_runtime import agy_canary_evidence

    monkeypatch.setattr(gemini_heartbeat, "QUALIFIED_IMAGES", {})
    account = tmp_path / "account"
    (account / ".local" / "bin").mkdir(parents=True)
    image_path, digest = _write_script(account / ".local" / "bin" / "agy")
    monkeypatch.setattr(agy_canary_evidence, "_account_home", lambda: account)
    # Caller-controlled HOME must never override kernel account home.
    monkeypatch.setenv("HOME", str(tmp_path / "spoofed-home"))

    # 1. Receipt-qualified non-wheel image is admitted directly without lookup.
    receipt = _valid_receipt(digest)
    runtime = agy_canary_evidence._trusted_provider_runtime("gemini", qualification_receipt=receipt)
    assert runtime.source == image_path
    assert runtime.sha256 == digest

    # 2. Without a receipt, canary admission consults exact-subject lookup with
    #    allow_lkg=False and HOME bound to _account_home().
    seen_envs: list[dict[str, str]] = []

    def fake_lookup(env, data, path, *, store=None, allow_lkg=True, help_measure=None):
        seen_envs.append(dict(env))
        assert allow_lkg is False
        assert data.sha256 == digest
        return gemini_heartbeat.Admission(data, "c" * 64, "locally_qualified", Path(path), source="subject")

    monkeypatch.setattr(agy_qualification, "lookup", fake_lookup)
    runtime_local = agy_canary_evidence._trusted_provider_runtime("gemini")
    assert runtime_local.source == image_path
    assert runtime_local.sha256 == digest
    assert len(seen_envs) == 1
    assert seen_envs[0]["HOME"] == str(account)
    assert seen_envs[0]["PATH"].split(os.pathsep)[0] == str(image_path.parent)

    # 3. Any held/LKG substitution returned by lookup is refused fail-closed.
    other_path, _other_digest = _write_script(tmp_path / "older-agy", b"#!/bin/sh\necho old\n")

    def fake_lkg_lookup(env, data, path, *, store=None, allow_lkg=True, help_measure=None):
        data.close()
        older = gemini_heartbeat.VerifiedImage.from_bytes(other_path.read_bytes(), other_path)
        return gemini_heartbeat.Admission(older, "d" * 64, "locally_qualified", other_path, source="lkg")

    monkeypatch.setattr(agy_qualification, "lookup", fake_lkg_lookup)
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        agy_canary_evidence._trusted_provider_runtime("gemini")


def test_g2_symbol_entry_is_retired_from_4b_allowlist() -> None:
    import json

    allowlist_path = Path(__file__).resolve().parent / "data" / "per_build_vendor_gate_allowlist.json"
    doc = json.loads(allowlist_path.read_text(encoding="utf-8"))
    entry_ids = [row["id"] for row in doc["entries"]]
    assert "G2" not in entry_ids
    assert len(entry_ids) <= 8
