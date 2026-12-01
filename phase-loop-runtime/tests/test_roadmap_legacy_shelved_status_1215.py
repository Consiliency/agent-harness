"""Regressions for Consiliency/agent-harness#1215: legacy shelved & malformed roadmap status/monitor handling."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from phase_loop_runtime import cli, discovery, roadmap_lint, state as state_mod, state_ops
from phase_loop_runtime.models import StateSnapshot, utc_now

ACTIVE_BANNER = "> **Status (2026-10-08): ACTIVE — created this date, nothing executed yet.**"
SUPERSEDED_BANNER = "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v13.md` (2026-10-08)"
DELIVERED_BANNER = "> # DELIVERED — CLOSED (assessed 2026-10-08)"
ADVISORY_BANNER = "> # ADVISORY — not runner-selected (2026-10-08)"
EXACT_1215_SHELF_BANNER = "> **⛔ SHELVED 2026-07-13 — do not revive without an explicit human decision.**"


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=root, check=True)
    (root / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)
    return root


def _write_and_commit(repo: Path, rel: str, content: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", rel], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"add {rel}"], cwd=repo, check=True)
    return path


def _write_registry(repo: Path, selected: str, entries: list[tuple[str, str]]) -> Path:
    payload = {
        "schema": roadmap_lint.ROADMAP_STATUS_SCHEMA,
        "selected_roadmap": selected,
        "roadmaps": [{"path": path, "status": status} for path, status in sorted(entries)],
    }
    return _write_and_commit(
        repo,
        roadmap_lint.ROADMAP_STATUS_REGISTRY_REL,
        json.dumps(payload, indent=2) + "\n",
    )


@pytest.mark.parametrize("blank_line_2", [False, True])
@pytest.mark.parametrize("with_registry", [False, True])
def test_exact_1215_legacy_shelved_banner_never_active_and_returns_structured_status_and_monitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    blank_line_2: bool,
    with_registry: bool,
) -> None:
    repo = _init_repo(tmp_path / f"repo-{blank_line_2}-{with_registry}")
    rel = "specs/phase-plans-v12-ai-stack-green-recovery.md"
    sep = "\n\n" if blank_line_2 else "\n"
    roadmap = _write_and_commit(
        repo,
        rel,
        f"# Phase roadmap v12{sep}{EXACT_1215_SHELF_BANNER}\n\n## Phase 1 (P1)\n",
    )
    if with_registry:
        _write_registry(repo, rel, [(rel, "active")])

    # 1. Selector MUST refuse as LegacyShelvedRoadmapError (never silently select as active).
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as exc_info:
        discovery.select_roadmap(repo, roadmap)
    assert exc_info.value.roadmap_path == rel
    assert exc_info.value.shelved_date == "2026-07-13"
    assert exc_info.value.banner_line == EXACT_1215_SHELF_BANNER
    assert str(repo) not in str(exc_info.value)

    # 2. Seed existing runtime files + touch tracked file mtime so an ordinary `git status`
    #    with optional locks enabled would refresh `.git/index`.
    pl_dir = repo / ".phase-loop"
    pl_dir.mkdir(parents=True, exist_ok=True)
    state_file = pl_dir / "state.json"
    events_file = pl_dir / "events.jsonl"
    handoff_file = pl_dir / "tui-handoff.md"
    orig_state = json.dumps(
        StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phases={"P1": "complete"},
            current_phase=None,
            last_action="status",
            human_required=False,
        ).to_json(),
        indent=2,
        sort_keys=True,
    ) + "\n"
    state_file.write_text(orig_state, encoding="utf-8")
    events_file.write_text('{"schema_version":2,"phase":"P1","status":"complete"}\n', encoding="utf-8")
    handoff_file.write_text("# preserved handoff\n", encoding="utf-8")
    orig_events = events_file.read_bytes()
    orig_handoff = handoff_file.read_bytes()

    readme = repo / "README.md"
    st = readme.stat()
    os.utime(readme, (st.st_atime + 60, st.st_mtime + 60))
    index_path = repo / ".git" / "index"
    orig_index_mtime = index_path.stat().st_mtime_ns
    orig_index_bytes = index_path.read_bytes()

    from phase_loop_runtime import git_topology as git_topology_mod

    observed_no_optional_locks: list[bool] = []
    real_git = git_topology_mod._git

    def _spy_git(r: Path, *args: str, no_optional_locks: bool = False) -> str:
        observed_no_optional_locks.append(no_optional_locks)
        return real_git(r, *args, no_optional_locks=no_optional_locks)

    monkeypatch.setattr(git_topology_mod, "_git", _spy_git)

    # 3. `status --json` emits structured non-runnable JSON and writes nothing.
    rc = cli.main(["--repo", str(repo), "--roadmap", str(roadmap), "status", "--json"])
    assert rc == 2
    assert observed_no_optional_locks and all(observed_no_optional_locks)
    captured = capsys.readouterr()
    assert captured.err == ""
    data = json.loads(captured.out)
    assert data["runnable"] is False
    assert data["roadmap_status"] == "legacy_shelved"
    assert data["error_code"] == "legacy_shelved_roadmap"
    assert data["blocker_class"] == "admin_approval"
    assert data["migration_required"] is True
    assert data["roadmap_path"] == rel
    assert data["roadmap"] == rel
    assert data["banner_line"] == EXACT_1215_SHELF_BANNER
    assert data["shelved_date"] == "2026-07-13"
    assert data["phases"] == {}
    assert data["human_required"] is True
    assert str(repo) not in data["blocker_summary"]
    assert str(repo) not in data["required_migration"]
    assert "do not auto-revive" in data["required_migration"]

    # 4. `monitor --once --json` preserves inspect_state schema & monitor_status overlay, never calls reconcile.
    reconcile_spy = Mock(side_effect=AssertionError("reconcile must not run on rejected roadmap"))
    monkeypatch.setattr(state_ops, "reconcile", reconcile_spy)
    rc_mon = cli.main(["--repo", str(repo), "--roadmap", str(roadmap), "monitor", "--once", "--json"])
    assert rc_mon == 2
    reconcile_spy.assert_not_called()
    mon_out = capsys.readouterr()
    assert mon_out.err == ""
    mon = json.loads(mon_out.out)
    assert mon["runnable"] is False
    assert mon["roadmap_status"] == "legacy_shelved"
    assert mon["roadmap_path"] == rel
    ms = mon["monitor_status"]
    assert ms["event_kind"] == "blocked"
    assert ms["human_required"] is True
    assert ms["blocker_class"] == "admin_approval"
    assert ms["recommended_action"] == mon["required_migration"]
    assert "stop_requested" in ms
    assert "metrics_summary" in ms
    assert mon["state"]["monitor_status"] == ms
    assert mon["state"]["state_exists"] is True
    assert mon["state"]["event_count"] == 1
    assert mon["state"]["stored_roadmap"] == str(roadmap)
    assert "git_topology" in mon["state"]

    # 5. Text outputs for both status and monitor exit 2 cleanly.
    assert cli.main(["--repo", str(repo), "--roadmap", str(roadmap), "status"]) == 2
    txt_status = capsys.readouterr().out
    assert "legacy_shelved" in txt_status
    assert rel in txt_status
    assert cli.main(["--repo", str(repo), "--roadmap", str(roadmap), "monitor", "--once"]) == 2
    txt_mon = capsys.readouterr().out
    assert "Monitor event: blocked" in txt_mon
    assert "Blocker: admin_approval" in txt_mon

    # 6. Historical runtime files AND `.git/index` are completely untouched, and every
    #    git invocation on both status and monitor refusal paths disabled optional locks.
    assert observed_no_optional_locks and all(observed_no_optional_locks)
    assert state_file.read_text(encoding="utf-8") == orig_state
    assert events_file.read_bytes() == orig_events
    assert handoff_file.read_bytes() == orig_handoff
    assert index_path.stat().st_mtime_ns == orig_index_mtime
    assert index_path.read_bytes() == orig_index_bytes

    # Direct render_status(..., no_optional_locks=True) with git_topology=None also leaves .git/index untouched.
    from phase_loop_runtime import render as render_mod

    empty_topo_snap = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap="",
        phases={},
        current_phase=None,
        last_action="status",
        human_required=True,
        blocker_class="admin_approval",
        blocker_summary="test",
    )
    render_mod.render_status(empty_topo_snap, as_json=True, no_optional_locks=True)
    assert all(observed_no_optional_locks)
    assert index_path.stat().st_mtime_ns == orig_index_mtime
    assert index_path.read_bytes() == orig_index_bytes

    # 7. Execution commands (`run`/`dry-run`) still refuse cleanly without calling run_loop.
    run_spy = Mock(side_effect=AssertionError("run_loop must not be reached"))
    monkeypatch.setattr(cli, "run_loop", run_spy)
    assert cli.main(["--repo", str(repo), "--roadmap", str(roadmap), "dry-run"]) == 2
    err = capsys.readouterr().err
    assert "roadmap status refusal" in err
    assert "Traceback" not in err
    run_spy.assert_not_called()


def test_bare_registry_first_discovery_surfaces_legacy_shelved_diagnostic(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo")
    rel = "specs/phase-plans-v12.md"
    _write_and_commit(repo, rel, f"# Phase roadmap v12\n{EXACT_1215_SHELF_BANNER}\n\n## Phase 1 (P1)\n")
    _write_registry(repo, rel, [(rel, "active")])

    # Strict registry validation still raises MalformedBannerError carrying shelf metadata from pinned bytes.
    with pytest.raises(roadmap_lint.MalformedBannerError) as exc_info:
        roadmap_lint.validate_roadmap_status_coherence(repo, required=True)
    assert exc_info.value.legacy_shelved is True
    assert exc_info.value.roadmap_path == rel
    assert exc_info.value.shelved_date == "2026-07-13"

    # Bare `status --json` and `monitor --once --json` both surface `legacy_shelved`.
    assert cli.main(["--repo", str(repo), "status", "--json"]) == 2
    status_data = json.loads(capsys.readouterr().out)
    assert status_data["runnable"] is False
    assert status_data["roadmap_status"] == "legacy_shelved"
    assert status_data["roadmap_path"] == rel
    assert status_data["shelved_date"] == "2026-07-13"

    assert cli.main(["--repo", str(repo), "monitor", "--once", "--json"]) == 2
    mon_data = json.loads(capsys.readouterr().out)
    assert mon_data["runnable"] is False
    assert mon_data["roadmap_status"] == "legacy_shelved"
    assert mon_data["roadmap_path"] == rel


def test_cross_roadmap_active_plus_shelf_banner_detected_during_registry_validation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo")
    v9_rel = "specs/phase-plans-v9.md"
    v12_rel = "specs/phase-plans-v12.md"
    # Registry is structurally valid with v12 as sole registered active roadmap,
    # while tracked v9 carries BOTH a canonical line-3 ACTIVE banner and a legacy shelf banner.
    _write_and_commit(
        repo,
        v9_rel,
        f"# Phase roadmap v9\n\n{ACTIVE_BANNER}\n{EXACT_1215_SHELF_BANNER}\n\n## Phase 1 (P1)\n",
    )
    v12 = _write_and_commit(repo, v12_rel, f"# Phase roadmap v12\n\n{ACTIVE_BANNER}\n\n## Phase 1 (P1)\n")
    _write_registry(repo, v12_rel, [(v12_rel, "active"), (v9_rel, "superseded")])

    assert cli.main(["--repo", str(repo), "--roadmap", str(v12), "status", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["runnable"] is False
    assert data["roadmap_status"] == "legacy_shelved"
    assert data["roadmap_path"] == v9_rel
    assert data["requested_roadmap"] == v12_rel
    assert data["shelved_date"] == "2026-07-13"

    assert cli.main(["--repo", str(repo), "--roadmap", str(v12), "monitor", "--once", "--json"]) == 2
    mon = json.loads(capsys.readouterr().out)
    assert mon["roadmap_status"] == "legacy_shelved"
    assert mon["roadmap_path"] == v9_rel
    assert mon["requested_roadmap"] == v12_rel


@pytest.mark.parametrize(
    ("raw_state", "expected_error"),
    [
        ("{not valid json", "JSONDecodeError"),
        ("[]", "ValueError"),
        ("null", "ValueError"),
        (
            json.dumps(
                {
                    "timestamp": "2026-10-11T00:00:00Z",
                    "repo": "/tmp/example",
                    "roadmap": "specs/phase-plans-v12.md",
                    "phases": {},
                    "schema_version": None,
                }
            ),
            "ValueError",
        ),
    ],
)
def test_monitor_refusal_survives_malformed_or_wrong_shape_state_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    raw_state: str,
    expected_error: str,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    rel = "specs/phase-plans-v12.md"
    roadmap = _write_and_commit(
        repo,
        rel,
        f"# Phase roadmap v12\n{EXACT_1215_SHELF_BANNER}\n\n## Phase 1 (P1)\n",
    )
    _write_registry(repo, rel, [(rel, "active")])
    runtime_dir = repo / ".phase-loop"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    state_file = runtime_dir / "state.json"
    state_file.write_text(raw_state, encoding="utf-8")
    events_file = runtime_dir / "events.jsonl"
    events_file.write_text(
        '{"schema_version":2,"phase":"P1","status":"complete","timestamp":"2026-10-11T00:00:00Z"}\n'
        '{"schema_version":null,"phase":"P1","status":"complete","timestamp":"2026-10-11T00:01:00Z"}\n'
        '{"schema_version":1e999,"phase":"P1","status":"complete","timestamp":"2026-10-11T00:02:00Z"}\n',
        encoding="utf-8",
    )
    stop_file = runtime_dir / "stop"
    stop_file.write_text("operator-stop\n", encoding="utf-8")
    active_loop_file = runtime_dir / "active-loop.json"
    active_loop_file.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    metrics_file = runtime_dir / "metrics.jsonl"
    metrics_file.write_text(
        json.dumps({"metric_id": "m1", "terminal_status": "complete", "duration_seconds": 1.5}) + "\n",
        encoding="utf-8",
    )

    # Direct load_state raises ValueError (JSONDecodeError is a subclass of ValueError), never AttributeError.
    with pytest.raises(ValueError):
        state_mod.load_state(repo)
    if raw_state in {"{not valid json", "[]", "null"}:
        assert discovery.active_state_roadmap(repo) is None
    else:
        assert discovery.active_state_roadmap(repo) == roadmap.resolve()

    # Both explicit --roadmap AND bare invocations survive malformed/wrong-shape state files.
    for argv in (
        ["--repo", str(repo), "--roadmap", str(roadmap), "monitor", "--once", "--json"],
        ["--repo", str(repo), "monitor", "--once", "--json"],
    ):
        rc = cli.main(argv)
        assert rc == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["runnable"] is False
        assert payload["roadmap_status"] == "legacy_shelved"
        assert payload["roadmap_path"] == rel
        ms = payload["monitor_status"]
        assert ms["event_kind"] == "blocked"
        assert ms["human_required"] is True
        assert ms["stop_requested"] is True
        assert "phase_status" in ms
        assert "metrics_summary" in ms
        st = payload["state"]
        assert st["state_exists"] is True
        assert st["state_inspection_error"] == expected_error
        assert st["event_count"] == 3
        assert st["legacy_count"] == 2
        assert st["active_loop_exists"] is True
        assert st["stop_requested"] is True
        assert "metrics_summary" in st
        assert "latest_work_unit" in st
        assert st["latest_metric"]["metric_id"] == "m1"
        assert state_file.read_text(encoding="utf-8") == raw_state

    # Bare `status --json` also survives wrong-shape state files without crashing in active_state_roadmap.
    assert cli.main(["--repo", str(repo), "status", "--json"]) == 2
    bare_status = json.loads(capsys.readouterr().out)
    assert bare_status["runnable"] is False
    assert bare_status["roadmap_status"] == "legacy_shelved"
    assert bare_status["roadmap_path"] == rel
    assert state_file.read_text(encoding="utf-8") == raw_state

    # Stale active-loop.json (dead PID) is NOT unlinked by read-only monitor refusal.
    active_loop_file.write_text(json.dumps({"pid": 999_999_999}), encoding="utf-8")
    assert cli.main(["--repo", str(repo), "monitor", "--once", "--json"]) == 2
    stale_mon = json.loads(capsys.readouterr().out)
    assert stale_mon["state"]["active_loop_exists"] is False
    assert active_loop_file.exists()


def test_malformed_non_shelved_banner_and_registry_mismatch_return_structured_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo")
    bad_rel = "specs/phase-plans-v9.md"
    req_rel = "specs/phase-plans-v12.md"
    bad = _write_and_commit(
        repo,
        bad_rel,
        "# Phase roadmap v9\n\n> **Status (2026-07-13): BROKEN_UNKNOWN**\n\n## Phase 1 (P1)\n",
    )

    assert cli.main(["--repo", str(repo), "--roadmap", str(bad), "status", "--json"]) == 2
    bad_status = json.loads(capsys.readouterr().out)
    assert bad_status["runnable"] is False
    assert bad_status["roadmap_status"] == "malformed_banner"
    assert bad_status["blocker_class"] == "contract_bug"
    assert bad_status["migration_required"] is True
    assert bad_status["roadmap_path"] == bad_rel

    assert cli.main(["--repo", str(repo), "--roadmap", str(bad), "monitor", "--once", "--json"]) == 2
    bad_mon = json.loads(capsys.readouterr().out)
    assert bad_mon["roadmap_status"] == "malformed_banner"
    assert bad_mon["monitor_status"]["blocker_class"] == "contract_bug"

    # Registry failure naming a different roadmap than --roadmap preserves both paths distinctly.
    req = _write_and_commit(repo, req_rel, f"# Phase roadmap v12\n\n{ACTIVE_BANNER}\n\n## Phase 1 (P1)\n")
    _write_registry(repo, req_rel, [(bad_rel, "superseded"), (req_rel, "active")])
    assert cli.main(["--repo", str(repo), "--roadmap", str(req), "status", "--json"]) == 2
    cross = json.loads(capsys.readouterr().out)
    assert cross["roadmap_status"] == "malformed_banner"
    assert cross["roadmap_path"] == bad_rel
    assert cross["requested_roadmap"] == req_rel


def test_superseded_roadmap_state_error_is_redacted_in_status_and_monitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo")
    v10_rel = "specs/phase-plans-v10.md"
    v11_rel = "specs/phase-plans-v11.md"
    v10 = _write_and_commit(repo, v10_rel, f"# Phase roadmap v10\n\n{SUPERSEDED_BANNER}\n\n## Phase 1 (ALPHA)\n")
    _write_and_commit(repo, v11_rel, f"# Phase roadmap v11\n\n{ACTIVE_BANNER}\n\n## Phase 1 (BETA)\n")
    _write_registry(repo, v11_rel, [(v10_rel, "superseded"), (v11_rel, "active")])

    # Retired manifest for v10 + stale state pointing at v10 triggers SupersededRoadmapStateError.
    from phase_loop_runtime.plan_manifest import DotfilesPlanEntry, DotfilesPlanRef, append_entry

    plan_rel = "plans/phase-plan-v10-ALPHA.md"
    plan_path = repo / plan_rel
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(f"---\nphase: ALPHA\nroadmap: {v10_rel}\n---\n# Plan ALPHA\n", encoding="utf-8")
    append_entry(
        repo,
        DotfilesPlanEntry(
            slug="v10-ALPHA",
            file=plan_rel,
            type="phase",
            status="completed",
            created_at="2026-10-11T00:00:00Z",
            updated_at="2026-10-11T00:00:00Z",
            owner_skill="codex-plan-phase",
            roadmap_ref=DotfilesPlanRef(
                slug="phase-plans-v10",
                file=v10_rel,
                type="phase",
                status="completed",
            ),
            phase_alias="ALPHA",
        ),
    )
    state_mod.write_state(
        repo,
        StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(v10),
            phases={"ALPHA": "executing"},
            current_phase="ALPHA",
            last_action="execute",
            human_required=False,
        ),
    )

    with pytest.raises(discovery.SupersededRoadmapStateError):
        discovery.select_roadmap(repo)

    assert cli.main(["--repo", str(repo), "status", "--json"]) == 2
    status_data = json.loads(capsys.readouterr().out)
    assert status_data["runnable"] is False
    assert status_data["roadmap_status"] == "superseded_state"
    assert status_data["roadmap_path"] == v10_rel
    assert str(repo) not in status_data["blocker_summary"]
    assert str(repo) not in status_data["required_migration"]
    assert "phase-loop archive-state" in status_data["required_migration"]

    assert cli.main(["--repo", str(repo), "monitor", "--once", "--json"]) == 2
    mon_data = json.loads(capsys.readouterr().out)
    assert mon_data["roadmap_status"] == "superseded_state"
    assert str(repo) not in mon_data["monitor_status"]["blocker_summary"]
    assert str(repo) not in mon_data["monitor_status"]["recommended_action"]

    # Execution path still keeps its existing stderr refusal text.
    monkeypatch.setattr(cli, "run_loop", Mock(side_effect=AssertionError("run_loop must not run")))
    assert cli.main(["--repo", str(repo), "run"]) == 2
    assert "roadmap status refusal" in capsys.readouterr().err


def test_status_json_does_not_read_cwd_relative_roadmap_during_render_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "repo")
    rel = "specs/phase-plans-v12.md"
    roadmap = _write_and_commit(
        repo,
        rel,
        f"# Phase roadmap v12\n{EXACT_1215_SHELF_BANNER}\n\n## Phase 1 (P1)\n",
    )
    decoy_cwd = tmp_path / "decoy-cwd"
    decoy_file = decoy_cwd / rel
    decoy_file.parent.mkdir(parents=True, exist_ok=True)
    decoy_file.write_text("# Decoy\n", encoding="utf-8")

    from phase_loop_runtime import render as render_mod

    parse_spy = Mock(side_effect=AssertionError("render_status must not read CWD-relative roadmap"))
    monkeypatch.setattr(render_mod, "parse_execution_policy", parse_spy)
    monkeypatch.chdir(decoy_cwd)

    assert cli.main(["--repo", str(repo), "--roadmap", str(roadmap), "status", "--json"]) == 2
    parse_spy.assert_not_called()
    data = json.loads(capsys.readouterr().out)
    assert data["roadmap"] == rel
    assert data["roadmap_path"] == rel


def test_prose_shelved_negative_controls_and_canonical_non_active_classification(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Leading prose, hyphenated compounds (`Shelved-in-place`), fenced examples,
    # mid-sentence prose, and body SHELVED after `## ` or `##\t` must NOT trigger shelf refusal.
    repo = _init_repo(tmp_path / "prose-repo")
    rel = "specs/phase-plans-v1.md"
    roadmap = _write_and_commit(
        repo,
        rel,
        (
            f"# Phase roadmap v1\n\n"
            f"{ACTIVE_BANNER}\n"
            "> Shelved drafts are described in the archive.\n"
            "> Shelved-in-place drafts are listed below.\n"
            "> Note: an earlier draft was shelved in favor of v2.\n"
            "```markdown\n"
            f"{EXACT_1215_SHELF_BANNER}\n"
            "    ```\n"
            "> **SHELVED:** still inside the fenced block after a 4-space indented fence\n"
            "```\n"
            "~~~\n"
            "> **SHELVED:** example inside tilde fence\n"
            "~~~\n"
            "    > **SHELVED:** 4-space indented code example\n"
            "\t> **SHELVED:** tab-indented code example\n"
            "> ```markdown\n"
            "> **SHELVED:** example inside blockquoted fence\n"
            "> ```\n"
            ">\t```markdown\n"
            "> **SHELVED:** example inside tab-prefixed blockquoted fence\n"
            ">\t```\n"
            ">     **SHELVED:** indented code inside blockquote\n"
            ">  \t  **SHELVED:** mixed-indent code reaching 4 columns inside blockquote\n\n"
            "##\tHistory\n"
            f"{EXACT_1215_SHELF_BANNER}\n\n"
            "## Phase 1 (P1)\n"
        ),
    )
    assert roadmap_lint.detect_legacy_shelved_banner(roadmap.read_text(encoding="utf-8")) is None
    assert discovery.select_roadmap(repo, roadmap) == roadmap.resolve()

    # Date extraction stays scoped to the declaration itself, never later explanation prose.
    expl_date = roadmap_lint.detect_legacy_shelved_banner(
        "# Roadmap\n\n> **SHELVED:** paused after 2025-11-01 incident\n\n## Phase 1 (P1)\n"
    )
    assert expl_date is not None
    assert expl_date[1] is None

    delim_date = roadmap_lint.detect_legacy_shelved_banner(
        "# Roadmap\n\n> **SHELVED:** 2026-04-06 — paused\n\n## Phase 1 (P1)\n"
    )
    assert delim_date is not None
    assert delim_date[1] == "2026-04-06"

    bold_then_paren = roadmap_lint.detect_legacy_shelved_banner(
        "# Roadmap\n\n> **SHELVED** (2026-04-06): paused\n\n## Phase 1 (P1)\n"
    )
    assert bold_then_paren is not None
    assert bold_then_paren[1] == "2026-04-06"

    # Linear-time matching on adversarial repeated punctuation AND long whitespace after STATUS.
    assert roadmap_lint.detect_legacy_shelved_banner("# R\n\n> " + ("*" * 5000) + " not shelved\n") is None
    assert roadmap_lint.detect_legacy_shelved_banner("# R\n\n> STATUS" + (" " * 5000) + " ordinary prose\n") is None
    assert roadmap_lint.detect_legacy_shelved_banner("# R\n\n> STATUS:" + (" " * 5000) + " ordinary prose\n") is None

    # Canonical superseded/delivered/advisory stay canonical non-active (never misclassified as legacy_shelved).
    for expected_status, banner in (
        ("superseded", SUPERSEDED_BANNER),
        ("delivered", DELIVERED_BANNER),
        ("advisory", ADVISORY_BANNER),
    ):
        sub_repo = _init_repo(tmp_path / f"canonical-{expected_status}")
        sub_rel = "specs/phase-plans-v2.md"
        sub_rm = _write_and_commit(sub_repo, sub_rel, f"# Phase roadmap v2\n\n{banner}\n\n## Phase 1 (P1)\n")
        assert cli.main(["--repo", str(sub_repo), "--roadmap", str(sub_rm), "status", "--json"]) == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["runnable"] is False
        assert payload["roadmap_status"] == expected_status
        assert payload["error_code"] == "non_active_roadmap"
        assert payload["roadmap_path"] == sub_rel


def test_ambiguous_discovery_is_readonly_for_status_and_monitor(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "ambig-repo")
    _write_and_commit(repo, "specs/phase-plans-v1.md", f"# Phase roadmap v1\n\n{ACTIVE_BANNER}\n\n## Phase 1 (P1)\n")
    _write_and_commit(
        repo,
        "specs/phase-plans-v2.md",
        f"# Phase roadmap v2\n{EXACT_1215_SHELF_BANNER}\n\n## Phase 1 (P1)\n",
    )
    # Pre-existing runtime state (unrelated / non-existent roadmap path so discovery falls through to glob).
    state_file = repo / ".phase-loop" / "state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    orig_state = json.dumps({"schema_version": 2, "repo": str(repo), "roadmap": "", "phases": {}})
    state_file.write_text(orig_state, encoding="utf-8")

    readme = repo / "README.md"
    st = readme.stat()
    os.utime(readme, (st.st_atime + 60, st.st_mtime + 60))
    index_path = repo / ".git" / "index"
    orig_index_mtime = index_path.stat().st_mtime_ns
    orig_index_bytes = index_path.read_bytes()

    assert cli.main(["--repo", str(repo), "status", "--json"]) == 2
    status_data = json.loads(capsys.readouterr().out)
    assert status_data["runnable"] is False
    assert status_data["roadmap_status"] == "ambiguous"
    assert status_data["blocker_class"] == "ambiguous_roadmap_selection"
    assert status_data["human_required"] is True
    assert status_data["required_human_inputs"] == ["explicit roadmap path or valid roadmap handoff"]
    assert status_data["candidates"] == ["specs/phase-plans-v1.md", "specs/phase-plans-v2.md"]
    assert str(repo) not in json.dumps(status_data["candidates"])

    assert cli.main(["--repo", str(repo), "status"]) == 2
    assert "ambiguous" in capsys.readouterr().out

    assert cli.main(["--repo", str(repo), "monitor", "--once", "--json"]) == 2
    mon_data = json.loads(capsys.readouterr().out)
    assert mon_data["runnable"] is False
    assert mon_data["roadmap_status"] == "ambiguous"
    assert mon_data["monitor_status"]["blocker_class"] == "ambiguous_roadmap_selection"
    assert mon_data["candidates"] == ["specs/phase-plans-v1.md", "specs/phase-plans-v2.md"]

    assert state_file.read_text(encoding="utf-8") == orig_state
    assert index_path.stat().st_mtime_ns == orig_index_mtime
    assert index_path.read_bytes() == orig_index_bytes


def test_refusal_diagnostics_redact_host_paths_embedded_in_banner_text(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _init_repo(tmp_path / "redact-repo")
    secret_posix = "/home/secret-operator/private/specs/phase-plans-v12.md"
    secret_angle = "</home/secret-operator/private/angle.md>"
    secret_win = r"C:\Users\secret\workspace\v12.md"
    secret_win_slash = "C:/Users/secret/workspace/v12-slash.md"
    secret_quoted_spaces = r'"C:\Users\Jane Doe\private.md"'
    secret_quoted_unc = r'"\\internal-server\shared folder\private.md"'
    secret_unquoted_unc = r"\\internal-server\share\secret.md"
    public_url = f"https://github.com/Consiliency/agent-harness/blob/main{repo}/issues/1215"
    upper_url = "HTTPS://example.org/docs/roadmap"

    # 1. Legacy shelved banner with repo path, external POSIX/angle/Windows/quoted-space/UNC paths, and mixed-case URLs.
    shelved_rel = "specs/phase-plans-v9.md"
    shelved_banner = (
        f"> **SHELVED (2026-07-13).** Moved to {repo}/specs/phase-plans-v12.md, "
        f"{secret_posix}, {secret_angle}, {secret_win}, {secret_win_slash}, {secret_quoted_spaces}, "
        f"{secret_quoted_unc}, and {secret_unquoted_unc} (see {public_url} and {upper_url})."
    )
    shelved_rm = _write_and_commit(repo, shelved_rel, f"# Roadmap v9\n{shelved_banner}\n\n## Phase 1 (P1)\n")

    assert cli.main(["--repo", str(repo), "--roadmap", str(shelved_rm), "status", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    for field in (data["banner_line"], data["blocker_summary"]):
        assert public_url in field
        assert upper_url in field
        field_without_url = field.replace(public_url, "")
        assert str(repo) not in field_without_url
        assert "/home/secret-operator" not in field
        assert r"C:\Users\secret" not in field
        assert "C:/Users/secret" not in field
        assert "Jane Doe" not in field
        assert "internal-server" not in field
        assert "shared folder" not in field
        assert "private.md" not in field
        assert "secret.md" not in field
        assert '"<redacted-path>"' in field
        assert "specs/phase-plans-v12.md" in field
        assert "<<redacted-path>>" in field

    # Also verify monitor --once --json redacts the same banner paths.
    assert cli.main(["--repo", str(repo), "--roadmap", str(shelved_rm), "monitor", "--once", "--json"]) == 2
    mon_data = json.loads(capsys.readouterr().out)
    for field in (
        mon_data["banner_line"],
        mon_data["monitor_status"]["banner_line"],
        mon_data["monitor_status"]["blocker_summary"],
    ):
        assert public_url in field
        assert upper_url in field
        field_without_url = field.replace(public_url, "")
        assert str(repo) not in field_without_url
        assert "/home/secret-operator" not in field
        assert r"C:\Users\secret" not in field
        assert "C:/Users/secret" not in field
        assert "Jane Doe" not in field
        assert "internal-server" not in field
        assert "shared folder" not in field
        assert "private.md" not in field
        assert "secret.md" not in field
        assert '"<redacted-path>"' in field
        assert "specs/phase-plans-v12.md" in field
        assert "<<redacted-path>>" in field

    # 2. Canonical non-active and superseded-state diagnostics also redact embedded host paths in banner_line.
    non_active_exc = roadmap_lint.NonActiveSelectionError(
        "specs/phase-plans-v10.md: non-active",
        roadmap_path="specs/phase-plans-v10.md",
        banner_status="superseded",
        banner_line=f"> # SUPERSEDED — moved to {secret_posix} and {repo}/specs/phase-plans-v11.md",
    )
    non_active_diag = cli._roadmap_status_refusal_diagnostic(repo, None, non_active_exc)
    for field in (str(non_active_diag["banner_line"]), str(non_active_diag["blocker_summary"])):
        assert "/home/secret-operator" not in field
        assert str(repo) not in field
        assert "<redacted-path>" in field
        assert "specs/phase-plans-v11.md" in field

    sup_state_exc = discovery.SupersededRoadmapStateError(
        repo / "specs/phase-plans-v10.md",
        repo=repo,
        state_path=repo / ".phase-loop/state.json",
        banner_status="superseded",
        banner_line=f"> # SUPERSEDED — archived at {secret_posix}",
    )
    sup_state_diag = cli._roadmap_status_refusal_diagnostic(repo, None, sup_state_exc)
    for field in (str(sup_state_diag["banner_line"]), str(sup_state_diag["blocker_summary"])):
        assert "/home/secret-operator" not in field
        assert "<redacted-path>" in field


def test_underscore_emphasis_legacy_shelved_banners_detected(tmp_path: Path) -> None:
    for banner in (
        "> __SHELVED 2026-07-13 — do not revive.__",
        "> _SHELVED (2026-07-13): legacy archive_",
        "> __STATUS:__ __SHELVED 2026-07-13 — archived__",
    ):
        text = f"# Legacy Roadmap\n\n{banner}\n\n## Phase 1 (P1)\n"
        decl = roadmap_lint.detect_legacy_shelved_banner(text)
        assert decl is not None, f"expected legacy shelved detection for {banner!r}"
        _banner_line, shelved_date = decl
        assert shelved_date == "2026-07-13"

    repo = _init_repo(tmp_path / "underscore-repo")
    rel = "specs/phase-plans-v7.md"
    _write_and_commit(
        repo,
        rel,
        "# Legacy Roadmap v7\n\n> __SHELVED 2026-07-13 — do not revive.__\n\n## Phase 1 (P1)\n",
    )
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as exc_info:
        discovery.select_roadmap(repo)
    assert exc_info.value.roadmap_path == rel
    assert exc_info.value.shelved_date == "2026-07-13"


def test_nested_blockquote_fences_do_not_misclassify_active_roadmap(tmp_path: Path) -> None:
    nested_fenced_text = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Example of a shelved banner inside a nested blockquote fence:\n"
        "> > ```markdown\n"
        "> > **SHELVED:** example\n"
        "> > > ```\n"
        "> > **SHELVED 2026-07-13 — still inside depth-2 fence**\n"
        "> > ```\n\n"
        "> > > ~~~\n"
        "> > > **SHELVED (2026-07-13):** triple-nested tilde fence\n"
        "> > > ~~~\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(nested_fenced_text, "specs/phase-plans-v12.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(nested_fenced_text) is None

    # Active roadmap with nested blockquote fenced example remains selectable by discovery.
    repo = _init_repo(tmp_path / "nested-fence-repo")
    rel = "specs/phase-plans-v12.md"
    roadmap = _write_and_commit(repo, rel, nested_fenced_text)
    assert discovery.select_roadmap(repo) == roadmap.resolve()

    # Exiting a depth-2 blockquote fence back to depth 1 closes the fence so a real
    # depth-1 shelving declaration below it is still detected.
    unclosed_then_shelved = (
        "# Legacy Roadmap\n\n"
        "> > ```markdown\n"
        "> > **SHELVED:** fenced example\n"
        "> **SHELVED (2026-07-13):** actual legacy banner after depth-2 quote ends\n\n"
        "## Phase 1 (P1)\n"
    )
    decl = roadmap_lint.detect_legacy_shelved_banner(unclosed_then_shelved)
    assert decl is not None
    assert decl[1] == "2026-07-13"


def test_list_contained_fences_do_not_misclassify_active_roadmap(tmp_path: Path) -> None:
    list_fenced_text = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> - ~~~markdown\n"
        ">   **SHELVED:** example inside blockquoted unordered list\n"
        ">\n"
        ">   **SHELVED 2026-07-13 — still inside list fence after blank line**\n"
        ">   ~~~\n\n"
        "> 1. ```markdown\n"
        ">    **SHELVED (2026-07-13):** example inside ordered list\n"
        ">    ```\n\n"
        "- ~~~markdown\n"
        "  > **SHELVED 2026-07-13 — top-level list fence**\n"
        "  ~~~\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(list_fenced_text, "specs/phase-plans-v12.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(list_fenced_text) is None

    repo = _init_repo(tmp_path / "list-fence-repo")
    rel = "specs/phase-plans-v12.md"
    roadmap = _write_and_commit(repo, rel, list_fenced_text)
    assert discovery.select_roadmap(repo) == roadmap.resolve()

    # Dedenting out of the list item closes an unclosed list fence so a real
    # shelving declaration below it is still detected.
    unclosed_list_then_shelved = (
        "# Legacy Roadmap\n\n"
        "> - ~~~markdown\n"
        ">   **SHELVED:** example inside list\n"
        "> **SHELVED (2026-07-13):** actual legacy banner after list dedent\n\n"
        "## Phase 1 (P1)\n"
    )
    decl = roadmap_lint.detect_legacy_shelved_banner(unclosed_list_then_shelved)
    assert decl is not None
    assert decl[1] == "2026-07-13"

    # Fence opened on a list continuation line (`> - Example:` then `>   ~~~markdown`,
    # including across a blank line) preserves the enclosing list frame so dedenting
    # out of the list item closes the fence and detects a real shelving banner below it.
    continuation_unclosed_then_shelved = (
        "# Legacy Roadmap\n\n"
        "> - Example:\n"
        ">   ~~~markdown\n"
        ">   **SHELVED:** fenced example on continuation line\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_cont = roadmap_lint.detect_legacy_shelved_banner(continuation_unclosed_then_shelved)
    assert decl_cont is not None
    assert decl_cont[1] == "2026-07-13"

    # Blank line between list item and continuation fence still preserves list container.
    continuation_after_blank = (
        "# Legacy Roadmap\n\n"
        "> - Example:\n"
        ">\n"
        ">   ~~~markdown\n"
        ">   **SHELVED:** fenced example after blank line\n"
        "> **SHELVED (2026-07-13): real banner after list ends**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_blank = roadmap_lint.detect_legacy_shelved_banner(continuation_after_blank)
    assert decl_blank is not None
    assert decl_blank[1] == "2026-07-13"

    # Closed continuation fence inside active roadmap still keeps roadmap selectable.
    continuation_closed_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> - Example:\n"
        ">   ~~~markdown\n"
        ">   **SHELVED 2026-07-13 — example only**\n"
        ">   ~~~\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(continuation_closed_active) is None

    # List-contained indented code blocks (inline 5+ spaces after marker, indented block
    # after blank line past list content column, and tab-indented) must not misclassify active roadmaps.
    list_indented_code_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> -     **SHELVED:** example only\n"
        "> - Example:\n"
        ">\n"
        ">       **SHELVED 2026-07-13 — continuation indented code**\n"
        ">   \t**SHELVED (2026-07-13):** tab-indented continuation code\n"
        "> - \t\t**SHELVED (2026-07-13):** double-tab inline list code\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(list_indented_code_active, "specs/phase-plans-v13.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(list_indented_code_active) is None
    indented_repo = _init_repo(tmp_path / "list-indented-repo")
    indented_rm = _write_and_commit(indented_repo, "specs/phase-plans-v13.md", list_indented_code_active)
    assert discovery.select_roadmap(indented_repo) == indented_rm.resolve()

    # Ordered-list shelving declarations (`> 1. **SHELVED ...**`, `> 2) **SHELVED ...**`)
    # must be detected identically to unordered-list banners.
    for ordered_banner in (
        "> 1. **SHELVED 2026-07-13 — do not revive.**",
        "> 2) **SHELVED (2026-07-13): legacy ordered banner**",
    ):
        ordered_text = f"# Legacy Roadmap\n\n{ordered_banner}\n\n## Phase 1 (P1)\n"
        decl_ord = roadmap_lint.detect_legacy_shelved_banner(ordered_text)
        assert decl_ord is not None, f"expected detection for {ordered_banner!r}"
        assert decl_ord[1] == "2026-07-13"

    ordered_repo = _init_repo(tmp_path / "ordered-list-shelved-repo")
    ordered_rel = "specs/phase-plans-v14.md"
    _write_and_commit(
        ordered_repo,
        ordered_rel,
        "# Legacy Roadmap\n\n> 1. **SHELVED 2026-07-13 — do not revive.**\n\n## Phase 1 (P1)\n",
    )
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as exc_info:
        discovery.select_roadmap(ordered_repo)
    assert exc_info.value.roadmap_path == ordered_rel
    assert exc_info.value.shelved_date == "2026-07-13"

    # Nested-list continuation (4 spaces total from two list levels, 0 relative to
    # surviving list containers) is a real shelving declaration, while 8 spaces
    # (4 past the nested list containers) remains an indented code example.
    nested_list_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> - Lifecycle:\n"
        ">   - Decision:\n"
        ">     **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_nested = roadmap_lint.detect_legacy_shelved_banner(nested_list_shelved)
    assert decl_nested is not None
    assert decl_nested[1] == "2026-07-13"

    nested_list_repo = _init_repo(tmp_path / "nested-list-shelved-repo")
    nested_rel = "specs/phase-plans-v15.md"
    _write_and_commit(nested_list_repo, nested_rel, nested_list_shelved)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as nested_exc:
        discovery.select_roadmap(nested_list_repo)
    assert nested_exc.value.roadmap_path == nested_rel
    assert nested_exc.value.shelved_date == "2026-07-13"

    nested_list_indented_code = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> - Lifecycle:\n"
        ">   - Example:\n"
        ">\n"
        ">         **SHELVED 2026-07-13 — indented code inside nested list**\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(nested_list_indented_code) is None

    # CommonMark §4.4: 4+ space indentation CANNOT start an indented code block mid-paragraph,
    # so an indented blockquote paragraph continuation with a shelving banner MUST be detected,
    # while the same line after a blank line IS an indented code block and stays excluded.
    indented_para_continuation = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Lifecycle decision:\n"
        ">     **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_para_cont = roadmap_lint.detect_legacy_shelved_banner(indented_para_continuation)
    assert decl_para_cont is not None
    assert decl_para_cont[1] == "2026-07-13"
    para_cont_repo = _init_repo(tmp_path / "indented-para-cont-repo")
    _write_and_commit(para_cont_repo, "specs/phase-plans-v29.md", indented_para_continuation)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(para_cont_repo)

    indented_after_blank_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Lifecycle example:\n"
        ">\n"
        ">     **SHELVED 2026-07-13 — indented code example**\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(indented_after_blank_active) is None

    # Intervening lazy blockquote continuation preserves paragraph container state so a
    # returning `>     **SHELVED ...**` line continues the paragraph and is detected.
    lazy_then_indented_para = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Lifecycle decision:\n"
        "lazy continuation\n"
        ">     **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_lazy_para = roadmap_lint.detect_legacy_shelved_banner(lazy_then_indented_para)
    assert decl_lazy_para is not None
    assert decl_lazy_para[1] == "2026-07-13"
    lazy_para_repo = _init_repo(tmp_path / "lazy-indented-para-repo")
    _write_and_commit(lazy_para_repo, "specs/phase-plans-v30.md", lazy_then_indented_para)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(lazy_para_repo)


def test_html_comments_excluded_from_legacy_shelving_detection(tmp_path: Path) -> None:
    # 1. Multiline top-level and blockquoted HTML comments retaining historical banners
    #    must not cause an active roadmap to be rejected.
    commented_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "<!-- Historical banner:\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n"
        "-->\n\n"
        "> <!-- Blockquoted historical comment:\n"
        "> **SHELVED (2026-07-13): archived**\n"
        "> -->\n\n"
        "> <!-- **SHELVED 2026-07-13 — inline commented out** -->\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(commented_active, "specs/phase-plans-v16.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(commented_active) is None
    repo = _init_repo(tmp_path / "html-comment-repo")
    roadmap = _write_and_commit(repo, "specs/phase-plans-v16.md", commented_active)
    assert discovery.select_roadmap(repo) == roadmap.resolve()

    # 2. A fence opener inside an HTML comment must not suppress a real shelving banner after `-->`.
    fence_in_comment = (
        "# Legacy Roadmap\n\n"
        "<!--\n"
        "~~~markdown\n"
        "-->\n"
        "> **SHELVED 2026-07-13 — real banner after commented fence**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_after_comment = roadmap_lint.detect_legacy_shelved_banner(fence_in_comment)
    assert decl_after_comment is not None
    assert decl_after_comment[1] == "2026-07-13"

    # 3. `<!--` inside a fenced code block is literal code and must not start an HTML comment.
    comment_in_fence = (
        "# Legacy Roadmap\n\n"
        "~~~markdown\n"
        "<!-- not an HTML comment\n"
        "~~~\n"
        "> **SHELVED 2026-07-13 — real banner after fenced comment opener**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_after_fence = roadmap_lint.detect_legacy_shelved_banner(comment_in_fence)
    assert decl_after_fence is not None
    assert decl_after_fence[1] == "2026-07-13"

    # 4. Real shelving banner with an inline HTML comment on the same line is still detected.
    inline_prefix_comment = (
        "# Legacy Roadmap\n\n"
        "> STATUS: <!-- legacy notice --> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_inline = roadmap_lint.detect_legacy_shelved_banner(inline_prefix_comment)
    assert decl_inline is not None
    assert decl_inline[1] == "2026-07-13"

    # 5. Literal `<!--` inside single/multi-backtick inline code spans or backslash escapes
    #    must NOT open an HTML comment or suppress a subsequent real shelving banner.
    for literal_line in (
        "Use `<!--` to begin an HTML comment.",
        "Use `` `<!--` `` to show a comment opener.",
        r"Use \<!-- to escape a literal opener.",
    ):
        literal_then_shelved = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{literal_line}\n\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_lit = roadmap_lint.detect_legacy_shelved_banner(literal_then_shelved)
        assert decl_lit is not None, f"expected detection after literal {literal_line!r}"
        assert decl_lit[1] == "2026-07-13"

    # 6. Chained multiline inline HTML comments on the same closing line stay excluded.
    chained_comments_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Historical note: <!-- first comment\n"
        "> --> <!-- second comment\n"
        "> **SHELVED 2026-07-13 — inside second comment**\n"
        "> -->\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(chained_comments_active) is None

    # 7. A fence opener whose info string contains `<!--` (e.g. ```html <!--) must NOT
    #    leak HTML-comment state past the closing fence and suppress a real shelving banner.
    fence_info_with_comment_opener = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "```html <!--\n"
        "<div>example</div>\n"
        "```\n\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_info = roadmap_lint.detect_legacy_shelved_banner(fence_info_with_comment_opener)
    assert decl_info is not None
    assert decl_info[1] == "2026-07-13"

    # 8. An H2 heading inside a list item (`- Notes:\n  ## Background`) is not a
    #    top-level body boundary and must not stop scanning before a real shelving banner.
    list_contained_h2_then_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "- Notes:\n"
        "  ## Background\n\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_h2 = roadmap_lint.detect_legacy_shelved_banner(list_contained_h2_then_shelved)
    assert decl_h2 is not None
    assert decl_h2[1] == "2026-07-13"
    h2_repo = _init_repo(tmp_path / "list-h2-shelved-repo")
    h2_rel = "specs/phase-plans-v17.md"
    _write_and_commit(h2_repo, h2_rel, list_contained_h2_then_shelved)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as h2_exc:
        discovery.select_roadmap(h2_repo)
    assert h2_exc.value.roadmap_path == h2_rel
    assert h2_exc.value.shelved_date == "2026-07-13"

    # 9. Multiline Markdown code spans containing mid-line literal `<!--` across lines
    #    (including CommonMark lazy blockquote and list continuations) must NOT open
    #    HTML-comment state or suppress a subsequent real shelving declaration.
    for multiline_span in (
        "Use `a literal\nexample <!--` to document comments.",
        "Use ``a literal\nexample <!-- and `backtick` `` to document comments.",
        "> Use `a literal\n> example <!--` inside a blockquote.",
        "> Use `a literal\ncontinuation <!--` to document comments.",
        "> Use `a literal\nlazy middle <!--\n> closing` inside a blockquote.",
        "> - Use `a literal\n> continuation <!--` inside a list item.",
    ):
        multiline_then_shelved = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{multiline_span}\n\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_multi = roadmap_lint.detect_legacy_shelved_banner(multiline_then_shelved)
        assert decl_multi is not None, f"expected detection after multiline code span {multiline_span!r}"
        assert decl_multi[1] == "2026-07-13"

    lazy_repo = _init_repo(tmp_path / "lazy-bq-span-shelved-repo")
    lazy_rel = "specs/phase-plans-v20.md"
    _write_and_commit(
        lazy_repo,
        lazy_rel,
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Use `a literal\n"
        "continuation <!--` to document comments.\n\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n",
    )
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as lazy_exc:
        discovery.select_roadmap(lazy_repo)
    assert lazy_exc.value.roadmap_path == lazy_rel
    assert lazy_exc.value.shelved_date == "2026-07-13"

    # 10. An unmatched stray backtick in a paragraph must NOT suppress a real multiline
    #     HTML comment later in that paragraph.
    unmatched_backtick_then_comment = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "Note about ` stray backtick\n"
        "<!--\n"
        "> **SHELVED 2026-07-13 — inside real comment**\n"
        "-->\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(unmatched_backtick_then_comment) is None

    # 11. Shelving examples inside single-line or multiline blockquoted code spans must NOT
    #     misclassify an active roadmap as shelved, while a real declaration after the span
    #     still detects cleanly.
    multiline_code_span_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Example: `literal\n"
        "> SHELVED: example only\n"
        "> `\n\n"
        "> `SHELVED 2026-07-13 — inline code example`\n\n"
        "> `prefix` SHELVED: 2026-07-13 — prose after inline code\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(multiline_code_span_active) is None
    span_repo = _init_repo(tmp_path / "multiline-code-span-active-repo")
    span_roadmap = _write_and_commit(span_repo, "specs/phase-plans-v18.md", multiline_code_span_active)
    assert discovery.select_roadmap(span_repo) == span_roadmap.resolve()

    real_shelved_after_span = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Example: `literal\n"
        "> SHELVED: example only\n"
        "> `\n\n"
        "> **SHELVED 2026-07-13** — see `docs/archive.md`\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_after_span = roadmap_lint.detect_legacy_shelved_banner(real_shelved_after_span)
    assert decl_after_span is not None
    assert decl_after_span[1] == "2026-07-13"

    # 12. Container-local paragraph boundaries (blockquoted headings, thematic breaks,
    #     setext underlines, and single-line ATX headings with stray backticks) must stop
    #     code-span lookahead so a subsequent real shelving declaration containing inline
    #     code is never swallowed and redacted.
    for case_name, prefix_block in (
        (
            "bq-heading-interrupt",
            "> Example: `literal\n> ## Lifecycle\n> SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n",
        ),
        (
            "bq-thematic-break-interrupt",
            "> Example: `literal\n> ---\n> SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n",
        ),
        (
            "bq-heading-with-stray-tick",
            "> ## Note about ` stray backtick\n> SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n",
        ),
        (
            "bq-sibling-unordered-list-item",
            "> - Example: `literal\n> - SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n",
        ),
        (
            "bq-sibling-ordered-list-item",
            "> 1. Example: `literal\n> 2. SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n",
        ),
        (
            "bq-nested-list-item",
            "> - Example: `literal\n>   - SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n",
        ),
    ):
        bounded_text = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{prefix_block}\n"
            "## Phase 1 (P1)\n"
        )
        decl_bounded = roadmap_lint.detect_legacy_shelved_banner(bounded_text)
        assert decl_bounded is not None, f"expected detection for {case_name}"
        assert decl_bounded[1] == "2026-07-13"
        b_repo = _init_repo(tmp_path / f"repo-{case_name}")
        b_rel = "specs/phase-plans-v19.md"
        _write_and_commit(b_repo, b_rel, bounded_text)
        with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError) as b_exc:
            discovery.select_roadmap(b_repo)
        assert b_exc.value.roadmap_path == b_rel
        assert b_exc.value.shelved_date == "2026-07-13"

    # A true multiline code span continuing within the SAME list item stays excluded.
    same_list_item_span_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> - Example: `literal\n"
        ">   SHELVED: 2026-07-13 — example inside same list item\n"
        ">   `\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(same_list_item_span_active) is None

    # 13. Raw HTML code/verbatim blocks (CommonMark Type 1 `<pre>`, `<script>`, `<style>`,
    #     `<textarea>` and Type 5 `<![CDATA[`) must be excluded from shelving detection
    #     without suppressing a real shelving declaration that follows them.
    for raw_name, raw_block in (
        ("top-level-pre", "<pre>\n> **SHELVED:** example only\n</pre>"),
        ("pre-with-attr", '<pre class="markdown">\n> **SHELVED 2026-07-13 — example**\n</pre>'),
        ("blockquoted-pre", "> <pre>\n> **SHELVED:** example only\n> </pre>"),
        ("single-line-pre", "> <pre>SHELVED: example only</pre>"),
        ("script-block", "<script>\n> **SHELVED:** example only\n</script>"),
        ("style-block", "<style>\n> **SHELVED:** example only\n</style>"),
        ("textarea-block", "<textarea>\n> **SHELVED:** example only\n</textarea>"),
        ("cdata-block", "<![CDATA[\n> **SHELVED:** example only\n]]>"),
    ):
        raw_active_text = (
            "# Active Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{raw_block}\n\n"
            "## Phase 1 (P1)\n"
        )
        assert roadmap_lint.detect_legacy_shelved_banner(raw_active_text) is None, (
            f"unexpected shelving detection in raw HTML block {raw_name}"
        )

    pre_repo = _init_repo(tmp_path / "raw-html-pre-active-repo")
    pre_roadmap = _write_and_commit(
        pre_repo,
        "specs/phase-plans-v21.md",
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "<pre>\n"
        "> **SHELVED:** example only\n"
        "</pre>\n\n"
        "## Phase 1 (P1)\n",
    )
    assert discovery.select_roadmap(pre_repo) == pre_roadmap.resolve()

    # Real shelving declaration after a closed raw HTML block (including one containing
    # a literal unclosed `<!--`) or after a fenced code block containing `<pre>` still detects.
    for after_name, prefix_block in (
        (
            "after-pre-with-unclosed-comment",
            "<pre>\n<!-- unclosed literal comment\n> **SHELVED:** example only\n</pre>\n",
        ),
        (
            "after-fenced-unclosed-pre",
            "```html\n<pre>\n```\n",
        ),
    ):
        after_raw_text = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{prefix_block}\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_after_raw = roadmap_lint.detect_legacy_shelved_banner(after_raw_text)
        assert decl_after_raw is not None, f"expected detection for {after_name}"
        assert decl_after_raw[1] == "2026-07-13"

    # 14. CommonMark Type 2 HTML comment blocks (`<!--`) interrupt paragraphs and must stop
    #     code-span lookahead so a backtick inside the comment cannot pair with an unmatched
    #     backtick in the preceding paragraph and expose commented-out shelving text.
    comment_interrupt_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Example: `literal\n"
        "> <!-- `\n"
        "> SHELVED: historical example only\n"
        "> -->\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(comment_interrupt_active) is None
    comment_repo = _init_repo(tmp_path / "html-comment-interrupt-active-repo")
    comment_roadmap = _write_and_commit(
        comment_repo, "specs/phase-plans-v22.md", comment_interrupt_active
    )
    assert discovery.select_roadmap(comment_repo) == comment_roadmap.resolve()

    comment_interrupt_then_real = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Example: `literal\n"
        "> <!-- `\n"
        "> SHELVED: historical example only\n"
        "> -->\n\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_after_comment_interrupt = roadmap_lint.detect_legacy_shelved_banner(
        comment_interrupt_then_real
    )
    assert decl_after_comment_interrupt is not None
    assert decl_after_comment_interrupt[1] == "2026-07-13"

    # 15. CommonMark Type 3 processing-instruction (`<? ... ?>`) and Type 4 declaration
    #     (`<![A-Za-z] ... >`) raw HTML blocks must track their own closing delimiters so
    #     literal `<!--` inside them cannot suppress a following shelving declaration, and
    #     multiline PI/declaration bodies cannot trigger false-positive shelving matches.
    for raw_name, prefix_block in (
        ("single_line_pi_with_comment_opener", "<?example <!-- ?>\n"),
        ("multiline_pi_with_comment_opener", "<?example\n<!--\n> **SHELVED:** inside PI\n?>\n"),
        ("single_line_decl_with_comment_opener", "<!DOCTYPE example <!-- >\n"),
        ("multiline_decl_with_comment_opener", "<!ENTITY\n<!--\n> **SHELVED:** inside decl\n>\n"),
    ):
        raw_only_active = (
            "# Active Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{prefix_block}\n"
            "## Phase 1 (P1)\n"
        )
        assert roadmap_lint.detect_legacy_shelved_banner(raw_only_active) is None, raw_name

        raw_then_shelved = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{prefix_block}\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_after_pi = roadmap_lint.detect_legacy_shelved_banner(raw_then_shelved)
        assert decl_after_pi is not None, f"expected detection for {raw_name}"
        assert decl_after_pi[1] == "2026-07-13"

    pi_shelved_repo = _init_repo(tmp_path / "pi-shelved-repo")
    _write_and_commit(
        pi_shelved_repo,
        "specs/phase-plans-v23.md",
        (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            "<?example <!-- ?>\n\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        ),
    )
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(pi_shelved_repo)

    # 16. CommonMark Type 6 (block tags like <div>) and Type 7 (standalone tags) HTML blocks
    #     run until a blank line and must exclude literal shelving examples inside them.
    for block_name, html_block in (
        ("type6_div", "<div>\n> **SHELVED:** example only\n</div>\n"),
        ("type6_details", "<details>\n<summary>Notes</summary>\n> **SHELVED 2026-07-13 — example**\n</details>\n"),
        ("type7_custom_tag", "<custom-note>\n> **SHELVED:** example only\n</custom-note>\n"),
    ):
        html_active = (
            "# Active Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{html_block}\n"
            "## Phase 1 (P1)\n"
        )
        assert roadmap_lint.detect_legacy_shelved_banner(html_active) is None, block_name
        html_then_shelved = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{html_block}\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_after_html = roadmap_lint.detect_legacy_shelved_banner(html_then_shelved)
        assert decl_after_html is not None, f"expected detection after {block_name}"
        assert decl_after_html[1] == "2026-07-13"

    div_repo = _init_repo(tmp_path / "type6-div-active-repo")
    div_roadmap = _write_and_commit(
        div_repo,
        "specs/phase-plans-v24.md",
        (
            "# Active Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            "<div>\n"
            "> **SHELVED:** example only\n"
            "</div>\n\n"
            "## Phase 1 (P1)\n"
        ),
    )
    assert discovery.select_roadmap(div_repo) == div_roadmap.resolve()

    # 17. A fenced code block following a paragraph resets paragraph state so a subsequent
    #     Type 7 HTML block (without an intervening blank line) is recognized and excludes
    #     literal shelving examples inside it.
    fence_then_type7_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "Intro paragraph\n"
        "~~~\n"
        "example\n"
        "~~~\n"
        "<custom-element>\n"
        "> **SHELVED:** example only\n"
        "</custom-element>\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(fence_then_type7_active, "specs/phase-plans-v25.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(fence_then_type7_active) is None
    fence_type7_repo = _init_repo(tmp_path / "fence-then-type7-repo")
    fence_type7_rm = _write_and_commit(fence_type7_repo, "specs/phase-plans-v25.md", fence_then_type7_active)
    assert discovery.select_roadmap(fence_type7_repo) == fence_type7_rm.resolve()

    # 18. CommonMark Type 2 HTML comment blocks (`<!-- ... -->` at line start, single-line
    #     or multiline) consume their entire closing line as raw HTML so a backtick tail
    #     (e.g. `> --> \`literal`) never opens a Markdown code span that suppresses a real
    #     shelving declaration on the next line.
    for case_name, comment_block in (
        ("multiline_type2", "> <!-- note\n> --> `literal\n"),
        ("single_line_type2", "> <!-- note --> `literal\n"),
    ):
        type2_then_shelved = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{comment_block}"
            "> SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_type2 = roadmap_lint.detect_legacy_shelved_banner(type2_then_shelved)
        assert decl_type2 is not None, f"expected shelving detection after {case_name}"
        assert decl_type2[1] == "2026-07-13"

    type2_repo = _init_repo(tmp_path / "type2-closing-line-shelved-repo")
    _write_and_commit(
        type2_repo,
        "specs/phase-plans-v26.md",
        (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            "> <!-- note\n"
            "> --> `literal\n"
            "> SHELVED: 2026-07-13 — do not revive; see `docs/archive.md`\n\n"
            "## Phase 1 (P1)\n"
        ),
    )
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(type2_repo)

    # 19. Unclosed inline HTML comments (`Note: <!-- unfinished`) are bounded to their
    #     Markdown paragraph and MUST NOT swallow subsequent lines after a blank line,
    #     new container, or end of paragraph.
    for case_name, prefix in (
        ("blank_line_after_unclosed_inline", "Note: <!-- unfinished\n\n"),
        ("blockquote_after_unclosed_inline", "Note: <!-- unfinished\n"),
        ("unclosed_inline_inside_blockquote", "> Note: <!-- unfinished\n"),
    ):
        unclosed_inline_shelved = (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            f"{prefix}"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        )
        decl_unclosed = roadmap_lint.detect_legacy_shelved_banner(unclosed_inline_shelved)
        assert decl_unclosed is not None, f"expected detection for {case_name}"
        assert decl_unclosed[1] == "2026-07-13"

    inline_unclosed_repo = _init_repo(tmp_path / "unclosed-inline-comment-repo")
    _write_and_commit(
        inline_unclosed_repo,
        "specs/phase-plans-v27.md",
        (
            "# Legacy Roadmap\n\n"
            f"{ACTIVE_BANNER}\n\n"
            "Note: <!-- unfinished\n\n"
            "> **SHELVED 2026-07-13 — do not revive.**\n\n"
            "## Phase 1 (P1)\n"
        ),
    )
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(inline_unclosed_repo)

    # 20. Inline HTML comments spanning lazy blockquote continuations remain excluded
    #     across the lazy continuation line until `-->`.
    lazy_inline_comment_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Note: <!-- hidden\n"
        "lazy continuation\n"
        "> SHELVED: historical example only\n"
        "> -->\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(lazy_inline_comment_active, "specs/phase-plans-v28.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(lazy_inline_comment_active) is None
    lazy_comment_repo = _init_repo(tmp_path / "lazy-inline-comment-repo")
    lazy_comment_rm = _write_and_commit(lazy_comment_repo, "specs/phase-plans-v28.md", lazy_inline_comment_active)
    assert discovery.select_roadmap(lazy_comment_repo) == lazy_comment_rm.resolve()

    # 21. Shelving declarations written on lazy blockquote continuation lines belong to
    #     the blockquote paragraph and MUST be detected, while paragraph-interrupting lines
    #     (e.g. ATX headings, new top-level lists) after a blockquote are NOT in the blockquote.
    lazy_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Lifecycle decision:\n"
        "**SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_lazy = roadmap_lint.detect_legacy_shelved_banner(lazy_shelved)
    assert decl_lazy is not None
    assert decl_lazy[1] == "2026-07-13"
    lazy_shelved_repo = _init_repo(tmp_path / "lazy-bq-shelved-repo")
    _write_and_commit(lazy_shelved_repo, "specs/phase-plans-v29.md", lazy_shelved)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(lazy_shelved_repo)

    interrupted_not_bq = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Lifecycle decision:\n"
        "### **SHELVED 2026-07-13 — do not revive.**\n\n"
        "> Lifecycle decision:\n"
        "- **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.detect_legacy_shelved_banner(interrupted_not_bq) is None
    interrupted_repo = _init_repo(tmp_path / "interrupted-bq-active-repo")
    interrupted_rm = _write_and_commit(interrupted_repo, "specs/phase-plans-v30.md", interrupted_not_bq)
    assert discovery.select_roadmap(interrupted_repo) == interrupted_rm.resolve()

    # 22. Ordered list markers with start != 1 (e.g. `> 2. ...`) cannot interrupt a
    #     CommonMark paragraph, so multiline code spans and inline HTML comments across
    #     such lines remain intact and do not misclassify active roadmaps as shelved.
    non_interrupting_ordered_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Note: `example\n"
        "> 2. SHELVED: example only\n"
        "> end`\n\n"
        "> Note: <!-- hidden\n"
        "> 2. SHELVED: hidden example\n"
        "> -->\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(non_interrupting_ordered_active, "specs/phase-plans-v31.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(non_interrupting_ordered_active) is None
    ordered_span_repo = _init_repo(tmp_path / "non-interrupting-ordered-span-repo")
    ordered_span_rm = _write_and_commit(ordered_span_repo, "specs/phase-plans-v31.md", non_interrupting_ordered_active)
    assert discovery.select_roadmap(ordered_span_repo) == ordered_span_rm.resolve()

    # 23. CommonMark link reference definitions (single-line, split destination,
    #     multiline label, or continuation title) are non-rendered metadata and MUST NOT
    #     be misclassified as shelving declarations, while real shelving declarations
    #     (including bracketed declarations or lines following a link ref def) remain detected.
    link_ref_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [SHELVED]: https://example.com/archive\n"
        "> [SHELVED]: <https://example.com/archive> \"Archive\"\n"
        "> [SHELVED]:\n"
        "> https://example.com/archive\n"
        "> [archive]: https://example.com/archive\n"
        "> \"SHELVED: historical version\"\n"
        "> [multi\n"
        "> SHELVED: label]: https://example.com/archive\n"
        "> 'line 1\n"
        "> SHELVED: title line 2'\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(link_ref_active, "specs/phase-plans-v32.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(link_ref_active) is None
    link_ref_repo = _init_repo(tmp_path / "link-ref-def-active-repo")
    link_ref_rm = _write_and_commit(link_ref_repo, "specs/phase-plans-v32.md", link_ref_active)
    assert discovery.select_roadmap(link_ref_repo) == link_ref_rm.resolve()

    bracketed_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [SHELVED]: 2026-07-13 — do not revive.\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_bracketed = roadmap_lint.detect_legacy_shelved_banner(bracketed_shelved)
    assert decl_bracketed is not None
    assert decl_bracketed[1] == "2026-07-13"

    after_link_ref_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [archive]: https://example.com/archive\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_after_link_ref = roadmap_lint.detect_legacy_shelved_banner(after_link_ref_shelved)
    assert decl_after_link_ref is not None
    assert decl_after_link_ref[1] == "2026-07-13"

    # 24. A newly opened list inside a blockquote interrupts a preceding link reference
    #     definition's unclosed title so visible list shelving prose is still detected.
    list_interrupts_ref_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [archive]: /archive \"Title\n"
        "> - **SHELVED 2026-07-13 — do not revive.**\"\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_list_ref = roadmap_lint.detect_legacy_shelved_banner(list_interrupts_ref_shelved)
    assert decl_list_ref is not None
    assert decl_list_ref[1] == "2026-07-13"
    list_ref_repo = _init_repo(tmp_path / "list-interrupts-link-ref-repo")
    _write_and_commit(list_ref_repo, "specs/phase-plans-v33.md", list_interrupts_ref_shelved)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(list_ref_repo)

    # 25. CommonMark §4.1: thematic breaks (`- - -`, `* * *`) take precedence over
    #     nested list-item markers so a following 4-space indented code example inside
    #     the blockquote is NOT treated as list-indented shelving prose.
    thematic_break_indented_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> - - -\n"
        ">     **SHELVED: example only**\n\n"
        "> * * *\n"
        ">     **SHELVED: example two**\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(thematic_break_indented_active, "specs/phase-plans-v34.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(thematic_break_indented_active) is None
    thematic_repo = _init_repo(tmp_path / "thematic-break-indented-repo")
    thematic_rm = _write_and_commit(thematic_repo, "specs/phase-plans-v34.md", thematic_break_indented_active)
    assert discovery.select_roadmap(thematic_repo) == thematic_rm.resolve()

    # 26. CommonMark inline-link titles (single-line or spanning multiple paragraph lines)
    #     are link-title metadata, not visible shelving prose, while real shelving lines
    #     after the link or inside an interrupting list remain detected.
    inline_link_title_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [archive](/archive\n"
        "> \"SHELVED: historical version\")\n\n"
        "> [archive2](/archive \"SHELVED: inline title\")\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(inline_link_title_active, "specs/phase-plans-v35.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(inline_link_title_active) is None
    inline_link_repo = _init_repo(tmp_path / "inline-link-title-active-repo")
    inline_link_rm = _write_and_commit(inline_link_repo, "specs/phase-plans-v35.md", inline_link_title_active)
    assert discovery.select_roadmap(inline_link_repo) == inline_link_rm.resolve()

    after_inline_link_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [archive](/archive\n"
        "> \"Title\")\n"
        "> **SHELVED 2026-07-13 — do not revive.**\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_after_inline_link = roadmap_lint.detect_legacy_shelved_banner(after_inline_link_shelved)
    assert decl_after_inline_link is not None
    assert decl_after_inline_link[1] == "2026-07-13"

    # 27. Escaped opening bracket (`\[archive](/archive`) does NOT open a CommonMark
    #     inline link, so a following shelving declaration line is NOT consumed as a
    #     link title and remains detected as shelved.
    escaped_open_bracket_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> \\[archive](/archive\n"
        "> \"SHELVED: 2026-07-13 — do not revive.\")\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_escaped_open = roadmap_lint.detect_legacy_shelved_banner(escaped_open_bracket_shelved)
    assert decl_escaped_open is not None
    assert decl_escaped_open[1] == "2026-07-13"
    escaped_open_repo = _init_repo(tmp_path / "escaped-open-bracket-shelved-repo")
    _write_and_commit(escaped_open_repo, "specs/phase-plans-v36.md", escaped_open_bracket_shelved)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(escaped_open_repo)

    # 28. CommonMark §6.3: inline-link destination is optional even when a title is present
    #     (e.g. `> [archive](` followed by `> "SHELVED: historical version")`), so the title
    #     is still metadata and NOT a visible shelving declaration.
    omitted_dest_title_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [archive](\n"
        "> \"SHELVED: historical version\")\n\n"
        "> [archive2]('SHELVED: single-quoted title')\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(omitted_dest_title_active, "specs/phase-plans-v37.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(omitted_dest_title_active) is None
    omitted_dest_repo = _init_repo(tmp_path / "omitted-dest-title-active-repo")
    omitted_dest_rm = _write_and_commit(omitted_dest_repo, "specs/phase-plans-v37.md", omitted_dest_title_active)
    assert discovery.select_roadmap(omitted_dest_repo) == omitted_dest_rm.resolve()

    # 29. CommonMark §6.6: inline raw HTML tags (including multiline attribute values)
    #     are tag markup/attributes, not visible shelving prose, while visible shelving
    #     declarations wrapped in or following inline HTML tags remain detected.
    inline_html_attr_active = (
        "# Active Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> Note: <span title=\"\n"
        "> SHELVED: historical version\">example</span>\n\n"
        "> <span title=\"SHELVED: inline attr\">example2</span>\n\n"
        "## Phase 1 (P1)\n"
    )
    assert roadmap_lint.parse_roadmap_banner_status(inline_html_attr_active, "specs/phase-plans-v38.md") == "active"
    assert roadmap_lint.detect_legacy_shelved_banner(inline_html_attr_active) is None
    inline_html_repo = _init_repo(tmp_path / "inline-html-attr-active-repo")
    inline_html_rm = _write_and_commit(inline_html_repo, "specs/phase-plans-v38.md", inline_html_attr_active)
    assert discovery.select_roadmap(inline_html_repo) == inline_html_rm.resolve()

    wrapped_html_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> <strong>SHELVED 2026-07-13 — do not revive.</strong>\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_wrapped = roadmap_lint.detect_legacy_shelved_banner(wrapped_html_shelved)
    assert decl_wrapped is not None
    assert decl_wrapped[1] == "2026-07-13"

    # 30. CommonMark §6.3: links cannot contain other links; recognizing an inner link
    #     deactivates enclosing `[` link openers so a following `](/archive\n"SHELVED: ...")`
    #     is visible text rather than link metadata, whereas `![` image openers stay active.
    nested_link_shelved = (
        "# Legacy Roadmap\n\n"
        f"{ACTIVE_BANNER}\n\n"
        "> [outer [inner](/inner)](/archive\n"
        "> \"SHELVED: 2026-07-13 — do not revive.\")\n\n"
        "## Phase 1 (P1)\n"
    )
    decl_nested_link = roadmap_lint.detect_legacy_shelved_banner(nested_link_shelved)
    assert decl_nested_link is not None
    assert decl_nested_link[1] == "2026-07-13"
    nested_link_repo = _init_repo(tmp_path / "nested-link-shelved-repo")
    _write_and_commit(nested_link_repo, "specs/phase-plans-v39.md", nested_link_shelved)
    with pytest.raises(roadmap_lint.LegacyShelvedRoadmapError):
        discovery.select_roadmap(nested_link_repo)
