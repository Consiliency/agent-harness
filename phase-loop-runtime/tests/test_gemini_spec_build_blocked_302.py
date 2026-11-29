from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import (
    _gemini_cli_model,
    build_gemini_command,
    build_launch_request,
    build_launch_spec,
)
from phase_loop_runtime.models import (
    DelegationDecision,
    DelegationRequest,
    HarnessLaneAssignment,
    ModelSelection,
)
from phase_loop_runtime.prompts import build_prompt
from phase_loop_runtime.runner import (
    _delegated_child_status_and_blocker,
    launch_delegated_child,
    launch_harness_lane_work_unit,
    run_loop,
)
from phase_loop_runtime.state import load_work_unit_state
from phase_loop_test_utils import make_repo, write_phase_plan


def _lane_plan_body() -> str:
    return (
        "# Phase Plan\n\n"
        "## Lanes\n\n"
        "### SL-0 - Core\n"
        "- **Owned files**: `producer.py`\n"
        "- **Work unit**: `lane_execute`\n"
        "- **Prompt kind**: `implementation`\n"
    )


class GeminiSpecBuildBlockedTest(unittest.TestCase):
    def test_direct_gemini_command_helpers_still_fail_loud(self):
        """Consiliency/agent-harness#302: direct `_gemini_cli_model` and
        `build_gemini_command` remain fail-loud (`ValueError`) on unmapped
        `gemini-*` ids and conflicting embedded effort."""
        with self.assertRaises(ValueError):
            _gemini_cli_model("gemini-9.9-imaginary")
        with self.assertRaises(ValueError):
            build_gemini_command(
                Path("/repo"),
                ModelSelection(
                    profile="execute",
                    model="gemini-9.9-imaginary",
                    effort="high",
                    source="cli_override",
                ),
                action="execute",
                context_file="workflow.md",
            )
        with self.assertRaises(ValueError):
            build_gemini_command(
                Path("/repo"),
                ModelSelection(
                    profile="execute",
                    model="gemini-3.6-flash-high",
                    effort="medium",
                    source="cli_override",
                ),
                action="execute",
                context_file="workflow.md",
            )

    def test_build_launch_spec_wraps_unmapped_gemini_model_into_unavailable_spec(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(repo, "RUNNER", roadmap)
            prompt_bundle = build_prompt(
                "execute",
                roadmap=roadmap,
                phase="RUNNER",
                plan=plan,
                harness_target="gemini",
            )
            request = build_launch_request(
                executor="gemini",
                action="execute",
                repo=repo,
                roadmap=roadmap,
                phase="RUNNER",
                plan=plan,
                model_selection=ModelSelection(
                    profile="execute",
                    model="gemini-9.9-imaginary",
                    effort="high",
                    source="cli_override",
                ),
                prompt_bundle=prompt_bundle,
                json_output=False,
                bypass_approvals=False,
            )
            spec = build_launch_spec(request)
            self.assertFalse(spec.available)
            self.assertEqual(spec.unavailable_blocker_class, "contract_bug")
            self.assertIn("gemini-9.9-imaginary", spec.reason or "")
            self.assertIsNone(spec.effective_effort)
            serialized = spec.to_json()
            self.assertFalse(serialized["available"])
            self.assertIsNone(serialized["effective_effort"])
            self.assertIn("gemini-9.9-imaginary", serialized["reason"])
            # Positive control: valid Gemini model still builds an available spec.
            valid_request = build_launch_request(
                executor="gemini",
                action="execute",
                repo=repo,
                roadmap=roadmap,
                phase="RUNNER",
                plan=plan,
                model_selection=ModelSelection(
                    profile="execute",
                    model="gemini-4-neon",
                    effort="high",
                    source="cli_override",
                ),
                prompt_bundle=prompt_bundle,
                json_output=False,
                bypass_approvals=False,
            )
            valid_spec = build_launch_spec(valid_request)
            self.assertTrue(valid_spec.available)
            self.assertIsNone(valid_spec.unavailable_blocker_class)
            self.assertEqual(valid_spec.command[:3], ["agy", "--model", "gemini-4-neon-high"])
            self.assertEqual(valid_spec.effective_effort, "high")
            # Conflicting policy_effort vs embedded Gemini effort must also fail closed
            # at the spec-build boundary instead of raising from _adapter_effective_effort.
            conflict_request = build_launch_request(
                executor="gemini",
                action="execute",
                repo=repo,
                roadmap=roadmap,
                phase="RUNNER",
                plan=plan,
                model_selection=ModelSelection(
                    profile="execute",
                    model="gemini-3.6-flash-high",
                    effort="high",
                    policy_effort="medium",
                    source="cli_override",
                ),
                prompt_bundle=prompt_bundle,
                json_output=False,
                bypass_approvals=False,
            )
            conflict_spec = build_launch_spec(conflict_request)
            self.assertFalse(conflict_spec.available)
            self.assertEqual(conflict_spec.unavailable_blocker_class, "contract_bug")
            self.assertIsNone(conflict_spec.effective_effort)
            self.assertIn("gemini-3.6-flash-high", conflict_spec.reason or "")
            conflict_json = conflict_spec.to_json()
            self.assertFalse(conflict_json["available"])
            self.assertIsNone(conflict_json["effective_effort"])

    def test_run_loop_routes_unmapped_gemini_model_to_blocked_terminal(self):
        """Both live and dry-run loops must produce a clean `blocked` terminal
        summary with `blocker_class == 'contract_bug'` and never raise a raw
        traceback or launch a subprocess."""
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                roadmap = repo / "specs" / "phase-plans-v1.md"
                write_phase_plan(repo, "RUNNER", roadmap)
                with patch("phase_loop_runtime.runner.launch_with_spec") as mock_launch:
                    snapshot, results = run_loop(
                        repo=repo,
                        roadmap=roadmap,
                        phase="RUNNER",
                        executor="gemini",
                        model="gemini-9.9-imaginary",
                        effort="high",
                        dry_run=dry_run,
                    )
                mock_launch.assert_not_called()
                self.assertEqual(results, [])
                self.assertEqual(snapshot.phases["RUNNER"], "blocked")
                self.assertEqual(snapshot.blocker_class, "contract_bug")
                self.assertIn("gemini-9.9-imaginary", snapshot.blocker_summary or "")
                event = read_events(repo)[-1]
                self.assertEqual(event["status"], "blocked")
                self.assertEqual(event["blocker"]["blocker_class"], "contract_bug")
                terminal = event["metadata"]["terminal_summary"]
                self.assertEqual(terminal["terminal_status"], "blocked")
                self.assertEqual(terminal["terminal_blocker"]["blocker_class"], "contract_bug")
                self.assertIn("gemini-9.9-imaginary", terminal["terminal_blocker"]["blocker_summary"])

    def test_delegated_child_routes_unmapped_gemini_model_to_blocked_terminal(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(repo, "RUNNER", roadmap)
            request = DelegationRequest(
                request_id="req-302",
                product_action="review",
                target_executor="gemini",
                reason="cross-vendor review",
                owned_files=("src/app.py",),
                expected_output="review summary",
                review_context="review the candidate change",
            )
            approved_decision = DelegationDecision(
                request_id="req-302",
                status="approved",
                reason_code="approved",
                summary="approved",
                selected_executor="gemini",
            )
            bad_selection = ModelSelection(
                profile="review",
                model="gemini-9.9-imaginary",
                effort="high",
                source="cli_override",
            )
            with (
                patch("phase_loop_runtime.runner.validate_delegation_request", return_value=approved_decision),
                patch("phase_loop_runtime.runner.resolve_profile_for_executor", return_value=bad_selection),
                patch("phase_loop_runtime.runner.launch_with_spec") as mock_launch,
            ):
                outcome = launch_delegated_child(
                    repo=repo,
                    roadmap=roadmap,
                    parent_phase="RUNNER",
                    parent_action="execute",
                    parent_executor="codex",
                    plan=plan,
                    request=request,
                    dry_run=False,
                )
            self.assertEqual(outcome["decision"]["status"], "approved", outcome["decision"])
            mock_launch.assert_not_called()
            self.assertIsNone(outcome["result"])
            terminal = outcome["terminal_summary"]
            self.assertEqual(terminal["terminal_status"], "blocked")
            self.assertEqual(terminal["terminal_blocker"]["blocker_class"], "contract_bug")
            self.assertIn("gemini-9.9-imaginary", terminal["terminal_blocker"]["blocker_summary"])
            # Parent reduction must preserve the child's blocker_class and summary rather
            # than degrading to `repeated_verification_failure` with a generic message.
            child_closeout = outcome["launch_metadata"]["parent_child"]["child_closeout_result"]
            self.assertEqual(child_closeout["blocker_class"], "contract_bug")
            self.assertIn("gemini-9.9-imaginary", child_closeout["blocker_summary"])
            reduced_status, reduced_blocker = _delegated_child_status_and_blocker(child_closeout)
            self.assertEqual(reduced_status, "blocked")
            self.assertIsNotNone(reduced_blocker)
            self.assertEqual(reduced_blocker["blocker_class"], "contract_bug")
            self.assertIn("gemini-9.9-imaginary", str(reduced_blocker["blocker_summary"]))

    def test_harness_lane_routes_unmapped_gemini_model_to_blocked_terminal(self):
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                roadmap = repo / "specs" / "phase-plans-v1.md"
                plan = write_phase_plan(repo, "RUNNER", roadmap, body=_lane_plan_body())
                assignment = HarnessLaneAssignment(
                    phase="RUNNER",
                    lane_id="SL-0",
                    work_unit_kind="lane_execute",
                    prompt_kind="implementation",
                    owned_files=("producer.py",),
                )
                bad_selection = ModelSelection(
                    profile="execute",
                    model="gemini-9.9-imaginary",
                    effort="high",
                    source="cli_override",
                )
                with (
                    patch("phase_loop_runtime.runner.resolve_profile_for_executor", return_value=bad_selection),
                    patch("phase_loop_runtime.runner.launch_with_spec") as mock_launch,
                ):
                    launched = launch_harness_lane_work_unit(
                        repo=repo,
                        roadmap=roadmap,
                        plan=plan,
                        assignment=assignment,
                        executor="gemini",
                        dry_run=dry_run,
                    )
                mock_launch.assert_not_called()
                self.assertIsNone(launched["result"])
                self.assertIsNone(launched["state"])
                # Must not leave a stuck `running` lane state or launch event on disk.
                self.assertEqual(load_work_unit_state(repo), {})
                self.assertEqual(read_events(repo), [])
                terminal = launched["terminal_summary"]
                self.assertEqual(terminal["terminal_status"], "blocked")
                self.assertEqual(terminal["terminal_blocker"]["blocker_class"], "contract_bug")
                self.assertIn("gemini-9.9-imaginary", terminal["terminal_blocker"]["blocker_summary"])


if __name__ == "__main__":
    unittest.main()
