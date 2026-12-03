"""Strict JSON parsing and serialization regressions for evidence_audit, fleet_map_artifact, lane_wave_executor, and maintenance."""
from __future__ import annotations

import math
from pathlib import Path
from unittest import mock

import pytest

from phase_loop_runtime import evidence_audit, fleet_map_artifact, lane_wave_executor, maintenance


@pytest.mark.parametrize(
    "mod",
    [evidence_audit, fleet_map_artifact, lane_wave_executor, maintenance],
)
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
def test_modules_loads_strict_json_rejects_invalid(mod: object, payload: str | bytes) -> None:
    with pytest.raises((ValueError, UnicodeDecodeError)):
        mod._loads_strict_json(payload)  # type: ignore[attr-defined]


def test_evidence_audit_detectors_and_serializers_strict_json(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    for content in (
        b'{"arr": [1, 1, 1, 1], "arr": [2, 2, 2, 2]}',
        b'{"arr": [NaN, NaN, NaN, NaN]}',
        b"\xff\xfe",
        b"[" * 129 + b"0" + b"]" * 129,
    ):
        bad.write_bytes(content)
        assert evidence_audit.detect_uniform_numeric(bad) == []
        assert evidence_audit.detect_missing_references(bad, tmp_path) == []
        assert evidence_audit.detect_loose_uniform(bad) == []

    bad_finding = evidence_audit.LooseUniformFinding(
        json_artifact="a.json",
        json_pointer="$",
        array_length=4,
        mean=math.nan,
        stdev=0.0,
        coefficient_of_variation=0.0,
    )
    with pytest.raises(ValueError):
        evidence_audit._finding_summary(bad_finding)


def test_fleet_map_artifact_write_artifact_rejects_strict_json_violations(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    out = tmp_path / "out.json"
    for content in (
        b'{"a": 1, "a": 2}',
        b'{"v": NaN}',
        b"\xff\xfe",
        b"[" * 129 + b"0" + b"]" * 129,
    ):
        manifest.write_bytes(content)
        with pytest.raises(fleet_map_artifact.ArtifactError):
            fleet_map_artifact.write_artifact(manifest, "a" * 40, "2026-01-01T00:00:00Z", out)
    assert not out.exists()


def test_lane_wave_executor_journal_strict_json(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        lane_wave_executor._write_journal(tmp_path / "journal.json", {"bad": math.nan})
    assert not (tmp_path / "journal.json").exists()

    attempts = tmp_path / ".phase-loop" / "lane-attempts"
    attempts.mkdir(parents=True)
    corrupt = attempts / "bad.json"
    corrupt.write_text('{"phase": "P1", "phase": "P2"}', encoding="utf-8")

    with mock.patch("phase_loop_runtime.state.load_work_unit_state", return_value={}):
        blocker = lane_wave_executor.lane_recovery_blocker(tmp_path, "P1")
    assert blocker == {"journal_paths": [str(corrupt)], "work_unit_ids": []}


def test_maintenance_read_active_loop_rejects_strict_json_violations(tmp_path: Path) -> None:
    loop_dir = tmp_path / ".phase-loop"
    loop_dir.mkdir(parents=True)
    active = loop_dir / "active-loop.json"

    for content in (
        b'{"mode": "run", "mode": "other", "pid": 1}',
        b'{"mode": "run", "pid": NaN}',
        b'["not-a-dict"]',
        b"\xff\xfe",
        b"[" * 129 + b"0" + b"]" * 129,
    ):
        active.write_bytes(content)
        assert maintenance._read_active_loop(tmp_path) == {"mode": "unknown"}
