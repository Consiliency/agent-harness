import json
import sys
import tempfile
import unittest
from pathlib import Path

from phase_loop_runtime.cli import main
from phase_loop_runtime.events import read_events
from phase_loop_test_utils import commit_fixture_paths, make_repo


class HotfixLaneTest(unittest.TestCase):
    def test_init_stub_writes_stub_without_run_directory(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            stub = repo / "hotfixes" / "prod-fix.md"

            code = main(["hotfix", "--repo", str(repo), "--init-stub", "hotfixes/prod-fix.md", "--json"])

            self.assertEqual(code, 0)
            self.assertIn("objective:", stub.read_text(encoding="utf-8"))
            self.assertIn("verification_command:", stub.read_text(encoding="utf-8"))
            self.assertFalse((repo / ".phase-loop" / "runs").exists())

    def test_execute_requires_reason_and_plan(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))

            self.assertEqual(main(["hotfix", "--repo", str(repo), "--plan", "stub.md"]), 2)
            self.assertEqual(main(["hotfix", "--repo", str(repo), "--reason", "bounded fix"]), 2)

    def test_hotfix_execution_records_artifact_paths_and_event_metadata(self):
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

            code = main(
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
            self.assertTrue((run_dirs[0] / "launch.json").exists())
            self.assertTrue((run_dirs[0] / "verification.json").exists())
            self.assertTrue((run_dirs[0] / "verification.log").exists())
            launch = json.loads((run_dirs[0] / "launch.json").read_text(encoding="utf-8"))
            self.assertEqual(launch["work_unit"], "hotfix")
            self.assertEqual(launch["plan_stub"], str(stub))

            event = read_events(repo)[-1]
            hotfix = event["metadata"]["hotfix_closeout"]
            self.assertEqual(event["action"], "hotfix.closeout")
            self.assertEqual(event["status"], "complete")
            self.assertEqual(event["metadata"]["work_unit"], "hotfix")
            self.assertEqual(hotfix["work_unit"], "hotfix")
            self.assertEqual(hotfix["verification_exit_summary"]["commands"], [0])
            self.assertEqual(hotfix["verification_exit_summary"]["suite"], 0)
            self.assertEqual(hotfix["artifact_validation"]["code"], "ok")

    def test_hotfix_verification_failure_blocks_event(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text("# Roadmap\n\n### Phase 0 - Hotfix (HL)\n", encoding="utf-8")
            stub = repo / "hotfix.md"
            stub.write_text(
                "objective: bounded incident fix\n"
                f"verification_command: {sys.executable} -c \"raise SystemExit(7)\"\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)

            code = main(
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

            self.assertEqual(code, 1)
            event = read_events(repo)[-1]
            self.assertEqual(event["status"], "blocked")
            self.assertEqual(event["blocker"]["blocker_class"], "verification_evidence_missing")
            self.assertEqual(event["metadata"]["terminal_summary"]["verification_status"], "blocked")

    def test_hotfix_verification_failure_with_secret_redacts_artifact_validation_at_source(self):
        # agent-harness#266: the hotfix path builds `artifact_validation` from
        # `validation.to_json()` independently of the runner-owned `_run_execute_verification`
        # path, and persists it into BOTH the ledger event (`hotfix_closeout.artifact_validation`)
        # and the printed CLI JSON payload. A secret-shaped `raw_tail` there is the same egress
        # class as `runner_verification` -- must be redacted at the source, not left raw.
        import io
        from unittest.mock import patch

        secret = "AKIAIOSFODNN7EXAMPLEKEY"
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            roadmap.write_text("# Roadmap\n\n### Phase 0 - Hotfix (HL)\n", encoding="utf-8")
            stub = repo / "hotfix.md"
            stub.write_text(
                "objective: bounded incident fix\n"
                f"verification_command: {sys.executable} -c \"print('api_key={secret}'); "
                "import sys; sys.exit(1)\"\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)

            captured = io.StringIO()
            with patch("sys.stdout", captured):
                code = main(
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

            self.assertEqual(code, 1)
            printed = json.loads(captured.getvalue())
            self.assertNotIn(secret, json.dumps(printed))
            printed_diag = printed["artifact_validation"]["diagnostics"][0]
            self.assertTrue(printed_diag["redacted"])
            self.assertNotIn("raw_tail", printed_diag)

            event = read_events(repo)[-1]
            hotfix = event["metadata"]["hotfix_closeout"]
            self.assertNotIn(secret, json.dumps(event))
            event_diag = hotfix["artifact_validation"]["diagnostics"][0]
            self.assertTrue(event_diag["redacted"])
            self.assertNotIn("raw_tail", event_diag)
            # Structured fields survive.
            self.assertIn("exit_code", event_diag)
            self.assertIn("failure_kind", event_diag)

            # verification.log on disk stays FULL.
            run_dirs = sorted((repo / ".phase-loop" / "runs").glob("*-hotfix-hotfix"))
            self.assertEqual(len(run_dirs), 1)
            log_text = (run_dirs[0] / "verification.log").read_text(encoding="utf-8")
            self.assertIn(secret, log_text)

    def test_hotfix_rejects_shell_operators_in_verification_command_without_running(self):
        """Consiliency/agent-harness#344: unquoted shell operators/substitutions must
        fail closed with exit 2 before creating run artifacts, never silently pass
        chained commands as trailing argv tokens."""
        import io
        from unittest.mock import patch

        cases = (
            ("and", f"verification_command: {sys.executable} -c 'pass' && {sys.executable} -c 'raise SystemExit(9)'\n"),
            ("or", f"verification_command: {sys.executable} -c 'pass' || {sys.executable} -c 'pass'\n"),
            ("semi", f"verification_command: {sys.executable} -c 'pass'; {sys.executable} -c 'raise SystemExit(9)'\n"),
            ("pipe", f"verification_command: {sys.executable} -c 'print(1)' | cat\n"),
            ("redir", f"verification_command: {sys.executable} -c 'print(1)' > out.txt\n"),
            ("cmdsub", f"verification_command: {sys.executable} -c \"print($(echo hi))\"\n"),
            ("backtick", f"verification_command: {sys.executable} -c \"print(`echo hi`)\"\n"),
            ("newline", f"verification_command: {sys.executable} -c 'pass' \\n echo sentinel\n"),
            (
                "list_item_and",
                "verification_commands:\n"
                f"  - {sys.executable} -c 'pass' && {sys.executable} -c 'raise SystemExit(9)'\n",
            ),
            (
                "list_item_newline",
                "verification_commands:\n"
                f"  - {sys.executable} -c 'pass' \\n echo sentinel\n",
            ),
        )
        for label, stub_tail in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                roadmap = repo / "specs" / "phase-plans-v1.md"
                roadmap.write_text("# Roadmap\n\n### Phase 0 - Hotfix (HL)\n", encoding="utf-8")
                stub = repo / "hotfix.md"
                stub.write_text(f"objective: reject shell syntax ({label})\n{stub_tail}", encoding="utf-8")
                commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)

                err = io.StringIO()
                with patch("sys.stderr", err):
                    code = main(
                        [
                            "hotfix",
                            "--repo",
                            str(repo),
                            "--roadmap",
                            str(roadmap),
                            "--reason",
                            "bounded fix",
                            "--plan",
                            str(stub),
                            "--json",
                        ]
                    )

                self.assertEqual(code, 2, (label, err.getvalue()))
                self.assertIn("control operator", err.getvalue().lower(), label)
                self.assertIn("verification_commands:", err.getvalue(), label)
                self.assertFalse((repo / ".phase-loop" / "runs").exists(), label)
                self.assertEqual(read_events(repo), [], label)

    def test_hotfix_rejects_empty_list_item_and_indented_continuations(self):
        """Codex R1 P2: an empty `-` list item or indented continuation line must fail
        closed with exit 2 rather than silently dropping trailing commands."""
        import io
        from unittest.mock import patch

        cases = (
            (
                "empty_list_item",
                "verification_commands:\n"
                f"  - {sys.executable} -c 'pass'\n"
                "  - \n"
                f"  - {sys.executable} -c 'pass' && false\n",
            ),
            (
                "list_indented_continuation",
                "verification_commands:\n"
                f"  - {sys.executable} -c 'pass'\n"
                "    && false\n",
            ),
            (
                "scalar_indented_continuation",
                f"verification_command: {sys.executable} -c 'pass'\n"
                "  && false\n",
            ),
            (
                "indented_stub_list_with_shell_operator",
                "  verification_commands:\n"
                f"    - {sys.executable} -c 'pass'\n"
                f"    - {sys.executable} -c 'pass' && false\n",
            ),
            (
                "indented_stub_scalar_continuation",
                f"  verification_command: {sys.executable} -c 'pass'\n"
                "    && false\n",
            ),
            (
                "indented_stub_list_continuation",
                "  verification_commands:\n"
                f"    - {sys.executable} -c 'pass'\n"
                "      && false\n",
            ),
            (
                "nested_bullet_continuation",
                "verification_commands:\n"
                f"  - {sys.executable} -c 'pass'\n"
                f"    - {sys.executable} -c 'pass'\n",
            ),
        )
        for label, stub_tail in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                roadmap = repo / "specs" / "phase-plans-v1.md"
                roadmap.write_text("# Roadmap\n\n### Phase 0 - Hotfix (HL)\n", encoding="utf-8")
                stub = repo / "hotfix.md"
                stub.write_text(f"objective: reject {label}\n{stub_tail}", encoding="utf-8")
                commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)

                err = io.StringIO()
                with patch("sys.stderr", err):
                    code = main(
                        [
                            "hotfix",
                            "--repo",
                            str(repo),
                            "--roadmap",
                            str(roadmap),
                            "--reason",
                            "bounded fix",
                            "--plan",
                            str(stub),
                            "--json",
                        ]
                    )
                self.assertEqual(code, 2, (label, err.getvalue()))
                self.assertFalse((repo / ".phase-loop" / "runs").exists(), label)
                self.assertEqual(read_events(repo), [], label)

    def test_hotfix_verification_commands_list_executes_each_command_separately(self):
        """Consiliency/agent-harness#344: explicit `verification_commands:` executes each
        command as its own argv entry (failing if the second fails), allows quoted
        metacharacters inside arguments, and stops list parsing at subsequent keys."""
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
                "objective: run two verification commands\n"
                "verification_commands:\n"
                f"  - {sys.executable} -c \"print('a && b'); print('first')\"\n"
                f"  - {sys.executable} -c \"print('second')\"\n"
                "notes: trailing key ends the list\n"
                "- not a verification command\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)

            code = main(
                [
                    "hotfix",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--reason",
                    "bounded fix",
                    "--plan",
                    str(stub),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            event = read_events(repo)[-1]
            self.assertEqual(event["metadata"]["hotfix_closeout"]["verification_exit_summary"]["commands"], [0, 0])

            # Negative control: second command fails -> hotfix blocks (never false green).
            stub.write_text(
                "objective: second command fails\n"
                "verification_commands:\n"
                f"  - {sys.executable} -c \"print('first')\"\n"
                f"  - {sys.executable} -c \"raise SystemExit(5)\"\n",
                encoding="utf-8",
            )
            code2 = main(
                [
                    "hotfix",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--reason",
                    "bounded fix",
                    "--plan",
                    str(stub),
                    "--json",
                ]
            )
            self.assertEqual(code2, 1)
            event2 = read_events(repo)[-1]
            self.assertEqual(event2["status"], "blocked")
            self.assertEqual(event2["metadata"]["hotfix_closeout"]["verification_exit_summary"]["commands"], [0, 5])

    def test_hotfix_rejects_unbalanced_quotes_and_inline_verification_commands(self):
        import io
        from unittest.mock import patch

        for stub_body in (
            f"objective: bad quotes\nverification_command: {sys.executable} -c \"unterminated\n",
            f"objective: inline list\nverification_commands: [{sys.executable!r}]\n",
        ):
            with tempfile.TemporaryDirectory() as td:
                repo = make_repo(Path(td))
                roadmap = repo / "specs" / "phase-plans-v1.md"
                roadmap.write_text("# Roadmap\n\n### Phase 0 - Hotfix (HL)\n", encoding="utf-8")
                stub = repo / "hotfix.md"
                stub.write_text(stub_body, encoding="utf-8")
                commit_fixture_paths(repo, "add hotfix inputs", roadmap, stub)

                err = io.StringIO()
                with patch("sys.stderr", err):
                    code = main(
                        [
                            "hotfix",
                            "--repo",
                            str(repo),
                            "--roadmap",
                            str(roadmap),
                            "--reason",
                            "bounded fix",
                            "--plan",
                            str(stub),
                        ]
                    )
                self.assertEqual(code, 2, err.getvalue())
                self.assertFalse((repo / ".phase-loop" / "runs").exists())

    def test_hotfix_executes_uniformly_indented_verification_fields(self):
        """Consiliency/agent-harness#344: uniformly indented stubs still execute
        `verification_command:` and `verification_commands:` (never silently skipped),
        and same-indent sibling keys terminate list parsing."""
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
                "  objective: indented failing scalar\n"
                f"  verification_command: {sys.executable} -c 'raise SystemExit(7)'\n"
                "  notes: sibling key\n",
                encoding="utf-8",
            )
            commit_fixture_paths(repo, "add indented hotfix inputs", roadmap, stub)

            code = main(
                [
                    "hotfix",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--reason",
                    "bounded fix",
                    "--plan",
                    str(stub),
                    "--json",
                ]
            )
            self.assertEqual(code, 1)
            event = read_events(repo)[-1]
            self.assertEqual(event["status"], "blocked")
            self.assertEqual(event["metadata"]["hotfix_closeout"]["verification_exit_summary"]["commands"], [7])

            stub.write_text(
                "  objective: indented valid list\n"
                "  verification_commands:\n"
                f"    - {sys.executable} -c 'print(\"ok\")'\n"
                "  notes: sibling key ends the list\n"
                "  - not a verification command\n",
                encoding="utf-8",
            )
            code2 = main(
                [
                    "hotfix",
                    "--repo",
                    str(repo),
                    "--roadmap",
                    str(roadmap),
                    "--reason",
                    "bounded fix",
                    "--plan",
                    str(stub),
                    "--json",
                ]
            )
            self.assertEqual(code2, 0)
            event2 = read_events(repo)[-1]
            self.assertEqual(event2["metadata"]["hotfix_closeout"]["verification_exit_summary"]["commands"], [0])


if __name__ == "__main__":
    unittest.main()
