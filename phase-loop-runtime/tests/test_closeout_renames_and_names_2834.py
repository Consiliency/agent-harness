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


def _staged_twice(repo):
    _mv(repo, "other/theirs.py", "src/first.py")
    _move(repo, "src/first.py", "src/new.py")


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("change", (
    lambda repo: _mv(repo, "other/theirs.py", "src/new.py"),
    lambda repo: _move(repo, "other/theirs.py", "src/new.py"),
    _staged_twice,
), ids=("staged", "unstaged", "staged, then moved again"))
def test_an_exact_move_to_an_owned_name_takes_the_old_name_along(made, run, change, scheduler):
    """The documented rule for moves, for both forms that Git reports."""
    repo = made[0]
    launched, snapshot = run(change, scheduler=scheduler)
    assert snapshot.phases["A"] == "complete" and launched[:2] == ["A", "B"]
    assert _files(repo) == BASE - {"other/theirs.py"} | {"new.py"} and _git(repo, "status", "--porcelain") == ""


CHANGED = "other/theirs.py\ntwo\nthree\nfour\nmore\n"


@pytest.mark.parametrize("move", (_mv, _move))
def test_an_exact_move_to_a_name_that_the_plan_does_not_own_takes_nothing_along(made, move):
    repo, roadmap, _plans = made
    move(repo, "other/theirs.py", "other/moved.py")
    plan = repo / "plans" / "phase-plan-v1-A.md"
    summary = R._classify_dirty_paths(repo, roadmap, plan, [], R._dirty_paths(repo), current_phase="A")
    assert summary["rename_sources_promoted"] == [] and summary["phase_owned_dirty_paths"] == []
    assert sorted(summary["unowned_dirty_paths"]) == ["other/moved.py", "other/theirs.py"]


def _then_edited(move, *, stage=False):
    def change(repo):
        move(repo, "other/theirs.py", "src/new.py")
        _write(repo, "src/new.py", CHANGED)
        if stage:
            _git(repo, "add", "src/new.py")
    return change


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("change, named", (
    (_then_edited(_mv), "other/theirs.py"), (_then_edited(_mv, stage=True), "other/theirs.py"),
    (_then_edited(_move), "other/theirs.py"),
    (lambda repo: _mv(repo, "src/old.py", "other/new.py"), "other/new.py"),
    (lambda repo: _move(repo, "src/old.py", "other/new.py"), "other/new.py"),
), ids=("staged, then edited", "staged edit", "unstaged edit", "to a name of others", "to a name of others, unstaged"))
def test_another_rename_with_a_side_outside_the_plan_needs_a_person(made, run, change, named, scheduler):
    repo = made[0]
    before = _git(repo, "rev-parse", "HEAD")
    launched, snapshot = run(change, scheduler=scheduler)
    assert launched[:1] == ["A"] and "B" not in launched and snapshot.phases["A"] == "blocked"
    assert _git(repo, "rev-parse", "HEAD") == before, "not one half of it"
    first = next(event for event in read_events(repo) if (event.get("blocker") or {}).get("blocker_class"))
    assert first["blocker"]["blocker_class"] == "dirty_worktree_conflict" and first["blocker"]["human_required"]
    assert named in first["blocker"]["blocker_summary"]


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


def _report_only(made, run, path):
    """A closeout is pending whose report names only ``path``."""
    repo = made[0]
    run(lambda repo: _write(repo, "src/first.py"), mode="manual")
    (repo / "src/first.py").unlink()
    _record_as_before(repo, {"src/first.py": path})


def test_an_unrecorded_old_name_of_an_exact_move_is_added(made, run):
    repo = made[0]
    _report_only(made, run, "src/new.py")
    _mv(repo, "other/theirs.py", "src/new.py")
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and _files(repo) == BASE - {"other/theirs.py"} | {"new.py"}


@pytest.mark.parametrize("recorded, change, unowned", (
    ("src/new.py", _then_edited(_mv), "other/theirs.py"),
    ("src/old.py", lambda repo: _mv(repo, "src/old.py", "other/new.py"), "other/new.py"),
    ("src/old.py", lambda repo: _move(repo, "src/old.py", "other/new.py"), "other/new.py"),
))
def test_an_unrecorded_side_that_the_plan_does_not_own_needs_a_person(made, run, recorded, change, unowned):
    repo = made[0]
    _report_only(made, run, recorded)
    change(repo)
    before = _git(repo, "rev-parse", "HEAD")
    launched, snapshot = run()
    assert snapshot.phases["A"] == "blocked" and snapshot.human_required and "B" not in launched
    assert snapshot.blocker_class == "closeout_scope_violation" and unowned in snapshot.blocker_summary
    assert _git(repo, "rev-parse", "HEAD") == before, "not one half of it"


def _closeout(made, dirty, *, reason=None, recorded=()):
    """The closeout of a report that lists ``dirty`` without saying what the phase owns."""
    repo, roadmap, _plans = made
    snapshot = replace(
        reconcile(repo, roadmap), phases={"A": "awaiting_phase_closeout", "B": "planned"}, current_phase="A",
        dirty_paths=tuple(dirty), phase_owned_dirty_paths=tuple(recorded), phase_owned_dirty=bool(recorded),
        closeout_terminal_status="complete")
    status, event = R._perform_phase_closeout(
        repo, roadmap, "A", snapshot, R.resolve_profile("execute"), action="execute", closeout_mode="commit",
        allow_unowned_reason=reason)
    return status, event


@pytest.mark.parametrize("move", (_mv, _move))
def test_a_report_without_ownership_follows_the_same_rule_for_a_move(made, move):
    repo = made[0]
    move(repo, "other/theirs.py", "src/new.py")
    status, event = _closeout(made, R._dirty_paths(repo))
    assert status == "complete", event.blocker
    assert _files(repo) == BASE - {"other/theirs.py"} | {"new.py"} and _git(repo, "status", "--porcelain") == ""
    assert "closeout_exceptions" not in event.metadata["closeout"]


@pytest.mark.parametrize("move", (_mv, _move))
@pytest.mark.parametrize("recorded", ((), ("src/new.py",)))
def test_break_glass_commits_both_sides_and_records_the_reason(made, recorded, move):
    repo = made[0]
    _then_edited(move)(repo)
    before = _git(repo, "rev-parse", "HEAD")
    status, event = _closeout(made, R._dirty_paths(repo), recorded=recorded)
    assert (status, event.blocker["blocker_class"]) == ("blocked", "closeout_scope_violation")
    assert event.metadata["closeout"]["unowned_dirty_paths"] == ["other/theirs.py"]
    assert _git(repo, "rev-parse", "HEAD") == before
    status, event = _closeout(made, R._dirty_paths(repo), recorded=recorded, reason="approved")
    assert status == "complete", event.blocker
    assert _files(repo) == BASE - {"other/theirs.py"} | {"new.py"}
    assert "other/theirs.py" in str(event.metadata["closeout"][R.CLOSEOUT_EXCEPTIONS_METADATA_KEY])


def test_a_reason_is_not_for_a_side_that_nobody_named(made):
    repo = made[0]
    _then_edited(_mv)(repo)
    status, event = _closeout(made, ["src/new.py"], recorded=["src/new.py"], reason="approved")
    assert (status, event.blocker["blocker_class"]) == ("blocked", "closeout_scope_violation")
    assert "other/theirs.py" in event.blocker["blocker_summary"] and "other/theirs.py" in _files(repo)
    R.append_event(repo, event)
    status, event = _closeout(made, ["src/new.py"], recorded=["src/new.py"], reason="approved")
    assert status == "complete" and "other/theirs.py" not in _files(repo), event.blocker


def test_a_refused_closeout_leaves_the_index_as_it_was(made):
    repo = made[0]
    _then_edited(_move)(repo)
    before = _git(repo, "status", "--porcelain")
    assert _closeout(made, R._dirty_paths(repo), recorded=["src/new.py"])[0] == "blocked"
    assert _git(repo, "status", "--porcelain") == before


def test_break_glass_does_not_commit_a_rename_of_a_secret(made):
    repo = made[0]
    _write(repo, "other/.env", CHANGED)
    _git(repo, "add", "-f", "other/.env")
    _git(repo, "commit", "-q", "-m", "a file")
    before = _git(repo, "rev-parse", "HEAD")
    _mv(repo, "other/.env", "src/new.py")
    _write(repo, "src/new.py", CHANGED + "more\n")
    status, event = _closeout(made, R._dirty_paths(repo), reason="approved")
    assert (status, event.blocker["blocker_class"]) == ("blocked", "closeout_scope_violation")
    assert _git(repo, "rev-parse", "HEAD") == before
    assert "--closeout-allow-unowned" not in str(event.blocker["required_human_inputs"])


# A name is a name, not a pattern.


@pytest.mark.parametrize("name", ("src/a*.py", "src/a?.py", "src/a[bc].py", "src/*"))
def test_a_name_with_a_wildcard_stands_for_that_file_only(made, name):
    repo = made[0]
    (repo / ".gitignore").write_text("ab.py\n", encoding="utf-8")
    _write(repo, name, "one\n")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "a file")
    _write(repo, name, "two\n")
    for other in ("src/ab.py", "src/ac.py", "src/dir/ax.py"):
        _write(repo, other, "mine\n")
    assert R._tracked_paths(repo, [name]) == {name}
    status, event = _closeout(made, [name], recorded=[name])
    assert _git(repo, "show", "--name-only", "-z", "--format=", "HEAD").split("\0") == [name, ""]
    assert status == "complete", event.blocker


def test_a_name_that_starts_like_an_option_of_a_pattern_is_transferred(tmp_path, made):
    repo = made[0]
    _write(repo, ":b.py", "another file\n")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-q", "-m", "a file")
    assert R._tracked_paths(repo, [":b.py", "b.py"]) == {":b.py"}
    handle = create_phase_worktree(
        repo, phase="a", target_branch=_git(repo, "branch", "--show-current").strip(), base_sha=resolve_base_sha(repo),
        workspace_mount=tmp_path / "worktrees")
    _write(handle.worktree_path, ":a.py")
    _mv(handle.worktree_path, "src/old.py", ":new.py")
    _mv(handle.worktree_path, ":b.py", "src/b.py")
    result = transfer_phase_worktree_dirty(repo, handle, owns_path=lambda _path: True)
    assert result.applied, result.reason
    assert R._dirty_paths(repo) == [":a.py", ":b.py", ":new.py", "src/b.py", "src/old.py"]
    status, event = _closeout(made, R._dirty_paths(repo), recorded=R._dirty_paths(repo))
    assert status == "complete" and _git(repo, "status", "--porcelain") == "", event.blocker


def test_a_directory_with_a_wildcard_in_its_name_lists_its_own_files(made):
    repo = made[0]
    for name in ("src/a*/one.py", "src/ab/two.py"):
        _write(repo, name)
    assert git_ops.expand_dir_dirty_paths(repo, ["src/a*/"]) == ["src/a*/one.py"]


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
