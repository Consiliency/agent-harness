"""Small cases of the check of the write limits before a commit. Every launch is stubbed."""
from __future__ import annotations

import pytest

from phase_loop_runtime import plan_manifest, runner
from phase_loop_runtime.discovery import load_phase_source_bundle
from phase_loop_test_utils import commit_fixture_paths
from test_commits_within_the_limits import TEXT, _asked_for_the_plan_step, _new_plan, _without_a_plan
from test_repair_write_limits import BUNDLE, PROTECTED, _committed_file, _during_each_launch, _head, _one_run, _with_bundle, _write_bundle
from test_stale_verified_report_2789 import SCHEDULERS

OWN = "src/one.py"
WHEN = "2026-12-01T00:00:00Z"


@SCHEDULERS
@pytest.mark.parametrize("work", ["execution", "repair", "waiting", "planner"])
@pytest.mark.parametrize("owns", [PROTECTED, "docs/**", OWN])
def test_a_folder_in_place_of_a_protected_file_stops_the_phase(tmp_path, monkeypatch, scheduler, work, owns):
    if work == "planner":
        made = repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    else:
        made = repo, roadmap, plans = _with_bundle(tmp_path, monkeypatch, "repair" if work == "repair" else "execution", owns=owns)
    before, file = _head(repo), repo / PROTECTED

    def change():
        if work == "planner":
            _new_plan(repo, roadmap, plans, owns=owns)
        if file.is_file():
            file.unlink()
            file.mkdir()
            (file / "in.md").write_text("done\n", encoding="utf-8")

    _during_each_launch(monkeypatch, change)
    if work == "waiting":
        with monkeypatch.context() as patch:
            patch.setattr(runner, "_pipeline_boundary_blocker", lambda *_args, **_options: None)
            _one_run(tmp_path, made, scheduler, leaves=OWN, mode="manual", replies=["complete"])
    for _run in range(3):
        snapshot = _one_run(tmp_path, made, scheduler, leaves=OWN, replies=["planned" if work == "planner" else "uncommitted"] * 6)[1]
        assert (snapshot.phases["ONE"], _committed_file(repo), _head(repo)) == ("blocked", "protected", before)
        assert PROTECTED in snapshot.blocker_summary


def _other_roadmap(roadmap):
    other = roadmap.with_name("phase-plans-v2.md")
    other.write_bytes(roadmap.read_bytes())
    return other


def _two_plans(tmp_path, monkeypatch):
    """An older plan of the phase has the strict bundle, the newer one allows the file."""
    repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    old = _new_plan(repo, roadmap, plans, bundle=BUNDLE).rename(repo / "plans" / "phase-plan-v0-ONE.md")
    _write_bundle(repo, roadmap, repo / "bundles" / "loose.json", allowed=[PROTECTED])
    return repo, roadmap, old, _new_plan(repo, roadmap, plans, bundle="bundles/loose.json")


def test_the_stop_names_the_plan_that_refuses_the_file(tmp_path, monkeypatch):
    repo, roadmap, _old, _new = _two_plans(tmp_path, monkeypatch)
    text = _asked_for_the_plan_step(repo, roadmap, given=None)[0]["blocker_summary"]
    assert TEXT in text and str(repo) not in text and "phase-plan-v1-ONE.md" not in text
    assert text.endswith(f"must allow the file. The source bundle {BUNDLE}, which plans/phase-plan-v0-ONE.md names, does not allow it.")


@pytest.mark.parametrize("owns", [PROTECTED, OWN])
@pytest.mark.parametrize("limits", ["of the run", "of the planning"])
def test_the_stop_names_no_plan_that_allows_the_file(tmp_path, monkeypatch, limits, owns):
    """The bundle that refuses is not the one that the plans name. A plan is named only if it does not own the file."""
    repo, roadmap, plans = _without_a_plan(tmp_path, monkeypatch)
    _write_bundle(repo, roadmap, repo / "bundles" / "loose.json", allowed=[PROTECTED])
    _new_plan(repo, roadmap, plans, owns=owns, bundle="bundles/loose.json").rename(repo / "plans" / "phase-plan-v0-ONE.md")
    _new_plan(repo, roadmap, plans, bundle="bundles/loose.json")
    if limits == "of the planning":
        strict = load_phase_source_bundle(repo, BUNDLE, phase="ONE", roadmap=roadmap, limits_only=True)
        monkeypatch.setattr(runner, "_write_limits_of_the_planning", lambda *_args: (strict, ""))
        if owns == OWN:
            monkeypatch.setattr(runner, "_write_limits_of_a_started_phase", lambda *_args, **_options: (None, ""))
    text = _asked_for_the_plan_step(repo, roadmap, given=BUNDLE if limits == "of the run" else None)[0]["blocker_summary"]
    plan = "" if owns == PROTECTED else " It is not in the owned files of plans/phase-plan-v0-ONE.md."
    assert text.endswith(f"must allow the file.{plan} The source bundle {BUNDLE} does not allow it.")


@pytest.mark.parametrize("now", ["allows the file", "gone"])
def test_the_stop_says_that_an_earlier_text_of_the_bundle_counts(tmp_path, monkeypatch, now):
    repo, roadmap, _old, _new = _two_plans(tmp_path, monkeypatch)
    strict = load_phase_source_bundle(repo, BUNDLE, phase="ONE", roadmap=roadmap, limits_only=True)
    monkeypatch.setattr(runner, "_write_limits_of_a_started_phase", lambda *_args, **_options: (strict, ""))
    if now == "gone":
        (repo / BUNDLE).unlink()
    else:
        _write_bundle(repo, roadmap, repo / BUNDLE, allowed=[PROTECTED])
    text = _asked_for_the_plan_step(repo, roadmap, given=None)[0]["blocker_summary"]
    assert text.endswith("names, did not allow it when the phase started, and that counts.")


def test_the_stop_blames_no_bundle_that_allows_the_file(tmp_path, monkeypatch):
    repo, roadmap, old, _new = _two_plans(tmp_path, monkeypatch)
    _new_plan(repo, roadmap, {}, owns=OWN, bundle="bundles/loose.json").rename(old)
    _new_plan(repo, roadmap, {}, bundle="bundles/loose.json")
    text = _asked_for_the_plan_step(repo, roadmap, given=None)[0]["blocker_summary"]
    assert text.endswith("must allow the file. It is not in the owned files of plans/phase-plan-v0-ONE.md.")


def test_the_stop_of_the_only_plan_names_no_plan(tmp_path, monkeypatch):
    repo, roadmap, old, new = _two_plans(tmp_path, monkeypatch)
    old.replace(new)
    text = _asked_for_the_plan_step(repo, roadmap, given=None)[0]["blocker_summary"]
    assert TEXT in text and "phase-plan-v1-ONE.md" not in text


@pytest.mark.parametrize("case", ["counts", "another roadmap", "another phase", "orphaned", "manifest switched off"])
def test_a_plan_that_only_the_manifest_knows(tmp_path, monkeypatch, case):
    repo, roadmap, old, _new = _two_plans(tmp_path, monkeypatch)
    old.rename(repo / "plans" / "ONE.md")
    commit_fixture_paths(repo, "a roadmap of its own", _other_roadmap(roadmap))
    plan_manifest._write_manifest(repo, plan_manifest.DotfilesPlanManifest(plans=(plan_manifest.DotfilesPlanEntry(
        slug="one", file="plans/ONE.md", type="phase", status="orphaned" if case == "orphaned" else "executing", created_at=WHEN, updated_at=WHEN,
        owner_skill="a-planner", phase_alias="TWO" if case == "another phase" else "ONE", roadmap_ref=plan_manifest.DotfilesPlanRef(
            slug="roadmap", file="specs/phase-plans-v2.md" if case == "another roadmap" else "specs/phase-plans-v1.md", type="phase", status="imported")),)))
    if case == "manifest switched off":
        monkeypatch.setenv("PHASE_LOOP_MANIFEST_DISABLED", "1")
    asked = _asked_for_the_plan_step(repo, roadmap, given=None)
    assert (asked is not None) is (case == "counts")
    if asked:
        assert TEXT in asked[0]["blocker_summary"] and "which plans/ONE.md names" in asked[0]["blocker_summary"]
