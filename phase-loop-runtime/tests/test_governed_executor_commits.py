"""A governed phase whose executor commits its own work holds until that work is reviewed.

``run_loop``, the review round and git run for real. The executor and the seats are synthetic.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
from dataclasses import replace

import pytest
from governed_round_fixtures import agreeing_invoke, approve_fixture_plan, git, ignore_runtime_state, synthetic_round_patches
from phase_loop_test_utils import build_fake_delegation_request, provenanced_event
from test_host_integration_runner import _closeout, _phase

from phase_loop_runtime import cli, runner
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.models import DelegationBudget, DelegationRequest, HarnessLaneAssignment

REASON = "governed_executor_committed"


def _never(*_args, **_kwargs):
    raise AssertionError("must not be reached")


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch = tmp_path, monkeypatch
        self.repo, self.roadmap, self.plan = _phase(tmp_path, monkeypatch)
        ignore_runtime_state(self.repo)
        self.base = self.head()
        self.launched, self.reviewed = [], []
        self.work, self.output, self.returncode = None, _closeout("complete", self.plan), 0
        for name in ("invoke_board", "invoke_panel"):
            monkeypatch.setattr(pi, name, _never)
        monkeypatch.setattr(runner, "available_panel_legs", lambda *_a, **_k: ("grok", "claude", "codex", "gemini"))
        monkeypatch.setattr(runner, "_run_execute_verification", lambda **_k: {"ok": True, "code": "passed"})
        monkeypatch.setattr(runner, "launch_with_spec", self._launch)

        def invoke(board, artifact, **kwargs):
            self.reviewed.append("closeout" if "pre-merge" in artifact[:60] else "plan")
            return agreeing_invoke(board, artifact, **kwargs)

        for patched in synthetic_round_patches(invoke=invoke):
            monkeypatch.setattr(*patched)
        append_event(self.repo, replace(
            provenanced_event(self.repo, self.roadmap, "RUNNER", "planned", action="run"),
            selected_executor="opencode",
        ))

    def _launch(self, spec, **kwargs):
        self.launched.append(spec.executor)
        if self.work is not None and not kwargs.get("dry_run"):
            self.work()
        return LaunchResult(command=list(spec.command), returncode=self.returncode, executor=spec.executor,
                            output=self.output, dry_run=bool(kwargs.get("dry_run")))

    def head(self):
        return git(self.repo, "rev-parse", "HEAD")

    def edit(self, name="notes.md", text="done\n"):
        (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, name="notes.md", message="executor"):
        self.edit(name)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-qm", message)

    def runner_commit(self, name=None):
        """A closeout commit of another phase, recorded the way the runner records it."""
        if name:
            self.commit(name, "phase-loop execute: ACCESS")
        else:
            git(self.repo, "commit", "-q", "--allow-empty", "-m", "phase-loop execute: ACCESS")
        append_event(self.repo, replace(
            provenanced_event(self.repo, self.roadmap, "ACCESS", "complete", action="run"),
            metadata={"closeout": {"closeout_action": "commit", "closeout_commit": self.head()}},
        ))

    def run(self, work=None, **options):
        """One run; ``work`` is what its executor does. Returns the phase's status."""
        self.work = work
        snapshot, _results = runner.run_loop(self.repo, self.roadmap, phase="RUNNER", executor="opencode", **{
            "run_mode": "governed", "closeout_mode": "commit", **options})
        return snapshot.phases["RUNNER"]

    def direct(self, route):
        """One launch outside the run loop, with ``self.work`` as what its executor does."""
        approve_fixture_plan(self.repo, self.roadmap, self.plan, self.patch)
        common = dict(repo=self.repo, roadmap=self.roadmap, plan=self.plan, dry_run=False, run_mode="governed")
        if route == "lane":
            return runner.launch_harness_lane_work_unit(**common, executor="codex", action="execute", assignment=(
                HarnessLaneAssignment(phase="RUNNER", lane_id="SL-0", owned_files=("notes.md",),
                                      work_unit_kind="lane_execute")))
        return runner.launch_delegated_child(**common, parent_phase="RUNNER", parent_action="execute", request=(
            DelegationRequest(request_id="child-1", product_action="execute", target_executor="codex",
                              reason="synthetic", owned_files=("notes.md",), expected_output="synthetic",
                              budget=DelegationBudget(max_seconds=60))))

    def summary(self):
        return self.holds()[-1]["blocker_summary"]

    def follow(self, command):
        """Run the reset the hold names, exactly as written."""
        return subprocess.run(["sh", "-c", command], cwd=self.repo, capture_output=True, text=True).returncode

    def reopen(self):
        """Run the reopen command the hold names."""
        options = re.search(r"`phase-loop (reopen [^`]*)`", self.summary()).group(1).split(" --reason")[0].split()
        return cli.main([*options, "--reason", "accepted", "--repo", str(self.repo), "--roadmap", str(self.roadmap)])

    def holds(self):
        return [e["blocker"] for e in read_events(self.repo)
                if (e.get("blocker") or {}).get("governed_executor_commits")]

    def upstream(self):
        """An origin, and a second clone that a colleague works in."""
        branch, origin = git(self.repo, "branch", "--show-current"), self.tmp / "origin.git"
        git(self.tmp, "init", "-q", "--bare", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.repo, "push", "-qu", "origin", branch)
        self.colleague = self.tmp / "colleague"
        git(self.tmp, "clone", "-q", "-b", branch, str(origin), str(self.colleague))

    def colleague_pushes(self):
        (self.colleague / "theirs.txt").write_text("theirs\n", encoding="utf-8")
        git(self.colleague, "add", "-A")
        git(self.colleague, "commit", "-qm", "theirs")
        git(self.colleague, "push", "-q")


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "Test User")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "test@example.com")
    return World(tmp_path, monkeypatch)


def _assert_held(world, base=None):
    hold = world.holds()[-1]
    assert (hold["blocker_class"], hold["human_required"]) == ("review_gate_block", False)
    assert hold["governed_executor_commits"]["reason"] == REASON and REASON in hold["blocker_summary"]
    assert hold["governed_executor_commits"]["commits"] == [world.head()]
    assert _reset(world).endswith(f"git reset --soft {base or world.base}")
    assert "phase-loop reopen --phase RUNNER" in hold["blocker_summary"]


def _reset(world):
    found = re.search(r"`([^`]*git reset --soft [^`]*)`", world.summary())
    return found and found.group(1)


@pytest.mark.parametrize("closeout_mode", ["commit", "push", "manual"])
def test_an_executor_commit_holds_the_phase_and_is_kept(world, closeout_mode):
    assert world.run(world.commit, closeout_mode=closeout_mode) == "blocked"
    _assert_held(world)
    assert world.reviewed == ["plan"]
    assert git(world.repo, "log", "--format=%s", f"{world.base}..HEAD") == "executor"


def test_a_partly_committed_change_holds_before_the_rest_is_committed(world):
    def work():
        world.commit()
        world.edit(text="done\nand uncommitted\n")

    assert world.run(work) == "blocked"
    _assert_held(world)
    assert git(world.repo, "status", "--porcelain") == "M notes.md"


@pytest.mark.parametrize("first", ["complete", "failed launch", "repair"])
def test_a_second_launch_that_changes_nothing_does_not_complete_the_phase(world, first):
    if first == "failed launch":
        world.returncode, world.output = 1, "boom"
    elif first == "repair":
        world.output = _closeout("blocked", world.plan)
        assert world.run() == "blocked" and world.holds() == []
        world.output = _closeout("complete", world.plan)
    assert world.run(world.commit) == "blocked"
    launches = len(world.launched)
    world.returncode, world.output = 0, _closeout("complete", world.plan)
    assert world.run() == "blocked"
    _assert_held(world)
    assert len(world.launched) == launches, "a standing hold launches nothing"


def test_the_named_reset_sends_the_work_through_the_closeout_review(world):
    world.run(world.commit)
    world.run()
    ledger = (world.repo / ".phase-loop" / "events.jsonl").read_text(encoding="utf-8")
    assert _reset(world) in ledger, "the command also works when copied from the raw ledger"
    assert world.follow(_reset(world)) == 0
    assert world.run() == "complete"
    assert world.reviewed == ["plan", "closeout"]
    assert git(world.repo, "log", "--format=%s", f"{world.base}..HEAD") == "phase-loop execute: RUNNER"
    assert git(world.repo, "show", "HEAD:notes.md") == "done"


def test_the_named_reopen_accepts_the_commits(world, capsys):
    world.run(world.commit)
    assert "accepts them WITHOUT a review" in world.summary()
    assert "the operator's decision, not the agent's" in world.summary()
    assert world.reopen() == 0
    capsys.readouterr()
    assert world.run() == "complete" and world.reviewed == ["plan"]


def test_a_rebased_executor_commit_still_holds(world):
    world.upstream()
    world.run(world.commit)
    world.colleague_pushes()
    git(world.repo, "pull", "-q", "--rebase")
    assert world.run() == "blocked"
    assert world.holds()[-1]["governed_executor_commits"]["commits"] == [world.head()]
    assert _reset(world) is None, "the rebased commit is not the one the launch made"


def test_an_executor_that_pushes_its_commit_is_held(world):
    world.upstream()

    def work():
        world.commit()
        git(world.repo, "push", "-q")

    assert world.run(work) == "blocked"
    _assert_held(world)


@pytest.mark.parametrize("other", ["pull", "another branch", "runner"])
def test_a_commit_that_is_not_the_executors_does_not_hold(world, other):
    if other == "pull":
        world.upstream()

    def work():
        if other == "pull":
            world.colleague_pushes()
            git(world.repo, "pull", "-q", "--ff-only")
        elif other == "another branch":
            tree = world.tmp / "elsewhere"
            git(world.repo, "worktree", "add", "-q", "-b", "elsewhere", str(tree))
            git(tree, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        else:
            world.runner_commit()
        world.edit()

    assert world.run(work) == "complete"
    assert world.holds() == [] and world.reviewed == ["plan", "closeout"]


def test_unreadable_history_holds(world, monkeypatch):
    real = runner._current_head
    monkeypatch.setattr(runner, "_current_head", lambda repo: None if world.reviewed else real(repo))
    assert world.run(world.commit) == "blocked"
    assert "cannot be read" in world.holds()[-1]["blocker_summary"]


@pytest.mark.parametrize("options", [{"run_mode": "autonomous"}, {"dry_run": True}])
def test_autonomous_and_dry_runs_are_not_checked(world, monkeypatch, options):
    for name in ("executor_commit_hold", "standing_executor_commit_hold"):
        monkeypatch.setattr(runner, name, _never)
    assert world.run(world.commit, **options) == ("planned" if options.get("dry_run") else "complete")
    assert world.holds() == []


def test_a_delegated_child_that_commits_holds_its_parent(world, monkeypatch):
    request = build_fake_delegation_request(request_id="child-1", target_executor="codex", product_action="execute")
    real, parent = runner._parsed_child_automation, []

    def parse(result, spec, *args, **kwargs):
        parent[:] = parent or [spec]
        if spec is parent[0]:
            return {"automation_status": "delegated", "delegation_request": request}
        return real(result, spec, *args, **kwargs)

    monkeypatch.setattr(runner, "_parsed_child_automation", parse)
    assert world.run(lambda: world.commit() if len(world.launched) == 2 else None) == "blocked"
    assert world.launched == ["opencode", "codex"]
    _assert_held(world)
    assert REASON in read_events(world.repo)[-1]["blocker"]["blocker_summary"]


@pytest.mark.parametrize("route", ["lane", "child"])
def test_a_direct_launch_that_commits_holds_the_phase(world, route):
    world.work = world.commit
    out = world.direct(route)
    assert out["terminal_summary"]["terminal_status"] == "blocked"
    assert REASON in out["terminal_summary"]["terminal_blocker"]["blocker_summary"]
    _assert_held(world)
    assert world.run() == "blocked" and world.launched == ["codex"], "the next run holds before launching"


def _records(world):
    return list((world.repo / ".phase-loop" / "governed-launches").glob("*"))


@pytest.mark.parametrize("stop", ["interrupt", "exception", "SIGKILL"])
@pytest.mark.parametrize("route", ["run loop", "lane", "child"])
def test_a_runner_that_stops_during_a_launch_leaves_the_hold_to_the_next_run(world, route, stop):
    def work():
        world.commit()
        if stop == "SIGKILL":
            os.kill(os.getpid(), signal.SIGKILL)
        raise KeyboardInterrupt if stop == "interrupt" else OSError("launch failed")

    def launch():
        world.work = work
        return world.run(work) if route == "run loop" else world.direct(route)

    if stop == "SIGKILL":
        runner_pid = os.fork()
        if not runner_pid:
            try:
                launch()
            finally:
                os._exit(1)
        assert os.waitstatus_to_exitcode(os.waitpid(runner_pid, 0)[1]) == -signal.SIGKILL
    else:
        with pytest.raises((KeyboardInterrupt, OSError)):
            launch()
    assert world.head() != world.base and world.holds() == [] and len(_records(world)) == 1
    world.launched.clear()
    for _ in range(2):
        assert world.run() == "blocked"
        assert world.holds()[-1]["governed_executor_commits"]["commits"] == [world.head()]
        assert _reset(world) is None, "nothing shows who made the commit"
    assert world.launched == [] and _records(world) == []


def test_a_reopen_does_not_claim_changes_made_before_the_launch(world, capsys):
    world.edit(text="the operator's\n")

    def work():
        world.commit("other.md")

    assert world.run(work) == "blocked"
    assert world.reopen() == 0
    capsys.readouterr()
    assert world.run() == "blocked"
    assert "pre-existing dirty paths: notes.md" in read_events(world.repo)[-1]["blocker"]["blocker_summary"]


def test_a_stopped_launch_without_commits_does_not_hold(world):
    def work():
        raise OSError("launch failed")

    with pytest.raises(OSError):
        world.run(work)
    assert world.run(world.edit) == "complete"
    assert world.holds() == [] and _records(world) == []


@pytest.mark.parametrize("moved", ["branch from the remote", "existing branch", "amended base", "other phase",
                                   "existing commits merged", "detached"])
def test_no_reset_is_offered_unless_it_undoes_only_the_launch(world, moved):
    branch = git(world.repo, "branch", "--show-current")
    if moved == "branch from the remote":
        world.upstream()
        world.runner_commit("reviewed.txt")
    elif moved in ("existing branch", "existing commits merged"):
        git(world.repo, "checkout", "-qb", "mine")
        world.commit("mine.txt", "the operator's")
        git(world.repo, "checkout", "-q", branch)

    def work():
        if moved == "branch from the remote":
            git(world.repo, "checkout", "-qb", "feature", f"origin/{branch}")
        elif moved == "existing branch":
            git(world.repo, "checkout", "-q", "mine")
        elif moved == "existing commits merged":
            git(world.repo, "merge", "-q", "--ff-only", "mine")
        elif moved == "detached":
            git(world.repo, "checkout", "-q", "--detach")
        elif moved == "amended base":
            git(world.repo, "commit", "-q", "--amend", "--allow-empty", "-m", "amended")
        world.commit()
        if moved == "other phase":
            world.runner_commit("reviewed.txt")

    assert world.run(work) == "blocked"
    assert world.run() == "blocked"
    for hold in world.holds():
        assert "git reset" not in hold["blocker_summary"]
        assert "No reset command is given, because" in hold["blocker_summary"]


def test_a_commit_made_after_the_launch_withdraws_the_reset(world):
    world.run(world.commit)
    first = _reset(world)
    world.commit("operator.txt", "the operator's")
    head = world.head()
    assert world.follow(first) != 0 and world.head() == head, "the earlier command does nothing now"
    assert world.run() == "blocked"
    assert _reset(world) is None


def test_the_reset_keeps_a_reviewed_commit_made_before_the_executors(world):
    def work():
        world.runner_commit("reviewed.txt")
        world.commit()

    assert world.run(work) == "blocked"
    _assert_held(world, base=git(world.repo, "rev-parse", "HEAD~1"))


@pytest.mark.parametrize("way", ["reset", "reopen", "reopen after another run", "reopen after a lane"])
def test_both_ways_out_work_after_a_partial_commit(world, capsys, way):
    def work():
        world.commit()
        world.edit(text="done\nand uncommitted\n")

    world.work = work
    world.direct("lane") if way.endswith("lane") else world.run(work)
    if way.endswith("another run"):
        world.run()
    assert (world.follow(_reset(world)) if way == "reset" else world.reopen()) == 0
    capsys.readouterr()
    assert world.run() == "complete" and world.reviewed[-1] == "closeout"
    assert git(world.repo, "show", "HEAD:notes.md") == "done\nand uncommitted"


@pytest.mark.parametrize("made", ["push, theirs, pull", "merged pull request", "push by URL, fetch", "cherry-pick"])
def test_an_executor_commit_still_holds_once_a_fetch_brings_it_back(world, made):
    world.upstream()
    branch = git(world.repo, "branch", "--show-current")

    def work():
        if made == "merged pull request":
            git(world.repo, "checkout", "-qb", "feature")
            world.commit()
            git(world.repo, "push", "-qu", "origin", "feature")
            git(world.colleague, "fetch", "-q")
            git(world.colleague, "merge", "-q", "--no-ff", "-m", "merge", "origin/feature")
            git(world.colleague, "push", "-q")
            git(world.repo, "checkout", "-q", branch)
        elif made == "push by URL, fetch":
            world.commit()
            git(world.repo, "push", "-q", str(world.tmp / "origin.git"), f"HEAD:{branch}")
        else:
            world.commit()
            if made == "cherry-pick":
                git(world.repo, "checkout", "-q", "-B", "side", "HEAD~1")
                world.commit("other.txt", "executor")
                git(world.repo, "checkout", "-q", branch)
                git(world.repo, "cherry-pick", "side")
            git(world.repo, "push", "-q")
            git(world.colleague, "pull", "-q")
            world.colleague_pushes()
        git(world.repo, "pull", "-q", "--ff-only")

    assert world.run(work) == "blocked"
    held = world.holds()[-1]["governed_executor_commits"]["commits"]
    names = git(world.repo, "log", "--no-walk", "--format=%s", *held).splitlines()
    assert names == ["executor"] * (2 if made == "cherry-pick" else 1)


def test_a_commit_made_here_before_the_launch_and_pulled_during_it_does_not_hold(world):
    world.upstream()
    branch = git(world.repo, "branch", "--show-current")
    git(world.repo, "checkout", "-qb", "mine")
    world.commit("mine.txt", "the operator's")
    git(world.repo, "push", "-qu", "origin", "mine")
    git(world.repo, "checkout", "-q", branch)

    def work():
        git(world.colleague, "fetch", "-q")
        git(world.colleague, "merge", "-q", "--no-ff", "-m", "merge", "origin/mine")
        git(world.colleague, "push", "-q")
        git(world.repo, "pull", "-q", "--ff-only")
        world.edit()

    assert world.run(work) == "complete" and world.holds() == []


@pytest.mark.parametrize("log", ["disabled", "expired during the launch"])
@pytest.mark.parametrize("pulls", [True, False])
def test_without_a_reflog_a_pull_passes_and_a_local_commit_holds(world, log, pulls):
    world.upstream()
    if log == "disabled":
        git(world.repo, "config", "core.logAllRefUpdates", "false")
        for name in ("logs/HEAD", "logs/refs"):
            path = world.repo / ".git" / name
            path.rename(path.with_name(path.name + ".away"))

    def work():
        if pulls:
            world.colleague_pushes()
            git(world.repo, "pull", "-q", "--ff-only")
            world.edit()
        else:
            world.commit()
        if log != "disabled":
            git(world.repo, "reflog", "expire", "--expire=all", "--all")

    assert world.run(work) == ("complete" if pulls else "blocked")
    if not pulls:
        assert _reset(world) is None and "reflog" in world.summary()
