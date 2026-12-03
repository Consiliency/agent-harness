from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import launch_supervisor, train_runner


def _deep_nested_object(depth: int = 140) -> str:
    return '{"a":' * depth + "1" + "}" * depth


def _non_strict_payloads() -> list[tuple[str, str]]:
    return [
        ("duplicate_key", '{"state": "OPEN", "state": "MERGED"}'),
        ("nan_constant", '{"number": NaN}'),
        ("infinity_constant", '{"number": Infinity}'),
        ("overflow_float", '{"number": 1e500}'),
        ("deep_nesting", _deep_nested_object(140)),
        ("non_object_list", '["not", "an", "object"]'),
        ("non_object_null", "null"),
    ]


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_launch_supervisor_strict_json_object_rejects_invalid(
    case_name: str, payload: str
) -> None:
    _ = case_name
    with pytest.raises(ValueError):
        launch_supervisor._loads_strict_json_object(payload)
    with pytest.raises(ValueError):
        launch_supervisor._loads_strict_json_object(payload.encode("utf-8"))


def test_launch_supervisor_strict_json_object_rejects_invalid_utf8_and_accepts_valid() -> None:
    with pytest.raises(ValueError):
        launch_supervisor._loads_strict_json_object(b"\xff\xfe\xfd")

    parsed = launch_supervisor._loads_strict_json_object(b'{"version": 1, "ok": true}')
    assert parsed == {"version": 1, "ok": True}


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_train_runner_strict_json_object_rejects_invalid(
    case_name: str, payload: str
) -> None:
    _ = case_name
    with pytest.raises(ValueError):
        train_runner._loads_strict_json_object(payload)


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_live_pr_queue_status_fails_closed_on_non_strict_pr_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(train_runner, "_gh_repo_binding", lambda ws: (["--repo", "org/repo"], None))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    assert train_runner._live_pr_queue_status(tmp_path, "feat/test") is None


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_live_pr_queue_status_fails_closed_on_non_strict_graphql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(train_runner, "_gh_repo_binding", lambda ws: (["--repo", "org/repo"], None))
    calls = {"count": 0}

    def fake_run(cmd, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout='{"number": 42, "state": "OPEN", "autoMergeRequest": null}',
                stderr="",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=payload, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    status = train_runner._live_pr_queue_status(tmp_path, "feat/test")
    assert status == {"state": "OPEN", "auto_merge": False, "in_queue": None}


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_dequeue_pr_fails_closed_on_non_strict_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(train_runner, "_gh_repo_binding", lambda ws: (["--repo", "org/repo"], None))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    assert train_runner._dequeue_pr(tmp_path, "feat/test") is False


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_live_pr_merged_sha_fails_closed_on_non_strict_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(train_runner, "_gh_repo_binding", lambda ws: (["--repo", "org/repo"], None))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    assert train_runner._live_pr_merged_sha(tmp_path, "feat/test") is None


@pytest.mark.parametrize(("case_name", "payload"), _non_strict_payloads())
def test_live_merge_pr_rejects_non_strict_pre_merge_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str, payload: str
) -> None:
    _ = case_name
    monkeypatch.setattr(train_runner, "_gh_repo_binding", lambda ws: (["--repo", "org/repo"], None))
    monkeypatch.setattr(train_runner, "_live_pr_merged_sha", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=payload, stderr=""
        ),
    )
    with pytest.raises(RuntimeError, match="could not parse PR state"):
        train_runner._live_merge_pr(tmp_path, "feat/test", base="main", head_sha="a" * 40)
