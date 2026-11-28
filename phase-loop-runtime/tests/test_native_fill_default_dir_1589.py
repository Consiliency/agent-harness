"""Regression tests for Consiliency/agent-harness#1589.

When ``--native-fill-dir`` is omitted on ``phase-loop advisor-board``, the default
directory must resolve outside the reviewed git repository so writing
``native-fill/president/`` or ``native-fill/<request_id>/`` never introduces
untracked files inside the repo after review authorization hashes the working tree.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from phase_loop_runtime import cli, panel_invoker, review_stage
from phase_loop_runtime.advisor_board import backing, composition
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
from phase_loop_runtime.panel_invoker import PanelResult


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "commit.gpgsign", "false"], check=True)
    plans = repo / "plans"
    plans.mkdir()
    artifact = plans / "plan.md"
    artifact.write_text("# Plan\n\nVerify default native-fill dir outside repo.\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "initial"], check=True)
    return artifact


def _stub_board_only(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(composition, "compose_review_board", lambda *a, **k: DEFAULT_BOARD)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))


def test_default_landing_tier_stream_dir_is_outside_repo_and_preserves_staged_tree_digest(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.chdir(repo)

    seen: dict[str, object] = {}

    def fake_prepare_auth(board, text, *, mode="review", canonical_repo_authority=None, **kwargs):
        stage_root = tmp_path / "stage-before"
        stage_root.mkdir()
        staged = review_stage.stage_review_tree(canonical_repo_authority, parent=stage_root)
        digest = review_stage.review_tree_manifest_sha256(staged)
        auth = SimpleNamespace(staged_tree_sha256=digest)
        seen["auth_digest"] = digest
        seen["canonical_repo_authority"] = canonical_repo_authority
        return auth

    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", fake_prepare_auth)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)

    def fake_invoke_board(board, text, **kwargs):
        stream_dir = Path(kwargs["stream_dir"])
        seen["stream_dir"] = stream_dir
        # Simulate writing president/preflight state into stream_dir during the run.
        stream_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (stream_dir / "president.pending.json").write_text('{"schema":"president.pending.v1"}\n', encoding="utf-8")
        # Re-stage the repo tree after stream_dir was populated: digest must still match!
        stage_after = tmp_path / "stage-after"
        stage_after.mkdir()
        restaged = review_stage.stage_review_tree(seen["canonical_repo_authority"], parent=stage_after)
        seen["after_digest"] = review_stage.review_tree_manifest_sha256(restaged)
        return PanelResult(legs=())

    monkeypatch.setattr(panel_invoker, "invoke_board", fake_invoke_board)

    rc = cli.main(["advisor-board", str(artifact), "--landing-tier", "plan", "--json"])
    assert rc in (0, 1)
    stream_dir = seen["stream_dir"]
    assert isinstance(stream_dir, Path)
    assert not stream_dir.resolve().is_relative_to(repo.resolve())
    assert stream_dir.resolve().is_relative_to((tmp_path / "xdg-state").resolve())
    assert stream_dir.parts[-2:] == ("native-fill", "president")
    assert seen["after_digest"] == seen["auth_digest"]
    assert not (repo / "plans" / "native-fill").exists()
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert status == ""
    assert "warning: --native-fill-dir" not in capsys.readouterr().err


def test_default_stream_dir_is_deterministic_for_defer_and_resume_and_isolated_per_artifact(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    artifact_a = _init_git_repo(repo)
    artifact_b = repo / "plans" / "other.md"
    artifact_b.write_text("# Other\n", encoding="utf-8")
    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)

    streams: list[Path] = []

    def fake_invoke_board(board, text, **kwargs):
        streams.append(Path(kwargs["stream_dir"]))
        return PanelResult(legs=())

    monkeypatch.setattr(panel_invoker, "invoke_board", fake_invoke_board)

    fill_path = tmp_path / "fill.json"
    fill_path.write_text(json.dumps({"rung": "fable", "brief_digest": "b", "findings_digest": "f", "text": "T"}), encoding="utf-8")

    cli.main(["advisor-board", str(artifact_a), "--landing-tier", "plan"])
    cli.main(["advisor-board", str(artifact_a), "--landing-tier", "plan", "--native-president", str(fill_path)])
    cli.main(["advisor-board", str(artifact_b), "--landing-tier", "plan"])

    assert len(streams) == 3
    assert streams[0] == streams[1]
    assert streams[0] != streams[2]
    assert all(not p.resolve().is_relative_to(repo.resolve()) for p in streams)


def test_default_emit_native_request_writes_outside_reviewed_repo(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)

    rc = cli.main(["advisor-board", str(artifact), "--emit-native-request", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    request_path = Path(payload["request_path"]).resolve()
    assert request_path.is_file()
    assert not request_path.is_relative_to(repo.resolve())
    assert request_path.is_relative_to((tmp_path / "xdg-state").resolve())
    assert not (repo / "plans" / "native-fill").exists()


def test_default_native_fill_root_falls_back_when_xdg_state_is_inside_repo(tmp_path, monkeypatch):
    import stat
    import tempfile

    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    monkeypatch.setenv("XDG_STATE_HOME", str(repo / ".state"))
    fallback_tmp = tmp_path / "private-tmp"
    fallback_tmp.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(fallback_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)

    root = cli._default_native_fill_root(artifact, repo)
    assert not root.resolve().is_relative_to(repo.resolve())
    assert root.resolve().is_relative_to(fallback_tmp.resolve())
    # Fallback base and scratch component must be strictly owner-only 0700.
    scratch_dir = root.parent.parent
    assert scratch_dir.name == "scratch"
    assert stat.S_IMODE(scratch_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(scratch_dir.parent.stat().st_mode) == 0o700


def test_temp_fallback_rejects_shared_writable_phase_loop_dir(tmp_path, monkeypatch):
    """Codex R2 P2 regression: a pre-existing 0777 phase-loop-<uid> directory under TMPDIR
    is rejected by strict private-directory validation instead of being used as a fallback."""
    import os
    import tempfile
    import pytest

    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    monkeypatch.setenv("XDG_STATE_HOME", str(repo / ".state"))
    fallback_tmp = tmp_path / "private-tmp"
    fallback_tmp.mkdir(mode=0o700)
    uid = os.getuid()
    shared_base = fallback_tmp / f"phase-loop-{uid}"
    shared_base.mkdir()
    shared_base.chmod(0o777)
    monkeypatch.setenv("TMPDIR", str(fallback_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    # Disable the /tmp second fallback so exhaustion raises cleanly.
    monkeypatch.setattr(os, "name", "non-posix")

    with pytest.raises(ValueError, match="no default --native-fill-dir outside the reviewed repository"):
        cli._default_native_fill_root(artifact, repo)
    assert not (shared_base / "scratch").exists()


def test_symlinked_tmpdir_fallback_does_not_suppress_real_posix_tmp_candidate(
    tmp_path, monkeypatch
):
    """Codex R3 P2 regression: when $TMPDIR/phase-loop-<uid> is a symlink pointing to
    /tmp/phase-loop-<uid>, deduplication must preserve the final component so the direct
    /tmp/phase-loop-<uid> candidate is still tried after the symlink is rejected."""
    import os
    import tempfile

    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    monkeypatch.setenv("XDG_STATE_HOME", str(repo / ".state"))
    uid = os.getuid()
    real_tmp_base = Path("/tmp") / f"phase-loop-{uid}"
    fake_tmpdir = tmp_path / "fake-tmpdir"
    fake_tmpdir.mkdir(mode=0o700)
    (fake_tmpdir / f"phase-loop-{uid}").symlink_to(real_tmp_base, target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(fake_tmpdir))
    monkeypatch.setattr(tempfile, "tempdir", None)

    root = cli._default_native_fill_root(artifact, repo)
    assert root.is_relative_to((real_tmp_base / "scratch").resolve())
    assert not root.is_relative_to(fake_tmpdir.resolve())


def test_explicit_native_fill_dir_inside_repo_is_honored_with_stderr_warning(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)

    seen: dict[str, object] = {}

    def fake_invoke_board(board, text, **kwargs):
        seen["stream_dir"] = Path(kwargs["stream_dir"])
        return PanelResult(legs=())

    monkeypatch.setattr(panel_invoker, "invoke_board", fake_invoke_board)

    explicit = repo / "plans"
    cli.main([
        "advisor-board", str(artifact), "--landing-tier", "plan",
        "--native-fill-dir", str(explicit), "--json",
    ])
    captured = capsys.readouterr()
    assert seen["stream_dir"] == explicit.resolve() / "native-fill" / "president"
    assert "warning: --native-fill-dir" in captured.err
    assert "staged tree digest" in captured.err
    # JSON stdout remains clean and parseable despite the stderr warning.
    parsed = json.loads(captured.out)
    assert "usable" in parsed


def test_native_fill_dir_help_mentions_outside_repo_default_and_warning():
    import argparse

    parser = cli.build_parser()
    subparsers_action = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    board_parser = subparsers_action.choices["advisor-board"]
    help_text = board_parser.format_help()
    assert "--native-fill-dir" in help_text
    assert "outside the reviewed repository" in help_text
    assert "temporary directory" in help_text
    assert "staged tree digest" in help_text
    assert "default: next to the artifact" not in help_text


def test_umask_002_president_stream_dir_accepts_diagnostics_and_private_writes(
    tmp_path, monkeypatch
):
    """P1 regression: under umask 002, preflight/modes publication and atomic president
    persistence must all succeed on a fresh default president stream directory."""
    import os
    import stat
    from phase_loop_runtime import seat_preflight

    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)

    written: dict[str, Path] = {}

    def fake_invoke_board(board, text, **kwargs):
        stream_dir = Path(kwargs["stream_dir"])
        seat_preflight.write_modes_record(stream_dir, ())
        seat_preflight.write_preflight_record(stream_dir, ())
        panel_invoker._write_json_atomically(
            stream_dir / "president.pending.json",
            {"schema": "president.pending.v1"},
        )
        written["stream_dir"] = stream_dir
        return PanelResult(legs=())

    monkeypatch.setattr(panel_invoker, "invoke_board", fake_invoke_board)

    old_umask = os.umask(0o002)
    try:
        rc = cli.main(["advisor-board", str(artifact), "--landing-tier", "plan"])
        assert rc in (0, 1)
        stream_dir = written["stream_dir"]
        assert stat.S_IMODE(stream_dir.stat().st_mode) == 0o700
        assert (stream_dir / "president.pending.json").is_file()

        # Direct callers of write_modes_record / write_preflight_record on a brand-new dir
        # under umask 002 also produce a 0700 directory compatible with _write_json_atomically.
        direct_dir = tmp_path / "direct-stream"
        seat_preflight.write_modes_record(direct_dir, ())
        seat_preflight.write_preflight_record(direct_dir, ())
        panel_invoker._write_json_atomically(
            direct_dir / "president.pending.json",
            {"schema": "president.pending.v1"},
        )
        assert stat.S_IMODE(direct_dir.stat().st_mode) == 0o700
    finally:
        os.umask(old_umask)


def test_default_native_fill_root_raises_and_cli_fails_when_no_safe_candidate_exists(
    tmp_path, monkeypatch, capsys
):
    """P2 regression: if every default candidate sits inside the reviewed authority (or
    fails scratch_root_allowed), _default_native_fill_root refuses instead of bypassing checks."""
    import pytest

    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    with pytest.raises(ValueError, match="no default --native-fill-dir outside the reviewed repository"):
        cli._default_native_fill_root(artifact, Path("/"))

    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)
    monkeypatch.setattr(
        cli, "_default_native_fill_root",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("no default --native-fill-dir outside the reviewed repository")),
    )
    called: list[object] = []
    monkeypatch.setattr(panel_invoker, "invoke_board", lambda *a, **k: called.append(a))

    rc = cli.main(["advisor-board", str(artifact), "--landing-tier", "plan"])
    assert rc == 2
    assert called == []
    assert "native-fill stream directory unavailable" in capsys.readouterr().err


def test_symlinked_native_fill_child_cannot_redirect_president_stream_into_repo(
    tmp_path, monkeypatch, capsys
):
    """P2 regression: a symlink at <default_root>/native-fill pointing into the reviewed
    repository is refused before any diagnostic or president file is written."""
    repo = tmp_path / "repo"
    artifact = _init_git_repo(repo)
    _stub_board_only(monkeypatch, tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backing, "prepare_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(backing, "prepare_review_composition_authorization", lambda: None)
    monkeypatch.setattr(backing, "clear_review_composition_authorization", lambda: None)

    default_root = cli._default_native_fill_root(artifact, repo)
    default_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (default_root / "native-fill").symlink_to(repo / "plans", target_is_directory=True)

    called: list[object] = []
    monkeypatch.setattr(panel_invoker, "invoke_board", lambda *a, **k: called.append(a))

    rc = cli.main(["advisor-board", str(artifact), "--landing-tier", "plan"])
    assert rc == 2
    assert called == []
    assert not (repo / "plans" / "president").exists()
    assert "native-fill stream directory unavailable" in capsys.readouterr().err
