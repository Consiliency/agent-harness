"""Tests for Option A §5.2 scheduled revocation refresh workflow and monotonic publisher.

Zero live vendor requests or network calls are performed.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from phase_loop_runtime import seat_qualification_receipt as sqr
from phase_loop_runtime import seat_revocation_publisher as srp

pytestmark = pytest.mark.skipif(
    shutil.which("ssh-keygen") is None,
    reason="ssh-keygen required for real Ed25519 SSH signature tests",
)

HEX_A = "a" * 64
HEX_B = "b" * 64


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


def test_revocation_publisher_monotonic_advance_preservation_and_roundtrip(tmp_path: Path) -> None:
    priv, allowed = _keygen(tmp_path, "rev", srp.DEFAULT_REVOCATION_PRINCIPAL)
    now = 1_800_000_000

    # 1. Initial publish starts at floor_sequence=5 with bounded 6h TTL and self-verifies.
    doc1 = srp.build_and_sign_revocation_list(
        key_path=priv,
        allowed_signers_path=allowed,
        revoked_binary_sha256s=[HEX_A],
        revoked_qualifier_ids=["dev0-qual-old"],
        floor_sequence=5,
        now_epoch=now,
    )
    assert doc1["schema"] == sqr.REVOCATIONS_SCHEMA
    assert doc1["sequence"] == 5
    assert doc1["issued_at"] == now
    assert doc1["expires_at"] == now + sqr.MAX_REVOCATION_TTL_S
    assert doc1["revoked_binary_sha256s"] == [HEX_A]
    assert doc1["revoked_qualifier_ids"] == ["dev0-qual-old"]

    # 2. Routine refresh 2h later advances sequence strictly and preserves prior revocations even if not re-passed.
    doc2 = srp.build_and_sign_revocation_list(
        key_path=priv,
        allowed_signers_path=allowed,
        revoked_binary_sha256s=[HEX_B],
        prior_revocation_doc=doc1,
        floor_sequence=1,
        now_epoch=now + srp.REVOCATION_REFRESH_INTERVAL_S,
    )
    assert doc2["sequence"] == 6
    assert doc2["revoked_binary_sha256s"] == [HEX_A, HEX_B]
    assert doc2["revoked_qualifier_ids"] == ["dev0-qual-old"]

    # 3. Recovery after an outage (expired prior doc) still advances cleanly while preserving entries.
    doc3 = srp.build_and_sign_revocation_list(
        key_path=priv,
        allowed_signers_path=allowed,
        prior_revocation_doc=doc2,
        floor_sequence=10,
        now_epoch=now + sqr.MAX_REVOCATION_TTL_S + 3600,
    )
    assert doc3["sequence"] == 10
    assert doc3["revoked_binary_sha256s"] == [HEX_A, HEX_B]
    assert doc3["revoked_qualifier_ids"] == ["dev0-qual-old"]

    # Consumer verifies doc1 -> doc2 -> doc3 sequentially against one persistent watermark.
    wm = tmp_path / "wm.json"
    c1 = sqr.verify_and_record_revocation_list(
        doc1, allowed_signers_path=allowed, watermark_path=wm, now_epoch=now + 60
    )
    c2 = sqr.verify_and_record_revocation_list(
        doc2,
        allowed_signers_path=allowed,
        watermark_path=wm,
        now_epoch=now + srp.REVOCATION_REFRESH_INTERVAL_S + 60,
    )
    c3 = sqr.verify_and_record_revocation_list(
        doc3,
        allowed_signers_path=allowed,
        watermark_path=wm,
        now_epoch=now + sqr.MAX_REVOCATION_TTL_S + 3660,
    )
    assert c1.valid and c2.valid and c3.valid
    assert c3.revoked_binary_sha256s == frozenset({HEX_A, HEX_B})


def test_revocation_publisher_fails_closed_on_tampered_prior_bad_ttl_and_dropped_entries(
    tmp_path: Path,
) -> None:
    priv, allowed = _keygen(tmp_path, "rev", srp.DEFAULT_REVOCATION_PRINCIPAL)
    now = 1_800_000_000
    doc1 = srp.build_and_sign_revocation_list(
        key_path=priv,
        allowed_signers_path=allowed,
        revoked_binary_sha256s=[HEX_A],
        now_epoch=now,
    )

    # Tampered prior doc fails closed (refuses to advance from unverified state).
    tampered = dict(doc1, sequence=99)
    with pytest.raises(srp.RevocationPublishError, match="prior_revocation_"):
        srp.build_and_sign_revocation_list(
            key_path=priv,
            allowed_signers_path=allowed,
            prior_revocation_doc=tampered,
            now_epoch=now + 60,
        )

    # TTL > 6h or <= 0 fails closed.
    for bad_ttl in (0, -10, sqr.MAX_REVOCATION_TTL_S + 1, True):
        with pytest.raises(srp.RevocationPublishError, match="revocation_ttl_invalid"):
            srp.build_and_sign_revocation_list(
                key_path=priv,
                allowed_signers_path=allowed,
                now_epoch=now,
                ttl_s=bad_ttl,  # type: ignore[arg-type]
            )

    # Dropping an active revocation without allow_unrevoke=True fails monotonic verification.
    doc_dropped = srp.build_and_sign_revocation_list(
        key_path=priv,
        allowed_signers_path=allowed,
        prior_revocation_doc=doc1,
        allow_unrevoke=True,
        now_epoch=now + 60,
    )
    assert doc_dropped["revoked_binary_sha256s"] == []
    with pytest.raises(srp.RevocationPublishError, match="revocation_active_binary_dropped"):
        srp.verify_revocation_monotonic_advance(doc1, doc_dropped, allow_unrevoke=False)

    # Malformed binary digest fails closed.
    with pytest.raises(srp.RevocationPublishError, match="revocation_binary_digest_invalid"):
        srp.normalize_revocation_entries(revoked_binary_sha256s=["not-a-sha256"])

    # Bare string inputs MUST fail closed before unpacking (never iterate by character).
    with pytest.raises(srp.RevocationPublishError, match="revocation_qualifier_list_invalid"):
        srp.build_and_sign_revocation_list(
            key_path=priv,
            allowed_signers_path=allowed,
            revoked_qualifier_ids="dev0-qual-old",  # type: ignore[arg-type]
            now_epoch=now + 60,
        )
    with pytest.raises(srp.RevocationPublishError, match="revocation_binary_list_invalid"):
        srp.build_and_sign_revocation_list(
            key_path=priv,
            allowed_signers_path=allowed,
            revoked_binary_sha256s=HEX_A,  # type: ignore[arg-type]
            now_epoch=now + 60,
        )

    # require_prior=True fails closed when prior_revocation_doc is absent (prevents silent reset after expiry).
    with pytest.raises(srp.RevocationPublishError, match="prior_revocation_missing"):
        srp.build_and_sign_revocation_list(
            key_path=priv,
            allowed_signers_path=allowed,
            prior_revocation_doc=None,
            require_prior=True,
            now_epoch=now + 60,
        )


def test_seat_revocation_refresh_workflow_schedule_and_disabled_gate() -> None:
    wf_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "seat-revocation-refresh.yml"
    if not wf_path.is_file():
        pytest.skip("workflow file absent in standalone Gate A test layout")
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert wf["name"] == "seat-revocation-refresh"
    on_block = wf.get("on", wf.get(True))
    assert on_block["schedule"] == [{"cron": "0 */2 * * *"}]
    assert on_block["workflow_dispatch"]["inputs"]["bootstrap_initial"]["default"] is False
    raw = wf_path.read_text(encoding="utf-8")
    assert "SEAT_REVOCATION_SIGNING_KEY" in raw
    assert "build_and_sign_revocation_list" in raw
    assert "require_prior=not is_explicit_bootstrap" in raw
    assert "isinstance(extra_bins, list)" in raw
    assert "trap 'rm -f" in raw


def test_revocation_monotonic_advance_and_builder_reject_malformed_lists_and_bool_now(
    tmp_path: Path,
) -> None:
    # Bare string or unhashable entry in revoked_binary_sha256s must raise RevocationPublishError.
    with pytest.raises(srp.RevocationPublishError):
        srp.verify_revocation_monotonic_advance(
            {"sequence": 1, "revoked_binary_sha256s": "a" * 64, "revoked_qualifier_ids": []},
            {"sequence": 2, "revoked_binary_sha256s": [], "revoked_qualifier_ids": []},
        )
    with pytest.raises(srp.RevocationPublishError):
        srp.verify_revocation_monotonic_advance(
            {"sequence": 1, "revoked_binary_sha256s": [{"nested": 1}], "revoked_qualifier_ids": []},
            {"sequence": 2, "revoked_binary_sha256s": [], "revoked_qualifier_ids": []},
        )

    # Boolean now_epoch rejected strictly.
    with pytest.raises(srp.RevocationPublishError, match="revocation_now_invalid"):
        srp.build_and_sign_revocation_list(
            key_path=tmp_path / "missing_key",
            allowed_signers_path=tmp_path / "missing_allowed",
            now_epoch=True,  # type: ignore[arg-type]
        )
