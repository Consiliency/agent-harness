from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import legible_evidence as le


def _deep_nested_object(depth: int = 140) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _non_strict_payloads() -> list[tuple[str, str]]:
    return [
        ("duplicate_key", '{"headRefOid": "a", "headRefOid": "b"}'),
        ("nan_constant", '{"headRefOid": NaN}'),
        ("infinity_constant", '{"headRefOid": Infinity}'),
        ("overflow_float", '{"headRefOid": 1e500}'),
        ("deep_nesting", _deep_nested_object(140)),
        ("non_object_list", '["not", "an", "object"]'),
        ("non_object_null", "null"),
    ]


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_legible_strict_json_object_rejects_invalid(case_name: str, payload: str) -> None:
    _ = case_name
    with pytest.raises(ValueError):
        le._loads_strict_json_object(payload)
    with pytest.raises(ValueError):
        le._loads_strict_json_object(payload.encode("utf-8"))


def test_legible_strict_json_rejects_invalid_utf8() -> None:
    with pytest.raises(ValueError):
        le._loads_strict_json(b"\xff\xfe\xfd")


@pytest.mark.parametrize(
    ("case_name", "payload"),
    [
        *_non_strict_payloads(),
        ("empty_head_oid", '{"headRefOid": ""}'),
        ("int_head_oid", '{"headRefOid": 123}'),
    ],
)
def test_resolve_pr_head_rejects_non_strict_or_invalid_response(
    monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    with pytest.raises(le.LegiblePrEvidenceError):
        le._resolve_pr_head("Consiliency/agent-harness", 347)


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_reviewtruth_issue_snapshot_fails_closed_on_non_strict_json(
    monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    assert le._reviewtruth_issue_snapshot(
        {"issue": 396, "repository": "Consiliency/agent-harness"},
        None,
    ) == (None, None)


@pytest.mark.parametrize(
    ("case_name", "raw_bytes"),
    [
        ("duplicate_key", b'{"schema": "x", "schema": "y"}'),
        ("nan_constant", b'{"schema": NaN}'),
        ("infinity_constant", b'{"schema": Infinity}'),
        ("overflow_float", b'{"schema": 1e500}'),
        ("deep_nesting", _deep_nested_object(140).encode("utf-8")),
        ("invalid_utf8", b"\xff\xfe\xfd"),
    ],
)
def test_validate_operational_evidence_rejects_non_strict_json(
    tmp_path: Path, case_name: str, raw_bytes: bytes
) -> None:
    run_dir = tmp_path / ".phase-loop" / "runs" / f"run-{case_name}"
    run_dir.mkdir(parents=True, exist_ok=True)
    evidence_path = run_dir / le._OPERATIONAL_EVIDENCE_FILE_NAME
    evidence_path.write_bytes(raw_bytes)

    result = le.validate_operational_evidence(
        repo=tmp_path,
        path=evidence_path,
        stage="candidate",
        expected_head="a" * 40,
    )
    assert result.ok is False
    assert result.code == "operational_evidence_malformed"


def test_operational_evidence_digest_and_assemble_reject_non_finite_floats(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        le._operational_evidence_digest({"score": float("nan")})

    run_dir = tmp_path / ".phase-loop" / "runs" / "run-nan"
    run_dir.mkdir(parents=True, exist_ok=True)
    sections = {key: {"bad": float("inf")} for key in le._OPERATIONAL_EVIDENCE_SECTIONS}
    with pytest.raises(ValueError):
        le._assemble_operational_evidence(
            repo=tmp_path,
            run_dir=run_dir,
            stage="candidate",
            expected_head="a" * 40,
            sections=sections,
        )
    assert list(run_dir.iterdir()) == []
