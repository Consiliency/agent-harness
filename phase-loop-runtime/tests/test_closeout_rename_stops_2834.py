"""agent-harness#2834: the cases in which a closeout must not commit part of a change, and the way on
that it prints. Every launch here is stubbed."""
# ruff: noqa: F811  (made and run are fixtures of the other file)
from __future__ import annotations

import re
import shlex
import subprocess
import time
from functools import partial

import pytest

import test_concurrent_blocked_dependencies_2737 as loop_fixture
from governed_round_fixtures import ignore_runtime_state
from phase_loop_runtime import cli, phase_worktree_executor, prompts
from phase_loop_runtime import runner as R
from phase_loop_runtime.events import read_events
from phase_loop_runtime.phase_worktree_executor import (
    create_phase_worktree, resolve_base_sha, transfer_phase_worktree_dirty,
)
from phase_loop_test_utils import write_phase_plan
from test_closeout_renames_and_names_2834 import (  # noqa: F401
    BASE, CHANGED, _closeout, _files, _git, _move, _mv, _then_edited, _write, made, run,
)
from test_concurrent_blocked_dependencies_2737 import _loop, _make


def _head(repo):
    return _git(repo, "rev-parse", "HEAD")


def _ignore(repo, *patterns):
    """Tracked: ``src/run.log``, which the patterns cover."""
    _write(repo, "src/run.log", "a log\ntwo\nthree\nfour\n")
    with open(repo / ".gitignore", "a", encoding="utf-8") as file:
        file.write("\n".join(("", *patterns, "")))
    _git(repo, "add", "-A")
    _git(repo, "add", "-f", "src/run.log")
    _git(repo, "commit", "-q", "-m", "ignore rules")


def _forced(repo, name):
    _write(repo, name)
    _git(repo, "add", "-f", name)


def _pause():
    time.sleep(1.1)  # The log keeps whole seconds: a second event within one second counts as a repeat.


# A new file that Git ignores.

IGNORED = {
    "to an ignored folder": (lambda repo: _mv(repo, "src/old.py", "src/lib/new.py"), ["src/lib/new.py"]),
    "a folder to an ignored one": (lambda repo: _mv(repo, "src/dir", "src/lib"), ["src/lib/x.py", "src/lib/y.py"]),
    "to an ignored name": (lambda repo: _mv(repo, "src/old.py", "src/old.log"), ["src/old.log"]),
    "from one ignored name to another": (lambda repo: _mv(repo, "src/run.log", "src/first.log"), ["src/first.log"]),
    "a new file in an ignored folder": (lambda repo: _forced(repo, "src/lib/gen.py"), ["src/lib/gen.py"]),
    "a new file in an ignored folder, and another": (
        lambda repo: (_forced(repo, "src/lib/gen.py"), _write(repo, "src/a.py")), ["src/lib/gen.py"]),
    "a new file with an ignored name, and another": (
        lambda repo: (_forced(repo, "src/gen.log"), _write(repo, "src/a.py")), ["src/gen.log"]),
    "committed by the phase": (
        lambda repo: (_forced(repo, "src/gen.log"), _write(repo, "src/a.py"), _git(repo, "add", "src/a.py"),
                      _git(repo, "commit", "-q", "-m", "by the phase")), ["src/gen.log"]),
}


@pytest.fixture
def wave(tmp_path, monkeypatch):
    """``go(change)``: phases A and C run in one wave, each in its own worktree; B needs A."""
    repo, roadmap, plans = made = _make(tmp_path, {"A": (), "C": (), "B": ("A",)}, ())
    ignore_runtime_state(repo)
    write_phase_plan(repo, "A", roadmap, owned_files=("src/**",))
    write_phase_plan(repo, "C", roadmap, owned_files=("cee/**",))
    for name in ("src/old.py", "src/dir/x.py", "src/dir/y.py", "other/theirs.py"):
        _write(repo, name, f"{name}\ntwo\nthree\nfour\nfive\n")
    _ignore(repo, "lib/", "*.log")
    trees = {}
    create = R.create_phase_worktree

    def created(*args, **kwargs):
        handle = create(*args, **kwargs)
        trees[kwargs["phase"].upper()] = handle.worktree_path
        return handle

    def go(change=None, **options):
        real = loop_fixture.build_fake_automation_output
        pending = [change] if change else []

        def report(**kwargs):
            if pending and kwargs["artifact"].endswith("-A.md"):
                pending.pop()(trees["A"])
            return real(**kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(R, "create_phase_worktree", created)
            patched.setattr(loop_fixture, "build_fake_automation_output", report)
            return _loop(tmp_path, *made, **{
                "scheduler": "concurrent", "closeout_mode": "commit", "max_phases": 3,
                "replies": {"A": ["complete"], "C": ["complete"], "B": ["blocked"]}, **options})

    go.repo, go.roadmap, go.trees = repo, roadmap, trees
    return go


def _refused_transfer(repo):
    event, = [event for event in read_events(repo) if event["action"] == "coordinator.concurrent_transfer_conflict"]
    return event["metadata"]["coordinator"]["transfer"]


@pytest.mark.parametrize("case", IGNORED)
def test_a_wave_hands_over_nothing_of_a_phase_with_a_new_ignored_file(wave, case):
    repo, (change, names) = wave.repo, IGNORED[case]
    before = _files(repo)
    launched, snapshot = wave(change)
    assert sorted(launched) == ["A", "C"] and snapshot.phases == {"A": "blocked", "C": "complete", "B": "planned"}
    assert _files(repo) == before and _git(repo, "status", "--porcelain") == "", "nothing of A, not one half of it"
    assert snapshot.human_required and all(name in snapshot.blocker_summary for name in names)
    tree = wave.trees["A"]
    assert str(tree) in snapshot.blocker_summary and all((tree / name).is_file() for name in names)
    assert _refused_transfer(repo)["ignored_paths"] == names
    _pause()
    launched, snapshot = wave()
    assert launched == [] and snapshot.phases["A"] == "blocked", "the text stays until a person acts"


@pytest.mark.parametrize("case", [name for name in IGNORED if name != "committed by the phase"])
def test_a_serial_closeout_commits_nothing_of_a_phase_with_a_new_ignored_file(made, run, case):
    repo, (change, _names) = made[0], IGNORED[case]
    _ignore(repo, "lib/", "*.log")
    before = _head(repo)
    launched, snapshot = run(change)
    assert "B" not in launched and snapshot.phases["A"] != "complete" and _head(repo) == before


def test_a_phase_that_edits_a_tracked_file_that_git_ignores_is_handed_over(wave):
    def change(repo):
        _write(repo, "src/run.log", "new\n")
        _mv(repo, "src/old.py", "src/new.py")

    launched, snapshot = wave(change)
    assert snapshot.phases["A"] == "complete" and "B" in launched
    assert "new.py" in _files(wave.repo) and _git(wave.repo, "show", "HEAD:src/run.log") == "new\n"


def test_an_ignored_file_that_the_phase_only_leaves_behind_does_not_stop_it(wave):
    launched, snapshot = wave(lambda repo: (_write(repo, "src/build.log"), _write(repo, "src/a.py")))
    assert snapshot.phases["A"] == "complete" and "B" in launched and "a.py" in _files(wave.repo)


@pytest.fixture
def child(tmp_path, made):
    repo = made[0]
    _ignore(repo, "lib/", "*.log")
    return create_phase_worktree(
        repo, phase="a", target_branch=_git(repo, "branch", "--show-current").strip(), base_sha=resolve_base_sha(repo),
        workspace_mount=tmp_path / "worktrees")


def test_a_refused_transfer_leaves_the_child_as_it_was(made, child):
    _mv(child.worktree_path, "src/old.py", "src/lib/new.py")
    _write(child.worktree_path, "src/a.py")
    before = _git(child.worktree_path, "status", "--porcelain")
    result = transfer_phase_worktree_dirty(made[0], child, owns_path=lambda _path: True)
    assert (result.applied, result.conflict, result.ignored_paths) == (False, True, ("src/lib/new.py",))
    assert _git(child.worktree_path, "status", "--porcelain") == before


def test_an_ignored_file_that_the_phase_committed_and_deleted_does_not_stop_the_transfer(made, child):
    tree = child.worktree_path
    _forced(tree, "src/gen.log")
    _write(tree, "src/a.py")
    _git(tree, "add", "src/a.py")
    _git(tree, "commit", "-q", "-m", "by the phase")
    _git(tree, "rm", "-q", "src/gen.log")
    result = transfer_phase_worktree_dirty(made[0], child, owns_path=lambda _path: True)
    assert result.applied, result.reason
    assert _git(made[0], "status", "--porcelain").splitlines() == ["?? src/a.py"]


def test_a_transfer_that_cannot_compare_the_files_is_refused(made, child, monkeypatch):
    _mv(child.worktree_path, "src/old.py", "src/new.py")

    def fails(*_args):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(phase_worktree_executor, "_new_ignored_paths", fails)
    result = transfer_phase_worktree_dirty(made[0], child, owns_path=lambda _path: True)
    assert not result.applied and result.conflict and _git(made[0], "status", "--porcelain") == ""


# A person's own commit between two runs.

BY_THE_PHASE = {
    "git mv": lambda repo: _mv(repo, "src/old.py", "src/new.py"),
    "git mv, edited": lambda repo: (_mv(repo, "src/old.py", "src/new.py"), _write(repo, "src/new.py", CHANGED)),
    "git mv, folder": lambda repo: _mv(repo, "src/dir", "src/moved"),
    "git mv and other work": lambda repo: (_mv(repo, "src/old.py", "src/new.py"), _write(repo, "src/a.py")),
    "mv": lambda repo: _move(repo, "src/old.py", "src/new.py"),
    "mv, folder": lambda repo: _move(repo, "src/dir", "src/moved"),
    "deletion": lambda repo: (repo / "src/old.py").unlink(),
    "edit": lambda repo: _write(repo, "src/old.py", "new\n"),
}


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("case", BY_THE_PHASE)
def test_a_change_that_a_person_committed_finishes_the_phase(made, run, case, scheduler):
    repo = made[0]
    _launched, snapshot = run(BY_THE_PHASE[case], mode="manual", scheduler=scheduler)
    assert snapshot.phases["A"] == "awaiting_phase_closeout"
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "by hand")
    head = _head(repo)
    launched, snapshot = run(scheduler=scheduler)
    assert snapshot.phases["A"] == "complete" and launched[:1] == ["B"] and _head(repo) == head
    closeout = [event["metadata"]["closeout"] for event in read_events(repo) if (event["metadata"] or {}).get("closeout")]
    assert closeout[-1]["closeout_action"] == "noop_already_committed"


@pytest.mark.parametrize("beside", (False, True))
def test_a_file_that_was_never_committed_and_is_gone_does_not_finish_the_phase(made, run, beside):
    repo = made[0]
    run(lambda repo: (_write(repo, "src/n.py"), beside and _mv(repo, "src/old.py", "src/new.py")), mode="manual")
    if beside:
        _git(repo, "commit", "-q", "-m", "by hand", "--", "src/old.py", "src/new.py")
    _move(repo, "src/n.py", "src/m.py")
    before = _head(repo)
    launched, snapshot = run()
    assert snapshot.phases["A"] == "awaiting_phase_closeout" and "B" not in launched and _head(repo) == before


def test_a_file_that_was_deleted_earlier_and_is_written_again_is_committed(made, run):
    repo = made[0]
    _git(repo, "rm", "-q", "src/old.py")
    _git(repo, "commit", "-q", "-m", "gone")
    _launched, snapshot = run(lambda repo: _write(repo, "src/old.py", "again\n"))
    assert snapshot.phases["A"] == "complete" and _git(repo, "show", "HEAD:src/old.py") == "again\n"


# A staged rename to an ignored name outside the plan.

OUT_OF_THE_PLAN = {
    "file": (lambda repo: _mv(repo, "src/old.py", "other/lib/new.py"), ["other/lib/new.py"]),
    "file, edited": (lambda repo: (_mv(repo, "src/old.py", "other/lib/new.py"),
                                   _write(repo, "other/lib/new.py", "src/old.py\ntwo\nthree\nfour\nmore\n")),
                     ["other/lib/new.py"]),
    "folder": (lambda repo: _mv(repo, "src/dir", "other/lib"), ["other/lib/x.py", "other/lib/y.py"]),
}


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("case", OUT_OF_THE_PLAN)
def test_a_staged_rename_to_an_ignored_name_outside_the_plan_needs_a_person(made, run, case, scheduler):
    repo, (change, names) = made[0], OUT_OF_THE_PLAN[case]
    _ignore(repo, "lib/")
    before = _head(repo)
    launched, snapshot = run(change, scheduler=scheduler)
    assert launched[:1] == ["A"] and "B" not in launched and snapshot.phases["A"] == "blocked"
    assert snapshot.blocker_class == "closeout_scope_violation" and snapshot.human_required
    assert all(name in snapshot.blocker_summary for name in names)
    assert _head(repo) == before, "not one half of it"
    assert _git(repo, "status", "--porcelain").startswith("R"), "the rename is still staged"


@pytest.mark.parametrize("case", OUT_OF_THE_PLAN)
def test_a_wave_hands_over_nothing_of_a_rename_out_of_the_plan(wave, case):
    change, names = OUT_OF_THE_PLAN[case]
    before = _files(wave.repo)
    launched, snapshot = wave(change, max_phases=2)
    assert "B" not in launched and snapshot.phases["A"] != "complete" and _files(wave.repo) == before
    assert _refused_transfer(wave.repo)["unowned_paths"] == names


def test_a_reason_does_not_commit_an_ignored_side(made):
    repo = made[0]
    _ignore(repo, "lib/")
    _mv(repo, "src/old.py", "other/lib/new.py")
    before = _head(repo)
    status, event = _closeout(made, R._dirty_paths(repo), recorded=["src/old.py"], reason="approved")
    assert (status, event.blocker["blocker_class"]) == ("blocked", "closeout_scope_violation") and _head(repo) == before
    assert "--closeout-allow-unowned" not in str(event.blocker["required_human_inputs"])


# What a person does between two runs stays out.


def _similar(old):
    return f"{old}\ntwo\nthree\nfour\nmine\n"


@pytest.mark.parametrize("change, person, theirs, expected", (
    (lambda repo: (repo / "src/old.py").unlink(), lambda repo: _write(repo, "src/mine.py", _similar("src/old.py")),
     "?? src/mine.py", BASE - {"old.py"}),
    (lambda repo: _write(repo, "src/n.py", _similar("src/old.py")), lambda repo: (repo / "src/old.py").unlink(),
     " D src/old.py", BASE | {"n.py"}),
    (lambda repo: _write(repo, "src/n.py", _similar("other/theirs.py")), lambda repo: (repo / "other/theirs.py").unlink(),
     " D other/theirs.py", BASE | {"n.py"}),
    (lambda repo: (_write(repo, "src/n.py", _similar("src/old.py")), (repo / "src/dir/x.py").unlink()),
     lambda repo: (repo / "src/old.py").unlink(), " D src/old.py", BASE - {"dir/x.py"} | {"n.py"}),
), ids=("a similar new file", "a deletion of a similar file", "a deletion outside the plan", "a deletion beside another"))
def test_a_later_change_of_a_person_is_not_taken_for_the_other_side(made, run, change, person, theirs, expected):
    repo = made[0]
    run(change, mode="manual")
    person(repo)
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and _files(repo) == expected
    assert _git(repo, "status", "--porcelain").splitlines() == [theirs]


def test_two_empty_files_are_not_a_rename(made):
    repo = made[0]
    _write(repo, "src/pkg/__init__.py", "")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "an empty file")
    (repo / "src/pkg/__init__.py").unlink()
    _write(repo, "notes/keep", "")
    status, event = _closeout(made, ["src/pkg/__init__.py"], recorded=["src/pkg/__init__.py"])
    assert status == "complete", event.blocker
    assert _git(repo, "status", "--porcelain", "-uall").splitlines() == ["?? notes/keep"]


def test_a_git_error_stops_the_closeout_before_it_changes_anything(made, monkeypatch):
    repo = made[0]
    _mv(repo, "src/old.py", "src/new.py")
    before = _head(repo), _git(repo, "status", "--porcelain")

    def fails(*_args):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(R, "_exact_moves", fails)
    status, event = _closeout(made, ["src/new.py"], recorded=["src/new.py"])
    assert status == "awaiting_phase_closeout" and (_head(repo), _git(repo, "status", "--porcelain")) == before
    assert event.metadata["closeout"]["commit_failure"]["stage"] == "rename_check"


# Many files, and Git settings.


def test_a_closeout_and_a_transfer_of_more_names_than_a_command_line_holds(made, child):
    repo = made[0]
    names = [f"src/{'long' * 45}/{number:05}-{'name' * 45}" for number in range(6500)]
    for name in names:
        _write(child.worktree_path, name, "x\n")
    result = transfer_phase_worktree_dirty(repo, child, owns_path=lambda _path: True)
    assert result.applied, result.reason
    status, event = _closeout(made, names, recorded=names)
    assert status == "complete" and _git(repo, "status", "--porcelain") == "", event.blocker


def test_exact_moves_take_the_same_few_git_calls_for_any_number_of_files(made, monkeypatch):
    repo = made[0]
    for number in range(40):
        _write(repo, f"other/many/{number}.py", f"{number}\ntwo\nthree\n")
        _write(repo, f"other/more/{number}.py", f"more {number}\ntwo\nthree\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "many files")
    _mv(repo, "other/many", "src/many")
    _move(repo, "other/more", "src/more")
    calls = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: calls.append(args) or real(*args, **kwargs))
    moves = R._detect_dirty_renames(repo)
    assert moves == {f"other/{kind}/{number}.py": f"src/{kind}/{number}.py" for kind in ("many", "more") for number in range(40)}
    assert len(calls) == 3


@pytest.mark.parametrize("name", ("a\nb.py", '"q".py', "a\\b.py", "\u00fc.py", " a.py "))
def test_an_exact_move_to_a_name_that_git_quotes_is_found(made, name):
    repo = made[0]
    _move(repo, "other/theirs.py", "src/" + name)
    assert R._detect_dirty_renames(repo) == {"other/theirs.py": "src/" + name}


def test_equal_files_are_paired_with_one_new_name_each(made):
    repo = made[0]
    for name in ("other/one.py", "other/two.py"):
        _write(repo, name, "equal\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "equal files")
    _move(repo, "other/one.py", "src/one.py")
    _move(repo, "other/two.py", "src/two.py")
    assert R._detect_dirty_renames(repo) == {"other/one.py": "src/one.py", "other/two.py": "src/two.py"}


def test_nothing_staged_is_about_the_given_files_and_not_about_a_git_error(made, tmp_path):
    repo = made[0]
    assert R._closeout_nothing_staged(repo) and R._closeout_nothing_staged(repo, ("src/old.py",))
    _write(repo, "src/a.py")
    _git(repo, "add", "src/a.py")
    assert R._closeout_nothing_staged(repo, ("src/old.py",))
    assert not R._closeout_nothing_staged(repo, ("src/a.py",)) and not R._closeout_nothing_staged(repo)
    assert not R._closeout_nothing_staged(tmp_path / "no-repository", ("src/a.py",))


def test_a_file_that_cannot_be_read_does_not_hide_a_move(made):
    repo = made[0]
    _write(repo, "notes/closed")
    (repo / "notes/closed").chmod(0)
    _move(repo, "other/theirs.py", "src/new.py")
    assert R._detect_dirty_renames(repo) == {"other/theirs.py": "src/new.py"}


@pytest.mark.parametrize("scheduler", ("off", "concurrent"))
@pytest.mark.parametrize("setting", ("status.renames", "diff.renames"))
def test_the_rule_for_moves_does_not_depend_on_a_git_setting(made, run, setting, scheduler):
    repo = made[0]
    _git(repo, "config", setting, "false")
    _launched, snapshot = run(lambda repo: _mv(repo, "other/theirs.py", "src/new.py"), scheduler=scheduler)
    assert snapshot.phases["A"] == "complete" and _files(repo) == BASE - {"other/theirs.py"} | {"new.py"}


def test_a_name_with_a_line_break_adds_no_line_to_the_repair_prompt(made):
    fields = ("dirty_paths", "phase_owned_dirty_paths", "previous_phase_owned_paths", "unowned_dirty_paths",
              "pre_existing_dirty_paths")
    text = prompts.build_prompt(
        "repair", made[1], phase="A", repair_context={field: ["src/a\nnew line"] for field in fields}).render_prompt()
    assert "\nnew line" not in text
    for field in fields:
        assert f'- {field}="src/a\\nnew line"\n' in text


# The printed way on, step by step.


def _commands(text, start=""):
    return [item for item in re.findall(r"`([^`]+)`", text) if item.startswith(start)]


def _do(repo, roadmap, command, *names, dirty=False):
    """Run a printed command as it is printed; only what is in ``<...>`` is filled in."""
    args = []
    for item in shlex.split(command):
        if item in {"<new-name>", "<old-name>", "<path>"}:
            item, *names = names
        args.append({"<message>": "by hand", "<why>": "approved"}.get(item, item))
    if args[0] == "git":
        subprocess.run([*args], cwd=repo, check=True, capture_output=True)
        return None
    assert args[0] == "phase-loop"
    options = [*args[1:], *(["--allow-dirty"] if dirty else []), "--repo", str(repo), "--roadmap", str(roadmap)]
    if args[1] == "run":
        return cli.build_parser().parse_args(options)
    assert cli.main(options) == 0
    return None


def _reopen(repo, roadmap, text, *, dirty=False):
    _pause()
    _do(repo, roadmap, _commands(text, "phase-loop reopen")[0], dirty=dirty)
    assert "`--allow-dirty`" in text and _commands(text, "phase-loop run")[-1] == "phase-loop run"


def _rename_stop(made, run, beside=False):
    """A closeout that stops because its report names one side of the rename only."""
    repo = made[0]
    run(lambda repo: (_mv(repo, "src/old.py", "src/new.py"), beside and _write(repo, "src/a.py")), mode="manual")
    _git(repo, "reset", "-q", "--hard")
    _then_edited(_mv)(repo)
    _pause()
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "blocked" and snapshot.blocker_class == "closeout_scope_violation"
    _pause()
    return snapshot


def test_the_rename_stop_leads_out_with_the_printed_reason(made, run, monkeypatch):
    repo, roadmap, _plans = made
    snapshot = _rename_stop(made, run)
    step = snapshot.required_human_inputs[0]
    options = _do(repo, roadmap, _commands(step, "phase-loop run")[0])
    assert options.phase == "A" and options.closeout_allow_unowned == "approved"
    monkeypatch.setattr(R, "run_loop", partial(R.run_loop, phase=options.phase, allow_unowned_reason=options.closeout_allow_unowned))
    _launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and _files(repo) == BASE - {"other/theirs.py"} | {"new.py"}


@pytest.mark.parametrize("beside", (False, True))
def test_the_rename_stop_leads_out_with_a_commit_by_hand(made, run, beside):
    repo, roadmap, _plans = made
    snapshot = _rename_stop(made, run, beside)
    step = snapshot.required_human_inputs[1]
    add, commit = _commands(step, "git ")
    _do(repo, roadmap, add, "src/new.py")
    _do(repo, roadmap, commit, "other/theirs.py", "src/new.py")
    _reopen(repo, roadmap, step, dirty=beside)
    launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and launched[:2] == ["A", "B"]
    assert _files(repo) == BASE - {"other/theirs.py"} | {"new.py"} | ({"a.py"} if beside else set())


def test_the_stop_for_an_ignored_side_leads_out_with_a_commit_by_hand(made, run):
    repo, roadmap, _plans = made
    _ignore(repo, "lib/")
    _launched, snapshot = run(lambda repo: _mv(repo, "src/old.py", "other/lib/new.py"))
    step, = snapshot.required_human_inputs
    add, commit = _commands(step, "git ")
    _do(repo, roadmap, add, "other/lib/new.py")
    _do(repo, roadmap, commit, "src/old.py", "other/lib/new.py")
    _reopen(repo, roadmap, step)
    launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and launched[:2] == ["A", "B"]
    assert "other/lib/new.py" in _files(repo) and "old.py" not in _files(repo)


@pytest.mark.parametrize("by_hand", ("commit", "undo"))
def test_the_stop_for_unowned_files_leads_out(made, run, by_hand):
    repo, roadmap, _plans = made
    _launched, snapshot = run(_then_edited(_mv))
    assert snapshot.phases["A"] == "blocked" and snapshot.blocker_class == "dirty_worktree_conflict"
    step = snapshot.required_human_inputs[0]
    assert "other/theirs.py. Commit them yourself, both sides of a rename together, or undo the change." in step
    if by_hand == "commit":
        _git(repo, "commit", "-q", "-m", "by hand", "--", "other/theirs.py", "src/new.py")
    else:
        _git(repo, "restore", "--staged", "--worktree", "other/theirs.py")
    _reopen(repo, roadmap, step, dirty=by_hand == "undo")
    launched, snapshot = run()
    assert snapshot.phases["A"] == "complete" and launched[:2] == ["A", "B"]
    assert _files(repo) == (BASE | {"new.py"}) - ({"other/theirs.py"} if by_hand == "commit" else set())


@pytest.mark.parametrize("by_hand", ("take over", "correct the rules"))
def test_the_stop_for_new_ignored_files_leads_out(wave, by_hand):
    repo, roadmap = wave.repo, wave.roadmap

    def change(tree):
        _mv(tree, "src/old.py", "src/lib/new.py")
        _write(tree, "src/a.py")

    _launched, snapshot = wave(change)
    step, = snapshot.required_human_inputs
    if by_hand == "take over":
        for command in _commands(step, "git "):
            _do(repo, roadmap, command)
        change = None
    else:
        (repo / ".gitignore").write_text(".phase-loop/\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-m", "rules", "--", ".gitignore")
    _reopen(repo, roadmap, step)
    # A runs alone now, so its files come from the repository itself.
    wave.trees["A"] = repo
    launched, snapshot = wave(change)
    assert launched[:2] == ["A", "B"] and snapshot.phases["A"] == "complete"
    assert {"lib/new.py", "a.py"} <= _files(repo) and "old.py" not in _files(repo)


@pytest.mark.parametrize("by_hand", ("commit", "stash"))
def test_the_start_gate_leads_out(tmp_path, monkeypatch, by_hand):
    repo, roadmap, plans = _make(tmp_path, {"A": (), "B": ()}, ())
    ignore_runtime_state(repo)
    _write(repo, "src/old.py")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "files")
    write_phase_plan(repo, "A", roadmap, owned_files=("src/old.py", "src/new.py", "src/more.py"))
    _git(repo, "commit", "-q", "-a", "-m", "plan")
    _mv(repo, "src/old.py", "src/new.py")
    _write(repo, "src/more.py")
    names = ["src/more.py", "src/new.py", "src/old.py"]
    loop_fixture._record(repo, roadmap, "A", "blocked", names)
    monkeypatch.setattr(R, "run_loop", partial(R.run_loop, phase="B"))
    go = partial(_loop, tmp_path, repo, roadmap, plans, scheduler="off", replies={"B": ["complete"]})
    launched, snapshot = go()
    event = read_events(repo)[-1]
    assert launched == [] and event["action"] == "start_gate_refused"
    gate = event["metadata"]["start_gate"]
    assert gate["overlapping_dirty_paths"] == names
    step = next(item for item in gate["next_actions"] if "git stash" in item)
    add, commit, stash = _commands(step, "git ")
    if by_hand == "commit":
        for name in names[:2]:
            _do(repo, roadmap, add, name)
        first, rest = commit.split(" -- ")
        assert rest == "<path> <path>"
        _do(repo, roadmap, f"{first} -- <path> <path> <path>", *names)
    else:
        _do(repo, roadmap, stash)
    assert _git(repo, "status", "--porcelain") == ""
    _pause()
    launched, snapshot = go()
    assert launched == ["B"] and snapshot.phases["B"] == "complete"
