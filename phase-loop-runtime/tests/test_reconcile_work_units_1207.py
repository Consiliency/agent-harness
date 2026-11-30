"""agent-harness#1207: preserve and reconstruct persisted typed work-unit state across
reconciliation, status snapshots, runner persistence, and phase-only writers while
enforcing launch-bound roadmap/phase/plan content provenance across reconciliation,
selectors, lane-wave scheduling, resume, closeout lookup, and durable attempt numbering.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from phase_loop_runtime.cli import main as cli_main
from phase_loop_runtime.events import append_event, append_work_unit_event, event_path
from phase_loop_runtime.lane_scheduler import select_ready_lane_wave
from phase_loop_runtime.maintenance import _write_state_and_handoff as maintenance_write_state_and_handoff
from phase_loop_runtime.models import (
    EPOCH_UTC_ISO,
    HarnessLaneAssignment,
    LoopEvent,
    ModelSelection,
    StateSnapshot,
    WorkUnitCloseout,
    WorkUnitEventMetadata,
    WorkUnitIdentity,
    WorkUnitState,
    utc_now,
)
from phase_loop_runtime.plan_ir import parse_phase_plan_ir
from phase_loop_runtime.provenance import event_provenance, roadmap_sha256, snapshot_provenance
from phase_loop_runtime.reconcile import reconcile, trusted_work_unit_state_for_phase
from phase_loop_runtime.runner import (
    _launch_ready_lane_wave,
    _write_state_and_handoff,
    launch_harness_lane_work_unit,
    launch_work_unit_attempt,
    record_work_unit_closeout,
    reduce_harness_lane_closeout,
    resume_work_units,
    select_next_work_unit,
    select_phase_reducer_work_unit,
    select_review_work_units,
    status_snapshot,
)
from phase_loop_runtime.state import (
    load_state,
    load_work_unit_state,
    preserve_same_roadmap_work_units,
    state_path,
    write_state,
    write_work_unit_state,
)
from phase_loop_test_utils import make_repo, provenanced_state


def _write_two_lane_plan(
    repo: Path,
    roadmap: Path,
    *,
    phase: str = "RUNNER",
    extra_note: str = "v1",
    with_review_policy: bool = False,
) -> Path:
    review_line = (
        "- `action=review`: `work_unit_kind=lane_review`, `executor=codex`, `effort=high`\n"
        if with_review_policy
        else ""
    )
    body = (
        f"# Phase Plan ({phase}) - {extra_note}\n\n"
        f"## Execution Policy\n\n"
        f"- `default`: `executor=codex`, `effort=medium`\n"
        f"{review_line}\n"
        f"## Lane Index & Dependencies\n\n"
        f"- SL-0 - Core Lane ({extra_note}); Depends on: (none); Blocks: SL-1, SL-2; Parallel-safe: no\n"
        f"- SL-1 - Follow-up Lane ({extra_note}); Depends on: SL-0; Blocks: SL-2; Parallel-safe: no\n"
        f"- SL-2 - Phase Reducer ({extra_note}); Depends on: SL-0, SL-1; Blocks: (none); Parallel-safe: no\n\n"
        f"## Lanes\n\n"
        f"### SL-0 - Core Lane ({extra_note})\n"
        f"- **Owned files**: `src/core.py`\n"
        f"- **Interfaces provided**: `core.out`\n"
        f"- **Interfaces consumed**: none\n"
        f"- **Parallel-safe**: no\n\n"
        f"### SL-1 - Follow-up Lane ({extra_note})\n"
        f"- **Owned files**: `src/follow.py`\n"
        f"- **Interfaces provided**: `follow.out`\n"
        f"- **Interfaces consumed**: `core.out`\n"
        f"- **Parallel-safe**: no\n\n"
        f"### SL-2 - Phase Reducer ({extra_note})\n"
        f"- **Owned files**: none\n"
        f"- **Interfaces provided**: `reducer.out`\n"
        f"- **Interfaces consumed**: `core.out`, `follow.out`\n"
        f"- **Parallel-safe**: no\n"
    )
    import hashlib
    import re

    m = re.fullmatch(r"phase-plans-(v[\w.-]+)\.md", roadmap.name)
    version = m.group(1) if m else "v1"
    target = repo / "plans" / f"phase-plan-{version}-{phase.upper()}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    roadmap_hash = hashlib.sha256(roadmap.read_bytes()).hexdigest()
    rel_roadmap = roadmap.resolve().relative_to(repo.resolve()).as_posix()
    target.write_text(
        "---\n"
        "phase_loop_plan_version: 1\n"
        f"phase: {phase.upper()}\n"
        f"roadmap: {rel_roadmap}\n"
        f"roadmap_sha256: {roadmap_hash}\n"
        "---\n"
        f"{body}\n"
        "\n## Acceptance Criteria\n"
        "- [ ] compatibility fixture — proven by test, falsified by fails if test fails\n",
        encoding="utf-8",
    )
    return target


def _write_second_roadmap(repo: Path, name: str = "phase-plans-v2.md", *, phase_body: str = "Second roadmap body.") -> Path:
    specs = repo / "specs"
    specs.mkdir(parents=True, exist_ok=True)
    rm = specs / name
    rm.write_text(
        f"# Roadmap {name}\n\n"
        f"### Phase 1 - Runner (RUNNER)\n\n"
        f"{phase_body}\n\n"
        f"### Phase 2 - Follow (FOLLOW)\n\n"
        f"Follow-up phase.\n",
        encoding="utf-8",
    )
    return rm


class ReconcileWorkUnits1207Test(unittest.TestCase):
    def test_reconcile_and_write_state_preserve_four_typed_work_units_and_read_only_writes_nothing(self):
        """Actual Consiliency/agent-harness#1207 reproduction: blocked/not_run simulated preview,
        accepted SL-0 and SL-1 executions, and current running SL-2 execution."""
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)
            write_state(repo, provenanced_state(repo, roadmap, {"RUNNER": "executing"}))

            preview_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="PREVIEW", attempt=1)
            preview = WorkUnitState(
                identity=preview_id,
                status="blocked",
                created_at="2026-07-01T10:00:00Z",
                updated_at="2026-07-01T10:00:00Z",
                policy={"source": "simulated_preview", "dry_run": True},
                closeout_summary={"verification_status": "not_run", "simulated": True},
                blocker={"human_required": False, "blocker_class": "preview_only", "blocker_summary": "simulated preview"},
            )
            write_work_unit_state(repo, preview, roadmap=roadmap, plan=plan)

            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl0_id, policy={"lane": "SL-0"}, artifacts={"terminal": "/tmp/sl0.json"})
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl0_id, status="complete", closeout_summary={"ok": True}),
            )

            sl1_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-1", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl1_id, policy={"lane": "SL-1"}, artifacts={"terminal": "/tmp/sl1.json"})
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl1_id, status="complete", closeout_summary={"ok": True}),
            )

            sl2_id = WorkUnitIdentity(phase="RUNNER", kind="phase_reducer", lane_id="SL-2", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl2_id, policy={"lane": "SL-2"}, artifacts={"heartbeat": "/tmp/sl2.hb"})

            before = load_work_unit_state(repo)
            self.assertEqual(len(before), 4)
            state_bytes_before = state_path(repo).read_bytes()

            observed = reconcile(repo, roadmap, read_only=True)
            # read_only=True must not touch state.json on disk.
            self.assertEqual(state_path(repo).read_bytes(), state_bytes_before)
            self.assertEqual(len(observed.work_units), 4)
            self.assertIsNotNone(observed.latest_work_unit)
            self.assertEqual(observed.latest_work_unit["work_unit_id"], sl2_id.work_unit_id)
            self.assertEqual(observed.work_units[preview_id.work_unit_id]["status"], "blocked")
            self.assertEqual(observed.work_units[sl0_id.work_unit_id]["status"], "complete")
            self.assertEqual(observed.work_units[sl1_id.work_unit_id]["status"], "complete")
            self.assertEqual(observed.work_units[sl2_id.work_unit_id]["status"], "running")
            # Provenanced lane closeouts MUST NOT promote phase status to complete or emit spurious warnings.
            self.assertNotEqual(observed.phases["RUNNER"], "complete")
            warning_reasons = [w.get("reason") for w in observed.ledger_warnings]
            self.assertNotIn("not_in_allowed_status_set", warning_reasons)
            self.assertNotIn("legacy", warning_reasons)

            # Supported reconcile -> write_state round-trip preserves all 4 units & snapshot-only artifacts.
            write_state(repo, observed)
            after = load_work_unit_state(repo)
            self.assertEqual(set(after), set(before))
            self.assertEqual(after[preview_id.work_unit_id].status, "blocked")
            self.assertEqual(after[sl0_id.work_unit_id].artifacts, {"terminal": "/tmp/sl0.json"})
            self.assertEqual(after[sl2_id.work_unit_id].status, "running")

    def test_both_reconcile_return_paths_preserve_work_units_including_verified_dirty_closeout_recovery(self):
        """Cover the early StateSnapshot return at reconcile.py (~line 380) as well as the main return."""
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap, phase="CONTRACT")

            # Record a non-human blocked phase event on Phase 0 (CONTRACT) with verified-dirty-closeout recovery metadata.
            blocked_event = LoopEvent(
                timestamp="2026-07-01T10:00:00Z",
                repo=str(repo),
                roadmap=str(roadmap),
                phase="CONTRACT",
                action="execute",
                status="blocked",
                model="gpt-5.6-terra",
                reasoning_effort="medium",
                source="test",
                blocker={
                    "human_required": False,
                    "blocker_class": "dirty_worktree_conflict",
                    "blocker_summary": "dirty after verified execute",
                    "required_human_inputs": (),
                },
                metadata={
                    "completion_dirty_worktree": {
                        "reason": "verified_dirty_closeout_recovery",
                        "dirty_paths": ["src/core.py"],
                        "phase_owned_dirty_paths": ["src/core.py"],
                        "previous_phase_owned_paths": [],
                        "unowned_dirty_paths": [],
                        "pre_existing_dirty_paths": [],
                        "phase_owned_dirty": True,
                        "verification_status": "passed",
                        "terminal_status": "complete",
                    },
                    "closeout": {
                        "closeout_mode": "commit",
                        "closeout_action": "manual",
                        "verification_status": "passed",
                        "closeout_commit": "abc123",
                    },
                    "terminal_summary": {
                        "verification_status": "passed",
                        "terminal_status": "complete",
                    },
                },
                **event_provenance(roadmap, "CONTRACT"),
            )
            append_event(repo, blocked_event)

            sl0_id = WorkUnitIdentity(phase="CONTRACT", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl0_id, artifacts={"terminal": "/tmp/sl0.json"})
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl0_id, status="complete", closeout_summary={"ok": True}),
            )

            # Trigger the early return path (clean worktree + verified dirty closeout recovery).
            with mock.patch("phase_loop_runtime.reconcile._dirty", return_value=False):
                recovered = reconcile(repo, roadmap, read_only=True)

            warning_reasons = [w.get("reason") for w in recovered.ledger_warnings]
            self.assertIn("clean_verified_dirty_closeout_recovery_superseded_nonhuman_blocker", warning_reasons)
            self.assertEqual(recovered.phases["CONTRACT"], "complete")
            self.assertIn(sl0_id.work_unit_id, recovered.work_units)
            self.assertEqual(recovered.work_units[sl0_id.work_unit_id]["status"], "complete")
            self.assertIsNotNone(recovered.latest_work_unit)
            self.assertEqual(recovered.latest_work_unit["work_unit_id"], sl0_id.work_unit_id)

    def test_event_only_reconstruction_and_provenance_rejection_through_write_state_and_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)

            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl0_id, policy={"k": "v"})
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl0_id, status="complete", closeout_summary={"ok": True}),
            )

            # Wipe state.json to simulate pre-fix state erasure.
            state_path(repo).unlink()
            reconstructed = reconcile(repo, roadmap, read_only=True)
            self.assertIn(sl0_id.work_unit_id, reconstructed.work_units)
            self.assertEqual(reconstructed.work_units[sl0_id.work_unit_id]["status"], "complete")
            self.assertEqual(reconstructed.work_units[sl0_id.work_unit_id]["provenance_status"], "verified")

            # Write reconstructed snapshot to disk, then edit plan in-place at the SAME path.
            write_state(repo, reconstructed)
            _write_two_lane_plan(repo, roadmap, extra_note="v2-edited")

            stale_reconciled = reconcile(repo, roadmap, read_only=True)
            self.assertEqual(stale_reconciled.work_units, {})
            self.assertIsNone(stale_reconciled.latest_work_unit)
            self.assertTrue(
                any(str(w.get("reason", "")).startswith("work_unit_provenance_mismatch:") for w in stale_reconciled.ledger_warnings)
            )

            # Authoritative write with preserve_disk_work_units=False must NOT restore rejected records from disk!
            _write_state_and_handoff(
                repo,
                roadmap,
                stale_reconciled,
                action="reconcile",
                results=[],
                preserve_disk_work_units=False,
            )
            disk_after = load_state(repo)
            assert disk_after is not None
            self.assertEqual(disk_after.work_units, {})
            self.assertIsNone(disk_after.latest_work_unit)

    def test_launch_under_plan_a_then_closeout_under_plan_b_does_not_upgrade_provenance(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap, extra_note="plan-A")

            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launched = launch_work_unit_attempt(repo, roadmap, plan, sl0_id)
            plan_a_sha = launched.plan_sha256
            self.assertIsNotNone(plan_a_sha)

            # Edit plan in place to plan B before attempt 1 closes out.
            _write_two_lane_plan(repo, roadmap, extra_note="plan-B")
            closed = record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl0_id, status="complete", closeout_summary={"done": True}),
            )
            # Closeout MUST carry launch plan A's digest, NOT plan B's!
            self.assertEqual(closed.plan_sha256, plan_a_sha)

            # Both reconcile and schedulers must reject attempt 1 under plan B.
            self.assertEqual(reconcile(repo, roadmap, read_only=True).work_units, {})
            nxt = select_next_work_unit(repo, plan, "RUNNER", roadmap=roadmap)
            assert nxt is not None
            self.assertEqual(nxt.identity.lane_id, "SL-0")
            # Attempt numbering must advance to 2, NEVER reusing filtered-out attempt 1!
            self.assertEqual(nxt.identity.attempt, 2)

    def test_same_path_roadmap_phase_edit_and_plan_edit_rejected_by_all_schedulers_and_resume_before_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap, extra_note="v1", with_review_policy=True)

            # Complete SL-0 and leave SL-1 human-blocked under v1.
            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl0_id)
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl0_id, status="complete", closeout_summary={"ok": True}),
            )
            sl1_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-1", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl1_id)
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(
                    identity=sl1_id,
                    status="blocked",
                    human_required=True,
                    blocker_class="product_decision_missing",
                    blocker_summary="old blocker",
                ),
            )

            # Edit ONLY the RUNNER phase block in the roadmap (plan bytes unchanged!).
            original_rm = roadmap.read_text(encoding="utf-8")
            roadmap.write_text(original_rm + "\nAmended RUNNER requirement.\n", encoding="utf-8")

            # Without calling reconcile() or status() first, ALL selectors + resume + lane-wave must reject stale state!
            nxt = select_next_work_unit(repo, plan, "RUNNER", roadmap=roadmap)
            assert nxt is not None
            self.assertEqual(nxt.identity.lane_id, "SL-0")
            self.assertEqual(nxt.identity.attempt, 2)

            self.assertEqual(select_review_work_units(repo, plan, "RUNNER", roadmap=roadmap), ())
            self.assertIsNone(select_phase_reducer_work_unit(repo, plan, "RUNNER", roadmap=roadmap))

            resumed = resume_work_units(repo, roadmap, plan, "RUNNER")
            assert resumed is not None
            # Must NOT return the stale SL-1 human blocker; falls back to fresh SL-0 attempt 2!
            self.assertEqual(resumed.identity.lane_id, "SL-0")
            self.assertEqual(resumed.identity.attempt, 2)

            # Also verify trusted_work_unit_state_for_phase rejects when plan is missing (deleted) fail-closed.
            roadmap.write_text(original_rm, encoding="utf-8")
            self.assertIn(sl0_id.work_unit_id, trusted_work_unit_state_for_phase(repo, "RUNNER", roadmap=roadmap, plan=plan))
            plan.unlink()
            self.assertEqual(trusted_work_unit_state_for_phase(repo, "RUNNER", roadmap=roadmap), {})

    def test_unrelated_phase_roadmap_edit_preserves_terminal_unit_but_invalidates_active_unit(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = _write_second_roadmap(repo, "phase-plans-v2.md")
            plan = _write_two_lane_plan(repo, roadmap, extra_note="v1")

            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl0_id)
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl0_id, status="complete", closeout_summary={"ok": True}),
            )
            sl1_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-1", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl1_id)

            # Edit Phase 2 (FOLLOW), leaving Phase 1 (RUNNER) block and plan bytes intact.
            roadmap.write_text(
                roadmap.read_text(encoding="utf-8").replace("Follow-up phase.", "Updated follow-up phase."),
                encoding="utf-8",
            )
            obs = reconcile(repo, roadmap, read_only=True)
            self.assertIn(sl0_id.work_unit_id, obs.work_units)
            self.assertEqual(obs.work_units[sl0_id.work_unit_id]["status"], "complete")
            # Active running unit checks roadmap_sha256 -> rejected on roadmap change.
            self.assertNotIn(sl1_id.work_unit_id, obs.work_units)

    def test_orphan_closeout_and_legacy_unprovenanced_visible_but_never_scheduler_trusted(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)

            # Orphan closeout (no prior launch record).
            orphan_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            orphan = record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=orphan_id, status="complete", closeout_summary={"ok": True}),
            )
            self.assertEqual(orphan.provenance_status, "legacy_unprovenanced")
            self.assertIsNone(orphan.phase_sha256)
            self.assertIsNone(orphan.plan_sha256)

            # Visible on disk and in reconcile, NEVER scheduler-trusted before OR after reconcile!
            self.assertIn(orphan_id.work_unit_id, load_work_unit_state(repo))
            nxt_before = select_next_work_unit(repo, plan, "RUNNER", roadmap=roadmap)
            assert nxt_before is not None
            self.assertEqual(nxt_before.identity.lane_id, "SL-0")
            self.assertEqual(nxt_before.identity.attempt, 2)

            ir = parse_phase_plan_ir(plan)
            wave_decision = select_ready_lane_wave(ir, load_work_unit_state(repo))
            self.assertNotIn("SL-0", wave_decision.completed_lane_ids)

            obs = reconcile(repo, roadmap, read_only=True)
            self.assertIn(orphan_id.work_unit_id, obs.work_units)
            self.assertEqual(obs.work_units[orphan_id.work_unit_id]["provenance_status"], "legacy_unprovenanced")
            write_state(repo, obs)
            nxt_after = select_next_work_unit(repo, plan, "RUNNER", roadmap=roadmap)
            assert nxt_after is not None
            self.assertEqual(nxt_after.identity.lane_id, "SL-0")

            # Also verify event-only legacy unprovenanced event (v0.7.21 shape without digests).
            state_path(repo).unlink()
            obs_events = reconcile(repo, roadmap, read_only=True)
            self.assertIn(orphan_id.work_unit_id, obs_events.work_units)
            self.assertEqual(obs_events.work_units[orphan_id.work_unit_id]["provenance_status"], "legacy_unprovenanced")
            self.assertTrue(any(w.get("reason") == "work_unit_legacy_unprovenanced" for w in obs_events.ledger_warnings))

    def test_cross_roadmap_collision_on_closeout_lane_wave_and_selectors_isolated(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            rm_a = repo / "specs" / "phase-plans-v1.md"
            rm_b = _write_second_roadmap(repo, "phase-plans-v2.md")
            plan_a = _write_two_lane_plan(repo, rm_a, extra_note="rmA")
            plan_b = _write_two_lane_plan(repo, rm_b, extra_note="rmB")

            # Seed roadmap B with attempt 5 in state.json and events.jsonl.
            b_att5 = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=5)
            launch_work_unit_attempt(repo, rm_b, plan_b, b_att5, policy={"plan": str(plan_b), "from": "rmB"}, artifacts={"secret_b": "/tmp/b"})

            # Selector on roadmap A must ignore roadmap B's attempt 5 and allocate attempt 1!
            sel_a = select_next_work_unit(repo, plan_a, "RUNNER")
            assert sel_a is not None
            self.assertEqual(sel_a.identity.attempt, 1)

            # Lane-wave on roadmap A must also ignore roadmap B's attempt 5 in state.json and allocate attempt 1!
            selection = ModelSelection(profile="execute", model="gpt-5.6-terra", effort="medium", source="test")
            wave_result = _launch_ready_lane_wave(
                repo=repo,
                roadmap=rm_a,
                plan=plan_a,
                phase="RUNNER",
                mode="serialized",
                action="execute",
                selection=selection,
                dry_run=True,
            )
            self.assertEqual(wave_result["event"].metadata["lane_scheduler"]["launched_work_units"][0]["identity"]["attempt"], 1)

            # Same-ID collision: attempt 1 launched on roadmap A, then closeout called for roadmap B with SAME ID!
            a_att1 = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, rm_a, plan_a, a_att1, policy={"plan": str(plan_a), "owner": "rmA"}, artifacts={"a_only": "/tmp/a"})
            b_closeout = record_work_unit_closeout(
                repo,
                rm_b,
                WorkUnitCloseout(identity=a_att1, status="complete", closeout_summary={"note": "rmB-orphan"}),
            )
            # Must NOT inherit roadmap A's policy, artifacts, or digests!
            self.assertEqual(b_closeout.policy, {})
            self.assertEqual(b_closeout.artifacts, {})
            self.assertIsNone(b_closeout.plan_sha256)
            self.assertEqual(b_closeout.provenance_status, "legacy_unprovenanced")
            # Reconcile on roadmap B keeps it visible as legacy_unprovenanced; scheduler rejects it.
            obs_b = reconcile(repo, rm_b, read_only=True)
            self.assertIn(a_att1.work_unit_id, obs_b.work_units)
            self.assertEqual(obs_b.work_units[a_att1.work_unit_id]["provenance_status"], "legacy_unprovenanced")
            self.assertEqual(trusted_work_unit_state_for_phase(repo, "RUNNER", roadmap=rm_b, plan=plan_b), {})

    def test_harness_lane_launcher_allocates_attempt_2_after_reconcile_drops_stale_attempt_1(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap, extra_note="v1")

            att1 = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, att1)

            # Edit plan and write reconciled state (removing stale attempt 1 from state.json, while events.jsonl keeps it).
            _write_two_lane_plan(repo, roadmap, extra_note="v2")
            write_state(repo, reconcile(repo, roadmap))
            self.assertEqual(load_work_unit_state(repo), {})

            assignment = HarnessLaneAssignment(
                phase="RUNNER",
                lane_id="SL-0",
                work_unit_kind="lane_execute",
                prompt_kind="implementation",
                owned_files=("src/core.py",),
            )
            launched = launch_harness_lane_work_unit(
                repo=repo,
                roadmap=roadmap,
                plan=plan,
                assignment=assignment,
                dry_run=True,
            )
            self.assertEqual(launched["state"]["identity"]["attempt"], 2)
            # Late closeout for old attempt 1 cannot inherit attempt 2's provenance!
            late_closeout = record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=att1, status="complete", closeout_summary={"late": True}),
            )
            self.assertEqual(late_closeout.provenance_status, "legacy_unprovenanced")
            self.assertIsNone(late_closeout.plan_sha256)
            self.assertEqual(load_work_unit_state(repo)["RUNNER.lane_execute.SL-0.2"].identity.attempt, 2)

    def test_same_second_closeouts_blocker_clearing_explicit_empty_summary_and_delayed_launch_precedence(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)
            prov = event_provenance(roadmap, "RUNNER")
            wu_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            t0 = "2026-07-01T12:00:00Z"

            # Snapshot has human-blocked state with non-empty closeout_summary and snapshot-only artifacts.
            initial = WorkUnitState(
                identity=wu_id,
                status="blocked",
                created_at=t0,
                updated_at=t0,
                parent_phase_event_id="evt-parent-1",
                policy={"lane": "SL-0"},
                artifacts={"custom_log": "/tmp/custom.log"},
                closeout_summary={"old_key": "old_val"},
                blocker={"human_required": True, "blocker_class": "human_decision", "blocker_summary": "need human"},
                human_required=True,
                roadmap_sha256=str(prov["roadmap_sha256"]),
                phase_sha256=str(prov["phase_sha256"]),
                plan_sha256=None,
                provenance_status="verified",
            )
            write_work_unit_state(repo, initial, roadmap=roadmap, plan=plan, stamp_provenance=True)
            stored_plan_sha = load_work_unit_state(repo)[wu_id.work_unit_id].plan_sha256

            # 1. Same-second closeout: non-human blocked with explicit empty closeout_summary={} clears human_required & summary.
            append_work_unit_event(
                repo,
                WorkUnitEventMetadata(
                    identity=wu_id,
                    status="blocked",
                    event_type="closeout",
                    timestamp=t0,
                    closeout_summary={},
                    blocker=None,
                ),
                roadmap=roadmap,
                roadmap_sha256=str(prov["roadmap_sha256"]),
                phase_sha256=str(prov["phase_sha256"]),
                plan_sha256=stored_plan_sha,
                stamp_provenance=False,
            )
            # 2. Delayed earlier-stage launch event appended AFTER closeout with a later timestamp must NOT regress status!
            append_work_unit_event(
                repo,
                WorkUnitEventMetadata(
                    identity=wu_id,
                    status="running",
                    event_type="launch",
                    timestamp="2026-07-01T12:00:05Z",
                    launch_metadata={"policy": {"late_launch": True}},
                ),
                roadmap=roadmap,
                roadmap_sha256=str(prov["roadmap_sha256"]),
                phase_sha256=str(prov["phase_sha256"]),
                plan_sha256=stored_plan_sha,
                stamp_provenance=False,
            )

            # With snapshot present:
            obs = reconcile(repo, roadmap, read_only=True)
            rec = obs.work_units[wu_id.work_unit_id]
            self.assertEqual(rec["status"], "blocked")
            self.assertFalse(rec["human_required"])
            self.assertNotIn("blocker", rec)
            self.assertEqual(rec["closeout_summary"], {})
            # Snapshot-only fields preserved!
            self.assertEqual(rec["parent_phase_event_id"], "evt-parent-1")
            self.assertEqual(rec["artifacts"], {"custom_log": "/tmp/custom.log"})

            # Without snapshot (event-only fold): delayed launch still cannot regress closeout!
            state_path(repo).unlink()
            obs_no_snap = reconcile(repo, roadmap, read_only=True)
            rec_no_snap = obs_no_snap.work_units[wu_id.work_unit_id]
            self.assertEqual(rec_no_snap["status"], "blocked")
            self.assertFalse(rec_no_snap["human_required"])
            self.assertEqual(rec_no_snap["closeout_summary"], {})

            # Same-second blocked -> complete closeout transition (same status rank).
            append_work_unit_event(
                repo,
                WorkUnitEventMetadata(
                    identity=wu_id,
                    status="complete",
                    event_type="closeout",
                    timestamp=t0,
                    closeout_summary={"verified": True},
                ),
                roadmap=roadmap,
                roadmap_sha256=str(prov["roadmap_sha256"]),
                phase_sha256=str(prov["phase_sha256"]),
                plan_sha256=stored_plan_sha,
                stamp_provenance=False,
            )
            obs_complete = reconcile(repo, roadmap, read_only=True)
            self.assertEqual(obs_complete.work_units[wu_id.work_unit_id]["status"], "complete")
            self.assertEqual(obs_complete.work_units[wu_id.work_unit_id]["closeout_summary"], {"verified": True})

    def test_missing_and_malformed_timestamps_idempotent_across_writes_and_non_dict_metadata_guarded(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            _write_two_lane_plan(repo, roadmap)
            write_state(repo, provenanced_state(repo, roadmap, {"RUNNER": "executing"}))

            # Inject snapshot record with missing timestamps + valid event with malformed timestamp and non-dict metadata.
            raw_state = json.loads(state_path(repo).read_text(encoding="utf-8"))
            raw_state["work_units"] = {
                "RUNNER.lane_execute.SL-0.1": {
                    "identity": {"phase": "RUNNER", "kind": "lane_execute", "lane_id": "SL-0", "attempt": 1},
                    "status": "running",
                }
            }
            state_path(repo).write_text(json.dumps(raw_state, indent=2) + "\n", encoding="utf-8")

            # Loaded snapshot must NOT inject wall-clock time!
            loaded = load_work_unit_state(repo)["RUNNER.lane_execute.SL-0.1"]
            self.assertEqual(loaded.created_at, EPOCH_UTC_ISO)
            self.assertEqual(loaded.updated_at, EPOCH_UTC_ISO)

            # Append malformed/non-dict metadata work_unit events and missing-timestamp event.
            ev_file = event_path(repo)
            ev_file.parent.mkdir(parents=True, exist_ok=True)
            with ev_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "event_kind": "work_unit",
                    "action": "work_unit",
                    "repo": str(repo),
                    "roadmap": str(roadmap),
                    "phase": "RUNNER",
                    "status": "running",
                    "metadata": "not-a-dict",
                    "work_unit": "not-a-dict",
                }) + "\n")
                fh.write(json.dumps({
                    "event_kind": "work_unit",
                    "action": "work_unit",
                    "event_type": "launch",
                    "timestamp": "not-a-valid-iso-timestamp",
                    "repo": str(repo),
                    "roadmap": str(roadmap),
                    "phase": "RUNNER",
                    "status": "running",
                    "work_unit": {
                        "phase": "RUNNER",
                        "kind": "lane_execute",
                        "lane_id": "SL-1",
                        "attempt": 1,
                        "status": "running",
                        "launch_metadata": "not-a-dict",
                    },
                }) + "\n")

            first = reconcile(repo, roadmap, read_only=True)
            write_state(repo, first)
            second = reconcile(repo, roadmap, read_only=True)
            self.assertEqual(first.work_units, second.work_units)
            self.assertEqual(first.latest_work_unit, second.latest_work_unit)
            self.assertEqual(second.work_units["RUNNER.lane_execute.SL-1.1"]["created_at"], EPOCH_UTC_ISO)

    def test_relocation_relative_paths_blank_stored_roadmap_and_direct_phase_writers(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = make_repo(root / "orig")
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)

            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, plan, sl0_id, artifacts={"custom": "/tmp/keep.me"})

            # 1. status_snapshot preserves work_units and latest_work_unit.
            snap_status = status_snapshot(repo, roadmap, read_only=True)
            self.assertIn(sl0_id.work_unit_id, snap_status.work_units)
            self.assertEqual(snap_status.latest_work_unit["work_unit_id"], sl0_id.work_unit_id)

            # 2. Direct phase-only writers (cli execute missing --output, maintenance._write_state_and_handoff) preserve snapshot-only artifacts.
            rc = cli_main(["--repo", str(repo), "--roadmap", str(roadmap), "execute", "RUNNER"])
            self.assertEqual(rc, 1)
            self.assertEqual(load_work_unit_state(repo)[sl0_id.work_unit_id].artifacts, {"custom": "/tmp/keep.me"})

            maint_snap = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases={"RUNNER": "executing"},
                current_phase="RUNNER",
                last_action="maintain-skills",
                **snapshot_provenance(roadmap),
            )
            maintenance_write_state_and_handoff(repo, roadmap, maint_snap, results=[])
            self.assertEqual(load_work_unit_state(repo)[sl0_id.work_unit_id].artifacts, {"custom": "/tmp/keep.me"})

            # 3. Default preserve_same_roadmap_work_units(repo, snapshot) with string snapshot.roadmap (absolute & relative).
            rel_snap = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap="specs/phase-plans-v1.md",
                phases={"RUNNER": "executing"},
                current_phase="RUNNER",
                last_action="status",
            )
            preserved = preserve_same_roadmap_work_units(repo, rel_snap)
            self.assertIn(sl0_id.work_unit_id, preserved.work_units)

            # 4. Relative stored roadmap in state.json matches absolute target roadmap.
            raw = json.loads(state_path(repo).read_text(encoding="utf-8"))
            raw["roadmap"] = "specs/phase-plans-v1.md"
            state_path(repo).write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
            abs_snap = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases={"RUNNER": "executing"},
                current_phase="RUNNER",
                last_action="status",
            )
            self.assertIn(sl0_id.work_unit_id, preserve_same_roadmap_work_units(repo, abs_snap).work_units)

            # 5. Blank stored roadmap fails closed when write_work_unit_state supplies an explicit roadmap.
            raw["roadmap"] = ""
            state_path(repo).write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
            sl1_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-1", attempt=1)
            write_work_unit_state(repo, WorkUnitState(identity=sl1_id, status="running"), roadmap=roadmap)
            after_blank = load_work_unit_state(repo)
            self.assertNotIn(sl0_id.work_unit_id, after_blank)
            self.assertIn(sl1_id.work_unit_id, after_blank)

            # 6. Relocation portability: copy repo to a new root -> reconcile preserves provenanced work units!
            relocated = root / "moved"
            shutil.copytree(repo, relocated)
            relocated_rm = relocated / "specs" / "phase-plans-v1.md"
            obs_moved = reconcile(relocated, relocated_rm, read_only=True)
            self.assertIn(sl1_id.work_unit_id, obs_moved.work_units)
            self.assertTrue(any(w.get("reason") == "repo_relocated" for w in obs_moved.ledger_warnings))

    def test_pre_upgrade_unprovenanced_snapshot_does_not_grant_completion_before_or_after_reconcile(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)

            # Pre-upgrade snapshot: same roadmap, complete SL-0 record with NO per-unit digests
            # and NO provenance_status marker.
            sl0_id = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            raw_unit = WorkUnitState(identity=sl0_id, status="complete").to_json()
            for key in ("roadmap_sha256", "phase_sha256", "plan_sha256", "provenance_status"):
                raw_unit.pop(key, None)
            pre_upgrade = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases={"RUNNER": "executing"},
                current_phase="RUNNER",
                last_action="execute",
                work_units={sl0_id.work_unit_id: raw_unit},
                latest_work_unit=raw_unit,
                **snapshot_provenance(roadmap),
            )
            write_state(repo, pre_upgrade)

            # Before reconcile: scheduler must NOT trust unprovenanced completion or unlock SL-1.
            before_sel = select_next_work_unit(repo, plan, "RUNNER", roadmap=roadmap)
            self.assertEqual(before_sel.identity.lane_id, "SL-0")
            self.assertEqual(before_sel.identity.kind, "lane_execute")
            self.assertEqual(before_sel.identity.attempt, 2)

            # Reconcile preserves visibility but marks the record legacy_unprovenanced.
            reconciled = reconcile(repo, roadmap)
            self.assertIn(sl0_id.work_unit_id, reconciled.work_units)
            self.assertEqual(
                reconciled.work_units[sl0_id.work_unit_id].get("provenance_status"),
                "legacy_unprovenanced",
            )
            self.assertTrue(
                any(w.get("reason") == "work_unit_legacy_unprovenanced" for w in reconciled.ledger_warnings)
            )

            # After reconcile: SL-0 remains eligible for execution and SL-1 stays locked.
            after_sel = select_next_work_unit(repo, plan, "RUNNER", roadmap=roadmap)
            self.assertEqual(after_sel.identity.lane_id, "SL-0")
            self.assertEqual(after_sel.identity.kind, "lane_execute")
            self.assertEqual(after_sel.identity.attempt, 2)

            # Pairing the legacy complete snapshot with an earlier unprovenanced launch event
            # (taking the later-snapshot merge branch) must ALSO emit work_unit_legacy_unprovenanced once.
            ev_file = event_path(repo)
            ev_file.parent.mkdir(parents=True, exist_ok=True)
            with ev_file.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "event_kind": "work_unit",
                            "action": "work_unit",
                            "event_type": "launch",
                            "timestamp": "2026-01-01T00:00:00Z",
                            "repo": str(repo),
                            "roadmap": str(roadmap),
                            "phase": "RUNNER",
                            "status": "running",
                            "work_unit": {
                                "phase": "RUNNER",
                                "kind": "lane_execute",
                                "lane_id": "SL-0",
                                "attempt": 1,
                                "status": "running",
                            },
                        }
                    )
                    + "\n"
                )
            reconciled_paired = reconcile(repo, roadmap)
            self.assertEqual(reconciled_paired.work_units[sl0_id.work_unit_id]["status"], "complete")
            self.assertEqual(
                reconciled_paired.work_units[sl0_id.work_unit_id]["provenance_status"],
                "legacy_unprovenanced",
            )
            legacy_warnings = [
                w for w in reconciled_paired.ledger_warnings if w.get("reason") == "work_unit_legacy_unprovenanced"
            ]
            self.assertEqual(len(legacy_warnings), 1)

    def test_unrelated_phase_edit_preserves_terminal_units_for_suffixed_and_manifest_plans(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v32-VISUALPARITY.md"
            roadmap.write_text(
                "# Visual Parity Roadmap\n\n"
                "### Phase 1 - Visual Parity (SL-1)\n"
                "- Goal: parity slice one\n\n"
                "### Phase 2 - Custom Manifest Slice (CUST)\n"
                "- Goal: custom manifest plan slice\n\n"
                "### Phase 3 - Unrelated Later Phase (LATER)\n"
                "- Goal: original later text\n",
                encoding="utf-8",
            )
            initial_rm_sha = roadmap_sha256(roadmap)

            lane_body = (
                "## Lane Index & Dependencies\n\n"
                "- SL-0 - Core Lane; Depends on: (none); Blocks: (none); Parallel-safe: no\n\n"
                "## Lanes\n\n"
                "### SL-0 - Core Lane\n"
                "- **Owned files**: `src/core.py`\n"
                "- **Interfaces provided**: `core.out`\n"
                "- **Interfaces consumed**: none\n"
                "- **Parallel-safe**: no\n"
            )

            # 1. Suffixed roadmap exact-filename plan: PLAN_RE group(2) would be VISUALPARITY-SL-1, not SL-1.
            sl1_plan = repo / "plans" / "phase-plan-v32-VISUALPARITY-SL-1.md"
            sl1_plan.parent.mkdir(parents=True, exist_ok=True)
            sl1_plan.write_text(
                "---\n"
                "phase_loop_plan_version: 1\n"
                "phase: SL-1\n"
                "roadmap: specs/phase-plans-v32-VISUALPARITY.md\n"
                f"roadmap_sha256: {initial_rm_sha}\n"
                "---\n\n"
                "# Phase Plan (SL-1)\n\n"
                + lane_body,
                encoding="utf-8",
            )

            # 2. Manifest-backed plan with a non-standard filename.
            cust_plan = repo / "plans" / "custom-manifest-cust.md"
            cust_plan.write_text(
                "---\n"
                "phase_loop_plan_version: 1\n"
                "phase: CUST\n"
                "roadmap: specs/phase-plans-v32-VISUALPARITY.md\n"
                f"roadmap_sha256: {initial_rm_sha}\n"
                "---\n\n"
                "# Phase Plan (CUST)\n\n"
                + lane_body,
                encoding="utf-8",
            )
            manifest_file = repo / "plans" / "manifest.json"
            manifest_file.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "plans": [
                            {
                                "slug": "custom-manifest-cust",
                                "file": "plans/custom-manifest-cust.md",
                                "type": "phase",
                                "phase_alias": "CUST",
                                "status": "committed",
                                "created_at": "2026-11-30T00:00:00Z",
                                "updated_at": "2026-11-30T00:00:00Z",
                                "owner_skill": "codex-phase-planner",
                                "if_gates_produced": [],
                                "lanes": [],
                                "lifecycle": [],
                                "roadmap_ref": {
                                    "slug": "phase-plans-v32-VISUALPARITY",
                                    "file": "specs/phase-plans-v32-VISUALPARITY.md",
                                    "type": "roadmap",
                                    "status": "committed",
                                },
                            }
                        ],
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            sl1_wu = WorkUnitIdentity(phase="SL-1", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, sl1_plan, sl1_wu)
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=sl1_wu, status="complete", closeout_summary={"ok": True}),
            )

            cust_wu = WorkUnitIdentity(phase="CUST", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(repo, roadmap, cust_plan, cust_wu)
            record_work_unit_closeout(
                repo,
                roadmap,
                WorkUnitCloseout(identity=cust_wu, status="complete", closeout_summary={"ok": True}),
            )

            # Edit only the unrelated LATER phase -> whole-roadmap sha256 changes, SL-1 & CUST stay unchanged.
            roadmap.write_text(
                roadmap.read_text(encoding="utf-8").replace("original later text", "updated later text"),
                encoding="utf-8",
            )

            reconciled = reconcile(repo, roadmap)
            self.assertIn(sl1_wu.work_unit_id, reconciled.work_units)
            self.assertEqual(reconciled.work_units[sl1_wu.work_unit_id]["provenance_status"], "verified")
            self.assertIn(cust_wu.work_unit_id, reconciled.work_units)
            self.assertEqual(reconciled.work_units[cust_wu.work_unit_id]["provenance_status"], "verified")
            self.assertFalse(
                any("plan_missing" in str(w.get("reason", "")) for w in reconciled.ledger_warnings)
            )

    def test_reduce_harness_lane_closeout_completes_allocated_retry_attempt_after_reconcile(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)
            assignment = HarnessLaneAssignment(
                phase="RUNNER",
                lane_id="SL-0",
                work_unit_kind="lane_execute",
                prompt_kind="implementation",
                owned_files=("src/core.py",),
            )

            # Launch attempt 1, then edit the plan and reconcile so stale attempt 1 is pruned from snapshot.
            first_launch = launch_harness_lane_work_unit(
                repo=repo,
                roadmap=roadmap,
                plan=plan,
                assignment=assignment,
                executor="codex",
                dry_run=True,
            )
            self.assertEqual(first_launch["state"]["identity"]["attempt"], 1)

            plan = _write_two_lane_plan(repo, roadmap, extra_note="v2-edited")
            reconciled = reconcile(repo, roadmap)
            write_state(repo, reconciled)
            self.assertNotIn("RUNNER.lane_execute.SL-0.1", reconciled.work_units)

            # Relaunch allocates durable attempt 2 (ledger still contains attempt 1).
            second_launch = launch_harness_lane_work_unit(
                repo=repo,
                roadmap=roadmap,
                plan=plan,
                assignment=assignment,
                executor="codex",
                dry_run=True,
            )
            self.assertEqual(second_launch["state"]["identity"]["attempt"], 2)

            # Default reduce_harness_lane_closeout(repo, roadmap, assignment) must complete
            # active attempt 2 (verified provenance), NOT create an orphan attempt 1.
            reduced = reduce_harness_lane_closeout(repo, roadmap, assignment)
            self.assertEqual(reduced.identity.attempt, 2)
            self.assertEqual(reduced.status, "complete")
            self.assertEqual(reduced.provenance_status, "verified")
            loaded = load_work_unit_state(repo, roadmap=roadmap)
            self.assertNotIn("RUNNER.lane_execute.SL-0.1", loaded)
            self.assertEqual(loaded["RUNNER.lane_execute.SL-0.2"].status, "complete")

            # Explicit identity= parameter also completes the targeted durable attempt.
            third_launch = launch_harness_lane_work_unit(
                repo=repo,
                roadmap=roadmap,
                plan=plan,
                assignment=assignment,
                executor="codex",
                dry_run=True,
            )
            third_id = WorkUnitIdentity.from_json(third_launch["state"]["identity"])
            self.assertEqual(third_id.attempt, 3)
            reduced_explicit = reduce_harness_lane_closeout(
                repo, roadmap, assignment, identity=third_id
            )
            self.assertEqual(reduced_explicit.identity.attempt, 3)
            self.assertEqual(reduced_explicit.status, "complete")
            self.assertEqual(reduced_explicit.provenance_status, "verified")

    def test_reconcile_restores_artifacts_and_prevents_repeated_supersede_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(Path(tmp))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)
            hb_path = repo / ".phase-loop" / "runs" / "wu-hb.json"
            term_path = repo / ".phase-loop" / "runs" / "wu-term.json"
            log_path = repo / ".phase-loop" / "runs" / "wu.log"
            hb_path.parent.mkdir(parents=True, exist_ok=True)
            # Start with a stale heartbeat so first resume supersedes attempt 1.
            hb_path.write_text('{"ts": "old"}\n', encoding="utf-8")
            old_ts = time.time() - 7200
            os.utime(hb_path, (old_ts, old_ts))

            identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            launch_work_unit_attempt(
                repo,
                roadmap,
                plan,
                identity,
                policy={"executor": "codex"},
                artifacts={
                    "heartbeat": str(hb_path),
                    "terminal": str(term_path),
                    "log": str(log_path),
                },
            )
            # Delete state.json so reconcile must reconstruct attempt 1 strictly from events.
            state_path(repo).unlink()
            reconciled = reconcile(repo, roadmap)
            write_state(repo, reconciled)
            loaded = load_work_unit_state(repo, roadmap=roadmap)
            rec = loaded["RUNNER.lane_execute.SL-0.1"]
            self.assertEqual(
                rec.artifacts,
                {
                    "heartbeat": str(hb_path),
                    "terminal": str(term_path),
                    "log": str(log_path),
                },
            )
            self.assertEqual(rec.heartbeat_path, str(hb_path))
            self.assertEqual(rec.terminal_summary_path, str(term_path))

            # First resume supersedes stale attempt 1 and launches attempt 2 with restored artifacts.
            resumed = resume_work_units(repo, roadmap, plan, "RUNNER", stale_heartbeat_seconds=600)
            self.assertIsNotNone(resumed)
            assert resumed is not None
            self.assertEqual(resumed.identity.attempt, 2)
            self.assertEqual(resumed.heartbeat_path, str(hb_path))
            self.assertEqual(resumed.terminal_summary_path, str(term_path))
            self.assertEqual(resumed.artifacts.get("log"), str(log_path))

            # Refresh the heartbeat; a second resume must keep attempt 2 running (not supersede it).
            now_ts = time.time()
            os.utime(hb_path, (now_ts, now_ts))
            second_resume = resume_work_units(repo, roadmap, plan, "RUNNER", stale_heartbeat_seconds=600)
            self.assertIsNotNone(second_resume)
            assert second_resume is not None
            self.assertEqual(second_resume.identity.attempt, 2)
            self.assertEqual(second_resume.status, "running")

    def test_reconcile_legacy_launch_event_without_artifacts_synthesizes_heartbeat_and_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(Path(tmp))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = _write_two_lane_plan(repo, roadmap)
            hb_path = repo / ".phase-loop" / "runs" / "legacy-hb.json"
            term_path = repo / ".phase-loop" / "runs" / "legacy-term.json"
            hb_path.parent.mkdir(parents=True, exist_ok=True)
            hb_path.write_text('{"ts": "old"}\n', encoding="utf-8")
            old_ts = time.time() - 7200
            os.utime(hb_path, (old_ts, old_ts))

            identity = WorkUnitIdentity(phase="RUNNER", kind="lane_execute", lane_id="SL-0", attempt=1)
            # Emit a pre-fix launch event carrying only heartbeat_path + terminal_summary_path (no artifacts dict).
            append_work_unit_event(
                repo,
                WorkUnitEventMetadata(
                    identity=identity,
                    status="running",
                    event_type="launch",
                    launch_metadata={"plan": str(plan), "policy": {"executor": "codex"}},
                    heartbeat_path=str(hb_path),
                    terminal_summary_path=str(term_path),
                ),
                roadmap=roadmap,
                plan=plan,
            )
            reconciled = reconcile(repo, roadmap)
            write_state(repo, reconciled)
            loaded = load_work_unit_state(repo, roadmap=roadmap)
            rec = loaded["RUNNER.lane_execute.SL-0.1"]
            self.assertEqual(
                rec.artifacts,
                {"heartbeat": str(hb_path), "terminal": str(term_path)},
            )

            resumed = resume_work_units(repo, roadmap, plan, "RUNNER", stale_heartbeat_seconds=600)
            self.assertIsNotNone(resumed)
            assert resumed is not None
            self.assertEqual(resumed.identity.attempt, 2)
            self.assertEqual(resumed.heartbeat_path, str(hb_path))
            self.assertEqual(resumed.terminal_summary_path, str(term_path))

            now_ts = time.time()
            os.utime(hb_path, (now_ts, now_ts))
            second_resume = resume_work_units(repo, roadmap, plan, "RUNNER", stale_heartbeat_seconds=600)
            self.assertIsNotNone(second_resume)
            assert second_resume is not None
            self.assertEqual(second_resume.identity.attempt, 2)
            self.assertEqual(second_resume.status, "running")


if __name__ == "__main__":
    unittest.main()
