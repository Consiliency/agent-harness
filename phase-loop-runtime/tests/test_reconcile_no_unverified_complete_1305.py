"""Regression tests for Consiliency/agent-harness#1305.

A bare `phase-loop reconcile --phase <P>` (no `--verification-status passed`,
no `--to-status planned`) must never mark an unverified phase `complete` with
`verification_status=not_run`.
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phase_loop_test_utils import (
    commit_fixture_paths,
    make_repo,
    write_named_roadmap,
    write_phase_plan,
)
from phase_loop_runtime.cli import main
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.models import LoopEvent, utc_now
from phase_loop_runtime.provenance import event_provenance
from phase_loop_runtime.reconcile import reconcile
from phase_loop_runtime.verification_evidence import run_verification


def _run(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = main(argv)
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, stdout.getvalue(), stderr.getvalue()


class ReconcileNoUnverifiedComplete1305Test(unittest.TestCase):
    def _make_repo(self, td: str, *, with_plan: bool = True) -> tuple[Path, Path]:
        repo = make_repo(Path(td))
        roadmap = write_named_roadmap(repo, (("SIDSCHEMA", "Sid Schema"), ("NEXT", "Next")))
        commit_fixture_paths(repo, "add roadmap", roadmap)
        if with_plan:
            plan = write_phase_plan(repo, "SIDSCHEMA", roadmap)
            commit_fixture_paths(repo, "add sidschema plan", plan)
        return repo, roadmap

    def _append_dirty_blocked_closeout(self, repo: Path, roadmap: Path) -> None:
        event = LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase="SIDSCHEMA",
            action="execute",
            status="blocked",
            model="gpt-5.6-sol",
            reasoning_effort="medium",
            source="fixture",
            blocker={
                "human_required": False,
                "blocker_class": "dirty_worktree_conflict",
                "blocker_summary": "unowned steering edit left tree dirty before implementation",
                "required_human_inputs": (),
                "access_attempts": (),
            },
            metadata={
                "terminal_summary": {
                    "terminal_status": "blocked",
                    "verification_status": "not_run",
                    "dirty_paths": ["specs/phase-plans-v1.md"],
                    "phase_owned_dirty": False,
                    "phase_owned_dirty_paths": [],
                },
            },
            **event_provenance(roadmap, "SIDSCHEMA"),
        )
        append_event(repo, event)

    def test_bare_reconcile_on_cleaned_blocked_phase_refuses_and_directs_planned_recovery(self):
        """Exact Consiliency/agent-harness#1305 repro: planned -> blocked dirty closeout ->
        clean commit -> bare `reconcile --phase SIDSCHEMA` refuses instead of marking complete."""
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = self._make_repo(td, with_plan=True)
            self._append_dirty_blocked_closeout(repo, roadmap)
            # Clean tree commit (e.g. operator committed unrelated note) while phase remains blocked.
            note = repo / "operator-note.txt"
            note.write_text("steering note\n", encoding="utf-8")
            commit_fixture_paths(repo, "commit steering note", note)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "blocked")
            events_before = len(read_events(repo))

            code, _, stderr = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                ]
            )

            self.assertEqual(code, 2)
            self.assertIn("--verification-status passed", stderr)
            self.assertIn("--to-status planned --reason", stderr)
            self.assertIn("'planned'", stderr)
            self.assertEqual(len(read_events(repo)), events_before)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "blocked")

            # Following the refusal's recovery command clears the dirty blocker to planned.
            code2, _, stderr2 = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                    "--to-status",
                    "planned",
                    "--reason",
                    "cleared steering dirty conflict; implementation not started",
                ]
            )
            self.assertEqual(code2, 0, stderr2)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "planned")
            last = read_events(repo)[-1]
            self.assertEqual(last["action"], "manual_recovery")
            self.assertEqual(last["status"], "planned")
            self.assertEqual(last["metadata"]["manual_recovery"]["verification_status"], "not_run")

    def test_bare_reconcile_on_blocked_unplanned_phase_names_unplanned_recovery_target(self):
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = self._make_repo(td, with_plan=False)
            self._append_dirty_blocked_closeout(repo, roadmap)
            events_before = len(read_events(repo))

            code, _, stderr = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                ]
            )

            self.assertEqual(code, 2)
            self.assertIn("'unplanned'", stderr)
            self.assertIn("--to-status planned --reason", stderr)
            self.assertEqual(len(read_events(repo)), events_before)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "blocked")

    def test_bare_reconcile_on_non_blocked_phase_refuses_without_writing_event(self):
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = self._make_repo(td, with_plan=True)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "planned")
            events_before = len(read_events(repo))

            code, _, stderr = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                    "--repair-summary",
                    "missing verification flag",
                ]
            )

            self.assertEqual(code, 2)
            self.assertIn("--verification-status passed", stderr)
            self.assertEqual(len(read_events(repo)), events_before)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "planned")

    def test_verification_log_without_verification_status_passed_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = self._make_repo(td, with_plan=True)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "print('ok')"]], None, None, 5)
            events_before = len(read_events(repo))

            code, _, stderr = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                    "--verification-log",
                    str(run_dir / "verification.json"),
                    "--allow-dirty",
                ]
            )

            self.assertEqual(code, 2)
            self.assertIn("--verification-status passed", stderr)
            self.assertEqual(len(read_events(repo)), events_before)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "planned")

    def test_to_status_planned_on_complete_phase_points_operator_to_reopen(self):
        with tempfile.TemporaryDirectory() as td:
            repo, roadmap = self._make_repo(td, with_plan=True)
            code_done, _, stderr_done = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                    "--verification-status",
                    "passed",
                ]
            )
            self.assertEqual(code_done, 0, stderr_done)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "complete")

            code, _, stderr = _run(
                [
                    "reconcile",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                    "--to-status",
                    "planned",
                    "--reason",
                    "reopen mistaken complete",
                ]
            )

            self.assertEqual(code, 2)
            self.assertIn("--to-status planned only recovers blocked phases.", stderr)
            self.assertIn("phase-loop reopen --phase SIDSCHEMA --reason", stderr)

            # Running the suggested reopen command transitions complete back to planned.
            code_reopen, _, stderr_reopen = _run(
                [
                    "reopen",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--phase",
                    "SIDSCHEMA",
                    "--reason",
                    "reopen mistaken complete",
                ]
            )
            self.assertEqual(code_reopen, 0, stderr_reopen)
            self.assertEqual(reconcile(repo, roadmap).phases["SIDSCHEMA"], "planned")


if __name__ == "__main__":
    unittest.main()
