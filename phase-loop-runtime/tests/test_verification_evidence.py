import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
import pytest

from phase_loop_runtime.verification_evidence import (
    append_evidence_entry,
    load_verification_artifact,
    run_verification,
    validate_verification_artifact,
    validate_verification_commands,
)


class VerificationEvidenceTest(unittest.TestCase):
    def test_threaded_phase_alias_wins_over_current_phase(self):
        # ah#85(b): verification.json must record the LIVE run alias threaded by the caller,
        # not re-derive from state.json:current_phase (which drifts after a mid-run roadmap
        # amendment). Here current_phase is OVERLAY but the run's alias is VIRTUALDEV.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".phase-loop").mkdir()
            (repo / ".phase-loop/state.json").write_text('{"current_phase": "OVERLAY"}', encoding="utf-8")
            run_dir = repo / ".phase-loop/runs/test-run"

            run_verification(
                repo, run_dir, [[sys.executable, "-c", "print('ok')"]], None, None, 5,
                phase_alias="VIRTUALDEV",
            )
            payload = json.loads((run_dir / "verification.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["phase_alias"], "VIRTUALDEV")

    def test_phase_alias_is_explicit_only_ignoring_env_and_state(self):
        # Consiliency/agent-harness#1231: _phase_alias shares generated_outputs.current_phase
        # (explicit-only), never consulting PHASE_LOOP_PHASE_ALIAS, PHASE_ALIAS, or state.json.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import generated_outputs
        from phase_loop_runtime.verification_evidence import _phase_alias

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".phase-loop").mkdir()
            (repo / ".phase-loop/state.json").write_text('{"current_phase": "OVERLAY"}', encoding="utf-8")
            with patch.dict(
                os.environ,
                {"PHASE_LOOP_PHASE_ALIAS": "ENVWINS", "PHASE_ALIAS": "ENVWINS"},
                clear=False,
            ):
                self.assertEqual(_phase_alias(repo), "unknown")
                self.assertEqual(_phase_alias(repo, "VIRTUALDEV"), "VIRTUALDEV")
                for bad in ("", "  ", "lowercase", generated_outputs.ALIAS_PLACEHOLDER):
                    self.assertEqual(_phase_alias(repo, bad), "unknown", bad)

    def test_hotfix_verification_records_unknown_phase_alias_under_stale_env_and_state(self):
        # Consiliency/agent-harness#1231: hotfix supplies no phase alias, so its
        # verification.json intentionally records "unknown" even when stale env/state exist.
        import os
        from unittest.mock import patch

        from phase_loop_runtime.cli import main as cli_main
        from phase_loop_test_utils import commit_fixture_paths, make_repo

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n"
                f"  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n"
                "### Phase 0 - Hotfix (HL)\n",
                encoding="utf-8",
            )
            stub = repo / "hotfix.md"
            stub.write_text(
                "objective: bounded incident fix\n"
                f"verification_command: {sys.executable} -c \"print('hotfix')\"\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)
            (repo / ".phase-loop").mkdir(parents=True, exist_ok=True)
            (repo / ".phase-loop/state.json").write_text('{"current_phase": "OVERLAY"}', encoding="utf-8")

            with patch.dict(
                os.environ,
                {"PHASE_LOOP_PHASE_ALIAS": "STALEENV", "PHASE_ALIAS": "STALEENV"},
                clear=False,
            ):
                code = cli_main(
                    [
                        "hotfix",
                        "--repo",
                        str(repo),
                        "--roadmap",
                        str(roadmap),
                        "--reason",
                        "bounded production fix",
                        "--plan",
                        str(stub),
                        "--json",
                    ]
                )

            self.assertEqual(code, 0)
            run_dirs = sorted((repo / ".phase-loop" / "runs").glob("*-hotfix-hotfix"))
            self.assertEqual(len(run_dirs), 1)
            payload = json.loads((run_dirs[0] / "verification.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["phase_alias"], "unknown")

    def test_execute_verification_forwards_live_alias_into_artifact(self):
        # ah#85(b) — cover the helper->run_verification hop: _run_execute_verification must
        # thread `phase_alias` into the written verification.json, so breaking that forwarding
        # fails HERE. Uses a differing current_phase.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                f"automation:\n  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{sys.executable} -c \"print('verify')\"`\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            # state.json current_phase DIFFERS from the run's live alias (the drift scenario).
            (repo / ".phase-loop").mkdir(parents=True, exist_ok=True)
            (repo / ".phase-loop/state.json").write_text('{"current_phase": "OVERLAY"}', encoding="utf-8")
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            # Hermetic: an ambient operator override would (correctly) outrank the threaded
            # alias and mask the assertion, so clear both env vars for this check.
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="VIRTUALDEV",
                )
            # sanity: verification actually ran and wrote the artifact (not an early return)
            self.assertTrue(result.get("ok"), result)
            payload = json.loads((run_dir / "verification.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["phase_alias"], "VIRTUALDEV")

    def test_run_loop_callsite_forwards_live_alias_to_execute_verification(self):
        # ah#85(b) — pin the CALLSITE (runner.py:3508): run_loop must forward the LIVE run
        # `alias` into _run_execute_verification, so verification.json is attributed to this
        # run's phase (not re-derived from a drifted current_phase). Driving full run_loop at
        # runtime requires the injected skill bundle, which is why the end-to-end verification
        # test is dotfiles_integration-marked (excluded by CI's `-m "not dotfiles_integration"`).
        # Pin the invariant STATICALLY instead: parse run_loop's AST and assert the call passes
        # `phase_alias=alias`. Deleting the forwarding arg fails HERE — CI-visible, hermetic,
        # bundle-free. Pairs with the helper->artifact behavioral test above.
        import ast
        import inspect

        from phase_loop_runtime import runner

        tree = ast.parse(inspect.getsource(runner.run_loop))
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_run_execute_verification"
        ]
        self.assertTrue(calls, "run_loop must call _run_execute_verification")
        for call in calls:
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            self.assertIn(
                "phase_alias", kwargs, "run_loop must forward phase_alias to _run_execute_verification"
            )
            self.assertIsInstance(kwargs["phase_alias"], ast.Name)
            self.assertEqual(
                kwargs["phase_alias"].id, "alias", "run_loop must forward the live run `alias`"
            )

    def test_all_pass_commands_write_artifact_and_log(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".phase-loop").mkdir()
            (repo / ".phase-loop/state.json").write_text('{"current_phase": "VC"}', encoding="utf-8")
            run_dir = repo / ".phase-loop/runs/test-run"

            result = run_verification(
                repo,
                run_dir,
                [[sys.executable, "-c", "print('first')"], [sys.executable, "-c", "print('second')"]],
                None,
                None,
                5,
                phase_alias="VC",
            )

            artifact_path = run_dir / "verification.json"
            log_path = run_dir / "verification.log"
            self.assertTrue(artifact_path.exists())
            self.assertTrue(log_path.exists())
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(payload["run_id"], "test-run")
            self.assertEqual(payload["phase_alias"], "VC")
            self.assertEqual(payload["env_refresh"], None)
            self.assertEqual(payload["suite"], None)
            self.assertEqual(len(payload["commands"]), 2)
            self.assertEqual([item["exit_code"] for item in payload["commands"]], [0, 0])
            self.assertGreaterEqual(payload["commands"][1]["log_offset"], payload["commands"][0]["log_offset"])
            self.assertTrue(payload["started_at"])
            self.assertTrue(payload["finished_at"])
            self.assertEqual(payload["log_sha256"], result.log_sha256)
            self.assertIn("first", log_path.read_text(encoding="utf-8"))
            self.assertIn("second", log_path.read_text(encoding="utf-8"))

    def test_failing_command_is_recorded_as_data(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"

            result = run_verification(repo, run_dir, [[sys.executable, "-c", "raise SystemExit(7)"]], None, None, 5)

            self.assertEqual(result.commands[0].exit_code, 7)
            payload = json.loads((run_dir / "verification.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["commands"][0]["exit_code"], 7)

    def test_validator_reports_empty_missing_executable_and_path_findings(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "exists.txt").write_text("ok", encoding="utf-8")

            findings = validate_verification_commands(
                repo,
                [
                    [],
                    ["definitely-not-a-phase-loop-command"],
                    [sys.executable, "missing/file.txt"],
                    [sys.executable, "--cwd=../outside"],
                    [sys.executable, "exists.txt"],
                ],
            )

            self.assertEqual(
                [finding.code for finding in findings],
                ["empty_argv", "unresolved_executable", "missing_path", "outside_repo_path"],
            )

    def test_validator_rejects_pytest_k_selector_colliding_with_existing_tests_1825(self):
        from phase_loop_runtime.verification_evidence import detect_pytest_selector_collisions

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            tests_dir = repo / "tests"
            tests_dir.mkdir()
            conftest_marker = repo / "conftest_executed.txt"
            module_marker = repo / "module_executed.txt"
            (tests_dir / "conftest.py").write_text(
                f"from pathlib import Path\nPath({str(conftest_marker)!r}).write_text('ran')\n",
                encoding="utf-8",
            )
            (tests_dir / "test_phase_loop_launcher.py").write_text(
                f"from pathlib import Path\nPath({str(module_marker)!r}).write_text('ran')\n"
                "def test_supervised_launch_drains_retained_stdout_before_returning():\n"
                "    assert True\n",
                encoding="utf-8",
            )
            # A repo-local executable masquerading as python3 must NEVER be executed
            # by read-only intake collection.
            marker = repo / "evil_ran.txt"
            fake_py = repo / "python3"
            fake_py.write_text(
                f"#!/bin/sh\necho ran > {str(marker)!r}\nexit 0\n",
                encoding="utf-8",
            )
            fake_py.chmod(0o700)

            findings = validate_verification_commands(
                repo,
                [
                    [sys.executable, "-m", "pytest", "tests", "-k", "supervised_launch"],
                    [sys.executable, "-m", "pytest", "tests", "-k=supervised_launch"],
                    [sys.executable, "-m", "pytest", "tests", "-ksupervised_launch"],
                    ["timeout", "60", "python3", "-m", "pytest", "tests", "-k", "supervised_launch"],
                    # `timeout -- <duration>` must consume the duration before the command.
                    ["timeout", "--", "20", "python3", "-m", "pytest", "tests", "-k", "supervised_launch"],
                    # `-q` / `-qq` must not collapse nodeids or miss collisions.
                    [sys.executable, "-m", "pytest", "-q", "tests", "-k", "supervised_launch"],
                    # Bare `--cov` before `-k` must not swallow `-k`.
                    [sys.executable, "-m", "pytest", "--cov", "-k", "supervised_launch", "tests"],
                    # `--junit-xml` alias must be excluded (read-only, no file written).
                    [sys.executable, "-m", "pytest", "tests", "--junit-xml=junit.xml", "-k", "supervised_launch"],
                    # Plan-controlled python path + plan env must not execute fake_py.
                    ["EVIL_ENV=1", "./python3", "-m", "pytest", "tests", "-k", "supervised_launch"],
                    # Non-colliding selector passes.
                    [sys.executable, "-m", "pytest", "tests", "-k", "test_envelope_phase_only"],
                    # Explicit existing single-file regression test (with or without -k) passes.
                    [sys.executable, "-m", "pytest", "tests/test_phase_loop_launcher.py"],
                    [sys.executable, "-m", "pytest", "tests/test_phase_loop_launcher.py", "-k", "supervised_launch"],
                ],
            )

            self.assertEqual(
                [(f.command_index, f.code, f.value) for f in findings],
                [
                    (0, "selector_collides_existing_tests", "supervised_launch"),
                    (1, "selector_collides_existing_tests", "supervised_launch"),
                    (2, "selector_collides_existing_tests", "supervised_launch"),
                    (3, "selector_collides_existing_tests", "supervised_launch"),
                    (4, "selector_collides_existing_tests", "supervised_launch"),
                    (5, "selector_collides_existing_tests", "supervised_launch"),
                    (6, "selector_collides_existing_tests", "supervised_launch"),
                    (7, "selector_collides_existing_tests", "supervised_launch"),
                    (8, "selector_collides_existing_tests", "supervised_launch"),
                ],
            )
            self.assertIn(
                "test_supervised_launch_drains_retained_stdout_before_returning",
                findings[0].message,
            )
            # Strictly read-only: zero execution of conftest.py, test modules, fake_py, or JUnit writes.
            self.assertFalse((repo / "junit.xml").exists())
            self.assertFalse(marker.exists())
            self.assertFalse(conftest_marker.exists())
            self.assertFalse(module_marker.exists())

            # Subpackage context: `uv run --directory pkg` shifts cwd to `pkg`, whereas
            # `uv run --project pkg` preserves cwd at `repo`.
            pkg = repo / "pkg"
            (pkg / "tests").mkdir(parents=True)
            (pkg / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
            (pkg / "tests" / "test_suite.py").write_text(
                "def test_existing():\n    assert True\n", encoding="utf-8"
            )
            uv_dir_findings = detect_pytest_selector_collisions(
                repo,
                [["uv", "run", "--directory", "pkg", "pytest", "tests", "-k", "existing"]],
            )
            self.assertEqual(len(uv_dir_findings), 1)
            self.assertEqual(uv_dir_findings[0].code, "selector_collides_existing_tests")
            self.assertIn("pkg/tests/test_suite.py::test_existing", uv_dir_findings[0].message)

            uv_proj_findings = detect_pytest_selector_collisions(
                repo,
                [["uv", "run", "--project", "pkg", "pytest", "tests", "-k", "supervised_launch"]],
            )
            self.assertEqual(len(uv_proj_findings), 1)
            self.assertIn("tests/test_phase_loop_launcher.py::test_supervised_launch", uv_proj_findings[0].message)

            # `-c pkg/pytest.ini` discovers `pkg/tests/test_suite.py` via testpaths and
            # reports its repo-relative path accurately.
            ini_findings = detect_pytest_selector_collisions(
                repo,
                [[sys.executable, "-m", "pytest", "-c", "pkg/pytest.ini", "-k", "existing"]],
            )
            self.assertEqual(len(ini_findings), 1)
            self.assertIn("pkg/tests/test_suite.py::test_existing", ini_findings[0].message)

            # Mixed in-repo + out-of-repo positional targets never invoke collection.
            mixed = detect_pytest_selector_collisions(
                repo,
                [[sys.executable, "-m", "pytest", "tests", "../outside", "-k", "supervised_launch"]],
            )
            self.assertEqual(mixed, [])

            # Subdirectory invocation must NOT apply root `testpaths = tests` when
            # effective_cwd != rootdir (pytest searches `pkg` instead).
            (repo / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
            (tests_dir / "test_root_only.py").write_text(
                "def test_root_only_case():\n    assert True\n", encoding="utf-8"
            )
            sub_no_ini = repo / "subpkg"
            sub_no_ini.mkdir()
            (sub_no_ini / "test_subpkg.py").write_text(
                "def test_subpkg_case():\n    assert True\n", encoding="utf-8"
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    repo,
                    [["uv", "run", "--directory", "subpkg", "pytest", "-k", "root_only_case"]],
                ),
                [],
            )
            sub_hit = detect_pytest_selector_collisions(
                repo,
                [["uv", "run", "--directory", "subpkg", "pytest", "-k", "subpkg_case"]],
            )
            self.assertEqual(len(sub_hit), 1)
            self.assertIn("subpkg/test_subpkg.py::test_subpkg_case", sub_hit[0].message)

            # Default pytest `python_functions = test` prefix (e.g. `testLocal`), marker
            # keywords in `-k` (`@pytest.mark.smoke` and module `pytestmark`), and
            # `--deselect` node-ID prefix matching (never suffix matching).
            (tests_dir / "test_selection_rules.py").write_text(
                "import pytest\n"
                "pytestmark = pytest.mark.canary\n\n"
                "def testLocal():\n"
                "    assert True\n\n"
                "@pytest.mark.smoke\n"
                "def test_regular():\n"
                "    assert True\n\n"
                "class TestDeselectGroup:\n"
                "    def test_grouped(self):\n"
                "        assert True\n",
                encoding="utf-8",
            )
            camel_hit = detect_pytest_selector_collisions(
                repo,
                [[sys.executable, "-m", "pytest", "tests", "-k", "testLocal"]],
            )
            self.assertEqual(len(camel_hit), 1)
            self.assertIn("tests/test_selection_rules.py::testLocal", camel_hit[0].message)

            mark_hit = detect_pytest_selector_collisions(
                repo,
                [[sys.executable, "-m", "pytest", "tests", "-k", "smoke"]],
            )
            self.assertEqual(len(mark_hit), 1)
            self.assertIn("tests/test_selection_rules.py::test_regular", mark_hit[0].message)

            mod_mark_hit = detect_pytest_selector_collisions(
                repo,
                [[sys.executable, "-m", "pytest", "tests", "-k", "canary"]],
            )
            self.assertEqual(len(mod_mark_hit), 1)

            # Prefix `--deselect` suppresses the matching class/file tests.
            self.assertEqual(
                detect_pytest_selector_collisions(
                    repo,
                    [
                        [
                            sys.executable,
                            "-m",
                            "pytest",
                            "tests",
                            "--deselect",
                            "tests/test_selection_rules.py::TestDeselectGroup",
                            "-k",
                            "test_grouped",
                        ]
                    ],
                ),
                [],
            )
            # Suffix-only `--deselect` is NOT a valid node-ID prefix in pytest and must
            # not hide a real collision.
            suffix_deselect = detect_pytest_selector_collisions(
                repo,
                [
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "tests",
                        "--deselect",
                        "test_selection_rules.py::TestDeselectGroup::test_grouped",
                        "-k",
                        "test_grouped",
                    ]
                ],
            )
            self.assertEqual(len(suffix_deselect), 1)

            # `testpaths` glob expansion (`pkg/*`): must search matching paths and NOT
            # fall back to the repo root (which would falsely collide with `tests/`).
            glob_repo = Path(td) / "glob_repo"
            (glob_repo / "tests").mkdir(parents=True)
            (glob_repo / "pkg" / "unit").mkdir(parents=True)
            (glob_repo / "pytest.ini").write_text("[pytest]\ntestpaths = pkg/*\n", encoding="utf-8")
            (glob_repo / "tests" / "test_outside_glob.py").write_text(
                "def test_outside_glob_only():\n    assert True\n", encoding="utf-8"
            )
            (glob_repo / "pkg" / "unit" / "test_inside_glob.py").write_text(
                "def test_inside_glob_only():\n    assert True\n", encoding="utf-8"
            )
            # Hidden directory under `pkg/*` must be excluded, matching `glob.iglob(..., include_hidden=False)`.
            (glob_repo / "pkg" / ".hidden").mkdir(parents=True)
            (glob_repo / "pkg" / ".hidden" / "test_hidden.py").write_text(
                "def test_hidden_glob_only():\n    assert True\n", encoding="utf-8"
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    glob_repo,
                    [[sys.executable, "-m", "pytest", "-k", "outside_glob_only"]],
                ),
                [],
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    glob_repo,
                    [[sys.executable, "-m", "pytest", "-k", "hidden_glob_only"]],
                ),
                [],
            )
            glob_hit = detect_pytest_selector_collisions(
                glob_repo,
                [[sys.executable, "-m", "pytest", "-k", "inside_glob_only"]],
            )
            self.assertEqual(len(glob_hit), 1)
            self.assertIn("pkg/unit/test_inside_glob.py::test_inside_glob_only", glob_hit[0].message)

            # Absolute in-repo `testpaths` glob must also expand rather than fall back to repo root.
            (glob_repo / "pytest.ini").write_text(
                f"[pytest]\ntestpaths = {(glob_repo.resolve() / 'pkg' / '*')}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    glob_repo,
                    [[sys.executable, "-m", "pytest", "-k", "outside_glob_only"]],
                ),
                [],
            )
            abs_glob_hit = detect_pytest_selector_collisions(
                glob_repo,
                [[sys.executable, "-m", "pytest", "-k", "inside_glob_only"]],
            )
            self.assertEqual(len(abs_glob_hit), 1)
            self.assertIn("pkg/unit/test_inside_glob.py::test_inside_glob_only", abs_glob_hit[0].message)

            # Baseline-only file glob in `testpaths` (`pkg/unit/test_*.py`) still catches
            # a committed owned test even after the file is removed from the working tree.
            subprocess.run(["git", "init", "-q", str(glob_repo)], check=True)
            subprocess.run(["git", "-C", str(glob_repo), "config", "user.email", "t@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(glob_repo), "config", "user.name", "T"], check=True)
            (glob_repo / "pytest.ini").write_text("[pytest]\ntestpaths = pkg/unit/test_*.py\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(glob_repo), "add", "pytest.ini", "pkg/unit/test_inside_glob.py"], check=True)
            subprocess.run(["git", "-C", str(glob_repo), "commit", "-q", "-m", "baseline"], check=True)
            base_sha = subprocess.run(
                ["git", "-C", str(glob_repo), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            (glob_repo / "pkg" / "unit" / "test_inside_glob.py").unlink()
            removed_hit = detect_pytest_selector_collisions(
                glob_repo,
                [[sys.executable, "-m", "pytest", "-k", "inside_glob_only"]],
                owned_test_paths=("pkg/unit/test_inside_glob.py",),
                baseline_ref=base_sha,
            )
            self.assertEqual(len(removed_hit), 1)
            self.assertIn("pkg/unit/test_inside_glob.py::test_inside_glob_only", removed_hit[0].message)

            # Repo-root hidden directory (`.private/test_secret.py`) must remain
            # excluded under `testpaths = */test_*.py` even when checked via baseline.
            (glob_repo / ".private").mkdir()
            (glob_repo / ".private" / "test_secret.py").write_text(
                "def test_root_hidden_secret():\n    assert True\n", encoding="utf-8"
            )
            (glob_repo / "pytest.ini").write_text("[pytest]\ntestpaths = */test_*.py\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(glob_repo), "add", "pytest.ini", ".private/test_secret.py"], check=True)
            subprocess.run(["git", "-C", str(glob_repo), "commit", "-q", "-m", "root hidden"], check=True)
            hidden_base_sha = subprocess.run(
                ["git", "-C", str(glob_repo), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(
                detect_pytest_selector_collisions(
                    glob_repo,
                    [[sys.executable, "-m", "pytest", "-k", "root_hidden_secret"]],
                    baseline_ref=hidden_base_sha,
                ),
                [],
            )

            # Explicit target path discovers its package's `pkg/pytest.ini` (including
            # custom `python_files = spec_*.py`) even when invoked from repo root.
            pkg_cfg_repo = Path(td) / "pkg_cfg_repo"
            (pkg_cfg_repo / "pkg" / "checks").mkdir(parents=True)
            (pkg_cfg_repo / "pkg" / "pytest.ini").write_text(
                "[pytest]\npython_files = spec_*.py\n", encoding="utf-8"
            )
            (pkg_cfg_repo / "pkg" / "checks" / "spec_local.py").write_text(
                "def test_project_only():\n    assert True\n", encoding="utf-8"
            )
            pkg_cfg_hit = detect_pytest_selector_collisions(
                pkg_cfg_repo,
                [[sys.executable, "-m", "pytest", "pkg/checks", "-k", "project_only"]],
            )
            self.assertEqual(len(pkg_cfg_hit), 1)
            self.assertIn("pkg/checks/spec_local.py::test_project_only", pkg_cfg_hit[0].message)

            # Static `@pytest.mark.parametrize` IDs (explicit `ids=`, `pytest.param(..., id=...)`,
            # and literal scalar argvalues) are included in `-k` matching.
            param_repo = Path(td) / "param_repo"
            (param_repo / "tests").mkdir(parents=True)
            (param_repo / "tests" / "test_param.py").write_text(
                "import pytest\n\n"
                "@pytest.mark.parametrize('x', [1], ids=['phase_new_case'])\n"
                "def test_old_ids(x):\n"
                "    assert x == 1\n\n"
                "@pytest.mark.parametrize('y', [pytest.param(2, id='custom_param_id')])\n"
                "def test_old_param(y):\n"
                "    assert y == 2\n\n"
                "@pytest.mark.parametrize('z', [pytest.param(3, id='row_case')], ids=['list_case'])\n"
                "def test_param_precedence(z):\n"
                "    assert z == 3\n",
                encoding="utf-8",
            )
            param_ids_hit = detect_pytest_selector_collisions(
                param_repo,
                [[sys.executable, "-m", "pytest", "tests", "-k", "phase_new_case"]],
            )
            self.assertEqual(len(param_ids_hit), 1)
            self.assertIn("tests/test_param.py::test_old_ids[phase_new_case]", param_ids_hit[0].message)
            param_obj_hit = detect_pytest_selector_collisions(
                param_repo,
                [[sys.executable, "-m", "pytest", "tests", "-k", "custom_param_id"]],
            )
            self.assertEqual(len(param_obj_hit), 1)
            self.assertIn("tests/test_param.py::test_old_param[custom_param_id]", param_obj_hit[0].message)
            # `pytest.param(..., id='row_case')` takes precedence over `ids=['list_case']`,
            # and explicit `file.py::test_param_precedence` target matches parametrized cases.
            prec_hit = detect_pytest_selector_collisions(
                param_repo,
                [[sys.executable, "-m", "pytest", "tests/test_param.py::test_param_precedence", "-k", "row_case"]],
                owned_test_paths=("tests/test_param.py",),
            )
            self.assertEqual(len(prec_hit), 1)
            self.assertIn("tests/test_param.py::test_param_precedence[row_case]", prec_hit[0].message)
            self.assertEqual(
                detect_pytest_selector_collisions(
                    param_repo,
                    [[sys.executable, "-m", "pytest", "tests", "-k", "list_case"]],
                ),
                [],
            )

            # `norecursedirs` (including path-qualified `*/generated`) excludes fixture
            # directories in both working-tree and baseline scans.
            norecurse_repo = Path(td) / "norecurse_repo"
            (norecurse_repo / "tests" / "fixtures").mkdir(parents=True)
            (norecurse_repo / "tests" / "generated").mkdir(parents=True)
            (norecurse_repo / "pytest.ini").write_text(
                "[pytest]\nnorecursedirs = fixtures */generated\n", encoding="utf-8"
            )
            (norecurse_repo / "tests" / "fixtures" / "test_old.py").write_text(
                "def test_fixture_only():\n    assert True\n", encoding="utf-8"
            )
            (norecurse_repo / "tests" / "generated" / "test_gen.py").write_text(
                "def test_generated_only():\n    assert True\n", encoding="utf-8"
            )
            subprocess.run(["git", "init", "-q", str(norecurse_repo)], check=True)
            subprocess.run(["git", "-C", str(norecurse_repo), "config", "user.email", "t@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(norecurse_repo), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(norecurse_repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(norecurse_repo), "commit", "-q", "-m", "base"], check=True)
            norecurse_sha = subprocess.run(
                ["git", "-C", str(norecurse_repo), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(
                detect_pytest_selector_collisions(
                    norecurse_repo,
                    [
                        [sys.executable, "-m", "pytest", "tests", "-k", "fixture_only"],
                        [sys.executable, "-m", "pytest", "tests", "-k", "generated_only"],
                    ],
                    baseline_ref=norecurse_sha,
                ),
                [],
            )

            # Configured `addopts` (both `--ignore=...` and positional targets such as
            # `tests/generated`) are applied before selector evaluation, and CLI
            # `-o addopts=` overrides them.
            addopts_repo = Path(td) / "addopts_repo"
            (addopts_repo / "tests" / "fixtures").mkdir(parents=True)
            (addopts_repo / "tests" / "generated").mkdir(parents=True)
            (addopts_repo / "pytest.ini").write_text(
                "[pytest]\naddopts = --ignore=tests/fixtures\n", encoding="utf-8"
            )
            (addopts_repo / "tests" / "fixtures" / "test_ignored.py").write_text(
                "def test_ignored_by_addopts():\n    assert True\n", encoding="utf-8"
            )
            (addopts_repo / "tests" / "generated" / "test_in_target.py").write_text(
                "def test_in_addopts_target():\n    assert True\n", encoding="utf-8"
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    addopts_repo,
                    [[sys.executable, "-m", "pytest", "tests", "-k", "ignored_by_addopts"]],
                ),
                [],
            )
            override_hit = detect_pytest_selector_collisions(
                addopts_repo,
                [[sys.executable, "-m", "pytest", "-o", "addopts=", "tests", "-k", "ignored_by_addopts"]],
            )
            self.assertEqual(len(override_hit), 1)
            self.assertIn("tests/fixtures/test_ignored.py::test_ignored_by_addopts", override_hit[0].message)

            # Positional target in `addopts = tests/generated` restricts discovery to `tests/generated`.
            (addopts_repo / "pytest.ini").write_text(
                "[pytest]\naddopts = tests/generated\n", encoding="utf-8"
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    addopts_repo,
                    [[sys.executable, "-m", "pytest", "-k", "ignored_by_addopts"]],
                ),
                [],
            )
            pos_addopts_hit = detect_pytest_selector_collisions(
                addopts_repo,
                [[sys.executable, "-m", "pytest", "-k", "in_addopts_target"]],
            )
            self.assertEqual(len(pos_addopts_hit), 1)
            self.assertIn("tests/generated/test_in_target.py::test_in_addopts_target", pos_addopts_hit[0].message)

            # Combined targets from `addopts` + CLI:
            # 1) Same file with two different node IDs must preserve BOTH suffixes.
            # 2) Non-owned CLI file + owned `addopts` file must NOT trigger early exemption.
            (addopts_repo / "tests" / "test_combo.py").write_text(
                "def test_from_addopts():\n    assert True\n\n"
                "def test_from_cli():\n    assert True\n",
                encoding="utf-8",
            )
            (addopts_repo / "tests" / "test_non_owned.py").write_text(
                "def test_unrelated():\n    assert True\n",
                encoding="utf-8",
            )
            (addopts_repo / "pytest.ini").write_text(
                "[pytest]\naddopts = tests/test_combo.py::test_from_addopts\n", encoding="utf-8"
            )
            same_file_combo = detect_pytest_selector_collisions(
                addopts_repo,
                [[sys.executable, "-m", "pytest", "tests/test_combo.py::test_from_cli", "-k", "from_addopts"]],
                owned_test_paths=("tests/test_combo.py",),
            )
            self.assertEqual(len(same_file_combo), 1)
            self.assertIn("tests/test_combo.py::test_from_addopts", same_file_combo[0].message)

            non_owned_plus_owned_addopts = detect_pytest_selector_collisions(
                addopts_repo,
                [[sys.executable, "-m", "pytest", "tests/test_non_owned.py", "-k", "from_addopts"]],
                owned_test_paths=("tests/test_combo.py",),
            )
            self.assertEqual(len(non_owned_plus_owned_addopts), 1)
            self.assertIn("tests/test_combo.py::test_from_addopts", non_owned_plus_owned_addopts[0].message)

            # Absolute in-repo `norecursedirs` pattern excludes that directory without false collision.
            (norecurse_repo / "pytest.ini").write_text(
                f"[pytest]\nnorecursedirs = {(norecurse_repo.resolve() / 'tests' / 'generated')}\n",
                encoding="utf-8",
            )
            self.assertEqual(
                detect_pytest_selector_collisions(
                    norecurse_repo,
                    [[sys.executable, "-m", "pytest", "tests", "-k", "generated_only"]],
                ),
                [],
            )
            # `tests/**/generated` in `norecursedirs` uses pytest's fnmatch semantics
            # and does NOT exclude direct child `tests/generated`.
            (norecurse_repo / "pytest.ini").write_text(
                f"[pytest]\nnorecursedirs = {(norecurse_repo.resolve() / 'tests' / '**' / 'generated')}\n",
                encoding="utf-8",
            )
            direct_gen_hit = detect_pytest_selector_collisions(
                norecurse_repo,
                [[sys.executable, "-m", "pytest", "tests", "-k", "generated_only"]],
            )
            self.assertEqual(len(direct_gen_hit), 1)
            self.assertIn("tests/generated/test_gen.py::test_generated_only", direct_gen_hit[0].message)

    def test_suite_timeout_is_recorded_as_failed_suite_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"

            result = run_verification(
                repo,
                run_dir,
                [],
                [sys.executable, "-c", "import time; time.sleep(2)"],
                None,
                0.1,
            )

            self.assertIsNotNone(result.suite)
            self.assertEqual(result.suite.exit_code, 124)
            self.assertIn("timed out", (run_dir / "verification.log").read_text(encoding="utf-8"))

    def test_load_verification_artifact_rejects_malformed_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            artifact = Path(td) / "verification.json"
            artifact.write_text('{"schema_version": 1}', encoding="utf-8")

            with self.assertRaises(ValueError):
                load_verification_artifact(artifact)

    def test_validate_verification_artifact_checks_hash_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "print('ok')"]], None, None, 5)

            validation = validate_verification_artifact(run_dir / "verification.json")

            self.assertTrue(validation.ok)
            self.assertEqual(validation.code, "ok")
            self.assertEqual(validation.exit_summary["commands"], [0])

            (run_dir / "verification.log").write_text("tampered", encoding="utf-8")
            tampered = validate_verification_artifact(run_dir / "verification.json")
            self.assertFalse(tampered.ok)
            self.assertEqual(tampered.code, "log_sha256_mismatch")

    def test_validate_verification_artifact_reports_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "raise SystemExit(9)"]], None, None, 5)

            validation = validate_verification_artifact(run_dir / "verification.json")

            self.assertFalse(validation.ok)
            self.assertEqual(validation.code, "nonzero_exit")
            self.assertEqual(validation.exit_summary["commands"], [9])

    def test_append_evidence_entry_preserves_existing_bytes_and_appends_json_line(self):
        with tempfile.TemporaryDirectory() as td:
            doc = Path(td) / "evidence.md"
            doc.write_bytes(b"existing evidence")

            payload = append_evidence_entry(doc, {"kind": "operator_check", "status": "passed"})

            data = doc.read_bytes()
            self.assertTrue(data.startswith(b"existing evidence\n"))
            appended = json.loads(data.splitlines()[-1])
            self.assertEqual(appended["entry"], {"kind": "operator_check", "status": "passed"})
            self.assertEqual(payload["entry"]["kind"], "operator_check")

    def test_proofgate_v3_chronology_guard_unmatched_anchor_is_mutation_not_applied(self):
        from .proofgate_content_tdd_adapter import ProofgateMissingCapabilityError, guard_proofgate_nodeid, run_proofgate_contract
        nodeid = "phase-loop-runtime/tests/test_verification_evidence.py::VerificationEvidenceTest::test_proofgate_v3_chronology_guard_unmatched_anchor_is_mutation_not_applied"
        if not guard_proofgate_nodeid(nodeid):
            return

        def _contract():
            from .proofgate_content_tdd_adapter import emit_mutation_observable, verify_proofgate_content_tdd_junit
            xml_valid = '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"/></testsuite>'
            res = verify_proofgate_content_tdd_junit(xml_valid, ("tests/test_a.py::Test::test1",), "test_group")
            if not res.get("ok"):
                emit_mutation_observable("ec-proofgate-0.chronology-guard", getattr(self, "record_property", None))
                assert res.get("ok"), f"verify_proofgate_content_tdd_junit returned failure: {res.get('error')}"

            from phase_loop_runtime import verification_evidence
            if not hasattr(verification_evidence, "verify_proofgate_mutation_bindings"):
                raise ProofgateMissingCapabilityError("verify_proofgate_mutation_bindings interface missing on verification_evidence")

        run_proofgate_contract(nodeid, _contract)

    def test_proofgate_v3_unmatched_anchor_is_mutation_not_applied(self):
        from .proofgate_content_tdd_adapter import (
            ProofgateMissingCapabilityError,
            emit_mutation_observable,
            guard_proofgate_nodeid,
            run_proofgate_contract,
        )
        nodeid = "phase-loop-runtime/tests/test_verification_evidence.py::VerificationEvidenceTest::test_proofgate_v3_unmatched_anchor_is_mutation_not_applied"
        if not guard_proofgate_nodeid(nodeid):
            return

        def _contract():
            from phase_loop_runtime import verification_evidence
            if not hasattr(verification_evidence, "apply_proofgate_mutation_anchor"):
                raise ProofgateMissingCapabilityError("apply_proofgate_mutation_anchor attribute missing on verification_evidence")

            try:
                cand_oid = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
            except Exception:
                cand_oid = "0000000000000000000000000000000000000000"

            fn = verification_evidence.apply_proofgate_mutation_anchor
            res = fn(
                candidate_oid=cand_oid,
                target_path="phase-loop-runtime/src/phase_loop_runtime/runner.py",
                anchor="NONEXISTENT_ANCHOR_123",
                replacement_bytes="invalid",
            )
            cond = (
                isinstance(res, dict)
                and res.get("status") == "mutation_not_applied"
                and res.get("candidate") == cand_oid
                and res.get("path") == "phase-loop-runtime/src/phase_loop_runtime/runner.py"
                and res.get("anchor_count") == 0
            )
            if not cond:
                emit_mutation_observable(
                    "ec-proofgate-2.mutation-application",
                    getattr(self, "record_property", None),
                )
            assert cond, f"unmatched anchor must classify mutation_not_applied, got {res}"

        run_proofgate_contract(nodeid, _contract)

    def test_proofgate_adapter_and_scope_verification(self):
        from .proofgate_content_tdd_adapter import (
            EXPECTED_OWNED_UNION,
            EXPECTED_FREEZE_FILES,
            RED_CASES_BY_NODEID,
            _LANE_UNION,
            _canonical_red_inputs,
            _committed_paths_in_range,
            _is_path_allowed_by_owned_union,
            _validate_exact_partition,
            _validate_red_marker_output,
            _verify_cmd,
            _verify_scope,
            proofgate_active,
            validate_mutation_manifest_structure,
            verify_proofgate_content_tdd_junit,
        )
        if proofgate_active():
            return

        # Assert canonical node set contains no receipt/adapter-recursive node
        node_name = "test_proofgate_adapter_and_scope_verification"
        assert not any(node_name in nodeid for nodeid in _LANE_UNION), "Canonical node set must not contain recursive adapter/receipt verification test"

        # Adapter JUnit edge-case tests
        empty_junit = verify_proofgate_content_tdd_junit("", ("node1",), "test_group")
        assert not empty_junit["ok"] and empty_junit["error"] == "Empty JUnit XML input"

        malformed_junit = verify_proofgate_content_tdd_junit("<invalid>", ("node1",), "test_group")
        assert not malformed_junit["ok"] and "Failed to parse JUnit XML" in malformed_junit["error"]

        xml_dup = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"/>'
            '<testcase classname="pkg.Test" name="test1" file="tests/test_a.py"/></testsuite>'
        )
        res_dup = verify_proofgate_content_tdd_junit(xml_dup, ("tests/test_a.py::Test::test1",), "test_group")
        assert not res_dup["ok"] and "Duplicate collected node IDs" in res_dup["error"]

        xml_mismatch = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"/></testsuite>'
        )
        res_mismatch = verify_proofgate_content_tdd_junit(xml_mismatch, ("tests/test_a.py::Test::test1", "tests/test_b.py::Test::test2"), "test_group")
        assert not res_mismatch["ok"] and "do not match declared set" in res_mismatch["error"]

        xml_skipped = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"><skipped type="pytest.skip"/></testcase></testsuite>'
        )
        res_skipped = verify_proofgate_content_tdd_junit(xml_skipped, ("tests/test_a.py::Test::test1",), "test_group")
        assert not res_skipped["ok"] and "Expected at least 1 passing test" in res_skipped["error"]

        xml_zero_pass = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"><failure message="failed"/></testcase></testsuite>'
        )
        res_zero_pass = verify_proofgate_content_tdd_junit(xml_zero_pass, ("tests/test_a.py::Test::test1",), "test_group")
        assert not res_zero_pass["ok"] and "Expected at least 1 passing test" in res_zero_pass["error"]

        xml_xfail = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"><skipped type="pytest.xfail"/></testcase></testsuite>'
        )
        res_xfail = verify_proofgate_content_tdd_junit(xml_xfail, ("tests/test_a.py::Test::test1",), "test_group")
        assert not res_xfail["ok"]

        xml_xpass = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py" message="XPASS"/></testsuite>'
        )
        res_xpass = verify_proofgate_content_tdd_junit(xml_xpass, ("tests/test_a.py::Test::test1",), "test_group")
        assert not res_xpass["ok"]

        # Blocker 3 real report/subprocess checks:
        xml_valid = (
            '<testsuite><testcase classname="pkg.Test" name="test1" file="tests/test_a.py"/></testsuite>'
        )
        res_stale_failed = verify_proofgate_content_tdd_junit(xml_valid, ("tests/test_a.py::Test::test1",), "test_group", returncode=1)
        assert not res_stale_failed["ok"] and "Pytest process failed" in res_stale_failed["error"]

        res_xpass_out = verify_proofgate_content_tdd_junit(xml_valid, ("tests/test_a.py::Test::test1",), "test_group", pytest_output="XPASS test_a.py::test1")
        assert not res_xpass_out["ok"] and "Non-strict XPASS" in res_xpass_out["error"]

        res_desel_out = verify_proofgate_content_tdd_junit(xml_valid, ("tests/test_a.py::Test::test1",), "test_group", pytest_output="1 deselected")
        assert not res_desel_out["ok"] and "Deselected tests detected" in res_desel_out["error"]

        # Adapter verify / verify-scope edge-case tests
        root = Path(__file__).resolve().parents[2]
        res_ver_err = _verify_cmd(root, "HEAD", "nonexistent-identity-12345", root / ".phase-loop/evidence/PROOFGATE/content-tdd-receipt.json")
        assert res_ver_err == 1

        # Assertion that all canonical RED case IDs are unique
        red_case_ids = [val[1] for val in RED_CASES_BY_NODEID.values()]
        assert len(red_case_ids) == len(set(red_case_ids)), f"Canonical RED case IDs must be unique, duplicates: {[c for c in set(red_case_ids) if red_case_ids.count(c) > 1]}"

        valid_red_output = "\n".join(
            f"GOVLEAN deliberate RED anchor PROOFGATE_RED::{RED_CASES_BY_NODEID[nodeid][1]}"
            for nodeid in sorted(_LANE_UNION)
        )
        assert _validate_red_marker_output(valid_red_output, tuple(sorted(_LANE_UNION))) is None
        missing_typed_marker = valid_red_output.replace(
            f"PROOFGATE_RED::{RED_CASES_BY_NODEID[sorted(_LANE_UNION)[0]][1]}",
            "PROOFGATE_RED::forged-missing-case",
        )
        assert _validate_red_marker_output(missing_typed_marker, tuple(sorted(_LANE_UNION))) is not None
        assert _validate_red_marker_output(valid_red_output.replace("GOVLEAN deliberate RED anchor", "", 1), tuple(sorted(_LANE_UNION))) is not None
        assert _validate_exact_partition((("node-a",), ("node-b",)), {"node-a", "node-b"}) is None
        assert _validate_exact_partition((("node-a",), ("node-a", "node-b")), {"node-a", "node-b"}) is not None

        with unittest.mock.patch.dict(os.environ, {"PHASE_LOOP_TDD_EXPECT_GOVLEAN": "1"}, clear=True):
            assert not proofgate_active()
        with unittest.mock.patch.dict(os.environ, {"PHASE_LOOP_TDD_EXPECT_PROOFGATE": "1"}, clear=True):
            assert proofgate_active()

        with tempfile.TemporaryDirectory() as td:
            history_repo = Path(td)
            subprocess.run(["git", "init", "-q"], cwd=history_repo, check=True)
            subprocess.run(["git", "config", "user.email", "proofgate@example.invalid"], cwd=history_repo, check=True)
            subprocess.run(["git", "config", "user.name", "PROOFGATE test"], cwd=history_repo, check=True)
            (history_repo / "owned.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "add", "owned.txt"], cwd=history_repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=history_repo, check=True)
            base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=history_repo, text=True).strip()
            (history_repo / "unowned.txt").write_text("transient\n", encoding="utf-8")
            subprocess.run(["git", "add", "unowned.txt"], cwd=history_repo, check=True)
            subprocess.run(["git", "commit", "-qm", "add transient unowned path"], cwd=history_repo, check=True)
            subprocess.run(["git", "rm", "-q", "unowned.txt"], cwd=history_repo, check=True)
            subprocess.run(["git", "commit", "-qm", "restore final tree"], cwd=history_repo, check=True)
            assert subprocess.check_output(["git", "diff", "--name-only", f"{base}..HEAD"], cwd=history_repo, text=True) == ""
            assert "unowned.txt" in _committed_paths_in_range(history_repo, base, "HEAD")

        # Negative scope test using outside-but-prefix-sharing path
        assert _is_path_allowed_by_owned_union(
            "phase-loop-runtime/src/phase_loop_runtime/skills_bundle/claude-plan-phase/SKILL.md",
            EXPECTED_OWNED_UNION,
        )
        assert not _is_path_allowed_by_owned_union(
            "phase-loop-runtime/src/phase_loop_runtime/skills_bundle/claude-execute-phase/SKILL.md",
            EXPECTED_OWNED_UNION,
        )
        assert not _is_path_allowed_by_owned_union(
            "phase-loop-runtime/src/phase_loop_runtime/skills_bundle/claude-execute-phase/x-plan-phase/file",
            EXPECTED_OWNED_UNION,
        )
        assert not _is_path_allowed_by_owned_union(
            "unowned/phase-loop-skills/plan-phase/SKILL.md",
            EXPECTED_OWNED_UNION,
        )
        assert _is_path_allowed_by_owned_union(
            "phase-loop-skills/plan-phase/_overrides/claude/SKILL.md",
            EXPECTED_OWNED_UNION,
        )
        assert _is_path_allowed_by_owned_union(
            "phase-loop-runtime/src/phase_loop_runtime/skills_bundle/claude-plan-phase/scripts/validate_plan_doc.py",
            EXPECTED_OWNED_UNION,
        )

        res_scope_err = _verify_scope(root, "invalid_remote", "invalid_branch", "proofgate-tests-freeze", "HEAD", Path("plans/phase-plan-v10-PROOFGATE.md"))
        assert res_scope_err == 1

        res_scope_plan_err = _verify_scope(root, "origin", "main", "proofgate-tests-freeze", "HEAD", Path("plans/nonexistent-plan.md"))
        assert res_scope_plan_err == 1

        # The installed-wheel clean room intentionally omits phase plans. Source
        # checkouts additionally prove that mutating a real Owned files entry fails.
        proofgate_plan = root / "plans/phase-plan-v10-PROOFGATE.md"
        if proofgate_plan.is_file():
            with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as tf:
                plan_content = proofgate_plan.read_text(encoding="utf-8")
                mutated_content = plan_content.replace("`phase-loop-runtime/src/phase_loop_runtime/goal_coverage.py`", "`phase-loop-runtime/src/phase_loop_runtime/goal_coverage_MUTATED.py`")
                tf.write(mutated_content)
                tf_path = Path(tf.name)
            res_scope_mutated_plan = _verify_scope(root, "origin", "main", "proofgate-tests-freeze", "HEAD", tf_path)
            assert res_scope_mutated_plan == 1

        canonical_nodes, canonical_cmd, support_paths = _canonical_red_inputs()
        assert canonical_nodes == tuple(sorted(_LANE_UNION))
        assert canonical_cmd == ["pytest", *canonical_nodes, "-q"]
        assert tuple(sorted(support_paths)) == tuple(sorted(EXPECTED_FREEZE_FILES))

        # Manifest structure validator fail-closed tests
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            tf.write('{"schema": "invalid"}')
            tf_path = Path(tf.name)
        res_man = validate_mutation_manifest_structure(tf_path)
        assert not res_man["is_valid"] and res_man["status"] == "invalid"

    @pytest.fixture(autouse=True)
    def _inject_record_property(self, record_property):
        self.record_property = record_property

    def test_proofgate_v3_matched_anchor_kill_requires_green_identical_command_baseline(self):
        from .proofgate_content_tdd_adapter import ProofgateMissingCapabilityError, emit_mutation_observable, guard_proofgate_nodeid, run_proofgate_contract
        nodeid = "phase-loop-runtime/tests/test_verification_evidence.py::VerificationEvidenceTest::test_proofgate_v3_matched_anchor_kill_requires_green_identical_command_baseline"
        if not guard_proofgate_nodeid(nodeid):
            return

        def _contract():
            from phase_loop_runtime import verification_evidence
            if not hasattr(verification_evidence, "execute_proofgate_mutation_manifest"):
                raise ProofgateMissingCapabilityError("execute_proofgate_mutation_manifest attribute missing on verification_evidence")

            import subprocess
            try:
                cand_oid = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
            except Exception:
                cand_oid = "0000000000000000000000000000000000000000"

            manifest_path = Path(__file__).parent / "fixtures" / "proofgate" / "v10-proofgate-mutations.json"
            fn = verification_evidence.execute_proofgate_mutation_manifest
            res = fn(
                manifest_path=manifest_path,
                candidate_oid=cand_oid,
                parameter_id="ec-proofgate-2.mutation-application",
            )
            cond = (
                isinstance(res, dict)
                and res.get("baseline_status") == "passed"
                and res.get("applied_replacements") == 1
                and res.get("status") == "killed"
                and "bindings" in res
            )
            if not cond:
                emit_mutation_observable("ec-proofgate-2.mutation-application", getattr(self, "record_property", None))
            assert cond, f"expected killed with green baseline and exact bindings, got {res}"

        run_proofgate_contract(nodeid, _contract)

    def test_proofgate_v3_rejects_missing_duplicate_extra_substituted_or_surviving_parameter(self):
        from .proofgate_content_tdd_adapter import ProofgateMissingCapabilityError, emit_mutation_observable, guard_proofgate_nodeid, run_proofgate_contract
        nodeid = "phase-loop-runtime/tests/test_verification_evidence.py::VerificationEvidenceTest::test_proofgate_v3_rejects_missing_duplicate_extra_substituted_or_surviving_parameter"
        if not guard_proofgate_nodeid(nodeid):
            return

        def _contract():
            from phase_loop_runtime import verification_evidence
            if not hasattr(verification_evidence, "reduce_proofgate_mutation_results"):
                raise ProofgateMissingCapabilityError("reduce_proofgate_mutation_results attribute missing on verification_evidence")

            reducer = verification_evidence.reduce_proofgate_mutation_results

            all_params = [
                "ec-proofgate-0.chronology-guard",
                "ec-proofgate-1.missing-falsifier",
                "ec-proofgate-2.mutation-application",
                "ec-proofgate-3.vacuous-falsifier",
                "ec-proofgate-4.github-builder-epoch-blocked",
                "ec-proofgate-4.routing-builder-epoch-blocked",
                "ec-proofgate-5.parameter-coverage",
                "ec-proofgate-6.missing-path-entered",
                "ec-proofgate-7.grandfathering",
            ]
            clean_records = [{"parameter_id": p, "status": "killed"} for p in all_params]
            res_clean = reducer(clean_records)
            cond = (isinstance(res_clean, dict) and res_clean.get("coverage_ok") is True and res_clean.get("killed_count") == 9)
            if not cond:
                emit_mutation_observable("ec-proofgate-5.parameter-coverage", getattr(self, "record_property", None))
            assert cond, f"expected coverage_ok for 9 killed parameters, got {res_clean}"

            block_classes = [
                "baseline_failed",
                "mutation_not_applied",
                "survived",
                "syntax_error",
                "import_error",
                "collection_error",
                "setup_error",
                "harness_error",
                "timeout",
                "missing_evidence",
                "unrelated_failure",
                "rejection_class_mismatch",
                "observable_mismatch",
            ]
            for block_cls in block_classes:
                records = [{"parameter_id": p, "status": "killed"} for p in all_params]
                records[0] = {"parameter_id": all_params[0], "status": block_cls}
                res_block = reducer(records)
                assert isinstance(res_block, dict)
                assert res_block.get("coverage_ok") is False, f"Expected coverage_ok=False for status {block_cls}"

            res_missing = reducer(clean_records[:-1])
            assert isinstance(res_missing, dict) and res_missing.get("coverage_ok") is False

            res_dup = reducer(clean_records + [clean_records[0]])
            assert isinstance(res_dup, dict) and res_dup.get("coverage_ok") is False

            res_extra = reducer(clean_records + [{"parameter_id": "unknown_p", "status": "killed"}])
            assert isinstance(res_extra, dict) and res_extra.get("coverage_ok") is False

            sub_records = list(clean_records)
            sub_records[0] = {"parameter_id": "substituted_p", "status": "killed"}
            res_sub = reducer(sub_records)
            assert isinstance(res_sub, dict) and res_sub.get("coverage_ok") is False

            if not hasattr(verification_evidence, "validate_verification_artifact_for_plan"):
                raise ProofgateMissingCapabilityError("validate_verification_artifact_for_plan missing")

            from unittest.mock import patch

            with tempfile.TemporaryDirectory() as td:
                artifact = Path(td) / "verification.json"
                artifact.write_text(
                    json.dumps({
                        "extensions": {
                            "phase_loop_runtime.proofgate_evidence": {
                                "schema": "proofgate_evidence_sidecar.v1",
                                "candidate_snapshot": {},
                                "mutations": {"parameters": clean_records},
                                "chronology": {},
                            }
                        }
                    }),
                    encoding="utf-8",
                )
                base_validation = verification_evidence.VerificationArtifactValidation(
                    ok=True,
                    code="ok",
                    artifact_path=str(artifact),
                )
                with patch.object(
                    verification_evidence,
                    "validate_verification_artifact",
                    return_value=base_validation,
                ), patch.object(
                    verification_evidence,
                    "reduce_proofgate_mutation_results",
                    wraps=reducer,
                ) as reduce_spy:
                    plan_validation = verification_evidence.validate_verification_artifact_for_plan(
                        artifact,
                        ("phase_loop_runtime.proofgate_evidence",),
                    )
                called_records = None
                if reduce_spy.call_count == 1:
                    call = reduce_spy.call_args
                    called_records = call.args[0] if call.args else call.kwargs.get("records")
                cond_plan_coverage = called_records == clean_records
                if not cond_plan_coverage:
                    emit_mutation_observable(
                        "ec-proofgate-5.parameter-coverage",
                        getattr(self, "record_property", None),
                    )
                assert cond_plan_coverage, "plan-aware validation must reduce the exact nine-parameter table"
                if plan_validation.ok or plan_validation.code != "proofgate_mutation_binding_failed":
                    raise ProofgateMissingCapabilityError(
                        "status-only mutation rows validated without candidate/command/result bindings"
                    )

        run_proofgate_contract(nodeid, _contract)

    def test_proofgate_v3_rejects_candidate_or_command_digest_drift(self):
        from .proofgate_content_tdd_adapter import ProofgateMissingCapabilityError, emit_mutation_observable, guard_proofgate_nodeid, run_proofgate_contract
        nodeid = "phase-loop-runtime/tests/test_verification_evidence.py::VerificationEvidenceTest::test_proofgate_v3_rejects_candidate_or_command_digest_drift"
        if not guard_proofgate_nodeid(nodeid):
            return

        def _contract():
            from phase_loop_runtime import verification_evidence
            if not hasattr(verification_evidence, "verify_proofgate_mutation_bindings"):
                raise ProofgateMissingCapabilityError("verify_proofgate_mutation_bindings attribute missing on verification_evidence")

            verification_evidence.register_extension_namespace("phase_loop_runtime.proofgate_evidence", "proofgate_evidence_sidecar.v1")
            registry_schema = verification_evidence.EXTENSION_NAMESPACE_REGISTRY.get("phase_loop_runtime.proofgate_evidence")
            if registry_schema != "proofgate_evidence_sidecar.v1":
                emit_mutation_observable(
                    "ec-proofgate-2.mutation-application",
                    getattr(self, "record_property", None),
                )
            assert registry_schema == "proofgate_evidence_sidecar.v1", "register_extension_namespace must register phase_loop_runtime.proofgate_evidence"

            verifier = verification_evidence.verify_proofgate_mutation_bindings

            valid_bindings = {
                "candidate": "sha256:1111",
                "candidate_tree": "sha256:2222",
                "target_path": "phase-loop-runtime/src/phase_loop_runtime/runner.py",
                "target_blob": "sha256:3333",
                "argv": ["pytest", "foo.py"],
                "command": "pytest foo.py",
                "environment": {"PATH": "/usr/bin"},
                "testcase": "test_foo",
                "assertion": "assert_bar",
                "observable": "ec-proofgate-1",
            }

            res_valid = verifier(expected_bindings=valid_bindings, actual_bindings=valid_bindings)
            assert isinstance(res_valid, dict) and res_valid.get("valid") is True

            mismatch_keys = [
                "candidate",
                "candidate_tree",
                "target_path",
                "target_blob",
                "argv",
                "command",
                "environment",
                "testcase",
                "assertion",
                "observable",
            ]
            for key in mismatch_keys:
                mutated = dict(valid_bindings)
                if isinstance(mutated[key], list):
                    mutated[key] = mutated[key] + ["--extra"]
                elif isinstance(mutated[key], dict):
                    mutated[key] = {"PATH": "/bin"}
                else:
                    mutated[key] = str(mutated[key]) + "_drift"

                res_mismatch = verifier(expected_bindings=valid_bindings, actual_bindings=mutated)
                assert isinstance(res_mismatch, dict)
                assert res_mismatch.get("valid") is False
                assert res_mismatch.get("mismatch_key") == key
                assert res_mismatch.get("status") == f"mismatch_{key}"

        run_proofgate_contract(nodeid, _contract)



class VerificationFailureDiagnosticsTest(unittest.TestCase):
    """agent-harness#209: the verdict must localize + preserve the raw diagnostic of
    the stage that broke, with a runner-observed failure_kind, in declared order."""

    def _validate(self, repo, commands, suite=None, env_refresh=None, timeout=30):
        run_dir = repo / ".phase-loop/runs/test-run"
        run_verification(repo, run_dir, commands, suite, env_refresh, timeout)
        return validate_verification_artifact(run_dir / "verification.json")

    def test_single_failing_command_preserves_stderr_and_kind(self):
        # (a)
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [[sys.executable, "-c", "import sys; sys.stderr.write('DISTINCTIVE_REASON\\n'); sys.exit(1)"]],
            )
            self.assertFalse(v.ok)
            diags = v.to_json()["diagnostics"]
            self.assertEqual(len(diags), 1)
            self.assertIn("DISTINCTIVE_REASON", diags[0]["raw_tail"])
            self.assertEqual(diags[0]["failure_kind"], "nonzero_exit")
            self.assertEqual(diags[0]["role"], "command")
            self.assertTrue(diags[0]["argv"])

    def test_failing_last_command_tail_excludes_passing_suite_output(self):
        # (b) the decisive round-1 boundary bug: the command's tail must be the
        # command's OWN output, never the trailing passing suite's.
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [[sys.executable, "-c", "import sys; sys.stderr.write('CMD_FAILURE_MARK\\n'); sys.exit(1)"]],
                suite=[sys.executable, "-c", "print('SUITE_PASS_NOISE ' * 50)"],
            )
            self.assertFalse(v.ok)
            cmd_diag = [d for d in v.diagnostics if d["role"] == "command"][0]
            self.assertIn("CMD_FAILURE_MARK", cmd_diag["raw_tail"])
            self.assertNotIn("SUITE_PASS_NOISE", cmd_diag["raw_tail"])

    def test_two_step_chain_step1_fail_step2_pass_reduces_fail_closed_in_order(self):
        # (c)
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [
                    [sys.executable, "-c", "import sys; sys.stderr.write('STEP1\\n'); sys.exit(1)"],
                    [sys.executable, "-c", "print('step2 ok')"],
                ],
            )
            self.assertFalse(v.ok)
            self.assertEqual(v.exit_summary["commands"], [1, 0])
            diags = v.diagnostics
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0]["index"], 0)
            self.assertIn("STEP1", diags[0]["raw_tail"])

    def test_env_refresh_failure_tail_comes_from_head_of_log(self):
        # (d) env_refresh runs FIRST; a tail-of-whole-log would miss it.
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [[sys.executable, "-c", "print('later command ok')"]],
                env_refresh={
                    "triggered": True,
                    "install_argv": [sys.executable, "-c", "import sys; sys.stderr.write('ENV_REFRESH_BROKE\\n'); sys.exit(3)"],
                },
            )
            self.assertFalse(v.ok)
            env_diag = [d for d in v.diagnostics if d["role"] == "env_refresh"][0]
            self.assertIn("ENV_REFRESH_BROKE", env_diag["raw_tail"])

    def test_failure_kind_runner_observed_not_derived_from_exit_code(self):
        # (e) a real timeout is "timeout"; a child that ITSELF returns 124 is
        # "nonzero_exit"; a missing executable is "error".
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [[sys.executable, "-c", "import time; time.sleep(30)"]],
                timeout=1,
            )
            self.assertEqual(v.diagnostics[0]["failure_kind"], "timeout")
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(Path(td), [[sys.executable, "-c", "import sys; sys.exit(124)"]])
            self.assertEqual(v.diagnostics[0]["failure_kind"], "nonzero_exit")
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(Path(td), [["/nonexistent/verify-binary-xyz"]])
            self.assertEqual(v.diagnostics[0]["failure_kind"], "error")

    def test_no_output_failure_is_flagged_missing_output_not_absent(self):
        # (f) anti-scrubbing: a silent failure still carries typed context.
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(Path(td), [[sys.executable, "-c", "import sys; sys.exit(1)"]])
            self.assertFalse(v.ok)
            self.assertEqual(len(v.diagnostics), 1)
            self.assertEqual(v.diagnostics[0]["diagnostic_status"], "missing_output")
            self.assertEqual(v.diagnostics[0]["failure_kind"], "nonzero_exit")
            self.assertEqual(v.diagnostics[0]["exit_code"], 1)

    def test_raw_tail_is_bounded(self):
        # (g)
        from phase_loop_runtime.verification_evidence import DIAGNOSTIC_TAIL_BYTES

        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [[sys.executable, "-c", f"import sys; sys.stdout.write('x' * {DIAGNOSTIC_TAIL_BYTES * 3}); sys.exit(1)"]],
            )
            self.assertLessEqual(len(v.diagnostics[0]["raw_tail"].encode("utf-8")), DIAGNOSTIC_TAIL_BYTES)
            self.assertTrue(v.diagnostics[0]["truncated"])

    def test_green_run_has_no_diagnostics(self):
        # (h)
        with tempfile.TemporaryDirectory() as td:
            v = self._validate(Path(td), [[sys.executable, "-c", "print('ok')"]])
            self.assertTrue(v.ok)
            self.assertEqual(v.diagnostics, ())
            self.assertEqual(v.to_json()["diagnostics"], [])

    def test_v1_artifact_still_loads(self):
        # (i) back-compat: a v1 payload (no v2 stage fields) parses, fields default None.
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir(parents=True)
            log = run_dir / "verification.log"
            log.write_bytes(b"legacy log\n")
            import hashlib as _h

            payload = {
                "schema_version": 1,
                "run_id": "run",
                "phase_alias": "VC",
                "commands": [{"argv": ["true"], "cwd": ".", "exit_code": 0, "duration_s": 0.1, "log_offset": 0}],
                "env_refresh": None,
                "suite": None,
                "started_at": "2026-07-19T00:00:00Z",
                "finished_at": "2026-07-19T00:00:01Z",
                "log_sha256": _h.sha256(b"legacy log\n").hexdigest(),
            }
            (run_dir / "verification.json").write_text(json.dumps(payload), encoding="utf-8")
            result = load_verification_artifact(run_dir / "verification.json")
            self.assertEqual(result.schema_version, 1)
            self.assertIsNone(result.commands[0].log_end_offset)
            self.assertIsNone(result.commands[0].failure_kind)

    def test_non_executable_target_is_evidence_not_a_crash(self):
        # CR codex#3: a PermissionError (non-executable target) must be recorded as a
        # failed stage (failure_kind=error), not crash run_verification.
        import os

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            target = repo / "noexec.sh"
            target.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            os.chmod(target, 0o644)
            v = self._validate(repo, [[str(target)]])
            self.assertFalse(v.ok)
            self.assertEqual(v.diagnostics[0]["failure_kind"], "error")

    def test_load_rejects_unknown_failure_kind(self):
        # CR codex#2: an out-of-enum failure_kind is rejected at load, not passed
        # through as if runner-observed.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "raise SystemExit(1)"]], None, None, 5)
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["commands"][0]["failure_kind"] = "totally_bogus"
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_verification_artifact(artifact)

    def _tamper_end_and_validate(self, cmd0_argv):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(
                repo,
                run_dir,
                [cmd0_argv, [sys.executable, "-c", "print('CMD1_SECRET ' * 20)"]],
                None,
                None,
                5,
            )
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["commands"][0]["log_end_offset"] = 10_000_000  # lie: reach into cmd1
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            return validate_verification_artifact(artifact)

    def test_tampered_end_offset_fails_closed_no_leak(self):
        # CR codex#1 (round 1-3): a lying log_end_offset (> the next stage's start) was an
        # invalid recorded range that the #209 neighbour-bounds check failed closed to an
        # empty tail. agent-harness#243 CR round 4: the artifacts these tests build via
        # ``run_verification`` are SEALED, and the seal digest now covers the per-stage
        # offset fields too (a prior round's exclusion was itself the #243 CR round-4
        # defect being fixed). A sealed artifact's offset tamper now trips the STRONGER
        # ``artifact_seal_mismatch`` verdict before ever reaching the nonzero_exit /
        # neighbour-bounds branch -- still zero leak, just a different (and more
        # correct) verdict code. See ``test_unsealed_legacy_offset_tamper_still_bounded_by_neighbor_checks``
        # below for the neighbour-bounds check's continuing role on an UNSEALED artifact.
        v = self._tamper_end_and_validate(
            [sys.executable, "-c", "import sys; sys.stderr.write('CMD0_MARK\\n'); sys.exit(1)"]
        )
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "artifact_seal_mismatch")
        self.assertEqual(v.diagnostics, ())
        self.assertNotIn("CMD1_SECRET", " ".join(v.findings))

    def test_tampered_end_on_zero_output_stage_cannot_leak_shared_start(self):
        # CR codex#1 + gemini round 2 (updated agent-harness#243 CR round 4): a zero-output
        # failing stage shares its start offset with the next stage. On the SEALED artifacts
        # these tests build, the seal now covers offsets, so this tamper trips
        # artifact_seal_mismatch before the neighbour-bounds check is even reached -- no
        # leak either way.
        v = self._tamper_end_and_validate([sys.executable, "-c", "import sys; sys.exit(1)"])
        self.assertFalse(v.ok)
        self.assertEqual(v.code, "artifact_seal_mismatch")
        self.assertEqual(v.diagnostics, ())
        self.assertNotIn("CMD1_SECRET", " ".join(v.findings))

    def test_tampered_backward_start_cannot_leak_preceding_stage_bytes(self):
        # CR Fable round 3 (dual of the round-2 END leak, updated agent-harness#243 CR
        # round 4): cmd0 PASSES printing a secret, cmd1 fails zero-output; tampering cmd1's
        # log_offset BACKWARD used to be caught by the neighbour-bounds lower-bound check on
        # the nonzero_exit branch. The SEALED artifact this test builds now has offsets
        # covered by the seal, so the tamper trips artifact_seal_mismatch first -- still no
        # leak, just caught one layer earlier.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(
                repo,
                run_dir,
                [
                    [sys.executable, "-c", "print('EARLIER_STAGE_SECRET' * 5)"],
                    [sys.executable, "-c", "import sys; sys.exit(1)"],
                ],
                None,
                None,
                5,
            )
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["commands"][1]["log_offset"] = 0  # lie: reach back into cmd0
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "artifact_seal_mismatch")
            self.assertEqual(v.diagnostics, ())
            self.assertNotIn("EARLIER_STAGE_SECRET", " ".join(v.findings))

    def test_unsealed_legacy_offset_tamper_still_bounded_by_neighbor_checks(self):
        # agent-harness#243 CR round 4: on an UNSEALED legacy artifact (no valid seal
        # trailer in the log), the whole-artifact seal check is skipped entirely (back-compat)
        # -- so the #209 neighbour-bounds check (``_stage_bounds`` / ``_stage_raw_tail``)
        # remains the sole offset-integrity guard, exactly as it did before #243 existed.
        # This is the dual of the sealed-artifact tests above: same tamper shape, but on a
        # hand-built log with NO seal trailer, and the assertion is that it still fails
        # closed via nonzero_exit / bounded-empty-tail, not via a seal mismatch it can no
        # longer detect (there is nothing to seal-check).
        import hashlib as _h

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir(parents=True)
            log_bytes = b"CMD0_MARK\nCMD1_SECRET_OUTPUT " * 5 + b"\n"
            (run_dir / "verification.log").write_bytes(log_bytes)
            payload = {
                "schema_version": 2,
                "run_id": "run",
                "phase_alias": "VC",
                "commands": [
                    {
                        "argv": ["x"], "cwd": ".", "exit_code": 1, "duration_s": 0.1,
                        "log_offset": 0, "log_end_offset": 10, "failure_kind": "nonzero_exit",
                    },
                    {
                        "argv": ["y"], "cwd": ".", "exit_code": 0, "duration_s": 0.1,
                        "log_offset": 10, "log_end_offset": len(log_bytes),
                    },
                ],
                "env_refresh": None,
                "suite": None,
                "started_at": "2026-07-21T00:00:00Z",
                "finished_at": "2026-07-21T00:00:01Z",
                "log_sha256": _h.sha256(log_bytes).hexdigest(),
            }
            # tamper: extend cmd0's end offset to reach into cmd1's (secret-bearing) region.
            payload["commands"][0]["log_end_offset"] = len(log_bytes)
            artifact = run_dir / "verification.json"
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "nonzero_exit")  # no seal trailer -> neighbour-bounds guards
            self.assertEqual(v.diagnostics[0]["raw_tail"], "")
            self.assertNotIn("CMD1_SECRET", v.diagnostics[0]["raw_tail"])

    def test_unsealed_legacy_backward_start_tamper_still_bounded_by_neighbor_checks(self):
        # agent-harness#243 CR round 4: dual of the test above, exercising the LOWER edge of
        # the #209 neighbour-bounds check (Fable round 3's contribution -- a tampered backward
        # ``log_offset`` must not leak a PRECEDING stage's bytes) on an UNSEALED artifact. All
        # three sealed tests that used to cover this edge (in ``VerificationFailureDiagnosticsTest``
        # above) now short-circuit at the whole-artifact seal check before ever reaching
        # ``_stage_raw_tail`` -- so this unsealed variant is what keeps the lower-edge fail-closed
        # path itself under live test coverage.
        import hashlib as _h

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir(parents=True)
            secret = b"EARLIER_STAGE_SECRET" * 5
            log_bytes = secret + b"\n"  # cmd0 (passing) prints the secret; cmd1 fails zero-output
            (run_dir / "verification.log").write_bytes(log_bytes)
            cmd0_end = len(secret)
            payload = {
                "schema_version": 2,
                "run_id": "run",
                "phase_alias": "VC",
                "commands": [
                    {
                        "argv": ["x"], "cwd": ".", "exit_code": 0, "duration_s": 0.1,
                        "log_offset": 0, "log_end_offset": cmd0_end,
                    },
                    {
                        "argv": ["y"], "cwd": ".", "exit_code": 1, "duration_s": 0.1,
                        "log_offset": len(log_bytes), "log_end_offset": len(log_bytes),
                        "failure_kind": "nonzero_exit",
                    },
                ],
                "env_refresh": None,
                "suite": None,
                "started_at": "2026-07-21T00:00:00Z",
                "finished_at": "2026-07-21T00:00:01Z",
                "log_sha256": _h.sha256(log_bytes).hexdigest(),
            }
            # tamper: pull cmd1's start BACKWARD into cmd0's (secret-bearing) region.
            payload["commands"][1]["log_offset"] = 0
            artifact = run_dir / "verification.json"
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "nonzero_exit")  # no seal trailer -> neighbour-bounds guards
            self.assertEqual(v.diagnostics[0]["raw_tail"], "")
            self.assertNotIn("EARLIER_STAGE_SECRET", v.diagnostics[0]["raw_tail"])

    def test_v2_subprocess_env_refresh_missing_failure_kind_is_rejected(self):
        # CR Fable round 3 nit (a): a subprocess-backed v2 env_refresh (int log_offset)
        # that failed must also carry failure_kind.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(
                repo,
                run_dir,
                [[sys.executable, "-c", "print('ok')"]],
                None,
                {"triggered": True, "install_argv": [sys.executable, "-c", "raise SystemExit(2)"]},
                5,
            )
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertIsInstance(payload["env_refresh"].get("log_offset"), int)
            self.assertEqual(payload["env_refresh"]["failure_kind"], "nonzero_exit")
            del payload["env_refresh"]["failure_kind"]
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_verification_artifact(artifact)

    def test_v2_failed_command_missing_failure_kind_is_rejected(self):
        # CR codex#2 round 2: a v2 subprocess-backed failed stage must carry failure_kind;
        # stripping it (e.g. to mislabel a timeout) is rejected at load.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "raise SystemExit(1)"]], None, None, 5)
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual(payload["commands"][0]["failure_kind"], "nonzero_exit")
            del payload["commands"][0]["failure_kind"]
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_verification_artifact(artifact)

    def test_v2_failure_kind_inconsistent_with_exit_code_is_rejected(self):
        # CR codex#2 round 2: a valid-enum-but-inconsistent value (timeout without exit 124)
        # is rejected.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "raise SystemExit(1)"]], None, None, 5)
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["commands"][0]["failure_kind"] = "timeout"  # exit is 1, not 124
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_verification_artifact(artifact)

    def test_raw_tail_byte_bounded_on_multibyte_output(self):
        # CR Fable#1: a multibyte / high-density-replacement tail still respects the cap.
        from phase_loop_runtime.verification_evidence import DIAGNOSTIC_TAIL_BYTES

        with tempfile.TemporaryDirectory() as td:
            v = self._validate(
                Path(td),
                [[sys.executable, "-c",
                  f"import sys; sys.stdout.buffer.write(b'\\xe2\\x82\\xac' * {DIAGNOSTIC_TAIL_BYTES}); sys.exit(1)"]],
            )
            self.assertLessEqual(len(v.diagnostics[0]["raw_tail"].encode("utf-8")), DIAGNOSTIC_TAIL_BYTES)
            self.assertTrue(v.diagnostics[0]["truncated"])

    def test_single_field_exit_code_flip_to_zero_is_rejected(self):
        # CR codex#4 round 4: flipping a failed v2 stage's exit_code 1->0 (log +
        # failure_kind untouched) must not read as green — the leftover failure_kind
        # makes the single-field tamper fail closed.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "raise SystemExit(1)"]], None, None, 5)
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["commands"][0]["exit_code"] = 0  # lie: turn the red stage green
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)  # NOT a green pass
            self.assertEqual(v.code, "malformed_artifact")

    def test_malformed_schema_version_type_fails_closed_not_crash(self):
        # CR codex#4 round 4: a non-int schema_version (unhashable) must yield a
        # malformed_artifact verdict, not an uncaught TypeError.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            run_dir = repo / ".phase-loop/runs/test-run"
            run_verification(repo, run_dir, [[sys.executable, "-c", "print('ok')"]], None, None, 5)
            artifact = run_dir / "verification.json"
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["schema_version"] = []  # unhashable -> would crash `x not in frozenset`
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)  # must not raise
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "malformed_artifact")

    def test_interpreter_blocker_surfaces_reason_not_scrubbed(self):
        # (j) a requires-python/pin mismatch synthesizes 127 evidence OUTSIDE
        # _run_process; its diagnostic must surface the "unavailable" reason.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            # requires-python floor no local interpreter can satisfy -> blocker.
            (repo / "pyproject.toml").write_text(
                "[project]\nname='x'\nversion='0'\nrequires-python='>=99.0'\n", encoding="utf-8"
            )
            v = self._validate(repo, [[sys.executable, "-c", "print('never runs')"]])
            self.assertFalse(v.ok)
            self.assertTrue(v.diagnostics)
            blocker_diag = v.diagnostics[0]
            self.assertEqual(blocker_diag["failure_kind"], "error")
            self.assertIn("interpreter", blocker_diag["raw_tail"].lower())
            self.assertEqual(blocker_diag["diagnostic_status"], "present")


class VerificationEvidenceHardening243Test(unittest.TestCase):
    # agent-harness#243: whole-artifact integrity (seal + size bound) and closeout-diagnostic
    # redaction. Mirrors the #209 tamper tests in VerificationEvidenceTest above.

    def _run(self, repo, commands, env_refresh=None, suite=None, timeout=30):
        run_dir = repo / ".phase-loop/runs/test-run"
        run_verification(repo, run_dir, commands, suite, env_refresh, timeout)
        return run_dir / "verification.json"

    def test_normal_sealed_artifact_still_passes(self):
        # Round-trip: a freshly-sealed GREEN artifact validates ok=True (proves the writer
        # digest and the validator's recomputed digest agree byte-for-byte after JSON).
        with tempfile.TemporaryDirectory() as td:
            artifact = self._run(Path(td), [[sys.executable, "-c", "print('ok')"]])
            v = validate_verification_artifact(artifact)
            self.assertTrue(v.ok)
            self.assertEqual(v.code, "ok")

    def test_seal_line_present_in_log_and_after_stage_regions(self):
        with tempfile.TemporaryDirectory() as td:
            artifact = self._run(Path(td), [[sys.executable, "-c", "print('ok')"]])
            log = (artifact.parent / "verification.log").read_bytes()
            self.assertIn(b"verification-artifact-sha256:", log)
            # The seal is the LAST line.
            self.assertTrue(log.rstrip(b"\n").split(b"\n")[-1].startswith(b"verification-artifact-sha256:"))

    def test_structural_edit_deleting_failed_command_is_caught_fail_closed(self):
        # THE headline #243 case: a run with a failing cmd0 + passing cmd1; deleting the
        # failed commands[] entry would forge a PASS under #209 (log_sha256 still matches, no
        # nonzero remains). The whole-artifact seal detects the mutated payload.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact = self._run(
                repo,
                [
                    [sys.executable, "-c", "import sys; sys.exit(1)"],
                    [sys.executable, "-c", "print('cmd1 ok')"],
                ],
            )
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            del payload["commands"][0]  # forge: drop the only failing stage
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)  # NOT a forged green pass
            self.assertEqual(v.code, "artifact_seal_mismatch")

    def test_consistent_field_edit_on_pass_path_is_caught(self):
        # A single/multi-field internally-consistent edit that does not touch pass/fail (e.g.
        # rewriting phase_alias) still changes the sealed payload digest -> fail closed.
        with tempfile.TemporaryDirectory() as td:
            artifact = self._run(Path(td), [[sys.executable, "-c", "print('ok')"]])
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["phase_alias"] = "FORGED-PHASE"
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "artifact_seal_mismatch")

    def test_unsealed_legacy_artifact_still_validates(self):
        # Back-compat: an artifact whose log carries NO seal trailer (v1/older, or an
        # externally-built log) skips the seal check and still passes.
        import hashlib as _h

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir(parents=True)
            log_bytes = b"legacy stage output\n"
            (run_dir / "verification.log").write_bytes(log_bytes)
            payload = {
                "schema_version": 1,
                "run_id": "run",
                "phase_alias": "VC",
                "commands": [{"argv": ["true"], "cwd": ".", "exit_code": 0, "duration_s": 0.1, "log_offset": 0}],
                "env_refresh": None,
                "suite": None,
                "started_at": "2026-07-21T00:00:00Z",
                "finished_at": "2026-07-21T00:00:01Z",
                "log_sha256": _h.sha256(log_bytes).hexdigest(),
            }
            (run_dir / "verification.json").write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(run_dir / "verification.json")
            self.assertTrue(v.ok)
            self.assertEqual(v.code, "ok")

    def test_oversized_artifact_rejected_before_parse(self):
        from unittest.mock import patch

        from phase_loop_runtime import verification_evidence as ve

        with tempfile.TemporaryDirectory() as td:
            artifact = self._run(Path(td), [[sys.executable, "-c", "print('ok')"]])
            # Patch the bound below the (normal, valid) artifact's size so the size gate fires.
            with patch.object(ve, "MAX_ARTIFACT_BYTES", 10):
                v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "oversized_artifact")

    def test_failing_artifact_field_tamper_is_caught_as_seal_mismatch(self):
        # agent-harness#243 CR round 3 (defect 1): a FAILING artifact whose non-offset field is
        # tampered (seal stale) was previously UNCAUGHT on the failing path -- the seal was only
        # checked on the would-be-PASS branch, so the nonzero_exit verdict masked the tamper.
        # The seal check now runs BEFORE the pass/fail branch, so a failing artifact is
        # seal-protected too: this is caught as its own integrity verdict.
        with tempfile.TemporaryDirectory() as td:
            artifact = self._run(Path(td), [[sys.executable, "-c", "import sys; sys.exit(1)"]])
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["phase_alias"] = "FORGED-WHILE-FAILING"  # tamper a sealed field; log untouched
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "artifact_seal_mismatch")  # not masked by nonzero_exit

    def test_last_stage_tail_cannot_swallow_seal_trailer(self):
        # agent-harness#243 CR round 3 (defect 2), updated CR round 4: extending the LAST
        # (failing) stage's log_end_offset to len(log) used to make its tail swallow the
        # appended ``verification-artifact-sha256:`` trailer (persisting the seal bytes as
        # unredacted stage output). Round 3 fixed the bounding (``_artifact_seal_region_start``
        # keeps stage regions OUTSIDE the trailer, kept unchanged here) but excluded offsets
        # from the seal digest, so the tamper flowed to the nonzero_exit branch where bounding
        # caught it. Round 4 folds offsets INTO the seal digest (this file's actual fix), so
        # this exact tamper is now caught EARLIER, as its own seal-integrity verdict -- still
        # zero leak (the trailer never appears anywhere, since diagnostics are never built),
        # just a stronger, earlier-firing check.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact = self._run(repo, [[sys.executable, "-c", "import sys; sys.stderr.write('CMD_MARK\\n'); sys.exit(1)"]])
            log_bytes = (artifact.parent / "verification.log").read_bytes()
            self.assertIn(b"verification-artifact-sha256:", log_bytes)
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            payload["commands"][0]["log_end_offset"] = len(log_bytes)  # lie: reach into the trailer
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "artifact_seal_mismatch")  # offset tamper IS a seal break now
            self.assertEqual(v.diagnostics, ())
            self.assertNotIn("verification-artifact-sha256:", " ".join(v.findings))

    def test_correctly_sealed_failing_artifact_reports_failure_normally(self):
        # agent-harness#243 CR round 3: moving the seal check earlier must NOT reclassify a
        # LEGITIMATE (correctly-sealed) failing artifact -- it still reports its stage failure via
        # the normal nonzero_exit path with a preserved diagnostic tail, exactly as before. Only an
        # actual seal MISMATCH changes the outcome.
        with tempfile.TemporaryDirectory() as td:
            artifact = self._run(
                Path(td),
                [[sys.executable, "-c", "import sys; sys.stderr.write('LEGIT_FAILURE_MARK\\n'); sys.exit(1)"]],
            )
            v = validate_verification_artifact(artifact)  # no tampering
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "nonzero_exit")  # NOT artifact_seal_mismatch
            self.assertEqual(len(v.diagnostics), 1)
            self.assertIn("LEGIT_FAILURE_MARK", v.diagnostics[0]["raw_tail"])
            self.assertEqual(v.diagnostics[0]["failure_kind"], "nonzero_exit")

    def test_coordinated_offset_tamper_across_sealed_stages_is_seal_mismatch(self):
        # agent-harness#243 CR round 4 (codex + Fable, the headline defect this round fixes):
        # a prior round excluded per-stage offsets from the seal digest so a #209 offset tamper
        # would still be caught by the neighbour-bounds check on the nonzero_exit branch. But a
        # COORDINATED two-stage tamper -- extend the failing stage's log_end_offset to N AND
        # move its passing sibling's log_offset to the SAME N -- is internally CONSISTENT with
        # the neighbour-bounds check (both edges agree with each other), so it passed that
        # check while the seal digest stayed unchanged (offsets excluded) -- forging ownership
        # of the widened range and surfacing both stages' output in the failing diagnostic's
        # tail. With offsets now covered by the seal, this coordinated tamper changes the
        # digest and is caught as artifact_seal_mismatch before any diagnostic is built.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            artifact = self._run(
                repo,
                [
                    [sys.executable, "-c", "import sys; sys.stderr.write('CMD0_FAIL_MARK\\n'); sys.exit(1)"],
                    [sys.executable, "-c", "print('CMD1_SIBLING_SECRET ' * 20)"],
                ],
            )
            payload = json.loads(artifact.read_text(encoding="utf-8"))
            # N must land STRICTLY INSIDE the sibling's own original [log_offset, log_end_offset)
            # region -- an N beyond the log's total length fails closed for an unrelated reason
            # (the overall len(log) bound), not because of the coordinated-tamper bypass this
            # test targets. +100 is comfortably inside the ~400-byte secret-bearing region below.
            cmd1_start = payload["commands"][1]["log_offset"]
            self.assertLess(cmd1_start + 100, payload["commands"][1]["log_end_offset"])
            coordinated_n = cmd1_start + 100
            payload["commands"][0]["log_end_offset"] = coordinated_n  # extend failing stage's end
            payload["commands"][1]["log_offset"] = coordinated_n  # move sibling's start to match
            artifact.write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(artifact)
            self.assertFalse(v.ok)
            self.assertEqual(v.code, "artifact_seal_mismatch")
            self.assertEqual(v.diagnostics, ())  # no diagnostic built at all -- zero leak
            self.assertNotIn("CMD1_SIBLING_SECRET", " ".join(v.findings))
            self.assertNotIn("CMD0_FAIL_MARK", " ".join(v.findings))

    def test_redact_diagnostics_metadata_only_scrubs_secret_shaped_tail(self):
        from phase_loop_runtime.redaction import redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": [sys.executable, "-c", "x"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "api_key='AKIAIOSFODNN7EXAMPLEKEY'\ntest failed\n",
                "truncated": False, "diagnostic_status": "present",
            },
            {
                "role": "suite", "index": None, "argv": ["pytest"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "3 failed, 1 passed\n",  # no secret
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        # Secret-bearing diagnostic -> metadata-only (no raw_tail / argv).
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["diagnostic_status"], "redacted")
        self.assertNotIn("raw_tail", out[0])
        self.assertNotIn("argv", out[0])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertGreater(out[0]["raw_tail_bytes"], 0)
        # Clean diagnostic passes through untouched.
        self.assertNotIn("redacted", out[1])
        self.assertEqual(out[1]["raw_tail"], "3 failed, 1 passed\n")
        # No forbidden token survives in the serialized output.
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))

    def test_redact_diagnostics_force_all_suppresses_every_tail(self):
        from phase_loop_runtime.redaction import redact_diagnostics_metadata_only

        diagnostics = [{
            "role": "command", "index": 0, "argv": ["x"], "exit_code": 1,
            "failure_kind": "nonzero_exit", "raw_tail": "totally benign output\n",
            "truncated": False, "diagnostic_status": "present",
        }]
        out = redact_diagnostics_metadata_only(diagnostics, force_all=True)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["redaction_reason"], "operator_forced")
        self.assertNotIn("raw_tail", out[0])

    def test_apply_diagnostics_redaction_is_idempotent_on_an_already_redacted_payload(self):
        # agent-harness#266: source redaction now runs at MULTIPLE points that can, in
        # principle, see the same payload more than once (e.g. an already-redacted
        # ``runner_verification["validation"]`` copy passed back through the shared helper).
        # Re-applying it must not corrupt an already-redacted diagnostic: no forbidden pattern
        # should re-match the safe structural fields + short redaction-reason label, so the
        # diagnostic passes through unchanged and stays free of the original secret.
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        payload = {
            "ok": False,
            "code": "nonzero_exit",
            "diagnostics": [
                {
                    "role": "command", "index": 0,
                    "argv": [sys.executable, "-c", "x"],
                    "exit_code": 1, "failure_kind": "nonzero_exit",
                    "raw_tail": "api_key=AKIAIOSFODNN7EXAMPLEKEY\n",
                    "truncated": False, "diagnostic_status": "present",
                },
            ],
        }
        once = apply_diagnostics_redaction(payload)
        diag_once = once["diagnostics"][0]
        self.assertTrue(diag_once["redacted"])
        self.assertEqual(diag_once["redaction_reason"], "secret_like_value")
        self.assertNotIn("raw_tail", diag_once)

        twice = apply_diagnostics_redaction(once)
        diag_twice = twice["diagnostics"][0]
        # A second pass over an already-redacted diagnostic is a no-op: it does not re-match a
        # forbidden pattern, so it is copied through as-is (same shape, same fields).
        self.assertEqual(diag_twice, diag_once)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(twice))

    def test_apply_diagnostics_redaction_reads_force_all_env_var(self):
        # agent-harness#266: the SSOT helper must honor the SAME
        # PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS=all override the pre-existing closeout path did,
        # so every source-redaction call site (runner_verification, hotfix, reconcile
        # --verification-log, closeout) picks it up uniformly.
        import os
        from unittest.mock import patch

        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        payload = {
            "diagnostics": [
                {
                    "role": "command", "index": 0, "argv": ["x"], "exit_code": 1,
                    "failure_kind": "nonzero_exit", "raw_tail": "totally benign output\n",
                    "truncated": False, "diagnostic_status": "present",
                },
            ],
        }
        with patch.dict(os.environ, {"PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS": "all"}):
            out = apply_diagnostics_redaction(payload)
        self.assertTrue(out["diagnostics"][0]["redacted"])
        self.assertEqual(out["diagnostics"][0]["redaction_reason"], "operator_forced")

    def test_apply_diagnostics_redaction_passes_through_payload_with_no_diagnostics(self):
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        payload = {"ok": True, "code": "ok", "diagnostics": []}
        out = apply_diagnostics_redaction(payload)
        self.assertEqual(out, {"ok": True, "code": "ok", "diagnostics": []})

    def test_apply_diagnostics_redaction_scrubs_sibling_suite_command_field(self):
        # agent-harness#243 CR recheck (codex): a secret-bearing SIBLING command field --
        # persisted BESIDE (not inside) the ``diagnostics`` list -- must be redacted too, at
        # this same SSOT call. Unit-level coverage of the ``redaction`` module directly
        # (test_run_execute_verification_redacts_suite_command_sibling_field_at_source above
        # covers the full runner.py egress path end to end).
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        payload = {
            "ok": False,
            "code": "nonzero_exit",
            "suite_command": [sys.executable, "-c", "print('token=AKIAIOSFODNN7EXAMPLEKEY')"],
            "verification_artifact_path": "/home/example/.phase-loop/runs/x/verification.json",
            "diagnostics": [
                {
                    "role": "suite", "index": None,
                    "argv": [sys.executable, "-c", "print('token=AKIAIOSFODNN7EXAMPLEKEY')"],
                    "exit_code": 1, "failure_kind": "nonzero_exit",
                    "raw_tail": "token=AKIAIOSFODNN7EXAMPLEKEY\n",
                    "truncated": False, "diagnostic_status": "present",
                },
            ],
        }
        out = apply_diagnostics_redaction(payload)
        self.assertEqual(out["suite_command"], "<redacted:suite_command>")
        self.assertTrue(out["diagnostics"][0]["redacted"])
        self.assertNotIn("raw_tail", out["diagnostics"][0])
        self.assertNotIn("argv", out["diagnostics"][0])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        # A legitimate absolute path field is NOT touched even though it lives under
        # ``/home/...`` -- the sibling-field scan is name-scoped to command/argv-shaped
        # fields, not a blanket scan of every field's leaf strings.
        self.assertEqual(out["verification_artifact_path"], "/home/example/.phase-loop/runs/x/verification.json")

    def test_apply_diagnostics_redaction_leaves_non_secret_suite_command_unchanged(self):
        # Non-secret command strings must survive redaction untouched.
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        payload = {"ok": True, "code": "ok", "suite_command": ["/usr/bin/python3", "-m", "pytest", "-q"]}
        out = apply_diagnostics_redaction(payload)
        self.assertEqual(out["suite_command"], ["/usr/bin/python3", "-m", "pytest", "-q"])

    def test_apply_diagnostics_redaction_does_not_clobber_pytest_dash_k_selector(self):
        # agent-harness#269 regression guard: the command-context flag-aware matcher's
        # single-letter short-flag class is deliberately limited to `t` alone (NOT a wider
        # `[tksp]`-style set) specifically because `-k` is pytest's keyword-selector flag and
        # `suite_command` in this repo is overwhelmingly a pytest invocation --
        # `pytest -k <12+ char expr>` is the single most common command shape here. A
        # `-k`-matching short flag would over-redact it. Cover both the space-joined STRING
        # form and the structured LIST form (`_iter_leaf_strings` also yields the space-joined
        # concatenation of a list's elements, so a structured command is equally at risk).
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        keyword_expr = "test_verification_evidence_long_enough"
        string_payload = {"ok": True, "code": "ok", "suite_command": f"pytest -k {keyword_expr}"}
        out = apply_diagnostics_redaction(dict(string_payload))
        self.assertEqual(out["suite_command"], f"pytest -k {keyword_expr}")

        list_payload = {
            "ok": True, "code": "ok",
            "suite_command": ["/usr/bin/python3", "-m", "pytest", "-k", keyword_expr],
        }
        out = apply_diagnostics_redaction(dict(list_payload))
        self.assertEqual(out["suite_command"], ["/usr/bin/python3", "-m", "pytest", "-k", keyword_expr])

    def test_apply_diagnostics_redaction_scrubs_nested_suite_command_at_any_depth(self):
        # The whole-summary walk must find a command-shaped sibling field even when it is
        # nested a level down (e.g. a ``runner_verification`` copy embedded inside a larger
        # ``child_automation`` dict), not just at the payload's own top level.
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        payload = {
            "automation_status": "complete",
            "runner_verification": {
                "ok": False,
                "suite_command": ["tool", "--password", "SUPERSECRETVALUE123"],
            },
        }
        out = apply_diagnostics_redaction(payload)
        self.assertEqual(out["runner_verification"]["suite_command"], "<redacted:suite_command>")
        self.assertNotIn("SUPERSECRETVALUE123", json.dumps(out))

    def test_redact_diagnostics_metadata_only_scrubs_double_quoted_secret(self):
        # agent-harness#243 CR (defect 1): the pre-fix matcher tested a json.dumps(...)
        # serialization of the diagnostic. json.dumps backslash-escapes an embedded double
        # quote (api_key="X" -> api_key=\"X\" in the serialized blob), which put the escape
        # backslash between "=" and the quote and broke secret_like_value for a DOUBLE-quoted
        # secret (single-quoted secrets were unaffected, since JSON doesn't escape '). The fix
        # walks raw, unescaped leaf strings instead, so a double-quoted secret must now be
        # caught -- both by the redaction path and by the fatal closeout metadata gate, which
        # share the corrected matcher.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": [sys.executable, "-c", "x"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": 'api_key="AKIAIOSFODNN7EXAMPLEKEY"\ntest failed\n',
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["diagnostic_status"], "redacted")
        self.assertNotIn("raw_tail", out[0])
        self.assertNotIn("argv", out[0])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        # The fatal closeout metadata gate must independently catch the SAME unredacted
        # diagnostic (agent-harness#243: both paths reuse the corrected leaf-walk matcher, not
        # a forked/re-implemented pattern parser).
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_redact_diagnostics_metadata_only_scrubs_shell_escaped_quoted_secret(self):
        # agent-harness#243 CR (cross-vendor, codex): a VERBATIM shell-escaped secret -- e.g.
        # an operational command's ``curl -H "X-Api-Key: \"SECRET\""`` captured character-for-
        # character into raw_tail/argv, where the backslash sits directly before the quote --
        # broke the round-4 single-optional-quote fix the same way the round-4 fix broke the
        # original: the backslash occupies the one slot the pattern expected a bare quote or
        # nothing, so ``[A-Za-z0-9_\-]{12,}`` never finds a place to start. Must be caught by
        # BOTH the redaction path and the fatal closeout gate, same as every prior escaping
        # shape (double-quote, JSON, split-argv, dict-key, nested).
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": [sys.executable, "-c", "x", 'curl -H "X-Api-Key: \\"AKIAIOSFODNN7EXAMPLEKEY\\""'],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": 'api_key: \\"AKIAIOSFODNN7EXAMPLEKEY\\"\ntest failed\n',
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["diagnostic_status"], "redacted")
        self.assertNotIn("raw_tail", out[0])
        self.assertNotIn("argv", out[0])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        # The fatal closeout metadata gate must independently catch the SAME unredacted
        # diagnostic (shared matcher, not a forked/re-implemented pattern parser).
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")
        # Once redacted, the payload clears the gate.
        redacted_diagnostics = redact_diagnostics_metadata_only(diagnostics)
        self.assertIsNone(
            metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": redacted_diagnostics}]}})
        )

    def test_redact_diagnostics_metadata_only_scrubs_secret_in_nested_argv(self):
        # agent-harness#243 CR: a secret embedded inside a nested argv list ELEMENT (not just
        # a top-level raw_tail string) must be caught -- the leaf-walk must recurse into lists.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": [sys.executable, "-c", "print(1)", '--token="AKIAIOSFODNN7EXAMPLEKEY"'],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "ordinary failing output, no secret text here\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("argv", out[0])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_redact_diagnostics_metadata_only_scrubs_short_flag_argv_secret(self):
        # agent-harness#243 CR (cross-vendor codex, short-flag argv gap, follow-up to
        # agent-harness#269): a diagnostic's ``argv`` LIST is a STRUCTURED command-context
        # surface -- unlike ``raw_tail`` free text, there is no prose ambiguity in
        # ``["curl", "-t", "AKIA..."]``. #269 added a command-context flag matcher covering
        # long/short/quoted flags, but wired it ONLY into the sibling command-field branch
        # (``suite_command`` / ``operational_exemptions[].command``) -- the diagnostics path
        # is explicitly skipped by that recursive routing and instead uses the OLDER, strict
        # ``_forbidden_metadata_kind``/``_SECRET_FLAG_RE`` matcher, whose structural split-argv
        # composite only recognizes FULLY-SPELLED flags (``--token``), never the short ``-t``
        # form. So a diagnostic with a short-flag secret in ``argv`` and an otherwise BENIGN
        # ``raw_tail`` slipped through unredacted. Must FAIL (secret present, diagnostic NOT
        # redacted) at agent-harness#243/#269 HEAD (6ad2c79) and PASS once ``argv`` is routed
        # through the command-context flag matcher too.
        from phase_loop_runtime.redaction import redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": ["curl", "-t", "AKIAIOSFODNN7EXAMPLEKEY"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "connection refused\n",  # benign -- no secret shape here
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["diagnostic_status"], "redacted")
        self.assertNotIn("argv", out[0])
        self.assertNotIn("raw_tail", out[0])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_command_flag")
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))

        # Long-flag, structured form must still redact too (pre-existing coverage, not a
        # regression from routing argv through the command-context matcher).
        long_flag_diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": ["curl", "--token", "AKIAIOSFODNN7EXAMPLEKEY"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "connection refused\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out_long = redact_diagnostics_metadata_only(long_flag_diagnostics)
        self.assertTrue(out_long[0]["redacted"])
        self.assertNotIn("argv", out_long[0])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out_long))

    def test_redact_diagnostics_metadata_only_scrubs_backslash_escaped_quoted_argv_secret(self):
        # agent-harness#243 CR (cross-vendor codex, escaped-quote gap): ``_COMMAND_CONTEXT_FLAG_RE``
        # only allowed a SINGLE optional quote-or-backslash character at each boundary
        # (``['\"\\]?``), so a backslash-ESCAPED quote -- two characters, ``\`` then ``"`` --
        # exceeded that allowance and the pattern failed to match. Reproduces the gap with a
        # diagnostic ``argv`` element that IS the whole backslash-escaped-quoted flag/value
        # pair as one string (e.g. as produced when a command-context string is itself
        # JSON/shell-escaped before being embedded in argv). Must FAIL (secret present,
        # diagnostic NOT redacted) at agent-harness#243 HEAD (37992c5) and PASS once the
        # boundary classes are widened to a run.
        from phase_loop_runtime.redaction import redact_diagnostics_metadata_only

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": ["curl", f'\\"--token\\" \\"{secret}\\"'],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "connection refused\n",  # benign -- no secret shape here
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["diagnostic_status"], "redacted")
        self.assertNotIn("argv", out[0])
        self.assertNotIn("raw_tail", out[0])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_command_flag")
        self.assertNotIn(secret, json.dumps(out))

        # `=`-assignment form with backslash-escaped quotes around the value.
        assignment_diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": ["curl", f'--token=\\"{secret}\\"'],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "connection refused\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out_assignment = redact_diagnostics_metadata_only(assignment_diagnostics)
        self.assertTrue(out_assignment[0]["redacted"])
        self.assertNotIn("argv", out_assignment[0])
        self.assertNotIn(secret, json.dumps(out_assignment))

    def test_redact_diagnostics_metadata_only_does_not_over_redact_pytest_dash_k_argv(self):
        # agent-harness#269 regression guard, extended to the diagnostics ``argv`` LIST path:
        # the command-context flag matcher's short-flag vocabulary is deliberately narrow
        # (``-t`` only, never ``-k``/``-s``/``-p``) because ``-k`` is pytest's keyword-selector
        # flag and a suite diagnostic's ``argv`` is overwhelmingly a pytest invocation in this
        # repo. Routing ``argv`` through the command-context matcher (this CR round) must NOT
        # start over-redacting ``pytest -k <expr>`` diagnostics.
        from phase_loop_runtime.redaction import redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "suite", "index": None,
                "argv": ["pytest", "-k", "some_test_expression_long_enough"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "3 failed, 1 passed\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertNotIn("redacted", out[0])
        self.assertEqual(out[0]["argv"], ["pytest", "-k", "some_test_expression_long_enough"])
        self.assertEqual(out[0]["raw_tail"], "3 failed, 1 passed\n")

    def test_metadata_redaction_diagnostic_catches_secret_json_embedded_in_closeout_payload(self):
        # agent-harness#243 CR: a double-quoted secret buried deep inside the JSON-shaped
        # closeout payload (as `metadata_redaction_diagnostic` is actually invoked in
        # closeout.py, over the FULL closeout record, not just one diagnostic) must be caught.
        # This mirrors how a redacted diagnostic would reach closeout.py's fatal metadata gate
        # if redaction were ever bypassed.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        closeout_shaped_payload = {
            "schema": "phase_loop_closeout.v1",
            "verification": {
                "status": "blocked",
                "results": [
                    {
                        "code": "nonzero_exit",
                        "diagnostics": [
                            {
                                "role": "command", "index": 0, "argv": [sys.executable, "-c", "x"],
                                "exit_code": 1, "failure_kind": "nonzero_exit",
                                "raw_tail": 'api_key="AKIAIOSFODNN7EXAMPLEKEY"\ntest failed\n',
                                "truncated": False, "diagnostic_status": "present",
                            }
                        ],
                    }
                ],
            },
        }
        gate = metadata_redaction_diagnostic(closeout_shaped_payload)
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")
        # Once redacted, the same payload must clear the gate.
        diagnostics = closeout_shaped_payload["verification"]["results"][0]["diagnostics"]
        closeout_shaped_payload["verification"]["results"][0]["diagnostics"] = redact_diagnostics_metadata_only(diagnostics)
        self.assertIsNone(metadata_redaction_diagnostic(closeout_shaped_payload))

    def test_redact_diagnostics_metadata_only_scrubs_json_struct_secret_in_raw_tail(self):
        # agent-harness#243 CR round 4 (codex + Fable): a failing command that PRINTS ordinary
        # JSON credentials, e.g. ``print(json.dumps({"api_key": "SECRET"}))``, is captured
        # verbatim into ``raw_tail`` as the literal text ``{"api_key":"SECRET"}``. The
        # closing quote on the JSON KEY sits directly between the keyword and the ``:``
        # separator, breaking the (then-)required keyword->separator->value adjacency, so
        # neither redaction nor the fatal gate caught it. Must be redacted-to-metadata-only
        # and independently caught by the fatal closeout gate.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": [sys.executable, "-c", "x"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": '{"api_key":"AKIAIOSFODNN7EXAMPLEKEY"}\n',
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["diagnostic_status"], "redacted")
        self.assertNotIn("raw_tail", out[0])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_redact_diagnostics_metadata_only_scrubs_nested_json_struct_secret(self):
        # agent-harness#243 CR round 4: the same JSON-struct blind spot, one level deeper --
        # the secret key/value pair is nested inside another object
        # (``{"outer": {"token": "SECRET"}}``), as printed verbatim by a failing command.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": [sys.executable, "-c", "x"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": '{"outer":{"token":"AKIAIOSFODNN7EXAMPLEKEY"}}\n',
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertNotIn("raw_tail", out[0])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_redact_diagnostics_metadata_only_scrubs_json_struct_password(self):
        # agent-harness#243 CR round 4: same JSON-struct blind spot with the "password" keyword.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": [sys.executable, "-c", "x"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": '{"password": "AKIAIOSFODNN7EXAMPLEKEY"}\n',
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertNotIn("raw_tail", out[0])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_metadata_redaction_diagnostic_catches_json_struct_secret_as_nested_mapping(self):
        # agent-harness#243 CR round 4: the JSON-struct blind spot also applies when the
        # secret is a genuine NESTED PYTHON MAPPING inside the closeout payload (not merely
        # literal JSON text inside a raw_tail string) -- e.g. some other closeout field that
        # is itself a dict rather than a pre-serialized string. `_iter_leaf_strings` used to
        # yield a Mapping's key and its scalar value as two SEPARATE leaves, so neither carried
        # the other's keyword context.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic

        self.assertIsNotNone(metadata_redaction_diagnostic({"api_key": "AKIAIOSFODNN7EXAMPLEKEY"}))
        self.assertIsNotNone(metadata_redaction_diagnostic({"outer": {"token": "AKIAIOSFODNN7EXAMPLEKEY"}}))
        self.assertIsNotNone(metadata_redaction_diagnostic({"password": "AKIAIOSFODNN7EXAMPLEKEY"}))
        # No false positive on an ordinary benign nested mapping.
        self.assertIsNone(metadata_redaction_diagnostic({"outer": {"status": "ok"}}))

    def test_legacy_lookalike_seal_marker_not_final_line_still_validates(self):
        # agent-harness#243 CR (defect 2): the seal is written as the FINAL trailer line of
        # verification.log. An UNSEALED legacy log whose captured command output happens to
        # contain a marker-shaped line (e.g. a test that echoes a fake seal marker) followed
        # by MORE output must still be treated as unsealed (skip the seal check, legacy-
        # compatible) -- not misclassified as sealed from an earlier lookalike line and
        # rejected with a seal mismatch.
        import hashlib as _h

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir(parents=True)
            log_bytes = (
                b"test output line 1\n"
                b"verification-artifact-sha256:" + b"d" * 64 + b"\n"
                b"more ordinary test output printed AFTER the lookalike marker line\n"
            )
            (run_dir / "verification.log").write_bytes(log_bytes)
            payload = {
                "schema_version": 1,
                "run_id": "run",
                "phase_alias": "VC",
                "commands": [{"argv": ["true"], "cwd": ".", "exit_code": 0, "duration_s": 0.1, "log_offset": 0}],
                "env_refresh": None,
                "suite": None,
                "started_at": "2026-07-21T00:00:00Z",
                "finished_at": "2026-07-21T00:00:01Z",
                "log_sha256": _h.sha256(log_bytes).hexdigest(),
            }
            (run_dir / "verification.json").write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(run_dir / "verification.json")
            self.assertTrue(v.ok)
            self.assertEqual(v.code, "ok")

    def test_whitespace_padded_final_line_seal_lookalike_treated_as_unsealed(self):
        # agent-harness#243 CR (round 2, cross-vendor): _extract_artifact_seal used to
        # `.strip()` the final line before the anchored exact-match regex, so a final line with
        # incidental leading/trailing SPACE around an otherwise well-formed marker was still
        # accepted as a valid seal. A legacy/externally-built log whose final captured line
        # happens to have surrounding whitespace around a marker-shaped lookalike must be
        # treated as UNSEALED (skip the seal check, still validates) -- not seal-matched (which
        # would then fail closed on a legitimate legacy artifact whose digest was never sealed
        # in the first place).
        import hashlib as _h

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir(parents=True)
            log_bytes = (
                b"legacy stage output\n"
                b" verification-artifact-sha256:" + b"e" * 64 + b" \n"
            )
            (run_dir / "verification.log").write_bytes(log_bytes)
            payload = {
                "schema_version": 1,
                "run_id": "run",
                "phase_alias": "VC",
                "commands": [{"argv": ["true"], "cwd": ".", "exit_code": 0, "duration_s": 0.1, "log_offset": 0}],
                "env_refresh": None,
                "suite": None,
                "started_at": "2026-07-21T00:00:00Z",
                "finished_at": "2026-07-21T00:00:01Z",
                "log_sha256": _h.sha256(log_bytes).hexdigest(),
            }
            (run_dir / "verification.json").write_text(json.dumps(payload), encoding="utf-8")
            v = validate_verification_artifact(run_dir / "verification.json")
            # Treated as UNSEALED legacy (whitespace-padded lookalike is not an exact seal
            # match) -> back-compat pass, NOT an artifact_seal_mismatch rejection.
            self.assertTrue(v.ok)
            self.assertEqual(v.code, "ok")

    def test_redact_diagnostics_metadata_only_scrubs_secret_in_dict_key(self):
        # agent-harness#243 CR (round 2, cross-vendor): the leaf-values-only walk dropped dict
        # KEYS entirely, so a secret embedded in a KEY (not a value) -- e.g. an argv-parsing
        # bug that folds `--api-key=X` into a single dict key -- silently passed both the
        # redaction path and the fatal closeout gate. Both must catch it once the walker also
        # tests `str(key)`.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": [sys.executable],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "ordinary failing output, no secret text here\n",
                "truncated": False, "diagnostic_status": "present",
                "extra": {"api_key=AKIAIOSFODNN7EXAMPLEKEY": "safe-looking-value"},
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_redact_diagnostics_metadata_only_scrubs_numeric_scalar_secret(self):
        # agent-harness#243 CR (round 2, cross-vendor): the leaf-values-only walk yielded only
        # `isinstance(value, str)` leaves, so a non-string scalar (int/float/bool) was silently
        # dropped from the matched corpus -- the old json.dumps(...)-blob approach stringified
        # it in place and could still catch it. Exercise the restored non-string-scalar
        # coverage via an argv element that is a Python int (not a str) sitting adjacent to a
        # `--token` flag -- the split-argv adjacency join (defect 3's fix) is what makes this
        # concretely matchable, and it specifically requires the int leaf to be stringified.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": [sys.executable, "-c", "x", "--token", 123456789012345],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "ordinary failing output, no secret text here\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("123456789012345", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_redact_diagnostics_metadata_only_scrubs_split_argv_flag_value_pair(self):
        # agent-harness#243 CR (round 2, cross-vendor, defect 3): a SPLIT argv flag/value pair
        # -- e.g. argv=["tool", "--token", "ABCDEFGHIJKL"] -- puts the keyword and the value in
        # separate list elements, so examining one leaf at a time never sees them contiguous
        # and the old (post-fix, pre-CR2) secret_like_value pattern -- which needs the keyword
        # and value adjacent -- never matched. The traversal now also matches the space-joined
        # concatenation of a list's stringified elements.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic, redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0,
                "argv": [sys.executable, "-c", "x", "--token", "AKIAIOSFODNN7EXAMPLEKEY"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "ordinary failing output, no secret text here\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertTrue(out[0]["redacted"])
        self.assertEqual(out[0]["redaction_reason"], "secret_like_value")
        self.assertNotIn("argv", out[0])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLEKEY", json.dumps(out))
        gate = metadata_redaction_diagnostic({"verification": {"results": [{"diagnostics": diagnostics}]}})
        self.assertIsNotNone(gate)
        assert gate is not None
        self.assertEqual(gate["kind"], "malformed_closeout")

    def test_forbidden_metadata_kind_does_not_match_benign_prose_regression_guard(self):
        # agent-harness#243 CR (cross-vendor codex, REGRESSION): the round that fixed the
        # split-argv miss (defect 3, see the split-argv test above) widened
        # ``secret_like_value``'s separator to accept BARE WHITESPACE standing in for
        # ``[:=]``, so ordinary prose -- keyword + whitespace + 12+ alnum chars, with no
        # secret anywhere -- started matching too: "token configuration", "password
        # authentication documentation". Because ``_forbidden_metadata_kind`` backs the
        # FATAL ``metadata_redaction_diagnostic`` closeout gate, this turned legitimate
        # closeout text into a false-positive ``malformed_closeout`` block. MUST FAIL at
        # HEAD bec790f (returns "secret_like_value" for the first two) and pass once the
        # separator is strict again.
        from phase_loop_runtime.redaction import _forbidden_metadata_kind

        benign_phrases = [
            "token configuration",
            "password authentication documentation",
            "review the secret management guide before rotating credentials",
            "token authentication and authorization flow documentation",
            "the api key rotation policy is documented separately",
        ]
        for phrase in benign_phrases:
            self.assertIsNone(
                _forbidden_metadata_kind(phrase),
                f"benign prose false-positived as forbidden metadata: {phrase!r}",
            )

    def test_redact_diagnostics_metadata_only_does_not_redact_benign_prose_tail(self):
        # Companion to the regression guard above, exercised through the actual redaction
        # entrypoint: a diagnostic whose raw_tail is ordinary prose containing a secret
        # keyword followed by whitespace (not `:`/`=`) must pass through UNREDACTED, not be
        # coerced to metadata-only.
        from phase_loop_runtime.redaction import redact_diagnostics_metadata_only

        diagnostics = [
            {
                "role": "command", "index": 0, "argv": ["/usr/bin/python3", "-c", "x"],
                "exit_code": 1, "failure_kind": "nonzero_exit",
                "raw_tail": "failed while validating token configuration; see docs\n",
                "truncated": False, "diagnostic_status": "present",
            },
        ]
        out = redact_diagnostics_metadata_only(diagnostics)
        self.assertNotIn("redacted", out[0])
        self.assertEqual(out[0]["raw_tail"], "failed while validating token configuration; see docs\n")
        self.assertIn("argv", out[0])

    def test_secret_like_value_requires_explicit_separator_but_still_matches_prior_shapes(self):
        # agent-harness#243 CR (regression fix, explicit coverage): reverting the separator to
        # a REQUIRED ``[:=]`` must not lose any previously-closed escaping/shape gap. Positive
        # and negative cases side by side so a future edit that re-loosens (or over-tightens)
        # the pattern breaks visibly here.
        from phase_loop_runtime.redaction import _forbidden_metadata_kind

        positive_cases = [
            "api_key=AKIAIOSFODNN7EXAMPLEKEY",  # plain key=value
            "api_key: AKIAIOSFODNN7EXAMPLEKEY",  # colon + space
            "api_key='AKIAIOSFODNN7EXAMPLEKEY'",  # single-quoted
            'api_key="AKIAIOSFODNN7EXAMPLEKEY"',  # double-quoted
            'api_key: \\"AKIAIOSFODNN7EXAMPLEKEY\\"',  # backslash-escaped quote
            '{"api_key":"AKIAIOSFODNN7EXAMPLEKEY"}',  # JSON-formatted
        ]
        for case in positive_cases:
            self.assertEqual(
                _forbidden_metadata_kind(case), "secret_like_value", f"expected match: {case!r}"
            )

        # Split argv (flag element, then adjacent value element) — structural composite path.
        self.assertEqual(
            _forbidden_metadata_kind({"argv": ["tool", "--token", "AKIAIOSFODNN7EXAMPLEKEY"]}),
            "secret_like_value",
        )
        self.assertEqual(
            _forbidden_metadata_kind({"argv": ["tool", "--token", 123456789012345]}),
            "secret_like_value",
        )

        negative_cases = [
            "token configuration",
            "password authentication documentation",
        ]
        for case in negative_cases:
            self.assertIsNone(_forbidden_metadata_kind(case), f"expected no match: {case!r}")

        # The list-structural composite (above) must not reopen the same prose false positive
        # via an UNDASHED bare-word flag element: `_SECRET_FLAG_RE` requires a leading dash, so
        # `["token", "configuration"]` must NOT synthesize a `token=configuration` composite.
        self.assertIsNone(_forbidden_metadata_kind(["token", "configuration"]))
        self.assertIsNone(_forbidden_metadata_kind(["password", "authentication"]))
        # A genuinely dash-prefixed flag element still forms the composite and matches.
        self.assertEqual(
            _forbidden_metadata_kind(["tool", "--token", "AKIAIOSFODNN7EXAMPLEKEY"]),
            "secret_like_value",
        )

    def test_forbidden_metadata_kind_does_not_match_free_text_string_cli_flag(self):
        # agent-harness#243 CR (cross-vendor codex, REVERT of a since-removed dash-anchored
        # pattern): a space-separated ``--token VALUE`` inside a free-text command STRING
        # (e.g. ``{"command": "curl --token AKIA..."}``, per ``discovery.py``) matches neither
        # the strict ``[:=]``-required pattern (no separator) nor the structural split-argv
        # composite (there is no list to walk). A dash-anchored pattern attempting to close
        # this by widening the SHARED ``_forbidden_metadata_kind`` corpus WAS added and then
        # reverted: run over every leaf including prose, it cannot distinguish
        # ``--token AKIAIOSFODNN7EXAMPLEKEY`` (a real secret) from ``--token configuration``
        # (ordinary prose, e.g. "Document the --token configuration behavior.") -- both are
        # exactly ``-{1,2}keyword`` + whitespace + a 12+ char alnum run -- and reintroduced the
        # ordinary-prose false positive on the fatal ``metadata_redaction_diagnostic`` closeout
        # gate. This function (`_forbidden_metadata_kind`, the generic/prose-facing matcher
        # shared with that fatal gate) therefore stays permanently prose-safe and does NOT
        # attempt this shape -- assert it stays UNMATCHED here, and that the structural
        # split-argv LIST composite (a genuinely safe, unambiguous shape -- flag and value are
        # separate structured elements, not words in a sentence) still matches. agent-harness#269
        # (follow-up, resolved) closes the underlying free-text-COMMAND-FIELD gap a DIFFERENT
        # way -- a separate matcher (``_command_context_flag_kind``) scoped ONLY to fields
        # already identified by name as command-context, never wired into this generic
        # function -- see the command-context tests further down this file.
        from phase_loop_runtime.redaction import _forbidden_metadata_kind

        free_text_cases = [
            "curl --token AKIAIOSFODNN7EXAMPLEKEY",
            "curl -token AKIAIOSFODNN7EXAMPLEKEY",
            "some-tool --api-key AKIAIOSFODNN7EXAMPLEKEY --verbose",
            "some-tool --secret AKIAIOSFODNN7EXAMPLEKEY",
            "some-tool --password AKIAIOSFODNN7EXAMPLEKEY",
            "curl --token\tAKIAIOSFODNN7EXAMPLEKEY",
        ]
        for case in free_text_cases:
            self.assertIsNone(
                _forbidden_metadata_kind(case),
                f"free-text space-separated CLI flag unexpectedly matched (documented limit): {case!r}",
            )

        # Regression guard this revert restores: the prose false-positive a dash-anchored
        # pattern reintroduced. Must NOT match, and must not trip the fatal closeout gate.
        for phrase in [
            "Document the --token configuration behavior.",
            "token configuration",
            "the --secret handling documentation",
            "password authentication documentation",
            "review the secret management guide before rotating credentials",
            "token authentication and authorization flow documentation",
            "the api key rotation policy is documented separately",
        ]:
            self.assertIsNone(
                _forbidden_metadata_kind(phrase),
                f"benign prose false-positived as forbidden metadata: {phrase!r}",
            )
        self.assertIsNone(_forbidden_metadata_kind(["token", "configuration"]))
        self.assertIsNone(_forbidden_metadata_kind(["password", "authentication"]))

        # Safe coverage kept: the structural split-argv LIST composite still matches, because
        # there the flag and value are already separate structured elements, not prose.
        self.assertEqual(
            _forbidden_metadata_kind(["tool", "--token", "AKIAIOSFODNN7EXAMPLEKEY"]),
            "secret_like_value",
        )
        # And the strict `[:=]`-separator assignment form still matches.
        self.assertEqual(
            _forbidden_metadata_kind("curl --token=AKIAIOSFODNN7EXAMPLEKEY"),
            "secret_like_value",
        )

    def test_metadata_redaction_diagnostic_does_not_block_closeout_on_flag_prose(self):
        # End-to-end regression guard: the fatal closeout gate (`metadata_redaction_diagnostic`,
        # via `_forbidden_metadata_kind`) must not reject a legitimate closeout text field
        # (blocker_summary/next_action/finding) merely because it mentions a CLI flag name in
        # prose. This is the exact class of false positive the dash-anchored pattern
        # reintroduced and this revert closes.
        from phase_loop_runtime.redaction import metadata_redaction_diagnostic

        for text in [
            "Document the --token configuration behavior.",
            "the --secret handling documentation",
        ]:
            self.assertIsNone(
                metadata_redaction_diagnostic({"blocker_summary": text}),
                f"benign closeout prose incorrectly flagged malformed_closeout: {text!r}",
            )

    def test_run_execute_verification_redacts_secret_at_source_and_closes_launch_json_state_json_egress(self):
        # agent-harness#266 (source redaction, CR recheck of #243): a prior round redacted
        # ONLY the rebuilt closeout record, leaving ``runner_verification`` -- and everything
        # merged/derived from it -- carrying the RAW ``raw_tail``. That raw copy is a
        # deterministic egress: ``merge_launch_metadata`` writes ``runner_verification`` into
        # ``launch.json`` (mirroring the ``run_loop`` launch-action call site at runner.py
        # ~3581); ``inspect_state()`` reads the WHOLE launch file back out as
        # ``latest_launch_metadata``; and ``phase-loop state --json`` (which the harness SKILL
        # directs agents to run for exact state) serializes that object verbatim. Reproduce the
        # full path end to end, then confirm the fix closes it: the secret must be redacted at
        # the SOURCE (inside ``_run_execute_verification``, before ``launch.json`` is ever
        # written), so ``state --json`` / ``inspect_state()`` never sees it.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                f"automation:\n  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            secret_command = (
                f'{sys.executable} -c "import sys; '
                f"print('api_key={secret}'); sys.exit(1)\""
            )
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}`\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            # The verification genuinely ran and genuinely failed (not an early-return stub).
            self.assertFalse(result.get("ok"))
            self.assertEqual(result["validation"]["code"], "nonzero_exit")
            diag = result["validation"]["diagnostics"][0]
            self.assertTrue(diag["redacted"])
            self.assertEqual(diag["diagnostic_status"], "redacted")
            self.assertNotIn("raw_tail", diag)
            self.assertNotIn("argv", diag)
            # Structured fields relied on by reconcile/verification consumers survive redaction.
            self.assertIn("exit_code", diag)
            self.assertIn("failure_kind", diag)
            self.assertIn("role", diag)
            self.assertIn("index", diag)
            self.assertIn("truncated", diag)
            self.assertNotIn(secret, json.dumps(result))

            # verification.log on disk is the intentional local source of truth -- stays FULL.
            log_text = (run_dir / "verification.log").read_text(encoding="utf-8")
            self.assertIn(secret, log_text)

            # --- Egress reproduction: merge into launch.json exactly as the launch-action call
            # site does, then read it back the way an agent would via `state --json`.
            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            launch_metadata = summary["latest_launch_metadata"]
            self.assertIsInstance(launch_metadata, dict)
            egress_diag = launch_metadata["runner_verification"]["validation"]["diagnostics"][0]
            self.assertTrue(egress_diag["redacted"])
            self.assertNotIn("raw_tail", egress_diag)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_run_execute_verification_force_all_redaction_flows_through_source(self):
        # agent-harness#266: PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS=all must force-suppress
        # `raw_tail`/`argv` at the SOURCE too (not only in the closeout record), so the operator
        # override also covers launch.json / child_automation / the ledger event.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                f"automation:\n  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            benign_command = f'{sys.executable} -c "print(\'benign failing output\'); import sys; sys.exit(1)"'
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{benign_command}`\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {"PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS": "all"}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            diag = result["validation"]["diagnostics"][0]
            self.assertTrue(diag["redacted"])
            self.assertEqual(diag["redaction_reason"], "operator_forced")
            self.assertNotIn("raw_tail", diag)

    def test_run_execute_verification_redacts_suite_command_sibling_field_at_source(self):
        # agent-harness#243 CR recheck (codex): the prior source-redaction round narrowed the
        # NESTED ``diagnostics`` list but left a SIBLING field -- ``suite_command``, persisted
        # right BESIDE the redacted diagnostic in the same summary -- carrying the RAW secret
        # argv. For a FAILING suite, ``suite_command`` is the exact secret-bearing argv used to
        # produce the diagnostic, so the secret still egressed through launch.json/state --json/
        # child_automation/events.jsonl despite the nested diagnostic itself being clean. The
        # prior regression test (test_run_execute_verification_redacts_secret_at_source_...)
        # missed this because it put the secret in a PLAN command while using a BENIGN suite --
        # here the secret lives in the suite command itself.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            suite_snippet = f"import sys; print('api_key={secret}'); sys.exit(1)"
            roadmap.write_text(
                "---\n"
                f"automation:\n  suite_command: [{sys.executable!r}, -c, {suite_snippet!r}]\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            benign_command = f"{sys.executable} -c \"print('benign command output')\""
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{benign_command}`\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            # The verification genuinely ran and genuinely failed on the suite stage.
            self.assertFalse(result.get("ok"))
            self.assertEqual(result["validation"]["code"], "nonzero_exit")
            suite_diagnostics = [d for d in result["validation"]["diagnostics"] if d.get("role") == "suite"]
            self.assertEqual(len(suite_diagnostics), 1)
            suite_diag = suite_diagnostics[0]
            self.assertTrue(suite_diag["redacted"])
            self.assertNotIn("raw_tail", suite_diag)
            self.assertNotIn("argv", suite_diag)

            # The SIBLING suite_command field -- carrying the identical secret argv -- must
            # ALSO be redacted at the source, not just the nested diagnostic.
            self.assertNotIn(secret, json.dumps(result.get("suite_command")))
            self.assertNotIn(secret, json.dumps(result))

            # verification.log on disk is the intentional local source of truth -- stays FULL.
            log_text = (run_dir / "verification.log").read_text(encoding="utf-8")
            self.assertIn(secret, log_text)

            # --- Egress reproduction: merge into launch.json exactly as the launch-action call
            # site does, then read it back the way an agent would via `state --json`.
            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_run_execute_verification_redacts_early_return_malformed_suite_command_at_source(self):
        # agent-harness#243 CR recheck (codex, verified by grok): the prior source-redaction
        # rounds (agent-harness#266 / #243) applied ``apply_diagnostics_redaction`` only on
        # ``_run_execute_verification``'s MAIN return path, right before the final
        # ``return summary``. The malformed-``suite_command`` EARLY return (resolve_suite_command
        # fails to parse ``automation.suite_command`` -> ``suite_findings`` is non-empty) exits
        # the function *before* that call, still carrying the RAW, unparsed
        # ``operational_exemptions[].command`` string discovery.py stores verbatim (a plan
        # verification line marked ``evidence: operational``). If that command is secret-shaped,
        # the secret egresses through the same launch.json / child_automation / `state --json`
        # paths the main-path tests above cover. The fix routes EVERY return of
        # ``_run_execute_verification`` (regardless of internal branch) through
        # ``apply_diagnostics_redaction`` via a thin wrapper, closing this branch and any other
        # early-return path at once instead of patching this one call site.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            # Malformed automation.suite_command (unbalanced quote) -> shlex.split raises ->
            # resolve_suite_command_doc returns a non-empty suite_findings tuple, driving
            # _run_execute_verification down the EARLY-return branch (before the main-path
            # redaction call at the end of the function).
            roadmap.write_text(
                "---\n"
                "automation:\n  suite_command: 'echo \"unterminated'\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            secret_command = f"curl -H 'X-Api-Key: {secret}' https://example.com --data api_key={secret}"
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}` evidence: operational\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            # Confirm this genuinely takes the EARLY-return branch, not the main path.
            self.assertFalse(result.get("ok"))
            self.assertEqual(result["code"], "malformed_suite_command")
            self.assertIsNone(result.get("suite_command"))

            exemptions = result.get("operational_exemptions")
            self.assertTrue(exemptions, "expected operational_exemptions to be present on the early-return path")
            self.assertEqual(exemptions[0]["command"], "<redacted:command>")
            self.assertNotIn(secret, json.dumps(result))

            # --- Egress reproduction: merge into launch.json exactly as the launch-action call
            # site does, then read it back the way an agent would via `state --json`.
            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_run_execute_verification_redacts_shell_escaped_quoted_secret_end_to_end(self):
        # agent-harness#243 CR (cross-vendor, codex): the SAME early-return
        # (malformed suite_command) egress path as the test above, but with a VERBATIM
        # shell-escaped operational command -- ``curl -H "X-Api-Key: \"SECRET\""`` -- captured
        # character-for-character with a literal backslash directly before each inner quote, as
        # discovery.py stores an ``operational_exemptions[].command`` string. Must be redacted
        # to ``<redacted:command>`` at the source and stay out of every downstream egress copy
        # (launch.json, and the `state --json` payload an agent actually reads).
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n  suite_command: 'echo \"unterminated'\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            # Verbatim shell-escaped quoting: a literal backslash sits directly before each
            # inner double quote, exactly as a captured `curl -H "X-Api-Key: \"SECRET\""`
            # invocation would render.
            secret_command = f'curl -H "X-Api-Key: \\"{secret}\\"" https://example.com'
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}` evidence: operational\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            self.assertFalse(result.get("ok"))
            self.assertEqual(result["code"], "malformed_suite_command")

            exemptions = result.get("operational_exemptions")
            self.assertTrue(exemptions, "expected operational_exemptions to be present on the early-return path")
            self.assertEqual(exemptions[0]["command"], "<redacted:command>")
            self.assertNotIn(secret, json.dumps(result))

            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_run_execute_verification_redacts_free_text_space_separated_flag_operational_command(self):
        # agent-harness#269 (follow-up to #243, resolved via cross-vendor codex CR): a prior
        # round added a dash-anchored pattern to catch a space-separated CLI flag (``curl
        # --token SECRET``, no ``:``/``=`` anywhere) to the SHARED, prose-facing
        # ``_FORBIDDEN_METADATA_PATTERNS`` corpus, and it was reverted -- run over EVERY leaf
        # including free-text closeout prose, it could not distinguish a real secret from an
        # ordinary sentence mentioning a flag name, and reintroduced a fatal false positive
        # on legitimate closeout text (``metadata_redaction_diagnostic``). The codex CR that
        # did the reverting also showed the underlying free-text-COMMAND-FIELD gap is NOT
        # inherent -- it is resolvable by scoping a SEPARATE flag-aware matcher to fields
        # already identified BY NAME as command-context (``_looks_like_command_field`` --
        # ``suite_command``, ``operational_exemptions[].command``, ``argv``), where a value
        # can never legitimately be prose. This test exercises exactly that: the SAME
        # early-return (malformed suite_command) egress path as the two tests above, with a
        # free-text ``operational_exemptions[].command`` string carrying a space-separated
        # ``--token SECRET`` flag. Must FAIL (secret present) at agent-harness#243 HEAD
        # (68f1b60) and PASS once the command-context-scoped flag matcher lands.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n  suite_command: 'echo \"unterminated'\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            secret_command = f"curl --token {secret}"
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}` evidence: operational\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            self.assertFalse(result.get("ok"))
            self.assertEqual(result["code"], "malformed_suite_command")

            exemptions = result.get("operational_exemptions")
            self.assertTrue(exemptions, "expected operational_exemptions to be present on the early-return path")
            self.assertEqual(exemptions[0]["command"], "<redacted:command>")
            self.assertNotIn(secret, json.dumps(result))

            # --- Egress reproduction: merge into launch.json exactly as the launch-action call
            # site does, then read it back the way an agent would via `state --json`.
            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_run_execute_verification_redacts_backslash_escaped_quoted_flag_operational_command(self):
        # agent-harness#243 CR (cross-vendor codex, escaped-quote gap): full end-to-end
        # reproduction of the defect codex found at HEAD 37992c5 -- unlike
        # ``test_run_execute_verification_redacts_shell_escaped_quoted_secret_end_to_end``
        # above (which uses a colon-separated ``"X-Api-Key: \"SECRET\""`` value already caught
        # by the OLDER strict ``[:=]``-assignment matcher), this uses a bare, no-colon/equals
        # ``--token`` FLAG whose quotes are BACKSLASH-ESCAPED (``\"--token\" \"SECRET\"``,
        # two-character ``\"`` sequences) -- the shape only ``_COMMAND_CONTEXT_FLAG_RE``
        # covers, and whose boundary classes previously allowed only a single optional
        # quote-or-backslash character. Must FAIL (secret reaches launch.json / `state
        # --json`) at agent-harness#243 HEAD (37992c5) and PASS once the boundary classes are
        # widened to a run.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n  suite_command: 'echo \"unterminated'\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            secret_command = f'curl \\"--token\\" \\"{secret}\\"'
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}` evidence: operational\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            self.assertFalse(result.get("ok"))
            self.assertEqual(result["code"], "malformed_suite_command")

            exemptions = result.get("operational_exemptions")
            self.assertTrue(exemptions, "expected operational_exemptions to be present on the early-return path")
            self.assertEqual(exemptions[0]["command"], "<redacted:command>")
            self.assertNotIn(secret, json.dumps(result))

            # --- Egress reproduction: merge into launch.json exactly as the launch-action call
            # site does, then read it back the way an agent would via `state --json`.
            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_run_execute_verification_redacts_short_flag_operational_command(self):
        # agent-harness#269: companion to the long-flag test above, covering the short-flag
        # form (``-t VALUE``) within the same command-context field / egress path.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                "automation:\n  suite_command: 'echo \"unterminated'\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            secret_command = f"curl -t {secret}"
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}` evidence: operational\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            exemptions = result.get("operational_exemptions")
            self.assertTrue(exemptions, "expected operational_exemptions to be present on the early-return path")
            self.assertEqual(exemptions[0]["command"], "<redacted:command>")
            self.assertNotIn(secret, json.dumps(result))

    def test_run_execute_verification_redacts_short_flag_argv_secret_and_closes_launch_json_state_json_egress(self):
        # agent-harness#243 CR (cross-vendor codex, short-flag argv gap): full end-to-end
        # reproduction of the diagnostics-``argv``-specific short-flag gap (unlike the
        # operational-exemption / malformed-suite-command early-return path exercised above,
        # here the command genuinely RUNS and fails, so the diagnostic's ``argv`` field is the
        # actual argument vector -- not free text). The secret lives ONLY in ``argv`` via a
        # short ``-t`` flag; ``raw_tail`` is benign (no stdout/stderr). Must FAIL (secret
        # reaches launch.json / `state --json`) at agent-harness#243/#269 HEAD (6ad2c79) and
        # PASS once diagnostic ``argv`` is routed through the command-context flag matcher.
        import os
        from unittest.mock import patch

        from phase_loop_runtime import runner
        from phase_loop_runtime.observability import merge_launch_metadata
        from phase_loop_runtime.state_ops import inspect_state
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                f"automation:\n  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Runner (RUNNER)\n",
                encoding="utf-8",
            )
            # No stdout/stderr -- raw_tail stays benign. The secret is carried ONLY in argv,
            # via the short ``-t`` flag (extra positional args after ``-c CODE`` are ignored
            # by the interpreter, so the process still exits 1 from the code itself).
            secret_command = f'{sys.executable} -c "import sys; sys.exit(1)" -t {secret}'
            plan = write_phase_plan(
                repo, "RUNNER", roadmap,
                body=f"# RUNNER\n\n## Verification\n- `{secret_command}`\n",
            )
            commit_fixture_paths(repo, "add plan", roadmap, plan)
            run_dir = repo / ".phase-loop/runs/exec-test"
            run_dir.mkdir(parents=True, exist_ok=True)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PHASE_LOOP_PHASE_ALIAS", None)
                os.environ.pop("PHASE_ALIAS", None)
                os.environ.pop("PHASE_LOOP_VERIFY_REDACT_DIAGNOSTICS", None)
                result = runner._run_execute_verification(
                    repo=repo, roadmap=roadmap, plan=plan,
                    artifacts={"root": run_dir}, phase_alias="RUNNER",
                )

            # The verification genuinely ran and genuinely failed (not an early-return stub).
            self.assertFalse(result.get("ok"))
            self.assertEqual(result["validation"]["code"], "nonzero_exit")
            diag = result["validation"]["diagnostics"][0]
            self.assertTrue(diag["redacted"], "diagnostic with a short-flag argv secret must be redacted")
            self.assertEqual(diag["diagnostic_status"], "redacted")
            self.assertNotIn("raw_tail", diag)
            self.assertNotIn("argv", diag)
            self.assertNotIn(secret, json.dumps(result))

            # --- Egress reproduction: merge into launch.json exactly as the launch-action call
            # site does, then read it back the way an agent would via `state --json`.
            launch_path = run_dir / "launch.json"
            launch_path.write_text("{}", encoding="utf-8")
            merge_launch_metadata(launch_path, {"runner_verification": result})

            on_disk_launch = json.loads(launch_path.read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(on_disk_launch))

            summary = inspect_state(repo, roadmap=None)
            launch_metadata = summary["latest_launch_metadata"]
            self.assertIsInstance(launch_metadata, dict)
            egress_diag = launch_metadata["runner_verification"]["validation"]["diagnostics"][0]
            self.assertTrue(egress_diag["redacted"])
            self.assertNotIn("raw_tail", egress_diag)
            self.assertNotIn("argv", egress_diag)
            self.assertNotIn(secret, json.dumps(summary))  # the exact `state --json` payload

    def test_apply_diagnostics_redaction_scrubs_command_context_quoted_flag(self):
        # agent-harness#269: quoted-flag form (``'--token' 'VALUE'`` / ``"--token" "VALUE"``)
        # within a command-context field, exercised directly through the redaction entry
        # point (not the full runner path, to isolate the matcher from suite-command parsing).
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        for quote in ("'", '"'):
            payload = {
                "ok": False,
                "code": "malformed_suite_command",
                "suite_command": f"curl {quote}--token{quote} {quote}{secret}{quote}",
            }
            out = apply_diagnostics_redaction(payload)
            self.assertEqual(out["suite_command"], "<redacted:suite_command>", f"quote={quote!r}")
            self.assertNotIn(secret, json.dumps(out))

    def test_apply_diagnostics_redaction_scrubs_command_context_backslash_escaped_quoted_flag(self):
        # agent-harness#243 CR (cross-vendor codex, escaped-quote gap, follow-up to #269): the
        # sibling to the quoted-flag test above, but for a BACKSLASH-ESCAPED quote (``\"``,
        # two characters) rather than a bare quote (``"``, one character) around each of the
        # flag and the value -- the shape codex reproduced at HEAD 37992c5 in
        # ``operational_exemptions[].command``. ``_COMMAND_CONTEXT_FLAG_RE``'s boundary classes
        # previously allowed only ONE optional quote-or-backslash character, which a two-
        # character escaped quote exceeds. Must FAIL (secret present, field NOT redacted) at
        # HEAD 37992c5 and PASS once the boundary classes are widened to a run.
        from phase_loop_runtime.redaction import apply_diagnostics_redaction

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        payload = {
            "ok": False,
            "code": "malformed_suite_command",
            "suite_command": f'curl \\"--token\\" \\"{secret}\\"',
        }
        out = apply_diagnostics_redaction(payload)
        self.assertEqual(out["suite_command"], "<redacted:suite_command>")
        self.assertNotIn(secret, json.dumps(out))

        # `--token="VALUE"` with a backslash-escaped quote around the value only.
        assignment_payload = {
            "ok": False,
            "code": "malformed_suite_command",
            "suite_command": f'curl --token=\\"{secret}\\"',
        }
        out_assignment = apply_diagnostics_redaction(assignment_payload)
        self.assertEqual(out_assignment["suite_command"], "<redacted:suite_command>")
        self.assertNotIn(secret, json.dumps(out_assignment))

    def test_command_context_flag_kind_matches_long_short_and_quoted_flags(self):
        # agent-harness#269: unit-level coverage of the command-context-scoped matcher
        # itself, independent of the runner/egress plumbing above.
        from phase_loop_runtime.redaction import _command_context_flag_kind

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        positive_cases = [
            f"curl --token {secret}",
            f"curl -t {secret}",
            f"curl '--token' '{secret}'",
            f'curl "--token" "{secret}"',
            f"curl --token={secret}",
            f"some-tool --api-key {secret} --verbose",
            f"some-tool --secret {secret}",
            f"some-tool --password {secret}",
        ]
        for case in positive_cases:
            self.assertEqual(
                _command_context_flag_kind(case), "secret_like_command_flag", f"expected match: {case!r}"
            )

    def test_command_context_flag_kind_matches_backslash_escaped_quoted_flags(self):
        # agent-harness#243 CR (cross-vendor codex, escaped-quote gap): unit-level coverage of
        # the matcher itself for a BACKSLASH-ESCAPED quote (``\"``, two characters) around the
        # flag and/or value, distinct from the bare-quote case already covered above (``"``,
        # one character). The pre-fix boundary classes (``['\"\\]?``, a single optional
        # quote-or-backslash) could not absorb the two-character ``\"`` sequence. Covers the
        # command-string shape, the `=`-assignment shape, and an argv-list ELEMENT that is
        # itself the whole escaped-quoted flag/value pair.
        from phase_loop_runtime.redaction import _command_context_flag_kind

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        positive_cases = [
            f'curl \\"--token\\" \\"{secret}\\"',
            f'curl \\"-t\\" \\"{secret}\\"',
            f'--token=\\"{secret}\\"',
            f'curl --token=\\"{secret}\\"',
            [sys.executable, "-c", "x", f'\\"--token\\" \\"{secret}\\"'],
        ]
        for case in positive_cases:
            self.assertEqual(
                _command_context_flag_kind(case), "secret_like_command_flag", f"expected match: {case!r}"
            )

    def test_command_field_forbidden_kind_still_catches_strict_assignment_forms(self):
        # agent-harness#269: the union helper wired into the command-field branch must not
        # regress the pre-existing strict `[:=]`-assignment / structural split-argv coverage
        # -- it is additive (OR), not a replacement.
        from phase_loop_runtime.redaction import _command_field_forbidden_kind

        self.assertEqual(
            _command_field_forbidden_kind("curl --token=AKIAIOSFODNN7EXAMPLEKEY"), "secret_like_value"
        )
        self.assertEqual(
            _command_field_forbidden_kind(["tool", "--token", "AKIAIOSFODNN7EXAMPLEKEY"]), "secret_like_value"
        )
        self.assertIsNone(_command_field_forbidden_kind(["/usr/bin/python3", "-m", "pytest", "-q"]))

    def test_prose_fields_stay_unredacted_by_command_context_flag_matcher_regression_guard(self):
        # agent-harness#269: the CRITICAL invariant this whole follow-up depends on -- the
        # command-context-scoped flag matcher must NEVER reach a prose field. Exercise this
        # through the actual field-routing entry point (`apply_diagnostics_redaction`), using
        # a field NAME that is prose (`blocker_summary`, `next_action`), not command-context,
        # holding text that WOULD match `_command_context_flag_kind` if it were (wrongly)
        # applied there.
        from phase_loop_runtime.redaction import apply_diagnostics_redaction, metadata_redaction_diagnostic

        prose_texts = [
            "Document the --token configuration behavior.",
            "the --secret handling documentation",
        ]
        for text in prose_texts:
            payload = {"ok": True, "code": "ok", "blocker_summary": text, "next_action": text}
            out = apply_diagnostics_redaction(dict(payload))
            self.assertEqual(out["blocker_summary"], text, f"prose field wrongly redacted: {text!r}")
            self.assertEqual(out["next_action"], text, f"prose field wrongly redacted: {text!r}")
            # And the fatal closeout gate must still not block on it.
            self.assertIsNone(metadata_redaction_diagnostic(payload))


class RunnerPhaseTestAttribution1825Test(unittest.TestCase):
    """agent-harness#1825: runner-owned verification fails closed when the
    green run executed zero tests attributable to the phase."""

    def _run(self, repo, roadmap, plan, name):
        from phase_loop_runtime import runner

        run_dir = repo / f".phase-loop/runs/{name}"
        run_dir.mkdir(parents=True, exist_ok=True)
        return runner._run_execute_verification(
            repo=repo, roadmap=roadmap, plan=plan, artifacts={"root": run_dir}, phase_alias="ATTRIB"
        )

    def test_green_run_with_zero_phase_tests_fails_closed_then_extension_passes(self):
        from phase_loop_test_utils import commit_fixture_paths, make_repo, write_phase_plan

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            (repo / "tests").mkdir()
            existing = repo / "tests" / "test_existing.py"
            existing.write_text("def test_old_behavior():\n    assert True\n", encoding="utf-8")
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text(
                "---\n"
                f"automation:\n  suite_command: [{sys.executable!r}, -c, 'print(\"suite\")']\n"
                "---\n"
                "# Roadmap\n\n### Phase 0 - Attribution (ATTRIB)\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "pre-existing test", existing, roadmap)
            plan = write_phase_plan(
                repo,
                "ATTRIB",
                roadmap,
                body=(
                    "# ATTRIB\n\n## Lanes\n\n### SL-1 — Attribution\n"
                    "- **Owned files**: `tests/test_existing.py`\n\n"
                    "## Verification\n"
                    f"- `{sys.executable} -m pytest tests/test_existing.py`\n"
                ),
            )
            commit_fixture_paths(repo, "add plan", plan)
            (repo / ".phase-loop").mkdir(parents=True, exist_ok=True)

            result = self._run(repo, roadmap, plan, "zero-phase-tests")
            # Every command exited 0, yet nothing the phase added was run.
            self.assertTrue(result["validation"]["ok"], result)
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["code"], "zero_phase_attributable_tests")
            self.assertIn("zero_phase_attributable_tests", result["blocker_summary"])

            existing.write_text(
                "def test_old_behavior():\n    assert True\n\n\n"
                "def test_new_phase_behavior():\n    assert True\n",
                encoding="utf-8",
            )
            extended = self._run(repo, roadmap, plan, "legitimate-extension")
            self.assertTrue(extended["ok"], extended)

    def test_static_selection_edges(self):
        from phase_loop_runtime.verification_evidence import detect_zero_phase_attributable_tests
        from phase_loop_test_utils import make_repo

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            (repo / "tests").mkdir()
            (repo / "tests" / "test_new.py").write_text(
                "def test_feature():\n    assert True\n", encoding="utf-8"
            )
            owned = ("tests/test_new.py",)

            def codes(command, stage="verification"):
                return [
                    f.code
                    for f in detect_zero_phase_attributable_tests(
                        repo, [command], owned_test_paths=owned, stage=stage
                    )
                ]

            py = [sys.executable, "-m", "pytest"]
            self.assertEqual(codes([*py, "tests/test_new.py", "-k", "feature"]), [])
            self.assertEqual(
                codes([*py, "tests/test_new.py", "-k", "unrelated"]),
                ["zero_phase_attributable_tests"],
            )
            self.assertEqual(codes([*py, "tests/test_new.py::test_feature"]), [])
            # Non-pytest commands carry no selector and never trigger the check.
            self.assertEqual(codes([sys.executable, "-c", "print(1)"]), [])
            self.assertEqual(codes([sys.executable, "-c", "print(1)"], stage="intake"), [])
            # A targetless command is bounded by the configured testpaths.
            self.assertEqual(codes(py, stage="intake"), [])
            (repo / "other").mkdir()
            (repo / "pytest.ini").write_text("[pytest]\ntestpaths = other\n", encoding="utf-8")
            self.assertEqual(codes(py, stage="intake"), ["no_phase_attributable_selector"])
            self.assertEqual(codes(py), ["zero_phase_attributable_tests"])
            # Configured test naming decides what counts as a test node.
            (repo / "pytest.ini").write_text(
                "[pytest]\npython_functions = check_*\n", encoding="utf-8"
            )
            (repo / "tests" / "test_new.py").write_text(
                "def check_feature():\n    assert True\n", encoding="utf-8"
            )
            self.assertEqual(codes([*py, "tests/test_new.py"]), [])


if __name__ == "__main__":
    unittest.main()
