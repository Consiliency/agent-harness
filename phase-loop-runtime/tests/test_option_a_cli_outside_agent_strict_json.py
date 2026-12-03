from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import pytest

from phase_loop_runtime import cli
from phase_loop_runtime.conformance import outside_agent_conform_evidence as conform
from phase_loop_runtime.convergence.broker.live import LegacyCutoverConflict


def _deep_object(depth: int = 140) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _non_strict_payloads() -> list[tuple[str, str]]:
    return [
        ("duplicate_key", '{"schema": "x", "schema": "y"}'),
        ("nan_constant", '{"score": NaN}'),
        ("infinity_constant", '{"score": Infinity}'),
        ("overflow_float", '{"score": 1e500}'),
        ("deep_nesting", _deep_object(140)),
    ]


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_cli_load_rotation_attestation_rejects_non_strict_json(
    tmp_path: Path, case_name: str, payload: str
) -> None:
    authority_root = tmp_path / "authority"
    authority_root.mkdir()
    att_path = tmp_path / f"{case_name}.json"
    att_path.write_text(payload, encoding="utf-8")

    with pytest.raises(LegacyCutoverConflict):
        cli._load_rotation_attestation(str(att_path), authority_root=authority_root)


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_cli_outside_agent_advisory_and_validate_reject_non_strict_json(
    tmp_path: Path, case_name: str, payload: str, capsys: pytest.CaptureFixture[str]
) -> None:
    submission = tmp_path / f"{case_name}.json"
    submission.write_text(payload, encoding="utf-8")

    advisory_args = argparse.Namespace(submission_file=str(submission), output=None)
    advisory_code = cli._outside_agent_preflight_command(advisory_args)
    advisory_out = capsys.readouterr().out
    assert advisory_code == 2
    assert "malformed" in advisory_out.lower() or "blocked" in advisory_out.lower()

    validate_args = argparse.Namespace(
        submission_file=str(submission),
        output=str(tmp_path / f"{case_name}.out.json"),
        submitted_ref=[],
    )
    validate_code = cli._outside_agent_validate_command(validate_args)
    assert validate_code != 0
    validate_out = capsys.readouterr().out
    assert '"status": "blocked"' in validate_out or "malformed" in validate_out.lower()


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_conform_evidence_strict_json_rejects_invalid(
    tmp_path: Path, case_name: str, payload: str, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = payload.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    fact_path = tmp_path / f"{case_name}.json"
    fact_path.write_bytes(raw)

    with pytest.raises(ValueError):
        conform._read_json_fact({"path": str(fact_path), "sha256": digest})

    rc = conform.main(["chronology", "--records", str(fact_path)])
    assert rc == 1
    assert "CONFORM evidence rejected" in capsys.readouterr().err


def test_conform_evidence_canonical_digest_rejects_non_finite_floats() -> None:
    with pytest.raises(ValueError):
        conform._canonical_digest({"score": float("nan")})
    with pytest.raises(ValueError):
        conform._canonical_digest({"score": float("inf")})
