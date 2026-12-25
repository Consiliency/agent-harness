import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from phase_loop_runtime.discovery import (
    resolve_suite_command,
    resolve_suite_command_doc,
    validate_plan_verification_commands_for_intake,
    verification_commands_from_plan,
    plan_verification_advisories,
)
from phase_loop_runtime.events import read_events
from phase_loop_runtime.launcher import LaunchResult
from phase_loop_runtime.runner import run_loop
from phase_loop_runtime.verification_evidence import (
    detect_changed_dependency_manifests,
    resolve_install_command,
    run_verification,
    validate_verification_artifact,
)
from phase_loop_test_utils import build_fake_automation_output, commit_fixture_paths, make_repo, write_phase_plan

import pytest
from test_phase_test_outcomes_2554 import phase_repo as phase_repo, attempt, assert_verdict, new_test


@pytest.mark.parametrize("ownership", ["`test_old.py`, `tests/`", "`tests/**`", "`tests/test_*.py`"])
def test_b5_mixed_directory_and_glob_ownership(phase_repo, ownership):
    repo, plan = phase_repo
    plan.write_text("---\nphase: PROOF\n---\n## Lanes\n### SL-1\n- **Owned files**: " + ownership +
        f"\n## Verification\n- `{sys.executable} -m pytest test_old.py`\n- `{sys.executable} -m pytest tests`\n")
    new_test(repo, "def test_novel(): assert 13 > 7\n", "tests/test_phase.py")
    assert validate_plan_verification_commands_for_intake(repo, plan) == []
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok", ["tests/test_phase.py::test_novel"])


def test_b6_binding_is_reviewed_without_owning_existing_regression(phase_repo):
    repo, plan = phase_repo
    new_test(repo, "VALUE = 2\n", "src/value.py")
    plan.write_text("---\nphase: PROOF\nphase_test_attribution:\n  schema: phase_regression_bindings.v1\n  regressions:\n    - node: test_old.py::test_old\n      change_paths: [src/value.py]\n      reason: Existing contract remains valid.\n---\n- **Owned files**: `src/`\n## Verification\n" +
        f"- `{sys.executable} -m pytest test_old.py`\n")
    assert validate_plan_verification_commands_for_intake(repo, plan) == []
    s, _ = attempt(repo, plan)
    assert_verdict(s, "ok", ["test_old.py::test_old"])


def test_intake_advisories_do_not_import_repository_pytest_or_acceptance_examples(phase_repo):
    repo, plan = phase_repo
    poison = repo / "_pytest"
    poison.mkdir()
    (poison / "__init__.py").write_text("raise AssertionError('intake imported repository _pytest')\n")
    plan.write_text(plan.read_text() + f"\n## Acceptance Criteria\n- proven by `{sys.executable} -m pytest -k test_old`\n")
    assert validate_plan_verification_commands_for_intake(repo, plan) == []
    assert plan_verification_advisories(repo, plan) == []
    marker = repo / "imported-repository-pytest"
    (poison / "__init__.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise AssertionError('repository _pytest imported')\n")
    plan.write_text(plan.read_text() + f"\n## Verification\n- `{sys.executable} -m pytest -k test_old`\n")
    import subprocess
    code = "\n".join([
        "import sys", "from pathlib import Path", "sys.path.insert(0, str(Path.cwd()))",
        "from phase_loop_runtime.discovery import plan_verification_advisories",
        "result = plan_verification_advisories(Path.cwd(), Path('plan.md'))",
        "assert any(f.code == 'selector_collides_existing_tests' for f in result), result",
    ])
    process = subprocess.run([sys.executable, "-c", code], cwd=repo, capture_output=True, text=True, timeout=15)
    assert process.returncode == 0, process.stderr
    assert not marker.exists()


def test_future_owned_test_path_is_valid_but_other_missing_paths_block(phase_repo):
    repo, plan = phase_repo
    plan.write_text(plan.read_text() + f"\n## Verification\n- `{sys.executable} -m pytest tests/test_future.py`\n")
    assert validate_plan_verification_commands_for_intake(repo, plan) == []
    plan.write_text(plan.read_text().replace("tests/test_future.py", "unowned/missing.py"))
    assert validate_plan_verification_commands_for_intake(repo, plan)[0].code == "missing_path"


def test_invalid_selector_expression_is_unverifiable_advisory(phase_repo):
    repo, plan = phase_repo
    plan.write_text(plan.read_text() + f"\n## Verification\n- `{sys.executable} -m pytest -k 'test_old and ('`\n")
    assert validate_plan_verification_commands_for_intake(repo, plan) == []
    findings = plan_verification_advisories(repo, plan)
    assert [f.code for f in findings] == ["phase_attribution_unverifiable"]

# TESTDECOUPLE SL-1 (overlay-dependent): existing tests call run_loop which resolves dotfiles.
# Proofgate preflight test is standalone.


class PreflightVerificationTest(unittest.TestCase):
    @pytest.mark.dotfiles_integration
    def test_suite_command_prefers_plan_frontmatter_and_ignores_body_automation(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n"
                f"  suite_command: [{sys.executable!r}, -c, 'print(\"roadmap\")']\n"
                "---\n"
                "# Roadmap\n\n"
                "### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            plan = write_phase_plan(
                repo,
                "RUNNER",
                roadmap,
                body=(
                    "# RUNNER\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -c \"print('verify')\"`\n\n"
                    "automation:\n"
                    "  suite_command: definitely ignored\n"
                ),
                extra_frontmatter={"automation": ""},
            )
            text = plan.read_text(encoding="utf-8")
            text = text.replace("automation: \n", f"automation:\n  suite_command: [{sys.executable!r}, -c, 'print(\"plan\")']\n")
            plan.write_text(text, encoding="utf-8")

            command = resolve_suite_command(repo, roadmap, plan)

            self.assertEqual(command, [sys.executable, "-c", 'print("plan")'])

    @pytest.mark.dotfiles_integration
    def test_malformed_suite_command_returns_structured_finding(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n"
                "  suite_command: [python, 7]\n"
                "---\n"
                "# Roadmap\n\n"
                "### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            plan = write_phase_plan(repo, "RUNNER", roadmap)

            command, findings = resolve_suite_command_doc(repo, roadmap, plan)

            self.assertIsNone(command)
            self.assertEqual(findings[0].code, "malformed_suite_command")

    @pytest.mark.dotfiles_integration
    def test_dependency_manifest_change_resolves_install_and_failure_blocks_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            (repo / "pyproject.toml").write_text("[project]\nname = 'fixture'\n", encoding="utf-8")
            commit_fixture_paths(repo, "add pyproject", repo / "pyproject.toml")
            (repo / "pyproject.toml").write_text("[project]\nname = 'changed'\n", encoding="utf-8")

            manifests = detect_changed_dependency_manifests(repo, "HEAD")
            command = resolve_install_command(repo, manifests)
            run_dir = repo / ".phase-loop/runs/preflight"
            run_verification(
                repo,
                run_dir,
                [],
                None,
                {"triggered": True, "manifests": manifests, "install_argv": command or [], "exit_code": 9},
                5,
            )
            validation = validate_verification_artifact(run_dir / "verification.json")

            self.assertEqual(manifests, ["pyproject.toml"])
            self.assertIsNotNone(command)
            self.assertFalse(validation.ok)
            self.assertEqual(validation.exit_summary["env_refresh"], 9)

    @pytest.mark.dotfiles_integration
    def test_operational_evidence_is_recorded_but_not_executed(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(
                repo,
                "RUNNER",
                roadmap,
                body=(
                    "# RUNNER\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -c \"print('machine')\"`\n"
                    "- `definitely-not-executed-operational-command` evidence: operational\n"
                ),
            )

            commands, operational = verification_commands_from_plan(plan)
            run_dir = repo / ".phase-loop/runs/operational"
            run_verification(repo, run_dir, commands, None, None, 5, operational_exemptions=operational)
            payload = json.loads((run_dir / "verification.json").read_text(encoding="utf-8"))

            self.assertEqual(len(payload["commands"]), 1)
            self.assertEqual(payload["commands"][0]["exit_code"], 0)
            self.assertEqual(payload["operational_exemptions"][0]["reason"], "evidence: operational")
            self.assertNotIn("definitely-not-executed", (run_dir / "verification.log").read_text(encoding="utf-8"))

    @pytest.mark.dotfiles_integration
    def test_reducer_note_bullets_are_not_verification_commands(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(
                repo,
                "RUNNER",
                roadmap,
                body=(
                    "# RUNNER\n\n"
                    "## Verification\n\n"
                    "Reducer notes:\n\n"
                    "- `packages/pipeline-runtime/src/harness/claude-channel.mjs` now provides a helper.\n"
                    "- Channel preflight failure does not call print mode.\n\n"
                    "Lane-specific commands:\n\n"
                    f"- `{sys.executable} -c \"print('verify')\"`\n"
                    "- `definitely-not-executed-operational-command` evidence: operational\n"
                ),
            )

            commands, operational = verification_commands_from_plan(plan)

            self.assertEqual(commands, [[sys.executable, "-c", "print('verify')"]])
            self.assertEqual(len(operational), 1)
            self.assertEqual(operational[0]["command"], "definitely-not-executed-operational-command")

    @pytest.mark.dotfiles_integration
    def test_execute_launch_writes_runner_verification_metadata_before_reduction(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n"
                f"  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n"
                "### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            plan = write_phase_plan(
                repo,
                "RUNNER",
                roadmap,
                body=(
                    "# RUNNER\n\n"
                    "## Lanes\n\n"
                    "### SL-0 - Runner\n"
                    "- **Owned files**: `README.md`\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -c \"print('verify')\"`\n"
                ),
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)

            output = build_fake_automation_output(status="complete", verification_status="passed")

            with patch.dict(os.environ, {"PHASE_LOOP_VERIFY_ENFORCE": "hard"}), patch(
                "phase_loop_runtime.runner.launch_with_spec",
                return_value=LaunchResult(command=["codex", "exec"], returncode=0, output=output, executor="codex"),
            ):
                snapshot, _results = run_loop(repo, roadmap, phase="RUNNER", executor="codex")

            self.assertEqual(snapshot.phases["RUNNER"], "complete")
            event = read_events(repo)[-1]
            verification = event["metadata"]["child_automation"]["runner_verification"]
            self.assertTrue(verification["ok"])
            self.assertTrue(Path(verification["verification_artifact_path"]).exists())
            self.assertTrue(Path(verification["verification_log_path"]).exists())
            self.assertEqual(verification["verification_exit_summary"]["commands"], [0])
            self.assertEqual(verification["verification_exit_summary"]["suite"], 0)

    @pytest.mark.dotfiles_integration
    def test_hard_mode_missing_suite_blocks_before_execute_launch(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(
                repo,
                "RUNNER",
                roadmap,
                body="# RUNNER\n\n## Verification\n" f"- `{sys.executable} -c \"print('verify')\"`\n",
            )
            commit_fixture_paths(repo, "add plan", plan)

            with patch.dict(os.environ, {"PHASE_LOOP_VERIFY_ENFORCE": "hard"}), patch(
                "phase_loop_runtime.runner.launch_with_spec"
            ) as fake_launch:
                snapshot, results = run_loop(repo, roadmap, phase="RUNNER", executor="codex")

            fake_launch.assert_not_called()
            self.assertEqual(results, [])
            self.assertEqual(snapshot.phases["RUNNER"], "blocked")
            self.assertEqual(snapshot.blocker_class, "verification_evidence_missing")

    @pytest.mark.dotfiles_integration
    def test_bogus_verification_command_is_rejected_at_intake(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(
                repo,
                "RUNNER",
                roadmap,
                body="# RUNNER\n\n## Verification\n- `definitely-not-a-real-verifier`\n",
            )

            findings = validate_plan_verification_commands_for_intake(repo, plan)

            self.assertEqual(findings[0].code, "unresolved_executable")

    def test_plan_intake_advises_executable_selectors_only_1825(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            tests_dir = repo / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_phase_loop_launcher.py").write_text(
                "def test_supervised_launch_drains_retained_stdout_before_returning():\n"
                "    assert True\n",
                encoding="utf-8",
            )
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "# Roadmap\n\n### Phase 0 - Envelope (ENVELOPE)\n",
                encoding="utf-8",
            )
            plan = write_phase_plan(
                repo,
                "ENVELOPE",
                roadmap,
                body=(
                    "# ENVELOPE\n\n"
                    "## Lanes\n\n"
                    "### SL-1 — Envelope\n"
                    "- **Owned files**: `tests/test_envelope_runtime.py`\n\n"
                    "## Acceptance Criteria\n"
                    f"- EC-ENV-1: proven by `{sys.executable} -m pytest tests -k \"supervised_launch\"`\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -m pytest tests -k \"supervised_launch\"`\n"
                ),
                extra_frontmatter={"automation": ""},
            )
            text = plan.read_text(encoding="utf-8")
            text = text.replace(
                "automation: \n",
                f"automation:\n  suite_command: [{sys.executable!r}, '-m', 'pytest', 'tests', '-k', 'supervised_launch']\n",
            )
            plan.write_text(text, encoding="utf-8")

            self.assertEqual(validate_plan_verification_commands_for_intake(repo, plan), [])
            findings = plan_verification_advisories(repo, plan)
            self.assertEqual(
                [(f.command_index, f.code, f.value) for f in findings],
                [
                    (0, "selector_collides_existing_tests", "supervised_launch"),
                    (-1, "selector_collides_existing_tests", "supervised_launch"),
                ],
            )

            # A selector keyed on the new owned test file passes both before
            # implementation (0 collected) and after Wave 1 creates that owned file.
            clean_plan = write_phase_plan(
                repo,
                "ENVELOPE",
                roadmap,
                body=(
                    "# ENVELOPE\n\n"
                    "## Lanes\n\n"
                    "### SL-1 — Envelope\n"
                    "- **Owned files**: `tests/test_envelope_runtime.py`\n\n"
                    "## Acceptance Criteria\n"
                    f"- EC-ENV-1: proven by `{sys.executable} -m pytest tests -k \"test_envelope_runtime\"`\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -m pytest tests -k \"test_envelope_runtime\"`\n"
                ),
                extra_frontmatter={"automation": ""},
            )
            clean_text = clean_plan.read_text(encoding="utf-8")
            clean_text = clean_text.replace(
                "automation: \n",
                f"automation:\n  suite_command: [{sys.executable!r}, '-m', 'pytest', 'tests', '-k', 'test_envelope_runtime']\n",
            )
            clean_plan.write_text(clean_text, encoding="utf-8")
            commit_fixture_paths(repo, "commit clean plan at phase start", clean_plan)

            self.assertEqual(validate_plan_verification_commands_for_intake(repo, clean_plan), [])

            # After Wave 1 creates the declared owned test file, preflight passes
            # consistently whether the file is untracked, committed in Wave 1, or
            # later edited (evaluated against the phase-start baseline commit).
            new_owned = tests_dir / "test_envelope_runtime.py"
            new_owned.write_text(
                "def test_envelope_runtime_works():\n    assert True\n",
                encoding="utf-8",
            )
            self.assertEqual(validate_plan_verification_commands_for_intake(repo, clean_plan), [])
            commit_fixture_paths(repo, "wave 1 adds owned test file", new_owned)
            self.assertEqual(validate_plan_verification_commands_for_intake(repo, clean_plan), [])
            new_owned.write_text(
                "# comment edit\ndef test_envelope_runtime_works():\n    assert True\n",
                encoding="utf-8",
            )
            self.assertEqual(validate_plan_verification_commands_for_intake(repo, clean_plan), [])

            # An untouched pre-existing committed test inside an owned file MUST still
            # fail intake when a -k selector already matches it on the phase-start baseline,
            # even if the file is locally edited later.
            owned_existing = tests_dir / "test_owned_existing.py"
            owned_existing.write_text(
                "def test_preexisting_behavior():\n    assert True\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "add preexisting owned test", owned_existing)
            owned_collision_plan = write_phase_plan(
                repo,
                "ENVELOPE2",
                roadmap,
                body=(
                    "# ENVELOPE2\n\n"
                    "## Lanes\n\n"
                    "### SL-1 — Envelope\n"
                    "- **Owned files**: `tests/test_owned_existing.py`\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -m pytest tests/test_owned_existing.py -k \"preexisting_behavior\"`\n"
                ),
            )
            commit_fixture_paths(repo, "commit envelope2 plan", owned_collision_plan)
            owned_findings = plan_verification_advisories(repo, owned_collision_plan)
            self.assertEqual(
                [(f.command_index, f.code, f.value) for f in owned_findings],
                [(0, "selector_collides_existing_tests", "preexisting_behavior")],
            )
            # Even after editing the pre-existing owned file, the baseline collision remains caught.
            owned_existing.write_text(
                "# edited\ndef test_preexisting_behavior():\n    assert True\n",
                encoding="utf-8",
            )
            owned_findings_after_edit = plan_verification_advisories(
                repo, owned_collision_plan
            )
            self.assertEqual(
                [(f.command_index, f.code, f.value) for f in owned_findings_after_edit],
                [(0, "selector_collides_existing_tests", "preexisting_behavior")],
            )

            # When a plan was created earlier and later updated with `input_base_commit`
            # pointing to the actual phase input commit (after an owned test was already
            # committed), intake MUST evaluate against `input_base_commit` rather than
            # the earlier plan-creation commit.
            later_plan = write_phase_plan(
                repo,
                "ENVELOPE3",
                roadmap,
                body=(
                    "# ENVELOPE3\n\n"
                    "## Lanes\n\n"
                    "### SL-1 — Envelope\n"
                    "- **Owned files**: `tests/test_pre_dispatch_owned.py`, `tests/test_wave1_new.py`\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -m pytest tests -k \"pre_dispatch_case\"`\n"
                    f"- `{sys.executable} -m pytest tests -k \"wave1_new_case\"`\n"
                ),
            )
            commit_fixture_paths(repo, "create envelope3 plan before dispatch", later_plan)
            pre_dispatch_owned = tests_dir / "test_pre_dispatch_owned.py"
            pre_dispatch_owned.write_text(
                "def test_pre_dispatch_case():\n    assert True\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "commit owned test before first dispatch", pre_dispatch_owned)
            import subprocess

            input_base_sha = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            later_text = later_plan.read_text(encoding="utf-8")
            later_plan.write_text(
                later_text.replace("---\n", f"---\ninput_base_commit: {input_base_sha}\n", 1),
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "record input_base_commit on envelope3 plan", later_plan)

            # Initial intake catches `pre_dispatch_case` (exists at input_base_commit)
            # and allows `wave1_new_case` (does not exist at input_base_commit).
            input_base_findings = plan_verification_advisories(repo, later_plan)
            self.assertEqual(
                [(f.command_index, f.code, f.value) for f in input_base_findings],
                [(0, "selector_collides_existing_tests", "pre_dispatch_case")],
            )

            # Resumed intake after Wave 1 commits `test_wave1_new.py` still catches
            # `pre_dispatch_case` and still allows `wave1_new_case`.
            wave1_new = tests_dir / "test_wave1_new.py"
            wave1_new.write_text(
                "def test_wave1_new_case():\n    assert True\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "wave 1 commits new owned test", wave1_new)
            resumed_findings = plan_verification_advisories(repo, later_plan)
            self.assertEqual(
                [(f.command_index, f.code, f.value) for f in resumed_findings],
                [(0, "selector_collides_existing_tests", "pre_dispatch_case")],
            )



if __name__ == "__main__":
    unittest.main()
