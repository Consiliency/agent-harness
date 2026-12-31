"""Strict JSON parsing and serialization regressions for claude_bakeoff."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from phase_loop_runtime import claude_bakeoff as cb


@pytest.mark.parametrize(
    "payload",
    [
        '{"a": 1, "a": 2}',
        '{"v": NaN}',
        '{"v": Infinity}',
        '{"v": -Infinity}',
        '{"v": 1e500}',
        "[" * 129 + "0" + "]" * 129,
        b"\xff\xfe",
    ],
)
def test_claude_bakeoff_loads_strict_json_rejects_invalid(payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        cb._loads_strict_json(payload)


def test_canonical_bytes_rejects_non_finite() -> None:
    with pytest.raises(ValueError):
        cb.canonical_bytes({"v": math.nan})
    with pytest.raises(ValueError):
        cb.canonical_bytes({"v": float("inf")})


def test_load_records_rejects_strict_json_violations(tmp_path: Path) -> None:
    records_dir = tmp_path / "records"
    records_dir.mkdir()
    (records_dir / "w0-b1-r1.json").write_bytes(b'{"run_id": "w0-b1-r1", "run_id": "w0-b1-r1"}')
    (records_dir / "w0-b1-r2.json").write_bytes(b'{"run_id": "w0-b1-r2", "v": NaN}')
    (records_dir / "w0-b1-r3.json").write_bytes(b"\xff\xfe")
    (records_dir / "w0-b1-r4.json").write_bytes(b"[" * 129 + b"0" + b"]" * 129)

    records, problems = cb.load_records(records_dir)
    assert records == []
    assert len(problems) == 4
    assert all("not JSON" in p for p in problems)


def test_cli_version_beside_rejects_strict_json_violations(tmp_path: Path) -> None:
    image = tmp_path / "claude"
    image.write_text("", encoding="utf-8")
    pkg = tmp_path / "package.json"

    owned = '{"name": "@anthropic-ai/claude-code", "bin": {"claude": "claude"}, '
    pkg.write_text(owned + '"version": "1.0.0", "version": "2.0.0"}', encoding="utf-8")
    assert cb.cli_version_beside(image) == "unknown"

    pkg.write_text(owned + '"version": "1.0.0", "x": NaN}', encoding="utf-8")
    assert cb.cli_version_beside(image) == "unknown"

    pkg.write_text('["not-a-dict"]', encoding="utf-8")
    assert cb.cli_version_beside(image) == "unknown"

    pkg.write_text(owned + '"version": "2.1.3"}', encoding="utf-8")
    assert cb.cli_version_beside(image) == "2.1.3"


def test_meter_ledger_rejects_corrupt_strict_json(tmp_path: Path) -> None:
    meter = tmp_path / "meter.json"
    meter.write_bytes(b'[{"a": 1, "a": 2}]')
    meter.chmod(0o600)
    ledger = cb.MeterLedger(tmp_path)
    assert ledger.problem is not None
    assert "archive it first" in ledger.problem


def test_ingest_recorder_output_rejects_strict_json_violations() -> None:
    token = b"supersecret-token-value-123456"
    for bad in (
        b'{"kind": "summary", "kind": "summary", "accepted": 1, "recorded": 1}\n',
        b'{"kind": "summary", "accepted": NaN, "recorded": 1}\n',
        b"\xff\xfe\n",
        b"[" * 129 + b"0" + b"]" * 129 + b"\n",
    ):
        with pytest.raises(ValueError, match="not JSON lines"):
            cb.ingest_recorder_output(bad, token=token)


def test_ingest_control_and_model_problem_reject_strict_json_violations() -> None:
    dup = (
        b'{"entrypoint": "sdk", "entrypoint": "cli", "api_key_source": "none", '
        b'"model": "claude-opus-5-5", "canonical_output": "admitted", '
        b'"verdict": "AGREE", "cli_version": "2.0.0"}'
    )
    assert cb.control_model_problem(dup, "claude-opus-5-5") is None
    with pytest.raises(ValueError, match="not JSON"):
        cb.ingest_control(dup)

    nan_raw = (
        b'{"entrypoint": "sdk", "api_key_source": "none", "model": NaN, '
        b'"canonical_output": "admitted", "verdict": "AGREE", "cli_version": "2.0.0"}'
    )
    with pytest.raises(ValueError, match="not JSON"):
        cb.ingest_control(nan_raw)

    with pytest.raises(ValueError, match="not JSON"):
        cb.ingest_control(b"\xff\xfe")


def test_read_observations_rejects_strict_json_violations() -> None:
    for bad in (
        b'{"schema": "x", "schema": "y"}\n',
        b'{"schema": "x", "v": Infinity}\n',
        b"\xff\xfe\n",
        b"[" * 129 + b"0" + b"]" * 129 + b"\n",
    ):
        assert cb.read_observations(bad) == cb.Observed(damaged=True)


def test_identity_problems_rejects_strict_json_violations(tmp_path: Path) -> None:
    ident = tmp_path / cb.IDENTITY
    ident.write_bytes(b'{"a": 1, "a": 2}')
    ident.chmod(0o600)
    problems = cb.identity_problems(tmp_path, {}, tmp_path, session=2)
    assert any("cannot be read" in p for p in problems)


def test_main_control_brief_rejects_non_object_or_dup_plan(tmp_path: Path) -> None:
    plan_file = tmp_path / "plan.json"
    plan_file.write_text('{"w0_head": "a", "w0_head": "b"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        cb.main(["control-brief", "--plan", str(plan_file), "--block", "2"])

    plan_file.write_text('["not-a-dict"]', encoding="utf-8")
    with pytest.raises(ValueError, match="run plan must be a JSON object"):
        cb.main(["control-brief", "--plan", str(plan_file), "--block", "2"])
