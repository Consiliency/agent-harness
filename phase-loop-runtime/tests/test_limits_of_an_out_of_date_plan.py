"""The write limits also count while the phase plan is out of date. A changed protected file does that to a
plan that requires its source bundle. Every launch is stubbed."""
from __future__ import annotations

import hashlib

import pytest

from phase_loop_runtime import runner
from phase_loop_test_utils import commit_fixture_paths
from test_concurrent_blocked_dependencies_2737 import _loop
from test_repair_write_limits import (
    BUNDLE, DAMAGE, PROTECTED, _committed_file, _launch_actions, _one_run, _verified_and_left, _with_bundle)
from test_runner_verification_wins import _git
from test_stale_verified_report_2789 import SCHEDULERS, _event, _head


def _required_by_the_plan(tmp_path, monkeypatch, start, *, mode="pipeline_required", **options):
    """The run is given the bundle that ONE's plan names."""
    made = repo, _roadmap, plans = _with_bundle(tmp_path, monkeypatch, start, **options)
    digest = hashlib.sha256((repo / BUNDLE).read_bytes()).hexdigest()
    text = plans["ONE"].read_text(encoding="utf-8")
    assert text.startswith("---\n")
    plans["ONE"].write_text(text.replace("---\n", (
        f"---\nsource_bundle: {BUNDLE}\nsource_bundle_sha256: {digest}\npipeline_phase_id: ONE\n"
        f"pipeline_mode: {mode}\n"), 1), encoding="utf-8")
    commit_fixture_paths(repo, "a plan that names its bundle", plans["ONE"])
    return made


@SCHEDULERS
@pytest.mark.parametrize("start", ["repair", "failed execution"])
@pytest.mark.parametrize("runs", ["later run", "one run"])
@pytest.mark.parametrize("mode", ["pipeline_optional", "pipeline_required"])
def test_a_repair_keeps_the_limits_when_its_change_puts_the_plan_out_of_date(
        tmp_path, monkeypatch, scheduler, start, runs, mode):
    made = repo, _roadmap, _plans = _required_by_the_plan(
        tmp_path, monkeypatch, "repair" if start == "repair" else "execution", mode=mode)
    if start != "repair":
        _one_run(tmp_path, made, scheduler, replies=["half-done"])
        _git(repo, "checkout", "--", PROTECTED)
    before = _head(repo)
    for _run in range(3):
        _launched, snapshot = _loop(
            tmp_path, *made, scheduler=scheduler, max_phases=1 if runs == "later run" else 6, closeout_mode="commit",
            replies={"ONE": ["uncommitted"] * 6}, leaves=PROTECTED)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)
    if mode == "pipeline_required":
        assert f"protected_pipeline_source_write ({PROTECTED}). Undo this change." in snapshot.blocker_summary
        assert snapshot.human_required is False
        _git(repo, "checkout", "--", PROTECTED)
        launched, _snapshot = _one_run(tmp_path, made, scheduler, leaves="src/one.py")
        assert launched == ["ONE"], "the plan is current again"


@SCHEDULERS
def test_the_stop_asks_a_person_about_a_file_that_the_phase_did_not_change(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _required_by_the_plan(tmp_path, monkeypatch, "repair", owns="src/one.py")
    (repo / PROTECTED).write_text("a person's text\n", encoding="utf-8")
    launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (launched, snapshot.human_required) == ([], True)
    assert "The file was already changed before this launch" in snapshot.blocker_summary


@SCHEDULERS
def test_a_repair_finishes_what_an_out_of_date_plan_and_its_bundle_allow(tmp_path, monkeypatch, scheduler):
    made = repo, _roadmap, _plans = _required_by_the_plan(tmp_path, monkeypatch, "repair", allowed=[PROTECTED])
    for _run in range(2):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
    assert (snapshot.phases["ONE"], _committed_file(repo)) == ("complete", "done")


def test_the_last_launch_of_another_roadmap_does_not_count(tmp_path, monkeypatch):
    made = repo, roadmap, plans = _required_by_the_plan(tmp_path, monkeypatch, "repair")
    _one_run(tmp_path, made)
    other = roadmap.with_name("phase-plans-v2.md")
    other.write_bytes(roadmap.read_bytes())
    assert runner._latest_launch_plan_path(repo, roadmap, "ONE") == plans["ONE"]
    assert runner._latest_launch_plan_path(repo, other, "ONE") is None


def test_without_any_plan_every_protected_file_is_refused(tmp_path, monkeypatch):
    repo, roadmap, _plans = _with_bundle(tmp_path, monkeypatch, "repair", allowed=[PROTECTED])
    bundle = runner.load_phase_source_bundle(repo, BUNDLE, phase="ONE", roadmap=roadmap)
    stop = runner._pipeline_boundary_blocker(repo, roadmap, None, bundle, ["src/one.py", PROTECTED], phase="ONE")
    assert f"({PROTECTED})" in stop["blocker_summary"]
    assert runner._pipeline_boundary_blocker(repo, roadmap, None, bundle, ["src/one.py"], phase="ONE") is None


@SCHEDULERS
@pytest.mark.parametrize("record", ["of an execution", "none"])
@pytest.mark.parametrize("mode", ["pipeline_optional", "pipeline_required"])
def test_verified_files_on_record_are_finished_within_the_limits_only(tmp_path, monkeypatch, scheduler, record, mode):
    """The report of the launch is on record, and nobody asked about the limits yet."""
    made = repo, roadmap, plans = _required_by_the_plan(tmp_path, monkeypatch, "execution", mode=mode)
    bundle = runner.load_phase_source_bundle(repo, BUNDLE, phase="ONE", roadmap=roadmap).to_json()
    _verified_and_left(
        repo, roadmap,
        launch_request={"action": "repair" if record == "none" else "execute", "plan": str(plans["ONE"])},
        **({} if record == "none" else {"pipeline_source_bundle": bundle}))
    before = _head(repo)
    for _run in range(2):
        _launched, snapshot = _one_run(tmp_path, made, scheduler)
        assert (snapshot.phases["ONE"], _head(repo)) == ("blocked", before)


@SCHEDULERS
@pytest.mark.parametrize("runs", ["later run", "one run"])
@pytest.mark.parametrize("bundle", ["as recorded", "allows the file", "deleted"])
def test_an_out_of_date_plan_gives_the_limits_of_its_own_bundle(tmp_path, monkeypatch, scheduler, runs, bundle):
    """Only the plan names the bundle, and an earlier release left the files without a record of it."""
    made = repo, roadmap, plans = _required_by_the_plan(tmp_path, monkeypatch, "execution")
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    _verified_and_left(repo, roadmap, launch_request={"action": "repair", "plan": str(plans["ONE"])})
    if bundle != "as recorded":
        DAMAGE[bundle](repo, roadmap, repo / BUNDLE)
    before = _head(repo)
    for _run in range(2):
        launched, snapshot = _loop(
            tmp_path, *made, scheduler=scheduler, max_phases=1 if runs == "later run" else 6, closeout_mode="commit",
            replies={"ONE": ["uncommitted"] * 6}, leaves=PROTECTED)
        assert (launched, snapshot.phases["ONE"], _head(repo)) == ([], "blocked", before)
    text = f"protected_pipeline_source_write ({PROTECTED})" if bundle == "as recorded" else "which cannot be used"
    assert text in snapshot.blocker_summary


def test_an_out_of_date_plan_without_files_to_commit_is_planned_again(tmp_path, monkeypatch):
    """The roadmap was amended and the old bundle is gone. Nothing waits for its limits."""
    made = repo, roadmap, plans = _required_by_the_plan(tmp_path, monkeypatch, "execution", mode="pipeline_optional")
    monkeypatch.delenv("PHASE_LOOP_SOURCE_BUNDLE")
    _event(repo, roadmap, "blocked", blocker_class="dirty_worktree_conflict", metadata={
        "launch_request": {"action": "repair", "plan": str(plans["ONE"])}})
    roadmap.write_text(roadmap.read_text(encoding="utf-8") + "\nAmended.\n", encoding="utf-8")
    (repo / BUNDLE).unlink()
    _git(repo, "commit", "-qam", "amend the roadmap")
    _one_run(tmp_path, made, replies=["planned"])
    assert _launch_actions(repo) == ["repair", "plan"]
