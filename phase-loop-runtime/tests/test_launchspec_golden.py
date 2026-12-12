"""EXECREG acceptance spine — normalized full-``LaunchSpec`` golden.

Captures the ``LaunchSpec`` every pre-existing executor (codex, claude, gemini,
opencode, pi, command, manual) resolves to, with fully pinned inputs + env, and
asserts it is byte-identical to the golden frozen on the pre-refactor base commit.

This is the acceptance bar for rewriting ``build_launch_spec`` to delegate to
``record.build_command`` (IF-0-EXECREG-1): the port must be spec-identical for
every existing executor. It covers route/policy (claude) and stub (manual) /
adapter (command) metadata, not just argv.

Regenerate intentionally (only when a behavior change is deliberate and reviewed):

    PYTHONPATH=src:tests PHASE_LOOP_REGEN_LAUNCHSPEC_GOLDEN=1 \
        python3 -m pytest tests/test_launchspec_golden.py
"""
from __future__ import annotations

import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from _launchspec_golden_cases import _base_request, build_cases
from phase_loop_runtime.launcher import build_launch_spec
from phase_loop_runtime.models import ExecutionPolicyRule
from phase_loop_runtime.profiles import (
    resolve_execution_policy,
    resolve_model_selection_from_policy,
)

_GOLDEN_PATH = Path(__file__).parent / "data" / "launchspec_golden" / "launchspec_golden.json"


def _load_golden() -> dict:
    return json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))


class LaunchSpecGoldenTest(unittest.TestCase):
    def test_launchspec_golden_is_byte_identical(self):
        cases = build_cases()

        if os.environ.get("PHASE_LOOP_REGEN_LAUNCHSPEC_GOLDEN") == "1":
            _GOLDEN_PATH.write_text(
                json.dumps(cases, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            self.skipTest("regenerated launchspec golden")

        golden = _load_golden()
        self.assertEqual(
            set(cases), set(golden), "executor case set drifted from the golden"
        )
        for name in sorted(golden):
            with self.subTest(case=name):
                # Compare canonicalized JSON so the diff points at the drifting field.
                self.assertEqual(
                    json.dumps(cases[name], indent=2, sort_keys=True),
                    json.dumps(golden[name], indent=2, sort_keys=True),
                    f"LaunchSpec for {name!r} diverged from the pre-refactor golden",
                )


class GeminiWorkerLaunchSpecTest(unittest.TestCase):
    def test_worker_default_renders_neon_high_and_refuses_conflicting_effort(self):
        with patch.dict(os.environ):
            os.environ.pop("PHASE_LOOP_GEMINI_MODEL", None)
            request = _base_request("gemini")
            for effort in (None, "medium"):
                with self.subTest(effort=effort):
                    policy = resolve_execution_policy(
                        action=request.action, executor=request.executor,
                        model_selection=request.model_selection,
                        plan_policy=ExecutionPolicyRule(
                            action=request.action, model_class="worker", effort=effort,
                        ),
                    )
                    selection = resolve_model_selection_from_policy(
                        profile=request.model_selection.profile, resolved_policy=policy,
                    )
                    spec = build_launch_spec(replace(request, model_selection=selection))
                    self.assertEqual(spec.selected_model, "gemini-4-neon-high")
                    if effort is None:
                        self.assertTrue(spec.available)
                        self.assertEqual(spec.command[:3], ["agy", "--model", "gemini-4-neon-high"])
                        self.assertEqual(spec.effective_effort, "high")
                    else:
                        self.assertFalse(spec.available)
                        self.assertEqual(spec.unavailable_blocker_class, "contract_bug")
                        self.assertIn("conflicts with requested effort", spec.reason)


if __name__ == "__main__":
    unittest.main()
