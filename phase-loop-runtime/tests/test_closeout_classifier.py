"""GATE (roadmap v40) — sensitivity classifier (IF-0-GATE-1).

`classify_unowned_path` maps a repo-relative path to a SensitivityVerdict per the
PROTO SENSITIVITY_CLASSES taxonomy. Precedence is load-bearing: UNSAFE-specific
patterns (secrets, lockfile, ci) win over broad SAFE rules; tests are UNSAFE;
config_nonsource is a tight allowlist; unmatched is deny-by-default UNSAFE.
"""

import re
import unittest

import phase_loop_runtime.models as m
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from phase_loop_runtime.closeout_classifier import (
    RUNNER_OWNED,
    TOOL_CACHE,
    UNKNOWN_IGNORED,
    SensitivityVerdict,
    audit_ignored_outputs,
    classify_ignored_output,
    classify_unowned_path,
    main,
)


class CloseoutClassifierTest(unittest.TestCase):
    def _cls(self, path):
        return classify_unowned_path(path).sensitivity_class

    def test_safe_classes(self):
        for path in ("README.md", "docs/guide.md", "docs/sub/x.md", "notes.rst"):
            v = classify_unowned_path(path)
            self.assertEqual(v.sensitivity_class, "docs", path)
            self.assertTrue(v.safe, path)
        self.assertEqual(self._cls("plans/phase-plan-v40-GATE.md"), "plans")
        self.assertTrue(classify_unowned_path("plans/p.md").safe)
        self.assertEqual(self._cls(".dev-skills/handoffs/codex-execute-phase/latest.md"), "handoffs")
        self.assertTrue(classify_unowned_path(".dev-skills/handoffs/x/latest.md").safe)

    def test_config_nonsource_is_a_tight_allowlist(self):
        for path in (".gitignore", ".editorconfig", "setup.cfg", "tox.ini"):
            v = classify_unowned_path(path)
            self.assertEqual(v.sensitivity_class, "config_nonsource", path)
            self.assertTrue(v.safe, path)

    def test_source_is_unsafe(self):
        for path in ("ai_stack/router/models.py", "scripts/run.sh", "src/app.ts", "weird.bin", "unknown.xyz", "Makefile"):
            v = classify_unowned_path(path)
            self.assertFalse(v.safe, path)
            self.assertIn(v.sensitivity_class, m.UNSAFE_SENSITIVITY_CLASSES, path)

    def test_txt_is_docs_only_under_docs_dir(self):
        # A bare .txt is NOT auto-docs (source-adjacent text); only docs are SAFE.
        self.assertFalse(classify_unowned_path("src/foreign.txt").safe)
        self.assertEqual(classify_unowned_path("docs/notes.txt").sensitivity_class, "docs")
        self.assertTrue(classify_unowned_path("docs/notes.txt").safe)

    def test_tests_are_unsafe(self):
        for path in ("tests/test_x.py", "tests/queue/test_db_migrations.py", "pkg/__tests__/a.test.ts", "test_top.py"):
            v = classify_unowned_path(path)
            self.assertFalse(v.safe, path)
            self.assertEqual(v.sensitivity_class, "source", path)

    def test_precedence_unsafe_specific_beats_broad_safe(self):
        # CI config files are not docs/config_nonsource — they are ci (UNSAFE).
        self.assertEqual(self._cls(".github/workflows/release.yml"), "ci")
        self.assertFalse(classify_unowned_path(".github/workflows/release.yml").safe)
        # Secrets win regardless of suffix.
        for path in (".env", ".env.production", "deploy/server.pem", "secrets/token.txt"):
            self.assertEqual(self._cls(path), "secrets", path)
            self.assertFalse(classify_unowned_path(path).safe, path)
        # Lockfiles.
        for path in ("package-lock.json", "uv.lock", "pnpm-lock.yaml", "Cargo.lock", "poetry.lock"):
            self.assertEqual(self._cls(path), "lockfile", path)
            self.assertFalse(classify_unowned_path(path).safe, path)
        # A .toml/.yaml/.json is NOT auto-SAFE config — it is source (UNSAFE).
        for path in ("pyproject.toml", "config/nodes.toml", "settings.yaml", "data.json"):
            self.assertFalse(classify_unowned_path(path).safe, path)

    def test_deny_by_default_unmatched_is_unsafe(self):
        for path in ("", "no_extension", "a/b/c.weirdext", "binaryblob"):
            self.assertFalse(classify_unowned_path(path).safe, path)

    def test_verdict_safe_matches_taxonomy(self):
        for path in ("docs/a.md", "plans/p.md", ".gitignore", "src/a.py", "tests/t.py", ".env", "uv.lock", ".github/x.yml", "weird.bin"):
            v = classify_unowned_path(path)
            self.assertIn(v.sensitivity_class, m.SENSITIVITY_CLASSES, path)
            self.assertEqual(v.safe, v.sensitivity_class in m.SAFE_SENSITIVITY_CLASSES, path)

    def test_verdict_is_frozen_dataclass(self):
        v = SensitivityVerdict(sensitivity_class="docs", safe=True)
        with self.assertRaises(Exception):
            v.safe = False  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()


class TestIgnoredOutputProvenance(unittest.TestCase):
    """ah#670: an executor blocked closeout on the runner's OWN footprint.

    Its 13-file tracked diff was owned and verified; `.phase-loop/**`,
    `.ruff_cache/`, `.pytest_cache/` and `.venv/` were all produced by the
    governed command itself. Blocking there is a loop -- the repair turn re-runs
    the command and recreates them.
    """

    def test_the_exact_paths_from_the_reported_run_do_not_block(self):
        """Every path is taken verbatim from the terminal-summary of the run in
        the issue, so this pins the reported case rather than a paraphrase.

        Mutation that must kill this: drop `.venv`/`__pycache__` from the
        toolchain set, or stop consulting EXCLUDE_ENTRIES.
        """
        reported = [
            ".phase-loop/active-loop.json",
            ".phase-loop/events.jsonl",
            ".phase-loop/metrics.jsonl",
            ".phase-loop/runs/",
            ".phase-loop/state.json",
            ".phase-loop/tui-handoff.md",
            ".ruff_cache/",
            "phase-loop-runtime/.pytest_cache/",
            "phase-loop-runtime/.venv/",
            "phase-loop-runtime/src/phase_loop_runtime.egg-info/",
            "phase-loop-runtime/src/phase_loop_runtime/__pycache__/",
        ]
        for path in reported:
            verdict = classify_ignored_output(path)
            self.assertFalse(verdict.blocks, f"{path} must not block: {verdict}")
            self.assertIn(verdict.provenance, (RUNNER_OWNED, TOOL_CACHE))

    def test_runner_state_is_typed_from_the_runtime_s_own_exclusions(self):
        self.assertEqual(classify_ignored_output(".phase-loop/state.json").provenance,
                         RUNNER_OWNED)
        # The legacy location is in EXCLUDE_ENTRIES too, so reusing that constant
        # covers it without a second list here.
        self.assertEqual(classify_ignored_output(".codex/phase-loop/state.json").provenance,
                         RUNNER_OWNED)

    def test_an_unrecognised_ignored_output_STILL_blocks(self):
        """The point is to stop blocking on the runner's footprint, not to stop
        blocking. Deny-by-default must survive.

        Mutation that must kill this: return a non-blocking verdict as the
        fallback instead of UNKNOWN_IGNORED.
        """
        for path in ("scratch/dump.csv", "secrets.env.bak", "output/report.pdf"):
            verdict = classify_ignored_output(path)
            self.assertEqual(verdict.provenance, UNKNOWN_IGNORED)
            self.assertTrue(verdict.blocks, f"{path} must still block")

    def test_a_cache_NAME_matches_at_any_depth(self):
        """The reported run had caches at the root AND nested two levels down,
        so a root-anchored rule would have missed half of them.
        """
        self.assertEqual(
            classify_ignored_output("a/b/c/__pycache__/x.pyc").provenance, TOOL_CACHE)

    def test_a_path_merely_CONTAINING_a_cache_name_is_not_laundered(self):
        """`my__pycache__notes.txt` is not a cache. Substring matching would
        launder an arbitrary ignored file into the non-blocking bucket.

        Mutation that must kill this: match on substring rather than on a path
        COMPONENT.
        """
        self.assertEqual(
            classify_ignored_output("notes/my__pycache__notes.txt").provenance,
            UNKNOWN_IGNORED)


class TestTheAuditIsReachableWhereItIsPrescribed(unittest.TestCase):
    """Codex seat: the module form does not run on the primary install path.

    `uv tool install` isolates the package, so `python -m phase_loop_runtime...`
    fails to import — and the closeout contract reads that exit 1 as "unknown
    ignored outputs". An audit instruction with only a module form would
    therefore recreate the false blocker on the SUPPORTED install.
    """

    def test_the_console_entrypoint_target_exists_and_takes_no_arguments(self):
        """A `[project.scripts]` target is called with NO arguments. Pointing it
        at `main(argv)` would TypeError on first real use, in the isolated
        install where nobody is watching.

        Mutation that must kill this: point the entrypoint at `main`.
        """
        import inspect

        import phase_loop_runtime.closeout_classifier as cc

        # src/phase_loop_runtime/x.py -> parents[2] is the package root that
        # holds pyproject.toml. Skip under an installed (site-packages) layout,
        # where no source tree exists to assert against.
        package_root = Path(cc.__file__).parents[2]
        pyproject_path = package_root / "pyproject.toml"
        if not pyproject_path.exists():
            self.skipTest("installed layout: no source pyproject.toml to check")
        pyproject = pyproject_path.read_text()
        self.assertIn(
            'phase-loop-closeout-audit = "phase_loop_runtime.closeout_classifier:console_main"',
            pyproject,
            "the audit must be reachable as a console command, not only as a module",
        )
        target = getattr(cc, "console_main", None)
        self.assertIsNotNone(target, "declared entrypoint target must exist")
        self.assertEqual(len(inspect.signature(target).parameters), 0)

    def test_every_prose_surface_prescribes_the_console_command(self):
        """The instruction and the reachable command must agree. They did not:
        the prose named a module form that cannot run where the tool is
        installed.
        """
        import phase_loop_runtime.closeout_classifier as cc

        root = Path(cc.__file__).parents[3]
        surfaces = sorted(root.glob("skills-src/*/*-execute-phase/SKILL.md"))
        surfaces = [p for p in surfaces if "phase-loop-closeout-audit" in p.read_text()]
        if not surfaces:
            self.skipTest("installed layout: no skills-src tree to check")
        for path in surfaces:
            body = path.read_text()
            self.assertIn("phase-loop-closeout-audit --repo .", body, path.name)
            self.assertNotIn("python -m phase_loop_runtime.closeout_classifier", body, path.name)
            self.assertNotIn("python3 -m phase_loop_runtime.closeout_classifier", body, path.name)


class TestOneStatementOfEachFact(unittest.TestCase):
    """Two drift classes that each shipped a real defect on this PR.

    Adding one console entrypoint desynchronised THREE independent statements of
    the same fact (pyproject, the wheel validator, the binding validator), and
    the break was invisible because the wheel fixtures are synthetic while only
    a real release build validates. Separately, a prose rider landed on some of
    the surfaces that prescribe the audit but not all -- three times, because I
    kept counting files instead of occurrences.

    These assert the agreements rather than relying on a fourth manual sweep.
    """

    def _repo_root(self):
        import phase_loop_runtime.closeout_classifier as cc

        return Path(cc.__file__).parents[3]

    def test_release_console_allowlist_matches_pyproject(self):
        """The governed-release allowlist and `[project.scripts]` must agree.

        Mutation that must kill this: add an entrypoint to pyproject without
        updating the allowlist (which is exactly what broke the release path).
        """
        import re

        import phase_loop_runtime.agy_canary_evidence as ev

        pyproject = self._repo_root() / "phase-loop-runtime" / "pyproject.toml"
        if not pyproject.exists():
            self.skipTest("installed layout: no source pyproject.toml")
        body = pyproject.read_text()
        section = body.split("[project.scripts]", 1)[1].split("\n[", 1)[0]
        declared = {
            m.group(1): m.group(2)
            for m in re.finditer(r'^([\w.-]+)\s*=\s*"([^"]+)"', section, re.M)
        }
        allowlisted = {row["name"]: row["target"] for row in ev._CANONICAL_CONSOLE_SCRIPTS}
        self.assertEqual(
            declared, allowlisted,
            "pyproject [project.scripts] and the release console allowlist disagree",
        )

    def test_every_surface_prescribing_the_audit_covers_the_cannot_run_case(self):
        """Counted by OCCURRENCE, not by file, and whitespace-normalized.

        Both mistakes were live: the codex/gemini skills prescribe the audit
        TWICE (Core Rules and the closeout paragraph) while the rider reached
        only the first, and the claude rider wraps across lines so a naive
        line-wise grep reports a phantom gap.

        Mutation that must kill this: drop the rider from any one site.
        """
        import re

        root = self._repo_root()
        surfaces = [
            root / "skills-src",
            root / "phase-loop-skills",
            root / "phase-loop-runtime/src/phase_loop_runtime/skills_bundle",
        ]
        checked = 0
        for surface in surfaces:
            if not surface.exists():
                continue
            checked += 1
            prescribe = cover = 0
            for path in surface.rglob("*.md"):
                body = re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))
                prescribe += body.count("phase-loop-closeout-audit --repo .")
                cover += body.count("failure to run the closeout audit")
            self.assertEqual(
                prescribe, cover,
                f"{surface.name}: {prescribe} site(s) prescribe the audit but "
                f"{cover} cover the cannot-run case",
            )
        if not checked:
            self.skipTest("installed layout: no skill sources to check")


class TestProvenanceCannotBeSpoofed(unittest.TestCase):
    """Codex seat: provenance was inferred from path components alone.

    Two ways an arbitrary ignored payload could borrow a trusted name and skip
    the block. Neither was covered by the original tests, and both were live.
    """

    def test_a_FILE_named_like_a_cache_is_not_a_cache(self):
        """`.venv` as an ordinary file (or symlink) is not the environment
        directory. Git renders a collapsed directory WITH a trailing slash and a
        file without one, so the shape distinguishes them.

        Mutation that must kill this: accept a match on the final component
        without requiring directory form.
        """
        for path in (".venv", "node_modules", "private.egg-info", ".phase-loop"):
            verdict = classify_ignored_output(path)
            self.assertEqual(verdict.provenance, UNKNOWN_IGNORED,
                             f"{path} is a file, not a trusted directory")
            self.assertTrue(verdict.blocks)

    def test_leading_whitespace_cannot_borrow_runner_provenance(self):
        """" .phase-loop/" is a DIFFERENT directory from ".phase-loop/", and a
        `.strip()` handed it the runner's trust.

        Mutation that must kill this: strip the path before matching.
        """
        for path in (" .phase-loop/secrets.env", "  .venv/lib/x"):
            self.assertEqual(classify_ignored_output(path).provenance,
                             UNKNOWN_IGNORED, path)

    def test_a_traversal_component_is_never_trusted(self):
        """Parity with the absolute-path rule: neither shape comes from the
        porcelain this grades (Fable seat).
        """
        self.assertEqual(classify_ignored_output("../x/.venv/").provenance,
                         UNKNOWN_IGNORED)

    def test_an_absolute_path_is_never_trusted(self):
        self.assertEqual(classify_ignored_output("/abs/.venv/lib").provenance,
                         UNKNOWN_IGNORED)

    def test_the_legitimate_forms_still_pass(self):
        """The hardening must not re-break the case the whole PR exists to fix."""
        for path in (".phase-loop/", ".phase-loop/state.json", ".ruff_cache/",
                     "phase-loop-runtime/.venv/", "a/b/__pycache__/x.pyc",
                     "src/pkg.egg-info/", ".codex/phase-loop/x"):
            self.assertFalse(classify_ignored_output(path).blocks, path)


class TestIgnoredOutputAudit(unittest.TestCase):
    def _repo(self, tmp):
        run = lambda *a: subprocess.run(["git", "-C", tmp, *a], check=True,
                                        capture_output=True)
        run("init", "-q", "-b", "main")
        run("config", "user.email", "t@t")
        run("config", "user.name", "t")
        repo = Path(tmp)
        (repo / ".gitignore").write_text(
            ".phase-loop/\n.ruff_cache/\n__pycache__/\n.venv/\nscratch/\n")
        (repo / "src").mkdir()
        (repo / "src" / "owned.py").write_text("x = 1\n")
        run("add", "-A")
        run("commit", "-qm", "seed")
        return repo

    def test_the_reported_scenario_end_to_end_does_not_block(self):
        """Acceptance regression from the issue: an owned tracked diff PLUS
        `.phase-loop/**` plus pytest/Ruff caches must not block.
        """
        with TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / "src" / "owned.py").write_text("x = 2\n")     # owned tracked diff
            (repo / ".phase-loop" / "runs").mkdir(parents=True)
            (repo / ".phase-loop" / "state.json").write_text("{}")
            (repo / ".ruff_cache").mkdir()
            (repo / ".ruff_cache" / "c").write_text("x")
            (repo / "src" / "__pycache__").mkdir()
            (repo / "src" / "__pycache__" / "owned.pyc").write_text("x")
            result = audit_ignored_outputs(repo)
            self.assertFalse(result["blocks"], result)
            self.assertEqual(result[UNKNOWN_IGNORED], [])
            self.assertTrue(result[RUNNER_OWNED] or result[TOOL_CACHE])

    def test_a_directory_that_MIMICS_runner_state_blocks_end_to_end(self):
        """Built for real so git's own quoting is in the loop: a directory named
        " .phase-loop" (leading space) must not inherit runner provenance.

        Mutation that must kill this: strip whitespace in the classifier.
        """
        with TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / ".gitignore").write_text(
                ".phase-loop/\n.ruff_cache/\n__pycache__/\n.venv/\nscratch/\n"
                " .phase-loop/\n")
            spoof = repo / " .phase-loop"
            spoof.mkdir()
            (spoof / "payload.env").write_text("SECRET=1")
            result = audit_ignored_outputs(repo)
            self.assertTrue(result["blocks"],
                            f"spoofed runner dir must block: {result}")
            self.assertTrue(result[UNKNOWN_IGNORED])

    def test_the_required_skill_handoff_root_does_not_block(self):
        """agent-harness#1084: the handoff the skills must write, at the exact root the
        resolver returns, passes the audit end to end; the ignore entry is the one the
        skills direct.
        """
        from phase_loop_runtime.skill_paths import resolve_handoff_root

        with TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / ".gitignore").write_text(
                ".phase-loop/\n.ruff_cache/\n__pycache__/\n.venv/\nscratch/\n.dev-skills/handoffs/\n")
            root = resolve_handoff_root(repo)
            self.assertEqual(root, repo.resolve() / ".dev-skills" / "handoffs")
            (root / "codex-execute-phase").mkdir(parents=True)
            # agent-harness#1139: trusted by the handoff contract the file carries, not
            # by its directory, so the fixture writes what the skills actually write.
            head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=True).stdout.strip()
            (root / "codex-execute-phase" / "latest.md").write_text(
                "---\nfrom: codex-execute-phase\ntimestamp: 2026-09-30T00:00:00Z\n"
                f"repo: r\nrepo_root: {repo}\nbranch: main\nbranch_slug: main\n"
                f"commit: {head}\nrun_id: 1\nartifact: plans/p.md\n---\n")
            result = audit_ignored_outputs(repo)
            self.assertFalse(result["blocks"], result)
            self.assertEqual(result[UNKNOWN_IGNORED], [])

    def test_a_handoff_path_string_alone_is_never_trusted(self):
        """agent-harness#1139 supersedes the agent-harness#1084 by-name rule: a path
        string cannot show who wrote the file, so the path-only classifier trusts no
        handoff path, and the audit grades the file's own handoff contract instead
        (test_closeout_generated_outputs.py).
        """
        for path in (
            ".dev-skills/handoffs/",
            ".dev-skills/handoffs/claude-plan-phase/latest.md",
            ".dev-skills/handoffs",           # a FILE of that name
            ".dev-skills/",                   # the parent, not the handoff root
            ".dev-skills/other/x.md",
            "nested/.dev-skills/handoffs/x",  # the name elsewhere in the tree
            " .dev-skills/handoffs/x",        # leading whitespace
            ".dev-skills/handoffs2/x",
        ):
            self.assertEqual(classify_ignored_output(path).provenance, UNKNOWN_IGNORED, path)

    def test_an_unknown_ignored_output_makes_the_audit_block(self):
        with TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / "scratch").mkdir()
            (repo / "scratch" / "dump.csv").write_text("x")
            result = audit_ignored_outputs(repo)
            self.assertTrue(result["blocks"])
            self.assertTrue(result[UNKNOWN_IGNORED])
            # Assert the REASON too, not just the flag: the reason line is what
            # an LLM executor reads, and a seam that reports "produced by the
            # runner" beside a blocking exit code is a contradiction the exit
            # code alone cannot catch.
            self.assertIn("no recognised producer", result["reason"])

    def test_a_failed_git_probe_blocks_rather_than_reading_as_clean(self):
        """"Could not read the tree" must never present as "nothing to see".

        Mutation that must kill this: return empty buckets with blocks=False on
        a non-zero git exit.
        """
        with TemporaryDirectory() as tmp:
            result = audit_ignored_outputs(Path(tmp) / "not-a-repo")
            self.assertTrue(result["probe_failed"])
            self.assertTrue(result["blocks"])

    def test_a_missing_git_binary_is_a_typed_probe_failure_not_a_traceback(self):
        """"Could not run git" and "unknown outputs present" are different facts
        and the caller must be able to tell them apart (Fable seat).

        Mutation that must kill this: drop the OSError handler, which raises
        FileNotFoundError out of the audit instead of returning a verdict.
        """
        import phase_loop_runtime.closeout_classifier as cc

        def boom(*a, **k):
            raise FileNotFoundError("no git here")

        original = cc.subprocess.run
        cc.subprocess.run = boom
        try:
            with TemporaryDirectory() as tmp:
                result = cc.audit_ignored_outputs(Path(tmp))
                self.assertTrue(result["probe_failed"])
                self.assertTrue(result["blocks"])
                self.assertIn("git unavailable", result["reason"])
                self.assertEqual(main(["--repo", tmp]), 2)
        finally:
            cc.subprocess.run = original

    def test_the_cli_exit_codes_carry_the_verdict(self):
        with TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / ".ruff_cache").mkdir()
            (repo / ".ruff_cache" / "c").write_text("x")
            self.assertEqual(main(["--repo", str(repo)]), 0)
            (repo / "scratch").mkdir()
            (repo / "scratch" / "dump.csv").write_text("x")
            self.assertEqual(main(["--repo", str(repo)]), 1)
            self.assertEqual(main(["--repo", str(Path(tmp) / "nope")]), 2)

    def test_every_exit_prints_its_required_closeout_action_last(self):
        """agent-harness#1303: the exit-code meaning lived only in a 2.3KB skill
        sentence the executor had to parse to pick its terminal status. The tool
        now states the action itself, condition first, on its last line.

        Mutation that must kill this: drop the action line from any exit path,
        or let exit 1/2 omit the terminal status they force.
        """
        import contextlib
        import io

        def last_line(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = main(argv)
            lines = buf.getvalue().strip().splitlines()
            # Exactly one action line per exit, and it is the last line.
            self.assertEqual(sum(l.startswith("action: ") for l in lines), 1, lines)
            return code, lines[-1]

        with TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / ".ruff_cache").mkdir()
            (repo / ".ruff_cache" / "c").write_text("x")
            code, line = last_line(["--repo", str(repo)])
            self.assertEqual(code, 0)
            self.assertTrue(line.startswith("action: exit 0 "), line)
            self.assertIn("do not block", line)
            # Exit 0 clears ignored paths only; it must not read as "complete".
            self.assertIn("classification still decides", line)
            self.assertNotIn("dirty_worktree_conflict", line)

            (repo / "scratch").mkdir()
            (repo / "scratch" / "dump.csv").write_text("x")
            code, line = last_line(["--repo", str(repo)])
            self.assertEqual(code, 1)
            self.assertTrue(line.startswith("action: exit 1 "), line)
            self.assertIn("terminal_status=blocked and blocker_class=dirty_worktree_conflict", line)

            code, line = last_line(["--repo", str(Path(tmp) / "nope")])
            self.assertEqual(code, 2)
            self.assertTrue(line.startswith("action: exit 2 "), line)
            self.assertIn("terminal_status=blocked and blocker_class=dirty_worktree_conflict", line)
            self.assertIn("never evidence of a clean tree", line)

            # The other exit-2 path: --record-outputs refusing a declaration.
            import phase_loop_runtime.closeout_classifier as cc

            def refuse(*a, **k):
                raise cc.generated_outputs.DeclarationError("invalid declaration")

            original = cc.generated_outputs.run_declared_producers
            cc.generated_outputs.run_declared_producers = refuse
            try:
                code, line = last_line(["--repo", str(repo), "--record-outputs"])
            finally:
                cc.generated_outputs.run_declared_producers = original
            self.assertEqual(code, 2)
            self.assertTrue(line.startswith("action: exit 2 "), line)
            self.assertIn("terminal_status=blocked and blocker_class=dirty_worktree_conflict", line)

    def test_every_closeout_action_names_valid_closeout_fields(self):
        """agent-harness#1328: an action line that names a closeout field must name
        a value the closeout validators accept, or an executor that follows it writes
        a closeout that is rejected. The oracle is models.py, never the classifier.
        """
        import phase_loop_runtime.closeout_classifier as cc

        actions = [
            *cc.CLOSEOUT_ACTIONS.values(),
            getattr(cc, "PHASE_IDENTITY_ACTION", ""),
            getattr(cc, "CRASH_ACTION", ""),
        ]
        statuses = set(m.CLOSEOUT_SCHEMA["properties"]["terminal_status"]["enum"])
        named_status = named_class = 0
        for line in actions:
            for value in re.findall(r"terminal_status=([a-z_]+)", line):
                named_status += 1
                self.assertIn(value, statuses, line)
                self.assertIn(value, m.PIPELINE_CLOSEOUT_OUTCOMES, line)
            for value in re.findall(r"blocker_class=([a-z_]+)", line):
                named_class += 1
                self.assertIn(value, m.BLOCKER_CLASSES, line)
        self.assertGreaterEqual(named_status, 4)
        self.assertGreaterEqual(named_class, 4)

    def test_an_exception_exit_still_prints_one_blocking_action(self):
        """agent-harness#1328: an exit the audit raises from (here a recording
        failure, and a trailing --repo with no value) still ends with exactly one
        blocking action line, through both the module and the console entrypoint.
        The exception still propagates, so the process exits 1 with its traceback.
        """
        import contextlib
        import io
        import sys
        import phase_loop_runtime.closeout_classifier as cc

        def run(entry, argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(Exception):
                    if entry == "console":
                        saved = sys.argv
                        sys.argv = ["phase-loop-closeout-audit", *argv]
                        try:
                            cc.console_main()
                        finally:
                            sys.argv = saved
                    else:
                        cc.main(argv)
            return buf.getvalue().strip().splitlines()

        with TemporaryDirectory() as tmp:
            import json
            from phase_loop_test_utils import commit_fixture_paths, make_repo

            repo = make_repo(Path(tmp))
            declaration = repo / cc.generated_outputs.DECLARATION_PATH
            declaration.write_text(json.dumps({
                "schema": cc.generated_outputs.DECLARATION_SCHEMA,
                "producers": [{"name": "build", "command": [sys.executable, "-c", "pass"],
                               "outputs": ["dist/**"]}],
            }))
            commit_fixture_paths(repo, "declare producer", declaration)
            # Recording fails on a filesystem error, not a typed refusal.
            (repo / ".phase-loop").write_text("regular file, not a directory\n")
            cases = [
                ["--repo", str(repo), "--record-outputs", "--phase", "TEST"],
                ["--repo"],
            ]
            for entry in ("module", "console"):
                for argv in cases:
                    lines = run(entry, argv)
                    self.assertEqual(sum(l.startswith("action: ") for l in lines), 1, (entry, argv, lines))
                    self.assertTrue(lines[-1].startswith("action: "), (entry, argv, lines))
                    self.assertIn("terminal_status=blocked and blocker_class=dirty_worktree_conflict", lines[-1])

    def test_help_flag_prints_usage_and_exits_zero_without_running_audit(self):
        """agent-harness#1613: --help / -h prints usage and exits 0 without touching
        the working directory or running declared producers, through both main and
        console_main."""
        import contextlib
        import io
        import sys
        import phase_loop_runtime.closeout_classifier as cc

        def forbidden(*_a, **_k):
            raise AssertionError("audit or producer recording must not run for --help")

        orig_audit = cc.audit_ignored_outputs
        orig_record = cc.generated_outputs.run_declared_producers
        cc.audit_ignored_outputs = forbidden
        cc.generated_outputs.run_declared_producers = forbidden
        try:
            for entry in ("module", "console"):
                for argv in (
                    ["--help"],
                    ["-h"],
                    ["--repo", "/nonexistent", "--record-outputs", "--help"],
                ):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        if entry == "console":
                            saved = sys.argv
                            sys.argv = ["phase-loop-closeout-audit", *argv]
                            try:
                                code = cc.console_main()
                            finally:
                                sys.argv = saved
                        else:
                            code = cc.main(argv)
                    out = buf.getvalue()
                    self.assertEqual(code, 0, (entry, argv, out))
                    self.assertIn("usage: phase-loop-closeout-audit", out)
                    self.assertIn("--repo", out)
                    self.assertIn("--record-outputs", out)
                    self.assertIn("--phase", out)
                    self.assertNotIn("action: exit", out)
        finally:
            cc.audit_ignored_outputs = orig_audit
            cc.generated_outputs.run_declared_producers = orig_record

    def test_help_flag_as_option_value_does_not_trigger_help(self):
        """Passing -h or --help as the value of --phase or --repo is treated as that
        option's value, not a help request."""
        import phase_loop_runtime.closeout_classifier as cc

        self.assertFalse(cc._wants_help(["--phase", "-h"]))
        self.assertFalse(cc._wants_help(["--repo", "--help"]))
        self.assertFalse(cc._wants_help(["--", "--help"]))
        self.assertTrue(cc._wants_help(["--phase", "CORE", "--help"]))

    def test_help_does_not_mask_dangling_option_value(self):
        """agent-harness#1613: malformed invocations with a dangling --repo or --phase
        must still raise and emit CRASH_ACTION even when -h/--help is also present."""
        import contextlib
        import io
        import sys
        import phase_loop_runtime.closeout_classifier as cc

        for entry in ("module", "console"):
            for argv in (
                ["--record-outputs", "--help", "--repo"],
                ["--repo", ".", "-h", "--phase"],
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    with self.assertRaises(Exception):
                        if entry == "console":
                            saved = sys.argv
                            sys.argv = ["phase-loop-closeout-audit", *argv]
                            try:
                                cc.console_main()
                            finally:
                                sys.argv = saved
                        else:
                            cc.main(argv)
                lines = buf.getvalue().strip().splitlines()
                self.assertEqual(sum(l.startswith("action: ") for l in lines), 1, (entry, argv, lines))
                self.assertTrue(lines[-1].startswith("action: "), (entry, argv, lines))
                self.assertIn("terminal_status=blocked and blocker_class=dirty_worktree_conflict", lines[-1])

    def test_phase_identity_error_directs_rerun_instead_of_probe_failed(self):
        """Consiliency/agent-harness#1369: `--record-outputs` with a missing or
        unsubstituted `--phase` prints PHASE_IDENTITY_ACTION (directing a single
        re-run with `--phase <your alias>`) rather than the generic probe-failed
        exit-2 action, leaves existing outputs untouched, and recovers on re-run
        with a valid alias; DeclarationError still emits CLOSEOUT_ACTIONS[2]."""
        import contextlib
        import io
        import json
        import sys
        import phase_loop_runtime.closeout_classifier as cc
        from phase_loop_test_utils import commit_fixture_paths, make_repo

        def run(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cc.main(argv)
            lines = buf.getvalue().strip().splitlines()
            self.assertEqual(sum(l.startswith("action: ") for l in lines), 1, (argv, lines))
            return code, lines

        with TemporaryDirectory() as tmp:
            repo = make_repo(Path(tmp))
            (repo / ".gitignore").write_text("dist/\n", encoding="utf-8")
            (repo / "dist").mkdir()
            sentinel = repo / "dist" / "out.txt"
            sentinel.write_text("preexisting\n", encoding="utf-8")
            declaration = repo / cc.generated_outputs.DECLARATION_PATH
            declaration.write_text(json.dumps({
                "schema": cc.generated_outputs.DECLARATION_SCHEMA,
                "producers": [{
                    "name": "build",
                    "command": [
                        sys.executable, "-c",
                        "from pathlib import Path; Path('dist').mkdir(exist_ok=True); Path('dist/out.txt').write_text('built\\n')",
                    ],
                    "outputs": ["dist/**"],
                }],
            }), encoding="utf-8")
            commit_fixture_paths(repo, "declare producer", repo / ".gitignore", declaration)

            for argv in (
                ["--repo", str(repo), "--record-outputs"],
                ["--repo", str(repo), "--record-outputs", "--phase", "<ALIAS>"],
            ):
                code, lines = run(argv)
                self.assertEqual(code, 2, (argv, lines))
                self.assertTrue(any("CANNOT RECORD" in l for l in lines), (argv, lines))
                self.assertEqual(lines[-1], cc.PHASE_IDENTITY_ACTION, (argv, lines))
                self.assertIn(
                    're-run with --phase "<your alias>"; if it still exits 2, stop with '
                    'terminal_status=blocked and blocker_class=dirty_worktree_conflict',
                    lines[-1],
                )
                self.assertNotIn("probe failed", lines[-1])
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "preexisting\n")

            # Re-running with a valid phase alias records and exits 0.
            code, lines = run(["--repo", str(repo), "--record-outputs", "--phase", "STATE"])
            self.assertEqual(code, 0, lines)
            self.assertEqual(lines[-1], cc.CLOSEOUT_ACTIONS[0], lines)

            # DeclarationError must NOT use PHASE_IDENTITY_ACTION.
            declaration.write_text("{not valid json", encoding="utf-8")
            commit_fixture_paths(repo, "corrupt declaration", declaration)
            code, lines = run(["--repo", str(repo), "--record-outputs", "--phase", "STATE"])
            self.assertEqual(code, 2, lines)
            self.assertEqual(lines[-1], cc.CLOSEOUT_ACTIONS[2], lines)
            self.assertNotEqual(lines[-1], cc.PHASE_IDENTITY_ACTION, lines)

    def test_runner_prompt_closeout_audit_instruction_is_non_contradictory(self):
        """Consiliency/agent-harness#1367: prompts.closeout_audit_instruction is one
        condition-first statement covering exit 0, exit 1, exit 2, and failing to run,
        and directs the executor to follow the `action:` line."""
        from phase_loop_runtime.prompts import closeout_audit_instruction

        for phase in ("STATE", None):
            text = closeout_audit_instruction(phase)
            self.assertNotIn("block only when it exits 1", text)
            self.assertIn("`action: ...`", text)
            self.assertIn("`action:` line", text)
            self.assertIn("exit 0", text)
            self.assertIn("exit 1", text)
            self.assertIn("exit 2", text)
            self.assertNotIn("when directed", text)
            self.assertIn("follows that re-run's result", text)
            self.assertIn("failure to run the closeout audit", text)
            self.assertIn("never evidence of a clean tree", text)

    def test_execute_phase_skills_closeout_followups_1368_1369(self):
        """Consiliency/agent-harness#1368 and #1369: every execute-phase skill that
        prescribes the closeout audit carries the precedence exit-2/cannot-run reserve,
        the generalized fallback trigger, consistent 'closeout audit' terminology,
        explicit 'dirty-path classification' definition, and PhaseIdentityError re-run text."""
        import re
        import phase_loop_runtime.closeout_classifier as cc

        root = Path(cc.__file__).parents[3]
        skills_src = root / "skills-src"
        if not skills_src.exists():
            self.skipTest("installed layout: no skills-src tree to check")
        surfaces = sorted(skills_src.glob("*/*-execute-phase/SKILL.md"))
        surfaces = [p for p in surfaces if "phase-loop-closeout-audit" in p.read_text(encoding="utf-8")]
        self.assertEqual(len(surfaces), 3, surfaces)
        for path in surfaces:
            body = re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))
            self.assertIn("dirty-path classification", body, path.name)
            self.assertIn("phase-owned, planning/control, pre-existing unrelated, or unowned", body, path.name)
            self.assertNotIn("A runtime that predates that line", body, path.name)
            self.assertIn(
                "If there is no `action:` line, or the line disagrees with the exit code, the exit code governs:",
                body,
                path.name,
            )
            self.assertIn("failure to run the closeout audit", body, path.name)
            self.assertNotIn("failure to run the audit", body, path.name)
            self.assertIn("a closeout audit that exited 2", body, path.name)
            self.assertIn("the closeout audit exited 0 (including after a single `--phase` re-run)", body, path.name)
            self.assertIn('re-run once with `--phase "<your alias>"` and follow that re-run\'s result', body, path.name)
