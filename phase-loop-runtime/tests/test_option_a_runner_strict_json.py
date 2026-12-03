from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import legible_evidence, runner


def _deep_object(depth: int = 140) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _non_strict_payloads() -> list[tuple[str, str]]:
    return [
        ("duplicate_key", '{"status": "completed", "status": "completed"}'),
        ("nan_constant", '{"score": NaN}'),
        ("infinity_constant", '{"score": Infinity}'),
        ("overflow_float", '{"score": 1e500}'),
        ("deep_nesting", _deep_object(140)),
    ]


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_runner_strict_json_rejects_invalid(case_name: str, payload: str) -> None:
    _ = case_name
    with pytest.raises(ValueError):
        runner._loads_strict_json(payload)
    with pytest.raises(ValueError):
        runner._loads_strict_json(payload.encode("utf-8"))


def test_runner_strict_json_rejects_invalid_utf8() -> None:
    with pytest.raises(ValueError):
        runner._loads_strict_json(b"\xff\xfe\xfd")


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_phase_recorded_completed_fails_closed_on_non_strict_manifest(
    tmp_path: Path, case_name: str, payload: str
) -> None:
    repo = tmp_path / case_name
    manifest = repo / "plans" / "manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(payload, encoding="utf-8")

    assert runner._phase_recorded_completed(repo, Path("specs/phase-plans-v10.md"), "ALPHA") is False


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_legible_gh_readers_reject_non_strict_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    with pytest.raises(legible_evidence.LegibleProcessBootstrapError):
        runner._legible_pr_view(tmp_path)
    with pytest.raises(legible_evidence.LegibleProcessBootstrapError):
        runner._legible_candidate_pr_snapshot(tmp_path, "a" * 40, require_merged=False)
    with pytest.raises(legible_evidence.LegibleProcessBootstrapError):
        runner._legible_candidate_remote(tmp_path, "a" * 40)


@pytest.mark.parametrize(
    ("case_name", "raw_bytes"),
    [
        ("duplicate_key", b'{"schema": "x", "schema": "y"}'),
        ("nan_constant", b'{"score": NaN}'),
        ("infinity_constant", b'{"score": Infinity}'),
        ("overflow_float", b'{"score": 1e500}'),
        ("deep_nesting", _deep_object(140).encode("utf-8")),
        ("invalid_utf8", b"\xff\xfe\xfd"),
    ],
)
def test_legible_transition_loaders_reject_non_strict_json(
    tmp_path: Path, case_name: str, raw_bytes: bytes
) -> None:
    run_id = f"run-{case_name}"
    run_dir = tmp_path / ".phase-loop" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    intent_path = run_dir / "legible-pr-transition-intent.json"
    intent_path.write_bytes(raw_bytes)
    transition_path = run_dir / "legible-pr-transition.json"
    transition_path.write_bytes(raw_bytes)

    with pytest.raises(legible_evidence.LegibleProcessBootstrapError):
        runner._load_legible_transition_intent(tmp_path, intent_path)
    with pytest.raises(legible_evidence.LegibleProcessBootstrapError):
        runner._load_legible_transition(tmp_path, run_id)


@pytest.mark.parametrize(
    ("case_name", "raw_bytes"),
    [
        ("duplicate_key", b'{"phase": "P1", "phase": "P1"}'),
        ("nan_constant", b'{"phase": "P1", "x": NaN}'),
        ("infinity_constant", b'{"phase": "P1", "x": Infinity}'),
        ("overflow_float", b'{"phase": "P1", "x": 1e500}'),
        ("deep_nesting", _deep_object(140).encode("utf-8")),
        ("invalid_utf8", b"\xff\xfe\xfd"),
    ],
)
def test_resolve_release_dispatch_operator_approval_fails_closed_on_non_strict_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, raw_bytes: bytes
) -> None:
    repo = tmp_path / case_name
    record_path = runner.operator_approval_record_path(repo)
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_bytes(raw_bytes)
    plan = repo / "plans" / "phase-plan-v10-P1.md"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text("# plan\n", encoding="utf-8")

    monkeypatch.setattr(runner, "is_release_dispatch_plan", lambda _p: True)
    monkeypatch.setattr(
        runner,
        "plan_metadata",
        lambda _p: {"phase_loop_requires_operator_approval": "true"},
    )
    meta, blocker = runner._resolve_release_dispatch_operator_approval(
        repo, Path("specs/phase-plans-v10.md"), plan, "P1"
    )
    assert meta is None
    assert blocker is not None
    assert blocker.metadata["record_status"] == "malformed"


def test_legible_transition_digest_rejects_non_finite_floats() -> None:
    with pytest.raises(ValueError):
        runner._legible_transition_digest({"score": float("nan")})
    with pytest.raises(ValueError):
        runner._legible_transition_digest({"score": float("inf")})
