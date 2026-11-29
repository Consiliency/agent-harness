"""agent-harness#211 Increment 2 — validate_plan_doc.py (P) goal-ID coverage check.

When the anchored roadmap phase declares `EC-<ALIAS>-<N>` exit-criterion IDs, every
declared ID should be referenced by >=1 acceptance item and every reference should resolve
(no dangling); a plan referencing IDs against a no-ID phase is dangling; a legacy phase
with no IDs and a plan with no refs gets no finding.

check (P) uses ONLY the AUTHORITATIVE runtime parse (`phase_loop_runtime.goal_coverage` +
`roadmap_lint`) — the exact functions the goal-coverage gate calls — so the validator and
the gate can never disagree; it does NOT re-implement the parser (a divergent local parse
is worse than none for a WARN-lint). When the runtime is not importable the check is inert
but VISIBLE (an INFO line). This suite writes real files so the authoritative path runs.

Loads the GENERATED bundle validator (`phase-loop-skills/plan-phase/scripts/`), the copy
the runtime installs. Unmarked module → runs in CI.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "phase-loop-skills" / "plan-phase" / "scripts" / "validate_plan_doc.py"
if not SCRIPT.is_file():
    SCRIPT = ROOT / "skills-src" / "claude" / "claude-plan-phase" / "scripts" / "validate_plan_doc.py"


def _load():
    spec = importlib.util.spec_from_file_location("validate_plan_doc_gc_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _roadmap(exit_items: str, heading: str = "### Phase 1 — Foo (P1)") -> str:
    return (
        "# Proj — Phase Plan v1\n\n## Phases\n\n"
        f"{heading}\n\n"
        "**Objective**\nDo the foo.\n\n"
        "**Exit criteria**\n"
        f"{exit_items}\n\n"
        "**Produces**\n- IF-0-P1-1\n\n"
        "## Verification\n- [ ] EC-P1-9 — a stray checkbox in a later section\n"
    )


_EC_EXIT = "- [ ] EC-P1-1 — `pytest a` passes\n- [ ] EC-P1-2 — `pytest b` passes"
_LEGACY_EXIT = "- [ ] `pytest a` passes"


def _plan(acceptance: str) -> str:
    return (
        "---\n"
        "phase_loop_plan_version: 1\n"
        "phase: P1\n"
        "roadmap: specs/phase-plans-v1.md\n"
        "roadmap_sha256: deadbeef\n"
        "---\n\n"
        "## Acceptance Criteria\n"
        f"{acceptance}\n"
    )


class GoalCoverageCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def _run(self, roadmap_text: str, acceptance: str):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "specs").mkdir()
            (repo / "plans").mkdir()
            (repo / "specs" / "phase-plans-v1.md").write_text(roadmap_text, encoding="utf-8")
            src = _plan(acceptance)
            plan_path = repo / "plans" / "phase-plan-v1-p1.md"
            plan_path.write_text(src, encoding="utf-8")
            return self.mod._check_p_goal_id_coverage(src, plan_path, repo)

    def test_all_declared_ids_referenced_is_clean(self):
        findings = self._run(_roadmap(_EC_EXIT), "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`\n- [ ] EC-P1-2 — proven by `b`, falsified by `fails if b fails`")
        self.assertEqual(findings, [])

    def test_one_item_may_reference_several_ids(self):
        # 1:many — a single proving command discharges two goals (runtime supports this).
        findings = self._run(_roadmap(_EC_EXIT), "- [ ] EC-P1-1, EC-P1-2 — proven by `pytest ab`, falsified by `fails if ab fails`")
        self.assertEqual(findings, [])

    def test_unreferenced_declared_id_warns(self):
        findings = self._run(_roadmap(_EC_EXIT), "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")  # EC-P1-2 dropped
        self.assertEqual(len(findings), 1)
        self.assertIn("(P) WARN", findings[0])
        self.assertIn("EC-P1-2", findings[0])
        self.assertIn("not referenced", findings[0])

    def test_dangling_reference_warns(self):
        findings = self._run(
            _roadmap(_EC_EXIT),
            "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`\n- [ ] EC-P1-2 — proven by `b`, falsified by `fails if b fails`\n- [ ] EC-P1-7 — proven by `c`, falsified by `fails if c fails`",
        )
        self.assertEqual(len(findings), 1)
        self.assertIn("dangling", findings[0])
        self.assertIn("EC-P1-7", findings[0])

    def test_comma_suffixed_heading_still_finds_declared_ids(self):
        # Runtime-accepted heading form `(P1, owner team)` must not be treated as legacy.
        findings = self._run(
            _roadmap(_EC_EXIT, heading="### Phase 1 — Foo (P1, owner team)"),
            "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`",  # EC-P1-2 dropped -> must still warn
        )
        self.assertEqual(len(findings), 1)
        self.assertIn("EC-P1-2", findings[0])

    def test_stray_ec_checkbox_in_later_section_not_counted_as_declared(self):
        # The `## Verification` section's EC-P1-9 checkbox must NOT inflate `declared`
        # (phase body ends at the next `## ` heading).
        findings = self._run(_roadmap(_EC_EXIT), "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`\n- [ ] EC-P1-2 — proven by `b`, falsified by `fails if b fails`")
        self.assertEqual(findings, [])  # EC-P1-9 is not a declared goal of P1

    def test_legacy_phase_no_refs_no_finding(self):
        findings = self._run(_roadmap(_LEGACY_EXIT), "- [ ] `pytest a` passes")
        self.assertEqual(findings, [])

    def test_legacy_phase_with_ec_refs_is_dangling(self):
        # A plan that references goal IDs against a phase declaring NONE is a dangling
        # contract bug (mirrors the runtime), not a silent pass.
        findings = self._run(_roadmap(_LEGACY_EXIT), "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
        self.assertEqual(len(findings), 1)
        self.assertIn("dangling", findings[0])
        self.assertIn("EC-P1-1", findings[0])

    def test_missing_roadmap_is_inert(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "plans").mkdir()
            src = _plan("- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
            plan_path = repo / "plans" / "phase-plan-v1-p1.md"
            plan_path.write_text(src, encoding="utf-8")
            self.assertEqual(self.mod._check_p_goal_id_coverage(src, plan_path, repo), [])

    def test_phase_body_with_subheading_still_finds_declared_ids(self):
        # codex CR probe: a `### ` subheading INSIDE the phase (before Exit criteria) must
        # not truncate the phase body — the runtime parses the IDs, so check (P) must too
        # (it uses the runtime parse, no divergent local scan that would break on `### `).
        roadmap = (
            "# Proj — Phase Plan v1\n\n## Phases\n\n"
            "### Phase 1 — Foo (P1)\n\n"
            "**Objective**\nDo the foo.\n\n"
            "### Notes\nsome notes inside the phase.\n\n"
            "**Exit criteria**\n"
            "- [ ] EC-P1-1 — `a`\n- [ ] EC-P1-2 — `b`\n\n"
            "## Verification\n- [ ] EC-P1-9 — a stray checkbox in a later section\n"
        )
        # both declared IDs referenced -> clean; drop one -> the unreferenced one warns.
        self.assertEqual(self._run(roadmap, "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`\n- [ ] EC-P1-2 — proven by `b`, falsified by `fails if b fails`"), [])
        findings = self._run(roadmap, "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
        self.assertEqual(len(findings), 1)
        self.assertIn("EC-P1-2", findings[0])

    def test_duplicate_phase_alias_is_un_auditable(self):
        # Two phases with the same alias — the runtime gate fails closed (duplicate_phase_alias);
        # check (P) must not compute a plausible coverage verdict, it flags un-auditable.
        roadmap = (
            "# Proj — Phase Plan v1\n\n## Phases\n\n"
            "### Phase 1 — Foo (P1)\n\n**Objective**\no.\n\n**Exit criteria**\n- [ ] EC-P1-1 — `a`\n\n"
            "### Phase 2 — Bar (P1)\n\n**Objective**\no.\n\n**Exit criteria**\n- [ ] EC-P1-2 — `b`\n"
        )
        findings = self._run(roadmap, "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
        self.assertEqual(len(findings), 1)
        self.assertIn("un-auditable", findings[0])
        self.assertIn("(P) WARN", findings[0])

    def test_non_utf8_roadmap_warns_instead_of_crashing(self):
        """Consiliency/agent-harness#1425 item 2: a non-UTF-8 anchored roadmap must warn
        cleanly under check (P) instead of raising an uncaught `UnicodeDecodeError`."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "specs").mkdir()
            (repo / "plans").mkdir()
            (repo / "specs" / "phase-plans-v1.md").write_bytes(b"\xff\xfe\x00invalid-utf8")
            src = _plan("- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
            plan_path = repo / "plans" / "phase-plan-v1-p1.md"
            plan_path.write_text(src, encoding="utf-8")
            findings = self.mod._check_p_goal_id_coverage(src, plan_path, repo)
        self.assertEqual(len(findings), 1)
        self.assertIn("(P) WARN", findings[0])
        self.assertIn("could not read roadmap", findings[0])

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "chmod 000 requires non-root POSIX")
    def test_cli_unreadable_anchored_roadmap_reports_fm_and_reaches_check_p(self):
        """Consiliency/agent-harness#1425: a chmod 000 anchored roadmap must not crash
        `_check_frontmatter` with an unhandled `PermissionError`; the CLI must report a
        `(FM)` digest-read error and still reach check `(P)`."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "specs").mkdir()
            (repo / "plans").mkdir()
            roadmap_path = repo / "specs" / "phase-plans-v1.md"
            roadmap_path.write_text(_roadmap(_EC_EXIT), encoding="utf-8")
            src = _plan("- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
            plan_path = repo / "plans" / "phase-plan-v1-p1.md"
            plan_path.write_text(src, encoding="utf-8")
            roadmap_path.chmod(0o000)
            try:
                proc = subprocess.run(
                    [sys.executable, str(SCRIPT), str(plan_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                roadmap_path.chmod(0o644)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("(FM) could not read roadmap", proc.stderr)
        self.assertIn("roadmap_sha256", proc.stderr)
        self.assertIn("(P) WARN: could not read roadmap", proc.stderr)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "chmod 000 requires non-root POSIX")
    def test_cli_inaccessible_specs_dir_reports_fm_and_reaches_check_p(self):
        """Consiliency/agent-harness#1425: a chmod 000 `specs/` directory must produce a
        structured `(FM)` unreadable-roadmap finding AND `(P) WARN` on both Python 3.12
        and Python 3.14 (never raising `PermissionError` and never silently skipping `(P)`)."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            specs_dir = repo / "specs"
            specs_dir.mkdir()
            (repo / "plans").mkdir()
            (specs_dir / "phase-plans-v1.md").write_text(_roadmap(_EC_EXIT), encoding="utf-8")
            src = _plan("- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`")
            plan_path = repo / "plans" / "phase-plan-v1-p1.md"
            plan_path.write_text(src, encoding="utf-8")
            specs_dir.chmod(0o000)
            try:
                fm_findings = self.mod._check_frontmatter(src, plan_path, repo)
                p_findings = self.mod._check_p_goal_id_coverage(src, plan_path, repo)
                proc = subprocess.run(
                    [sys.executable, str(SCRIPT), str(plan_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                specs_dir.chmod(0o755)
        self.assertTrue(any("(FM) could not read roadmap" in f for f in fm_findings), fm_findings)
        self.assertFalse(any("does not resolve from repo root" in f for f in fm_findings), fm_findings)
        self.assertEqual(len(p_findings), 1, p_findings)
        self.assertIn("(P) WARN: could not read roadmap", p_findings[0])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("(FM) could not read roadmap", proc.stderr)
        self.assertIn("(P) WARN: could not read roadmap", proc.stderr)

    @unittest.skipIf(os.name != "posix", "symlink canonical-path test requires POSIX")
    def test_external_symlink_roadmap_requires_resolved_canonical_path(self):
        """Consiliency/agent-harness#1425: when `roadmap` is an external symlink outside
        `repo_root`, `_check_frontmatter` must still require the resolved target path rather
        than accepting the unresolved symlink path."""
        import hashlib

        with tempfile.TemporaryDirectory() as repo_td, tempfile.TemporaryDirectory() as ext_td:
            repo = Path(repo_td)
            ext = Path(ext_td)
            (repo / "plans").mkdir()
            target = ext / "phase-plans-v1.md"
            target_bytes = _roadmap(_EC_EXIT).encode("utf-8")
            target.write_bytes(target_bytes)
            link = ext / "phase-plans-link.md"
            link.symlink_to(target)
            sha = hashlib.sha256(target_bytes).hexdigest()
            src = (
                "---\n"
                "phase_loop_plan_version: 1\n"
                "phase: P1\n"
                f"roadmap: {link}\n"
                f"roadmap_sha256: {sha}\n"
                "---\n\n"
                "## Acceptance Criteria\n"
                "- [ ] EC-P1-1 — proven by `a`, falsified by `fails if a fails`\n"
            )
            plan_path = repo / "plans" / "phase-plan-v1-p1.md"
            plan_path.write_text(src, encoding="utf-8")
            findings = self.mod._check_frontmatter(src, plan_path, repo)
        expected = f"(FM) `roadmap` must be repo-relative canonical path `{target.resolve()}`"
        self.assertIn(expected, findings)


if __name__ == "__main__":
    unittest.main()
