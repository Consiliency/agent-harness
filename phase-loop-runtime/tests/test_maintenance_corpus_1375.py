"""Regression tests for Consiliency/agent-harness#1375:
maintain-skills corpus retention, unique stamps, --dry-run, locking, and PID leases.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from phase_loop_runtime import file_lock, maintenance
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.maintenance import (
    DEFAULT_CORPUS_RETENTION,
    MaintenanceOptions,
    collect_reflection_inventory,
    prepare_reflection_corpus,
    prune_reflection_corpora,
    run_maintenance,
)
from phase_loop_runtime.observability import stop_file
from phase_loop_test_utils import make_repo


def _seed_due_reflections(home: Path, skill: str = "codex-execute-detailed", count: int = 2) -> None:
    for idx in range(count):
        branch_dir = home / ".codex" / "skills" / skill / "reflections" / "0123abcd" / f"branch-{idx}"
        branch_dir.mkdir(parents=True, exist_ok=True)
        (branch_dir / f"r{idx}.md").write_text(
            f"## What didn't\nFriction on branch-{idx}.\n\n## Improvements to SKILL.md\nNone.\n",
            encoding="utf-8",
        )


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PHASE_LOOP_SKILL_BUNDLE", raising=False)
    return home


def test_dry_run_due_writes_no_corpus_and_does_not_prune(tmp_path, isolated_home):
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    _seed_due_reflections(isolated_home)

    # Pre-seed more than DEFAULT_CORPUS_RETENTION existing corpora to verify --dry-run does not prune either.
    corpus_root = repo / ".phase-loop" / "skill-maintenance"
    preexisting = []
    for day in range(1, DEFAULT_CORPUS_RETENTION + 3):
        d = corpus_root / f"corpus-2026010{day}T000000Z"
        d.mkdir(parents=True)
        (d / "bundle.md").write_text("old\n", encoding="utf-8")
        preexisting.append(d)

    snapshot, results = run_maintenance(repo, roadmap, MaintenanceOptions(min_reflections=2), dry_run=True)

    assert len(results) == 1
    command = " ".join(results[0].command)
    assert "codex-skill-improvement-planner --min-reflections 2" in command
    assert "--corpus" not in command
    assert snapshot.last_action == "maintain-skills"
    event = read_events(repo)[-1]
    assert event["status"] == "planned"
    assert event["metadata"]["reflection_inventory"]["due"] is True
    assert "corpus_dir" not in event["metadata"]["reflection_inventory"]
    # Exact preexisting dirs preserved: neither new corpus written nor old corpora pruned.
    assert sorted(p.name for p in corpus_root.iterdir()) == sorted(p.name for p in preexisting)


def test_dry_run_fresh_repo_does_not_create_skill_maintenance_dir(tmp_path, isolated_home):
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    _seed_due_reflections(isolated_home)

    snapshot, results = run_maintenance(repo, roadmap, MaintenanceOptions(min_reflections=2), dry_run=True)

    assert len(results) == 1
    assert not (repo / ".phase-loop" / "skill-maintenance").exists()
    assert read_events(repo)[-1]["status"] == "planned"


def test_dry_run_below_threshold_skips_and_writes_no_corpus(tmp_path, isolated_home):
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    _seed_due_reflections(isolated_home, count=1)

    snapshot, results = run_maintenance(repo, roadmap, MaintenanceOptions(min_reflections=2), dry_run=True)

    assert results == []
    assert read_events(repo)[-1]["status"] == "plan_skipped"
    assert not (repo / ".phase-loop" / "skill-maintenance").exists()


def test_stop_requested_when_due_writes_no_corpus(tmp_path, isolated_home):
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    _seed_due_reflections(isolated_home)
    sf = stop_file(repo)
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text("stop\n", encoding="utf-8")

    snapshot, results = run_maintenance(repo, roadmap, MaintenanceOptions(min_reflections=2), dry_run=False)

    assert results == []
    assert not (repo / ".phase-loop" / "skill-maintenance").exists()
    event = read_events(repo)[-1]
    assert event["status"] == "unknown"
    assert event["metadata"]["reflection_inventory"]["due"] is True
    assert "corpus_dir" not in event["metadata"]["reflection_inventory"]


def test_same_second_runs_produce_unique_corpus_dirs_and_retry_on_uuid_collision(tmp_path, isolated_home, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    _seed_due_reflections(isolated_home)
    monkeypatch.setattr(maintenance, "utc_now", lambda: "2026-10-08T22:05:08Z")

    tokens = iter(
        [
            uuid.UUID("00000000-0000-0000-0000-000000000001"),  # lease 1
            uuid.UUID("aaaaaaaa-0000-0000-0000-000000000000"),  # dir 1
            uuid.UUID("00000000-0000-0000-0000-000000000002"),  # lease 2
            uuid.UUID("aaaaaaaa-0000-0000-0000-000000000000"),  # colliding dir 2 attempt 1
            uuid.UUID("bbbbbbbb-0000-0000-0000-000000000000"),  # dir 2 attempt 2
        ]
    )
    monkeypatch.setattr(maintenance.uuid, "uuid4", lambda: next(tokens))

    inv1, dir1 = prepare_reflection_corpus(repo, 2)
    assert dir1 is not None and dir1.name == "corpus-20261008T220508Z-aaaaaaaa"
    marker = dir1 / "original-sentinel.txt"
    marker.write_text("do-not-overwrite\n", encoding="utf-8")

    inv2, dir2 = prepare_reflection_corpus(repo, 2)
    assert dir2 is not None and dir2.name == "corpus-20261008T220508Z-bbbbbbbb"
    assert dir1 != dir2
    assert marker.read_text(encoding="utf-8") == "do-not-overwrite\n"
    assert (dir2 / "bundle.md").is_file()
    assert (dir2 / "manifest.json").is_file()
    assert inv1["corpus_dir"] == str(dir1)
    assert inv2["corpus_dir"] == str(dir2)


def test_invalid_retain_rejected_before_any_side_effects(tmp_path, isolated_home):
    repo = make_repo(tmp_path / "repo")
    _seed_due_reflections(isolated_home)
    exclude_path = repo / ".git" / "info" / "exclude"
    before_exclude = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else None

    for bad_retain in (0, -1, False, True, "2"):
        with pytest.raises(ValueError, match="retain"):
            prepare_reflection_corpus(repo, 2, retain=bad_retain)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="retain"):
            prune_reflection_corpora(repo / ".phase-loop" / "skill-maintenance", retain=bad_retain)  # type: ignore[arg-type]

    assert not (repo / ".phase-loop" / "skill-maintenance").exists()
    after_exclude = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else None
    assert after_exclude == before_exclude


def test_retention_pruning_keeps_newest_and_preserves_non_matching_and_symlinks(tmp_path, isolated_home, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    _seed_due_reflections(isolated_home)
    corpus_root = repo / ".phase-loop" / "skill-maintenance"
    corpus_root.mkdir(parents=True)

    # Seed legacy and suffixed corpus dirs.
    seeded = [
        "corpus-20260101T000000Z",
        "corpus-20260102T000000Z-11111111",
        "corpus-20260103T000000Z",
        "corpus-20260104T000000Z-22222222",
    ]
    for name in seeded:
        d = corpus_root / name
        d.mkdir()
        (d / "bundle.md").write_text(name, encoding="utf-8")

    # Seed unrelated files/dirs, a symlinked corpus-like dir, and a trailing-newline near-match.
    (corpus_root / "notes.txt").write_text("keep\n", encoding="utf-8")
    (corpus_root / "corpus-manual-backup").mkdir()
    outside = tmp_path / "outside-target"
    outside.mkdir()
    (outside / "important.txt").write_text("safe\n", encoding="utf-8")
    symlink_dir = corpus_root / "corpus-20250101T000000Z"
    symlink_dir.symlink_to(outside, target_is_directory=True)

    newline_dir: Path | None = None
    if os.name != "nt":
        newline_dir = corpus_root / "corpus-20260101T000000Z\n"
        newline_dir.mkdir()
        (newline_dir / "keep.txt").write_text("preserve\n", encoding="utf-8")

    monkeypatch.setattr(maintenance, "utc_now", lambda: "2026-10-08T22:05:08Z")
    _, created = prepare_reflection_corpus(repo, 2, retain=3)
    assert created is not None

    remaining_corpora = sorted(
        p.name for p in corpus_root.iterdir()
        if maintenance._CORPUS_DIR_RE.fullmatch(p.name) and not p.is_symlink() and p.is_dir()
    )
    assert remaining_corpora == sorted([
        "corpus-20260103T000000Z",
        "corpus-20260104T000000Z-22222222",
        created.name,
    ])
    assert (corpus_root / "notes.txt").is_file()
    assert (corpus_root / "corpus-manual-backup").is_dir()
    assert symlink_dir.is_symlink()
    assert (outside / "important.txt").read_text(encoding="utf-8") == "safe\n"
    if newline_dir is not None:
        assert newline_dir.is_dir()
        assert (newline_dir / "keep.txt").read_text(encoding="utf-8") == "preserve\n"


def test_symlinked_skill_maintenance_root_refused_and_failed_write_leaves_no_partial_corpus(tmp_path, isolated_home, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    _seed_due_reflections(isolated_home)

    # 1. Symlinked skill-maintenance root is refused by prepare and ignored by prune.
    target = tmp_path / "outside-sm"
    target.mkdir()
    (repo / ".phase-loop").mkdir(parents=True, exist_ok=True)
    sm_link = repo / ".phase-loop" / "skill-maintenance"
    sm_link.symlink_to(target, target_is_directory=True)
    assert prune_reflection_corpora(sm_link, retain=1) == []
    with pytest.raises(ValueError, match="symlinked"):
        prepare_reflection_corpus(repo, 2)
    sm_link.unlink()

    # 2. Failed write_corpus cleans up staging dir and leaves no partial corpus-* dir.
    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(maintenance.reflection_corpus, "write_corpus", boom)
    with pytest.raises(OSError, match="disk full"):
        prepare_reflection_corpus(repo, 2)

    corpus_root = repo / ".phase-loop" / "skill-maintenance"
    assert not any(p.name.startswith(("corpus-", ".staging-")) for p in corpus_root.iterdir())


def test_staging_dir_preserves_active_and_reaps_abandoned_dead_pid_writers(tmp_path, monkeypatch):
    corpus_root = tmp_path / "skill-maintenance"
    corpus_root.mkdir()
    active_staging = corpus_root / f".staging-{os.getpid()}-active123"
    active_staging.mkdir()
    (active_staging / "partial.md").write_text("in progress\n", encoding="utf-8")

    dead_staging = corpus_root / ".staging-99999999-abandoned"
    dead_staging.mkdir()
    (dead_staging / "partial.md").write_text("orphaned\n", encoding="utf-8")

    unparsed_staging = corpus_root / ".staging-abc123"
    unparsed_staging.mkdir()
    zero_pid_staging = corpus_root / ".staging-0-invalid"
    zero_pid_staging.mkdir()
    outside = tmp_path / "outside-staging"
    outside.mkdir()
    symlink_staging = corpus_root / ".staging-99999999-link"
    symlink_staging.symlink_to(outside, target_is_directory=True)

    old = corpus_root / "corpus-20260101T000000Z"
    new = corpus_root / "corpus-20260102T000000Z"
    old.mkdir()
    new.mkdir()

    orig_kill = os.kill
    monkeypatch.setattr(
        maintenance.os,
        "kill",
        lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()) if pid == 99999999 else orig_kill(pid, sig),
    )

    pruned = prune_reflection_corpora(corpus_root, retain=1)
    assert set(pruned) == {dead_staging, old}
    assert not dead_staging.exists()
    assert not old.exists()
    assert active_staging.is_dir() and (active_staging / "partial.md").is_file()
    assert unparsed_staging.is_dir()
    assert zero_pid_staging.is_dir()
    assert symlink_staging.is_symlink() and outside.is_dir()
    assert new.is_dir()


def test_overlapping_planner_corpus_protected_during_launch_then_pruned_after_exit(tmp_path, isolated_home, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    _seed_due_reflections(isolated_home)

    observed: dict[str, object] = {}

    def fake_launch(command, **kwargs):
        cmd_str = " ".join(command)
        match = re.search(r"--corpus (\S+)", cmd_str)
        assert match is not None
        corpus_a = Path(match.group(1))
        observed["corpus_a"] = corpus_a
        # While Run A's planner is executing, Run B prepares a new corpus with retain=1.
        _, corpus_b = prepare_reflection_corpus(repo, 2, retain=1)
        observed["corpus_b"] = corpus_b
        # Run A's corpus must STILL exist and remain completely readable while Run A executes!
        assert corpus_a.is_dir()
        assert "Friction on branch-0." in (corpus_a / "bundle.md").read_text(encoding="utf-8")
        assert len(json.loads((corpus_a / "manifest.json").read_text(encoding="utf-8"))["reflections_consumed"]) == 2
        return LaunchResult(command=list(command), returncode=0, output="ok\n")

    monkeypatch.setattr(maintenance, "launch", fake_launch)
    _snapshot, results = run_maintenance(repo, roadmap, MaintenanceOptions(min_reflections=2), dry_run=False)
    assert len(results) == 1

    corpus_a = observed["corpus_a"]
    corpus_b = observed["corpus_b"]
    assert isinstance(corpus_a, Path) and isinstance(corpus_b, Path)
    assert corpus_a != corpus_b
    # Run A's lease file is cleaned up after launch exits, leaving corpus_a readable until next prune.
    assert not any(p.name.startswith(".in-use-") for p in corpus_a.iterdir())
    assert corpus_a.is_dir() and corpus_b.is_dir()

    # Subsequent Run C with retain=1 now sees Run A's lease is gone and prunes both older corpora.
    _, corpus_c = prepare_reflection_corpus(repo, 2, retain=1)
    assert corpus_c is not None
    assert not corpus_a.exists()
    assert not corpus_b.exists()
    assert corpus_c.is_dir()


def test_editor_run_protects_approved_plan_corpus_during_skill_editing(tmp_path, isolated_home, monkeypatch):
    # Use a Unicode directory name (`café`) so YAML `\u00e9` escapes are exercised in the live overlap path.
    repo = make_repo(tmp_path / "caf\u00e9-repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    _seed_due_reflections(isolated_home)

    # Seed an older managed corpus referenced by the approved improvement plan.
    corpus_root = repo / ".phase-loop" / "skill-maintenance"
    plan_corpus = corpus_root / "corpus-20260101T000000Z-11111111"
    plan_corpus.mkdir(parents=True)
    manifest_path = plan_corpus / "manifest.json"
    manifest_path.write_text(json.dumps({"reflections_consumed": []}) + "\n", encoding="utf-8")

    plan_path = repo / "plans" / "skill-plan.md"
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    # Serialize with json.dumps(..., ensure_ascii=True) so backslashes on Windows and `\u00e9`
    # Unicode escapes are valid YAML double-quoted scalars across both PyYAML and stdlib fallback.
    yaml_escaped_manifest = json.dumps(str(manifest_path), ensure_ascii=True)
    assert "\\u00e9" in yaml_escaped_manifest
    plan_path.write_text(
        f"---\nfrom: codex-skill-improvement-planner\ncorpus_manifest: {yaml_escaped_manifest} # approved input\n---\n# Plan\n",
        encoding="utf-8",
    )

    # Verify pure-stdlib YAML scalar fallback (including `\u00e9` escapes) when PyYAML is absent.
    with monkeypatch.context() as mp:
        mp.setattr(maintenance.discovery, "yaml", None)
        assert maintenance._plan_corpus_dir(repo, plan_path) == plan_corpus
        single_quoted = repo / "plans" / "single-quoted-plan.md"
        single_quoted.write_text(
            f"---\ncorpus_manifest: '{str(manifest_path).replace(chr(39), chr(39) * 2)}' # single quoted\n---\n# Plan\n",
            encoding="utf-8",
        )
        assert maintenance._plan_corpus_dir(repo, single_quoted) == plan_corpus
        plain_commented = repo / "plans" / "plain-commented-plan.md"
        plain_commented.write_text(
            f"---\ncorpus_manifest: {manifest_path} # plain comment\n---\n# Plan\n",
            encoding="utf-8",
        )
        assert maintenance._plan_corpus_dir(repo, plain_commented) == plan_corpus

    # Dry-run editor must NOT write any lease file into plan_corpus.
    opts = MaintenanceOptions(
        apply_skill_edits=True,
        allow_skills=("codex-plan-phase",),
        improvement_plan=plan_path,
    )
    _snap_dry, res_dry = run_maintenance(repo, roadmap, opts, dry_run=True)
    assert len(res_dry) == 1
    assert not any(p.name.startswith(".in-use-") for p in plan_corpus.iterdir())

    # Live editor holds a lease on plan_corpus so an overlapping retain=1 planner cannot prune it.
    def fake_editor_launch(command, **kwargs):
        assert any(p.name.startswith(".in-use-") for p in plan_corpus.iterdir())
        _, overlapping_corpus = prepare_reflection_corpus(repo, 2, retain=1)
        assert overlapping_corpus is not None and overlapping_corpus != plan_corpus
        assert plan_corpus.is_dir()
        assert manifest_path.is_file()
        return LaunchResult(command=list(command), returncode=0, output="ok\n")

    monkeypatch.setattr(maintenance, "launch", fake_editor_launch)
    _snap_live, res_live = run_maintenance(repo, roadmap, opts, dry_run=False)
    assert len(res_live) == 1
    assert not any(p.name.startswith(".in-use-") for p in plan_corpus.iterdir())
    assert plan_corpus.is_dir()

    # Same live overlap regression through the pure-stdlib YAML fallback (`\u00e9` escaped path).
    with monkeypatch.context() as mp:
        mp.setattr(maintenance.discovery, "yaml", None)
        _snap_fb, res_fb = run_maintenance(repo, roadmap, opts, dry_run=False)
    assert len(res_fb) == 1
    assert not any(p.name.startswith(".in-use-") for p in plan_corpus.iterdir())
    assert plan_corpus.is_dir()

    # After editor exit, a subsequent retain=1 prepare prunes the now-unleased old corpus.
    _, later_corpus = prepare_reflection_corpus(repo, 2, retain=1)
    assert later_corpus is not None
    assert not plan_corpus.exists()

    # Race regression: if a concurrent pruner holds `_corpus_root_lock` and prunes the approved
    # plan's corpus while the editor is waiting to acquire the lock, the editor must block
    # BEFORE launching instead of proceeding with a missing corpus.
    raced_corpus = corpus_root / "corpus-20260102T000000Z-22222222"
    raced_corpus.mkdir()
    raced_manifest = raced_corpus / "manifest.json"
    raced_manifest.write_text(json.dumps({"reflections_consumed": []}) + "\n", encoding="utf-8")
    raced_plan = repo / "plans" / "raced-plan.md"
    raced_plan.write_text(
        f"---\ncorpus_manifest: {json.dumps(str(raced_manifest))}\n---\n# Raced\n",
        encoding="utf-8",
    )
    raced_opts = MaintenanceOptions(
        apply_skill_edits=True,
        allow_skills=("codex-plan-phase",),
        improvement_plan=raced_plan,
    )

    orig_rmtree = shutil.rmtree
    entered_prune = threading.Event()
    release_prune = threading.Event()
    editor_launched = False

    def fail_if_launched(command, **kwargs):
        nonlocal editor_launched
        editor_launched = True
        raise AssertionError("editor must not launch after concurrent prune removed its corpus")

    def hooked_rmtree(path, *args, **kwargs):
        p = Path(path)
        orig_rmtree(path, *args, **kwargs)
        if p == raced_corpus:
            entered_prune.set()
            assert release_prune.wait(timeout=10), "timed out waiting to release prune hook"

    monkeypatch.setattr(maintenance, "launch", fail_if_launched)
    monkeypatch.setattr(maintenance.shutil, "rmtree", hooked_rmtree)

    prune_errs: list[BaseException] = []
    editor_out: list[tuple[object, list[LaunchResult]]] = []
    editor_errs: list[BaseException] = []

    def do_prune():
        try:
            prune_reflection_corpora(corpus_root, retain=1)
        except BaseException as exc:
            prune_errs.append(exc)

    def do_editor():
        try:
            editor_out.append(run_maintenance(repo, roadmap, raced_opts, dry_run=False))
        except BaseException as exc:
            editor_errs.append(exc)

    t_p = threading.Thread(target=do_prune)
    t_e = threading.Thread(target=do_editor)
    t_p.start()
    try:
        assert entered_prune.wait(timeout=10), "pruner never deleted raced_corpus"
        t_e.start()
        time.sleep(0.05)
    finally:
        release_prune.set()
        t_p.join(timeout=10)
        if t_e.is_alive():
            t_e.join(timeout=10)

    assert not prune_errs
    assert not editor_errs
    assert not editor_launched
    assert len(editor_out) == 1
    raced_snap, raced_results = editor_out[0]
    assert raced_results == []
    assert raced_snap.human_required is True
    assert raced_snap.blocker_class == "product_decision_missing"
    assert "missing" in (raced_snap.blocker_summary or "").lower()
    assert read_events(repo)[-1]["status"] == "blocked"
    monkeypatch.setattr(maintenance.shutil, "rmtree", orig_rmtree)

    # Negative control: plan referencing a manifest outside <repo>/.phase-loop/skill-maintenance/
    # must NOT write any lease file into that external directory.
    external_dir = tmp_path / "external" / "corpus-20260101T000000Z"
    external_dir.mkdir(parents=True)
    ext_manifest = external_dir / "manifest.json"
    ext_manifest.write_text("{}\n", encoding="utf-8")
    ext_plan = repo / "plans" / "ext-plan.md"
    ext_plan.write_text(f"---\ncorpus_manifest: {json.dumps(str(ext_manifest))}\n---\n# Ext\n", encoding="utf-8")
    monkeypatch.setattr(
        maintenance,
        "launch",
        lambda command, **kwargs: (
            assert_no_lease(external_dir),
            LaunchResult(command=list(command), returncode=0, output="ok\n"),
        )[1],
    )
    run_maintenance(
        repo,
        roadmap,
        MaintenanceOptions(apply_skill_edits=True, allow_skills=("codex-plan-phase",), improvement_plan=ext_plan),
        dry_run=False,
    )
    assert not any(p.name.startswith(".in-use-") for p in external_dir.iterdir())


def assert_no_lease(directory: Path) -> None:
    assert not any(p.name.startswith(".in-use-") for p in directory.iterdir())


def test_lease_pid_validation_malformed_and_windows_dispatch(tmp_path, monkeypatch):
    corpus_root = tmp_path / "skill-maintenance"
    corpus_root.mkdir()
    newest = corpus_root / "corpus-20261201T000000Z"
    newest.mkdir()

    # Malformed / non-positive / boolean / oversized / bad-JSON leases all protect their corpus fail-closed.
    malformed_cases = [
        ("corpus-20260101T000000Z", json.dumps({"pid": False})),
        ("corpus-20260102T000000Z", json.dumps({"pid": True})),
        ("corpus-20260103T000000Z", json.dumps({"pid": 0})),
        ("corpus-20260104T000000Z", json.dumps({"pid": -5})),
        ("corpus-20260105T000000Z", json.dumps({"pid": 10**30})),
        ("corpus-20260106T000000Z", json.dumps({"pid": "123"})),
        ("corpus-20260107T000000Z", "{not valid json"),
        ("corpus-20260107T120000Z", '{"pid": ' + ("9" * 5000) + "}"),
        ("corpus-20260107T180000Z", ("[" * 1500) + ("]" * 1500)),
    ]
    for name, payload in malformed_cases:
        d = corpus_root / name
        d.mkdir()
        (d / ".in-use-test.json").write_text(payload, encoding="utf-8")

    # Non-regular lease entry (POSIX FIFO) must be treated as malformed without blocking on read.
    fifo_dir: Path | None = None
    if hasattr(os, "mkfifo"):
        fifo_dir = corpus_root / "corpus-20260107T200000Z"
        fifo_dir.mkdir()
        os.mkfifo(fifo_dir / ".in-use-fifo.json")

    # Dead positive integer PID lease is unlinked and its corpus IS pruned.
    dead_dir = corpus_root / "corpus-20260108T000000Z"
    dead_dir.mkdir()
    (dead_dir / ".in-use-dead.json").write_text(json.dumps({"pid": 99999999}), encoding="utf-8")
    monkeypatch.setattr(
        maintenance.os,
        "kill",
        lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()) if pid == 99999999 else None,
    )

    pruned = prune_reflection_corpora(corpus_root, retain=1, keep=newest)
    assert pruned == [dead_dir]
    for name, _ in malformed_cases:
        d = corpus_root / name
        assert d.is_dir(), f"malformed lease dir {name} should be protected"
        assert (d / ".in-use-test.json").is_file()
    if fifo_dir is not None:
        assert fifo_dir.is_dir()
        assert (fifo_dir / ".in-use-fifo.json").exists()

    # Windows dispatch: os.kill must NEVER be called when os.name == "nt".
    win_root = tmp_path / "win-sm"
    win_root.mkdir()
    win_keep = win_root / "corpus-20261201T000000Z"
    win_keep.mkdir()
    win_overflow = win_root / "corpus-20260101T000000Z"
    win_overflow.mkdir()
    (win_overflow / ".in-use-ovf.json").write_text(json.dumps({"pid": 0x1_0000_0000}), encoding="utf-8")
    win_inconclusive = win_root / "corpus-20260102T000000Z"
    win_inconclusive.mkdir()
    (win_inconclusive / ".in-use-err.json").write_text(json.dumps({"pid": 4242}), encoding="utf-8")
    win_dead = win_root / "corpus-20260103T000000Z"
    win_dead.mkdir()
    (win_dead / ".in-use-dead.json").write_text(json.dumps({"pid": 4343}), encoding="utf-8")

    def forbid_kill(pid, sig):
        raise AssertionError("os.kill must not be called on Windows")

    def fake_win_probe(pid: int) -> bool:
        if pid == 4242:
            raise OSError("inconclusive")
        if pid == 4343:
            return False
        return True

    monkeypatch.setattr(maintenance.os, "name", "nt")
    monkeypatch.setattr(maintenance.os, "kill", forbid_kill)
    monkeypatch.setattr(maintenance.windows_process, "process_is_live", fake_win_probe)
    # Stub OS file lock calls while simulating os.name == "nt" on POSIX (where msvcrt is absent).
    monkeypatch.setattr(maintenance.file_lock, "acquire_exclusive", lambda handle, *, blocking=True: None)
    monkeypatch.setattr(maintenance.file_lock, "release_exclusive", lambda handle: None)

    assert maintenance._pid_is_live(0x1_0000_0000) is True
    assert maintenance._pid_is_live(4242) is True
    assert maintenance._pid_is_live(4343) is False

    win_pruned = prune_reflection_corpora(win_root, retain=1, keep=win_keep)
    assert win_pruned == [win_dead]
    assert win_overflow.is_dir() and (win_overflow / ".in-use-ovf.json").is_file()
    assert win_inconclusive.is_dir() and (win_inconclusive / ".in-use-err.json").is_file()


def test_in_process_thread_interleaving_prevents_stale_prune_deleting_reused_name(tmp_path, isolated_home, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    _seed_due_reflections(isolated_home)
    corpus_root = repo / ".phase-loop" / "skill-maintenance"
    corpus_root.mkdir(parents=True)

    target_name = "corpus-20261008T220508Z-aaaaaaaa"
    old_target = corpus_root / target_name
    old_target.mkdir()
    (old_target / "bundle.md").write_text("stale\n", encoding="utf-8")
    newer_existing = corpus_root / "corpus-20261009T000000Z-bbbbbbbb"
    newer_existing.mkdir()
    (newer_existing / "bundle.md").write_text("newer\n", encoding="utf-8")

    monkeypatch.setattr(maintenance, "utc_now", lambda: "2026-10-08T22:05:08Z")
    uuids = iter(
        [
            uuid.UUID("00000000-0000-0000-0000-000000000001"),
            uuid.UUID("aaaaaaaa-0000-0000-0000-000000000000"),
        ]
    )
    monkeypatch.setattr(maintenance.uuid, "uuid4", lambda: next(uuids))

    orig_rmtree = shutil.rmtree
    entered_rmtree = threading.Event()
    release_rmtree = threading.Event()
    removed_paths: list[Path] = []

    def hooked_rmtree(path, *args, **kwargs):
        p = Path(path)
        removed_paths.append(p)
        orig_rmtree(path, *args, **kwargs)
        if p == old_target:
            entered_rmtree.set()
            assert release_rmtree.wait(timeout=10), "timed out waiting to release prune hook"

    monkeypatch.setattr(maintenance.shutil, "rmtree", hooked_rmtree)

    prune_errors: list[BaseException] = []
    pub_result: list[Path | None] = []
    pub_errors: list[BaseException] = []

    def run_pruner():
        try:
            prune_reflection_corpora(corpus_root, retain=1)
        except BaseException as exc:
            prune_errors.append(exc)

    def run_publisher():
        try:
            _, out = prepare_reflection_corpus(repo, 2, retain=1)
            pub_result.append(out)
        except BaseException as exc:
            pub_errors.append(exc)

    t_prune = threading.Thread(target=run_pruner)
    t_pub = threading.Thread(target=run_publisher)
    t_prune.start()
    try:
        assert entered_rmtree.wait(timeout=10), "pruner never reached rmtree on old_target"
        assert old_target in removed_paths
        t_pub.start()
        # Publisher must block on _corpus_root_lock until pruner finishes.
        time.sleep(0.1)
        assert not old_target.exists()
    finally:
        release_rmtree.set()
        t_prune.join(timeout=10)
        if t_pub.is_alive():
            t_pub.join(timeout=10)

    assert not prune_errors
    assert not pub_errors
    assert pub_result == [old_target]
    assert (old_target / "bundle.md").is_file()
    assert "Friction on branch-0." in (old_target / "bundle.md").read_text(encoding="utf-8")
    assert (old_target / "manifest.json").is_file()


def test_cross_process_os_lock_interleaving_prevents_stale_prune_deleting_reused_name(tmp_path, isolated_home, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    _seed_due_reflections(isolated_home)
    corpus_root = repo / ".phase-loop" / "skill-maintenance"
    corpus_root.mkdir(parents=True)

    target_name = "corpus-20261008T220508Z-aaaaaaaa"
    old_target = corpus_root / target_name
    old_target.mkdir()
    (old_target / "bundle.md").write_text("stale\n", encoding="utf-8")
    newer_existing = corpus_root / "corpus-20261009T000000Z-bbbbbbbb"
    newer_existing.mkdir()
    (newer_existing / "bundle.md").write_text("newer\n", encoding="utf-8")

    contended_marker = tmp_path / "child-contended.txt"
    done_marker = tmp_path / "child-done.txt"

    orig_rmtree = shutil.rmtree
    entered_rmtree = threading.Event()
    release_rmtree = threading.Event()
    removed_paths: list[Path] = []

    def hooked_rmtree(path, *args, **kwargs):
        p = Path(path)
        removed_paths.append(p)
        orig_rmtree(path, *args, **kwargs)
        if p == old_target:
            entered_rmtree.set()
            assert release_rmtree.wait(timeout=15), "timed out waiting to release cross-process prune hook"

    monkeypatch.setattr(maintenance.shutil, "rmtree", hooked_rmtree)

    prune_errors: list[BaseException] = []

    def run_pruner():
        try:
            prune_reflection_corpora(corpus_root, retain=1)
        except BaseException as exc:
            prune_errors.append(exc)

    child_code = """
import os, sys, uuid
from pathlib import Path
from phase_loop_runtime import file_lock, maintenance

repo = Path(sys.argv[1])
contended_marker = Path(sys.argv[2])
done_marker = Path(sys.argv[3])

maintenance.utc_now = lambda: "2026-10-08T22:05:08Z"
uuids = iter([
    uuid.UUID("00000000-0000-0000-0000-000000000001"),
    uuid.UUID("aaaaaaaa-0000-0000-0000-000000000000"),
])
maintenance.uuid.uuid4 = lambda: next(uuids)

orig_acquire = file_lock.acquire_exclusive
saw_contention = False

def wrapped_acquire(handle, *, blocking=True):
    global saw_contention
    if not saw_contention:
        try:
            orig_acquire(handle, blocking=False)
        except BlockingIOError:
            saw_contention = True
            contended_marker.write_text("contended\\n", encoding="utf-8")
        else:
            file_lock.release_exclusive(handle)
            raise AssertionError("expected OS lock contention on .corpus.lock inside prepare_reflection_corpus")
    return orig_acquire(handle, blocking=blocking)

file_lock.acquire_exclusive = wrapped_acquire
_, out = maintenance.prepare_reflection_corpus(repo, 2, retain=1)
assert saw_contention, "prepare_reflection_corpus never acquired OS lock"
assert out is not None and out.name == "corpus-20261008T220508Z-aaaaaaaa", f"unexpected out: {out}"
done_marker.write_text(str(out) + "\\n", encoding="utf-8")
"""

    env = dict(os.environ)
    env["HOME"] = str(isolated_home)
    env.pop("PHASE_LOOP_SKILL_BUNDLE", None)
    src_root = str(Path(file_lock.__file__).resolve().parents[1])
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root

    t_prune = threading.Thread(target=run_pruner)
    child: subprocess.Popen[str] | None = None
    t_prune.start()
    try:
        assert entered_rmtree.wait(timeout=10), "parent pruner did not remove old_target"
        assert old_target in removed_paths

        child = subprocess.Popen(
            [sys.executable, "-c", child_code, str(repo), str(contended_marker), str(done_marker)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        deadline = time.monotonic() + 10.0
        while not contended_marker.exists():
            if child.poll() is not None:
                out_s, err_s = child.communicate(timeout=5)
                raise AssertionError(
                    f"child exited early ({child.returncode}) before reporting lock contention:\nstdout={out_s}\nstderr={err_s}"
                )
            if time.monotonic() >= deadline:
                raise AssertionError("timed out waiting for child prepare_reflection_corpus to hit OS lock contention")
            time.sleep(0.02)

        assert not done_marker.exists()
        assert not old_target.exists()
        release_rmtree.set()
        t_prune.join(timeout=10)
        assert not t_prune.is_alive()

        out_s, err_s = child.communicate(timeout=15)
        assert child.returncode == 0, f"child failed ({child.returncode}):\nstdout={out_s}\nstderr={err_s}"
    finally:
        release_rmtree.set()
        t_prune.join(timeout=10)
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    assert not prune_errors
    assert contended_marker.is_file()
    assert done_marker.is_file()
    assert old_target.is_dir()
    assert "Friction on branch-0." in (old_target / "bundle.md").read_text(encoding="utf-8")
    assert len(json.loads((old_target / "manifest.json").read_text(encoding="utf-8"))["reflections_consumed"]) == 2


def test_corpus_root_lock_releases_rlock_when_os_unlock_fails(tmp_path, monkeypatch):
    corpus_root = tmp_path / "skill-maintenance"
    corpus_root.mkdir()
    orig_release = file_lock.release_exclusive
    failed_once = False

    def failing_release(handle):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise OSError("simulated unlock failure")
        return orig_release(handle)

    monkeypatch.setattr(maintenance.file_lock, "release_exclusive", failing_release)

    with pytest.raises(OSError, match="simulated unlock failure"):
        with maintenance._corpus_root_lock(corpus_root):
            pass

    # Another thread must NOT stall on the in-process RLock after the OS unlock failure.
    acquired = threading.Event()
    errors: list[BaseException] = []

    def worker():
        try:
            with maintenance._corpus_root_lock(corpus_root, blocking=False):
                acquired.set()
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=5)
    assert not t.is_alive()
    assert not errors
    assert acquired.is_set()


def test_collect_reflection_inventory_works_with_or_without_repo_arg(tmp_path, isolated_home):
    _seed_due_reflections(isolated_home)
    inv_no_repo = collect_reflection_inventory(min_reflections=2)
    inv_with_repo = collect_reflection_inventory(tmp_path / "ignored-repo", 2)
    assert inv_no_repo == inv_with_repo
    assert inv_no_repo["due"] is True
    assert inv_no_repo["ready_skills"] == ["execute-detailed"]
