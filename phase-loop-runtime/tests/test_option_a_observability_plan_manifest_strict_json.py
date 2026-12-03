from __future__ import annotations

import json
from pathlib import Path

import pytest

from phase_loop_runtime import observability, plan_manifest
from phase_loop_runtime.models import WORK_UNIT_METRIC_SCHEMA_VERSION, WorkUnitMetric


def _deep_nested_object(depth: int = 140) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _deep_nested_dict(depth: int = 140) -> dict[str, object]:
    node: dict[str, object] = {"leaf": 1}
    for _ in range(depth):
        node = {"a": node}
    return node


def _invalid_strict_json_samples() -> list[tuple[str, str]]:
    return [
        ("duplicate_key", '{"schema_version": 1, "schema_version": 1, "plans": []}'),
        ("nan_constant", '{"schema_version": 1, "x": NaN, "plans": []}'),
        ("infinity_constant", '{"schema_version": 1, "x": Infinity, "plans": []}'),
        ("overflow_float", '{"schema_version": 1, "x": 1e500, "plans": []}'),
        ("deep_nesting", _deep_nested_object(140)),
    ]


@pytest.mark.parametrize(("case_name", "payload"), _invalid_strict_json_samples())
def test_observability_readers_reject_non_strict_json(
    tmp_path: Path, case_name: str, payload: str
) -> None:
    artifact = tmp_path / f"{case_name}.json"
    artifact.write_text(payload, encoding="utf-8")

    assert observability.read_launch_metadata(artifact) is None
    assert observability.read_run_heartbeat(artifact) is None
    assert observability.read_terminal_summary(artifact) is None
    assert observability.read_task_snapshot(artifact) is None


def test_observability_readers_reject_invalid_utf8_and_non_object(tmp_path: Path) -> None:
    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    assert observability.read_launch_metadata(bad_utf8) is None
    assert observability.read_run_heartbeat(bad_utf8) is None
    assert observability.read_terminal_summary(bad_utf8) is None
    assert observability.read_task_snapshot(bad_utf8) is None

    non_object = tmp_path / "list.json"
    non_object.write_text("[1, 2, 3]\n", encoding="utf-8")
    assert observability.read_launch_metadata(non_object) is None
    assert observability.read_run_heartbeat(non_object) is None
    assert observability.read_terminal_summary(non_object) is None
    assert observability.read_task_snapshot(non_object) is None


def test_read_work_unit_metrics_skips_non_strict_lines_and_handles_bad_utf8(tmp_path: Path) -> None:
    metrics_path = observability.phase_loop_metrics_path(tmp_path)
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    valid_line = json.dumps({"metric_id": "m-1", "executor": "codex"})
    lines = [
        valid_line,
        '{"metric_id": "m-dup", "metric_id": "m-dup2"}',
        '{"metric_id": "m-nan", "duration_seconds": NaN}',
        '{"metric_id": "m-inf", "duration_seconds": Infinity}',
        '{"metric_id": "m-big", "duration_seconds": 1e500}',
        _deep_nested_object(140),
        '["not", "an", "object"]',
        json.dumps({"metric_id": "m-2", "executor": "claude"}),
    ]
    metrics_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    records = observability.read_work_unit_metrics(tmp_path)
    assert [record["metric_id"] for record in records] == ["m-1", "m-2"]

    metrics_path.write_bytes(b"\xff\xfeinvalid-utf8\n")
    assert observability.read_work_unit_metrics(tmp_path) == []


def test_observability_writers_reject_non_finite_floats(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        observability.merge_launch_metadata(tmp_path / "launch.json", {"score": float("nan")})

    with pytest.raises(ValueError):
        observability.write_terminal_summary(tmp_path / "terminal.json", {"score": float("inf")})

    with pytest.raises(ValueError):
        observability.write_run_heartbeat(tmp_path / "heartbeat.json", {"elapsed": float("-inf")})

    metric = WorkUnitMetric(
        metric_id="wum-nan",
        schema_version=WORK_UNIT_METRIC_SCHEMA_VERSION,
        timestamp="2026-12-03T00:00:00Z",
        work_unit_id="wu-1",
        work_unit_kind="lane_execute",
        phase="P1",
        lane_id=None,
        wave_id=None,
        action="execute",
        executor="codex",
        provider="openai",
        model="gpt",
        effort=None,
        thinking_level=None,
        policy_source=None,
        policy_override_reason=None,
        profile_source=None,
        fallback_applied=False,
        fallback=None,
        fallback_reason=None,
        duration_seconds=float("nan"),
        returncode=0,
        terminal_status="completed",
        verification_status="passed",
        blocker_class=None,
        artifact_paths={},
    )
    with pytest.raises(ValueError):
        observability.append_work_unit_metric(tmp_path, metric)

    result = observability.run_notification_command("cat >/dev/null", {"ratio": float("nan")})
    assert result is not None
    assert result["status"] == "failed"


@pytest.mark.parametrize(("case_name", "payload"), _invalid_strict_json_samples())
def test_plan_manifest_readers_reject_non_strict_json(
    tmp_path: Path, case_name: str, payload: str
) -> None:
    repo = tmp_path / case_name
    manifest_path = repo / "plans" / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(payload, encoding="utf-8")

    with pytest.raises(ValueError):
        plan_manifest.read_manifest(repo)

    with pytest.raises(ValueError):
        plan_manifest.parseable_plan_entries(repo)

    validation = plan_manifest.validate_manifest(manifest_path)
    assert validation.structural_valid is False
    assert validation.valid is False
    assert any("manifest JSON is invalid:" in err for err in validation.structural_errors)

    assert plan_manifest.valid_phase_entries(manifest_path) is None


def test_plan_manifest_preserves_malformed_json_line_column_error(tmp_path: Path) -> None:
    manifest_path = tmp_path / "plans" / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text('{"schema_version": 1, "plans": [}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="manifest JSON is malformed at line 1 column"):
        plan_manifest.read_manifest(tmp_path)

    validation = plan_manifest.validate_manifest(manifest_path)
    assert validation.structural_valid is False
    assert any(
        "manifest JSON is malformed at line 1 column" in err
        for err in validation.structural_errors
    )


def test_plan_manifest_handles_invalid_utf8(tmp_path: Path) -> None:
    manifest_path = tmp_path / "plans" / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(b"\xff\xfe\xfd")

    validation = plan_manifest.validate_manifest(manifest_path)
    assert validation.structural_valid is False
    assert any("manifest JSON is invalid:" in err for err in validation.structural_errors)
    assert plan_manifest.valid_phase_entries(manifest_path) is None


def test_plan_manifest_writers_reject_non_finite_and_deep_nesting(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        plan_manifest._sorted_json({"x": float("nan")})

    with pytest.raises(ValueError):
        plan_manifest._sorted_json(_deep_nested_dict(140))

    with pytest.raises(ValueError):
        plan_manifest._write_manifest_document(
            tmp_path,
            {"schema_version": 1, "plans": [], "bad": float("inf")},
        )


@pytest.mark.parametrize(("case_name", "payload"), _invalid_strict_json_samples())
def test_plan_manifest_scope_from_snapshot_fails_closed_on_non_strict_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    monkeypatch.setattr(plan_manifest, "_history_boundary_complete", lambda repo: False)
    monkeypatch.setattr(
        plan_manifest,
        "_ancestor_manifest_sequences",
        lambda repo, working_manifest, *, head_oid, history_complete: ({}, {}, False),
    )
    snapshot = plan_manifest._ManifestSnapshot(
        data=payload.encode("utf-8"),
        source_error=False,
    )
    registered, findings = plan_manifest._manifest_entry_scope_from_snapshot(
        tmp_path,
        snapshot,
        head_oid="0" * 40,
    )
    assert registered == set()
    assert any(finding.kind == "history-incomplete" for finding in findings)


_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(
    not (_REPO_ROOT / "plans" / "manifest.json").is_file(),
    reason="repository plans/manifest.json absent in standalone clean-room",
)
def test_repo_manifest_parses_under_strict_json() -> None:
    manifest = plan_manifest.read_manifest(_REPO_ROOT)
    assert manifest.schema_version == plan_manifest.SCHEMA_VERSION
    rows = plan_manifest.parseable_plan_entries(_REPO_ROOT)
    assert len(rows.entries) >= 1


def test_valid_manifest_parses_under_strict_json(tmp_path: Path) -> None:
    manifest_dir = tmp_path / "plans"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": plan_manifest.SCHEMA_VERSION,
        "plans": [
            {
                "id": "detailed-sample-20261203",
                "type": "detailed",
                "slug": "sample",
                "file": "plans/detailed-sample-20261203.md",
                "status": "planned",
                "created_at": "2026-12-03T00:00:00Z",
                "updated_at": "2026-12-03T00:00:00Z",
                "title": "Sample clean-room manifest entry",
            }
        ],
    }
    (manifest_dir / "manifest.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    manifest = plan_manifest.read_manifest(tmp_path)
    assert manifest.schema_version == plan_manifest.SCHEMA_VERSION
    assert len(manifest.plans) == 1
    rows = plan_manifest.parseable_plan_entries(tmp_path)
    assert len(rows.entries) == 1
