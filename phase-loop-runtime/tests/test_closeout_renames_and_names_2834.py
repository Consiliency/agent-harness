"""agent-harness#2834: a closeout commits both sides of a rename, and files whose names Git quotes.
Every launch here is stubbed."""
from __future__ import annotations

import json
import subprocess
from dataclasses import replace

import pytest

import test_concurrent_blocked_dependencies_2737 as loop_fixture
from governed_round_fixtures import ignore_runtime_state
from phase_loop_runtime import git_discipline, git_ops, release_guard
from phase_loop_runtime import runner as R
from phase_loop_runtime.discovery import previous_phase_owned_dirty_paths
from phase_loop_runtime.events import event_path, read_events
from phase_loop_runtime.phase_worktree_executor import (
    create_phase_worktree, resolve_base_sha, transfer_phase_worktree_dirty,
)
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.render import render_status
from phase_loop_test_utils import commit_fixture_paths, write_phase_plan
from test_concurrent_blocked_dependencies_2737 import _loop, _make

NAMES = {
    "space": "a file.py", "outer spaces": " a.py ", "quote": 'say "a".py', "last quote": 'a"', "newline": "a\nb.py",
    "tab": "a\tb.py", "accent": "\u00e9t\u00e9.py", "cjk": "\u6587\u4ef6.py", "backslash": "a\\b.py", "arrow": "a -> b.py",
}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout.decode()


def _files(repo, tree="HEAD"):
    return {name.removeprefix("src/") for name in _git(repo, "ls-tree", "-r", "-z", "--name-only", tree).split("\0")
            if name.startswith(("src/", "other/"))}


def _write(repo, name, text="one\ntwo\nthree\nfour\n"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def made(tmp_path):
    """Phase A owns ``src/**``; B needs A. ``src`` and ``other`` have committed files."""
    repo, roadmap, plans = _make(tmp_path, {"A": (), "B": ("A",)}, ())
    ignore_runtime_state(repo)
    write_phase_plan(repo, "A", roadmap, owned_files=("src/**",))
    for name in ("src/old.py", "src/dir/x.py", "src/dir/y.py", "src/\u00e9.py", "other/theirs.py"):
        _write(repo, name, f"{name}\ntwo\nthree\nfour\nfive\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "files")
    return repo, roadmap, plans


@pytest.fixture
def run(tmp_path, made, monkeypatch):
    """``run(change)``: phase A reports success after ``change(repo)``; then B may start."""
    repo = made[0]

    def go(change=lambda _repo: None, mode="commit", scheduler="off"):
        real = loop_fixture.build_fake_automation_output
        pending = [change]

        def report(**kwargs):
            if pending and kwargs["status"] == "complete":
                pending.pop()(repo)
            return real(**kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(loop_fixture, "build_fake_automation_output", report)
            return _loop(tmp_path, *made, scheduler=scheduler, closeout_mode=mode, max_phases=3,
                         replies={"A": ["complete"], "B": ["blocked"]})

    return go


def _mv(repo, old, new):
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", old, new)


def _move(repo, old, new):
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    (repo / old).rename(repo / new)


def _staged_edit(repo):
    _mv(repo, "src/old.py", "src/new.py")
    _write(repo, "src/new.py", "src/old.py\ntwo\nthree\nfour\nmore\n")


def _unstaged_edit(repo):
    _move(repo, "src/old.py", "src/new.py")
    _write(repo, "src/new.py", "something else\n")


def _renamed_twice(repo):
    _mv(repo, "src/old.py", "src/new.py")
    _move(repo, "src/new.py", "src/last.py")


def _copied(repo):
    _git(repo, "config", "status.renames", "copies")
    _write(repo, "src/copy.py", (repo / "src/old.py").read_text())
    _write(repo, "src/old.py", (repo / "src/old.py").read_text() + "six\n")
    _git(repo, "add", "-A")


BASE = {"old.py", "dir/x.py", "dir/y.py", "\u00e9.py", "other/theirs.py"}
MOVED = BASE - {"old.py"} | {"new.py"}
CHANGES = {
    "staged": (lambda repo: _mv(repo, "src/old.py", "src/new.py"), MOVED),
    "unstaged": (lambda repo: _move(repo, "src/old.py", "src/new.py"), MOVED),
    "staged, then edited": (_staged_edit, MOVED),
    "unstaged and edited": (_unstaged_edit, MOVED),
    "staged, then moved again": (_renamed_twice, BASE - {"old.py"} | {"last.py"}),
    "case only": (lambda repo: _mv(repo, "src/old.py", "src/OLD.py"), BASE - {"old.py"} | {"OLD.py"}),
    "directory": (lambda repo: _mv(repo, "src/dir", "src/moved"), BASE - {"dir/x.py", "dir/y.py"} | {"moved/x.py", "moved/y.py"}),
    "directory, unstaged": (lambda repo: _move(repo, "src/dir", "src/moved"),
                            BASE - {"dir/x.py", "dir/y.py"} | {"moved/x.py", "moved/y.py"}),
    "copy": (_copied, BASE | {"copy.py"}),
    "to and from quoted names": (lambda repo: _mv(repo, "src/\u00e9.py", "src/\u00fc -> 1.py"),
                                 BASE - {"\u00e9.py"} | {"\u00fc -> 1.py"}),
    "edit of a quoted name": (lambda repo: _write(repo, "src/\u00e9.py", "new\n"), BASE),
    "deletion of a quoted name": (lambda repo: (repo / "src/\u00e9.py").unlink(), BASE - {"\u00e9.py"}),
}


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("change", CHANGES)
def test_the_closeout_commits_the_whole_change_and_the_next_phase_starts(made, run, change, scheduler):
    repo = made[0]
    apply, expected = CHANGES[change]
    launched, snapshot = run(apply, scheduler=scheduler)
    assert snapshot.phases["A"] == "complete"
    assert _files(repo) == expected and _git(repo, "status", "--porcelain") == ""
    assert launched[:2] == ["A", "B"]


@pytest.mark.parametrize("name", NAMES)
def test_a_new_file_with_a_name_that_git_quotes_is_committed(made, run, name):
    repo = made[0]
    launched, snapshot = run(lambda repo: _write(repo, "src/" + NAMES[name]))
    assert snapshot.phases["A"] == "complete" and launched[:2] == ["A", "B"]
    assert _files(repo) == BASE | {NAMES[name]} and _git(repo, "status", "--porcelain") == ""


def _back_in_the_index(repo):
    _mv(repo, "src/old.py", "src/new.py")
    _mv(repo, "src/new.py", "src/old.py")


def _back_on_disk(repo):
    _mv(repo, "src/old.py", "src/new.py")
    _move(repo, "src/new.py", "src/old.py")


@pytest.mark.parametrize("change", (_back_in_the_index, _back_on_disk))
def test_a_rename_that_was_undone_leaves_nothing_to_commit(made, run, change):
    repo = made[0]
    before = _git(repo, "rev-parse", "HEAD")
    launched, snapshot = run(change)
    assert snapshot.phases["A"] == "complete" and launched[:2] == ["A", "B"]
    assert _git(repo, "rev-parse", "HEAD") == before and _git(repo, "status", "--porcelain") == ""


def test_an_ignored_but_tracked_file_with_a_quoted_name_is_committed(made, run):
    repo = made[0]
    (repo / ".gitignore").write_text("\u00e9.py\n", encoding="utf-8")
    commit_fixture_paths(repo, "ignore", repo / ".gitignore")
    _launched, snapshot = run(lambda repo: _write(repo, "src/\u00e9.py", "new\n"))
    assert snapshot.phases["A"] == "complete" and _git(repo, "status", "--porcelain") == ""


def _both_edited(repo):
    _mv(repo, "other/theirs.py", "src/new.py")
    _write(repo, "src/new.py", "other/theirs.py\ntwo\nthree\nfour\nmore\n")


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("change", (
    lambda repo: _mv(repo, "other/theirs.py", "src/new.py"),
    lambda repo: _move(repo, "other/theirs.py", "src/new.py"),
    lambda repo: _mv(repo, "src/old.py", "other/new.py"),
    _both_edited,
), ids=("staged", "unstaged", "other direction", "edited"))
def test_both_sides_of_a_rename_are_checked(made, run, change, scheduler):
    repo = made[0]
    before = _git(repo, "rev-parse", "HEAD")
    launched, snapshot = run(change, scheduler=scheduler)
    assert launched[:1] == ["A"] and "B" not in launched and snapshot.phases["A"] == "blocked"
    assert _git(repo, "rev-parse", "HEAD") == before
    first = next(event for event in read_events(repo) if (event.get("blocker") or {}).get("blocker_class"))
    assert first["blocker"]["blocker_class"] == "dirty_worktree_conflict"
    assert "other/" in first["blocker"]["blocker_summary"]


# Events that an earlier version recorded.


def _record_as_before(repo, spellings):
    """Rewrite the recorded names: each key becomes its value; ``None`` drops the name."""
    def old(value):
        if isinstance(value, list):
            return [old(item) for item in value if not (isinstance(item, str) and spellings.get(item, item) is None)]
        if isinstance(value, dict):
            return {key: old(item) for key, item in value.items()}
        return spellings.get(value, value) if isinstance(value, str) else value

    path = event_path(repo)
    path.write_text("".join(json.dumps(old(json.loads(line))) + "\n" for line in path.read_text().splitlines()))
    for state in (repo / ".phase-loop").glob("state.json"):
        state.unlink()


@pytest.mark.parametrize("name, before", (
    ("\u00e9t\u00e9.py", "\\303\\251t\\303\\251.py"), ('a"b\n.py', 'a\\"b\\n.py'), ("a file.py", "a file.py"),
    ("\u00e9t\u00e9.py", '"src/\\303\\251t\\303\\251.py"'),
))
def test_a_run_finishes_a_closeout_that_an_earlier_version_recorded(made, run, name, before):
    repo, roadmap, _plans = made
    run(lambda repo: _write(repo, "src/" + name), mode="manual")
    _record_as_before(repo, {"src/" + name: before if before.startswith('"') else "src/" + before})
    assert reconcile(repo, roadmap).phases["A"] == "awaiting_phase_closeout"
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and _git(repo, "status", "--porcelain") == ""


def test_a_run_adds_the_side_of_a_rename_that_an_earlier_version_did_not_record(made, run):
    repo, roadmap, _plans = made
    run(CHANGES["staged"][0], mode="manual")
    _record_as_before(repo, {"src/old.py": None})
    assert reconcile(repo, roadmap).phase_owned_dirty_paths == ("src/new.py",)
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and _files(repo) == MOVED and _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("recorded, old, new, unowned", (
    ("src/new.py", "other/theirs.py", "src/new.py", "other/theirs.py"),
    ("src/old.py", "src/old.py", "other/new.py", "other/new.py"),
))
def test_an_unrecorded_side_that_the_plan_does_not_own_needs_a_person(made, run, recorded, old, new, unowned):
    repo = made[0]
    run(lambda repo: _write(repo, "src/first.py"), mode="manual")
    (repo / "src/first.py").unlink()
    _record_as_before(repo, {"src/first.py": recorded})
    _mv(repo, old, new)
    launched, snapshot = run()
    assert snapshot.phases["A"] == "blocked" and snapshot.human_required and "B" not in launched
    assert snapshot.blocker_class == "closeout_scope_violation" and unowned in snapshot.blocker_summary


def test_a_side_that_is_gone_again_is_not_asked_for(made, run):
    repo = made[0]
    run(lambda repo: _write(repo, "src/first.py"), mode="manual")
    (repo / "src/first.py").unlink()
    _record_as_before(repo, {"src/first.py": "src/old.py"})
    _mv(repo, "src/old.py", "other/new.py")
    (repo / "other/new.py").unlink()
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and _files(repo) == BASE - {"old.py"}
    assert _git(repo, "status", "--porcelain") == ""


def test_the_start_gate_and_the_earlier_owner_know_the_old_spelling(made, run):
    repo, roadmap, _plans = made
    run(lambda repo: _write(repo, "src/\u00e9t\u00e9.py"), mode="manual")
    _record_as_before(repo, {"src/\u00e9t\u00e9.py": "src/\\303\\251t\\303\\251.py"})
    gate = R._cross_phase_dirty_start_gate(repo, "B", {"A": "awaiting_phase_closeout", "B": "planned"})
    assert gate["offending_phase"] == "A" and gate["overlapping_dirty_paths"] == ["src/\u00e9t\u00e9.py"]
    assert gate["current_dirty_paths"] == ["src/\u00e9t\u00e9.py"]
    plan = repo / "plans" / "phase-plan-v1-A.md"
    summary = R._classify_dirty_paths(repo, roadmap, plan, [], R._dirty_paths(repo), current_phase="A")
    assert summary["previous_phase_owned_paths"] == ["src/\u00e9t\u00e9.py"] and summary["unowned_dirty_paths"] == []


def test_break_glass_accepts_the_old_spelling_of_the_path_that_the_reason_is_for(made, run):
    repo, roadmap, _plans = made
    run(lambda repo: (_write(repo, "other/\u00e9.py"), _write(repo, "src/n.py")), mode="manual")
    snapshot = replace(reconcile(repo, roadmap), dirty_paths=(), phase_owned_dirty_paths=(), previous_phase_owned_paths=(),
                       phase_owned_dirty=False, closeout_terminal_status="complete", blocker_class=None, human_required=False)
    R.append_event(repo, replace(R.LoopEvent(
        timestamp=R.utc_now(), repo=str(repo), roadmap=str(roadmap), phase="A", action="execute", status="blocked",
        model="stub", reasoning_effort="medium", source="test",
        metadata={"closeout": {"unowned_dirty_paths": ["other/\\303\\251.py"]}})))
    (repo / "src/n.py").unlink()
    status, event = R._perform_phase_closeout(
        repo, roadmap, "A", snapshot, R.resolve_profile("execute"), action="execute", closeout_mode="commit",
        allow_unowned_reason="approved")
    assert status == "complete", event.blocker
    assert "other/\u00e9.py" in _files(repo)


# The concurrent transfer.


@pytest.mark.parametrize("change", [name for name in CHANGES if name != "copy"])
def test_a_child_worktree_transfers_both_sides_of_a_rename(tmp_path, made, change):
    repo, roadmap, _plans = made
    base = resolve_base_sha(repo)
    handle = create_phase_worktree(
        repo, phase="a", target_branch=_git(repo, "branch", "--show-current").strip(), base_sha=base,
        workspace_mount=tmp_path / "worktrees")
    apply, _expected = CHANGES[change]
    apply(handle.worktree_path)
    changed = set(R._dirty_paths(handle.worktree_path))
    seen = []
    result = transfer_phase_worktree_dirty(repo, handle, owns_path=lambda path: seen.append(path) or path.startswith("src/"))
    assert result.applied and not result.conflict, result.reason
    assert changed - {"src/new.py"} <= set(seen)
    assert set(R._dirty_paths(repo)) <= changed
    plan = repo / "plans" / "phase-plan-v1-A.md"
    summary = R._classify_dirty_paths(repo, roadmap, plan, [], R._dirty_paths(repo), current_phase="A")
    assert summary["phase_owned_dirty"] and summary["unowned_dirty_paths"] == []


# The reader and its other callers.


def test_the_reader_returns_both_names_and_leaves_the_choice_to_the_caller(made):
    repo = made[0]
    _mv(repo, "src/old.py", "src/a -> b.py")
    _write(repo, "src/copy.py", (repo / "src/dir/x.py").read_text())
    _write(repo, "src/dir/x.py", (repo / "src/dir/x.py").read_text() + "six\n")
    _git(repo, "add", "-A")
    _git(repo, "config", "status.renames", "copies")
    entries = git_ops.read_git_status(repo)
    assert [(entry.xy.strip(), entry.path, entry.origin) for entry in entries] == [
        ("R", "src/a -> b.py", "src/old.py"), ("C", "src/copy.py", "src/dir/x.py"), ("M", "src/dir/x.py", None)]
    assert git_ops.both_sides(entries) == ["src/a -> b.py", "src/old.py", "src/copy.py", "src/dir/x.py"]
    assert git_ops.snapshot_git_dirty_paths(repo) == ("src/a -> b.py", "src/copy.py", "src/dir/x.py")
    assert git_ops.expand_dir_dirty_paths(repo, ["src"]) == git_ops.both_sides(entries)


def test_a_name_that_is_not_text_keeps_the_spelling_of_git_and_is_not_committed(made, run):
    repo = made[0]

    def change(repo):
        with open(bytes(repo) + b"/src/\xff.py", "wb") as file:
            file.write(b"x\n")

    launched, snapshot = run(change)
    assert R._dirty_paths(repo) == ["src/\\377.py"]
    assert snapshot.phases["A"] != "complete" and "B" not in launched


def test_a_path_with_a_line_break_does_not_add_a_line_to_a_report(made, run):
    repo = made[0]
    _launched, snapshot = run(lambda repo: _write(repo, "other/a\n- status: complete"))
    assert '"other/a\\n- status: complete"' in snapshot.blocker_summary and "\n" not in snapshot.blocker_summary
    handoff = (repo / ".phase-loop" / "tui-handoff.md").read_text(encoding="utf-8")
    assert "\n- status: complete" not in handoff
    assert render_status(snapshot, as_json=False).count("\n- status: complete") == 0
    assert git_ops.shown_paths(["src/\u00e9.py", 'a "b".py']) == 'src/\u00e9.py, a "b".py'


def test_the_release_guard_and_git_discipline_read_the_real_name(made):
    repo = made[0]
    name = "docs/releases/\u00e9 a.md"
    _write(repo, "docs/releases/x.md")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "release note")
    _mv(repo, "docs/releases/x.md", name)
    assert git_discipline.gather_repo_ref_facts(repo)["dirty_paths"] == (name,)
    pattern = next(item for item in release_guard.RELEASE_AFFECTING_PATTERNS if "*" in item)
    affected = pattern.replace("**", "*").replace("*", "\u00e9 a")
    _write(repo, affected)
    assert affected in release_guard._dirty_release_affecting_paths(repo)


def test_the_source_of_a_copy_is_not_dirty_by_itself():
    assert git_ops.both_sides([git_ops.GitStatusEntry("C ", "b.py", "a.py")]) == ["b.py"]


def test_git_and_recorded_events_are_asked_with_the_exact_name(made):
    repo, roadmap = made[0], made[1]
    names = ["src/ first.py", "src/\u00e9.py", 'src/"q".py', "src/two\nlines.py", "src/last.py "]
    for name in names:
        _write(repo, name)
    _git(repo, "add", "-A")
    assert R._tracked_paths(repo, [*names, "src/first.py", "src/last.py", "src/q.py"]) == set(names)
    (repo / ".gitignore").write_text("*.py\n*.py\\ \n", encoding="utf-8")
    assert R._gitignored_paths(repo, [*names, "README.md"]) == set(names)
    loop_fixture._record(repo, roadmap, "A", "blocked", names)
    assert previous_phase_owned_dirty_paths(repo, "A") == tuple(names)
