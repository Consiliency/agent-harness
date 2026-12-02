"""Strict JSON regression tests for verification_evidence."""

from __future__ import annotations

from pathlib import Path

import pytest

from phase_loop_runtime import verification_evidence as ve


def test_validate_and_load_verification_artifact_reject_strict_json_violations(tmp_path: Path) -> None:
    artifact = tmp_path / "verification.json"
    log_path = tmp_path / "verification.log"
    log_path.write_bytes(b"")

    for bad_bytes in (
        b'{"schema_version": 2, "schema_version": 2}',
        b'{"schema_version": 2, "duration_s": NaN}',
        b'{"schema_version": 2, "duration_s": Infinity}',
        b'{"schema_version": 2, "duration_s": 1e500}',
        b'{"a":' * 200 + b"1" + b"}" * 200,
        b"\xff\xfe",
    ):
        artifact.write_bytes(bad_bytes)
        validation = ve.validate_verification_artifact(artifact)
        assert not validation.ok
        assert validation.code == "malformed_artifact"
        with pytest.raises(ValueError):
            ve.load_verification_artifact(artifact)


def test_verification_evidence_serializers_reject_non_finite_floats(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ve._canonical_artifact_digest({"duration_s": float("nan")})
    with pytest.raises(ValueError):
        ve.append_evidence_entry(tmp_path / "evidence.jsonl", {"score": float("inf")})
    with pytest.raises(ValueError):
        ve._write_artifact_atomic(tmp_path / "out.json", {"score": float("nan")})
