"""#12 — a pinned/pip install resolves the workflow skill pack from the bundle
shipped inside the package, with no dotfiles overlay and no sibling
`phase-loop-skills/`; and (CR fix) a *source* checkout still fails loud rather than
silently serving the committed bundle.

These exercise the *packaged* `phase_loop_runtime/skills_bundle/` (committed, ships in
the wheel). Since the suite runs in-tree (where the sibling `phase-loop-skills/` source
IS present), the pinned case is simulated by patching the source-present gate to False;
the fail-loud case patches it to True — both deterministic regardless of layout.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from phase_loop_runtime import skill_inventory
from phase_loop_runtime.injection import SkillBundleResolutionError, _resolve_pack_skill_dirs

CORE_SKILLS = (
    "claude-phase-roadmap-builder",
    "claude-plan-phase",
    "claude-execute-phase",
    "claude-phase-loop",
)


def _clear_caches():
    skill_inventory.iter_skill_source_roots.cache_clear()
    skill_inventory._packaged_skills_bundle_dir.cache_clear()
    skill_inventory._canonical_skill_source_present.cache_clear()


class _BaseTest(unittest.TestCase):
    def setUp(self):
        self._saved = {
            k: os.environ.pop(k, None)
            for k in ("PHASE_LOOP_SKILL_SOURCE_PLUGINS", "PHASE_LOOP_RUNNER_REPO_ROOT")
        }
        _clear_caches()
        self._td = tempfile.TemporaryDirectory()
        self.repo = Path(self._td.name)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is not None:
                os.environ[k] = v
        _clear_caches()  # incl. _packaged_skills_bundle_dir + _canonical_skill_source_present (CR #7)
        self._td.cleanup()


class PackagedSkillBundleTest(_BaseTest):
    """Pinned install: no canonical source reachable -> the packaged bundle resolves."""

    def setUp(self):
        super().setUp()
        # Simulate a pinned consumer (no sibling phase-loop-skills/ source tree).
        p = patch.object(skill_inventory, "_canonical_skill_source_present", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_packaged_bundle_ships(self):
        bundle = skill_inventory._packaged_skills_bundle_dir()
        self.assertIsNotNone(bundle, "phase_loop_runtime/skills_bundle/ not packaged")
        self.assertTrue((bundle / "claude-phase-loop" / "SKILL.md").is_file())

    def test_core_skills_resolve_from_package(self):
        for skill in CORE_SKILLS:
            resolved = skill_inventory.resolve_source_skill_dir(self.repo, "claude", skill)
            self.assertIsNotNone(resolved, f"{skill} did not resolve from the packaged bundle")
            self.assertIn("skills_bundle", str(resolved))
            self.assertTrue((resolved / "SKILL.md").is_file())

    def test_resolve_pack_does_not_raise(self):
        resolved = _resolve_pack_skill_dirs(self.repo, "claude", CORE_SKILLS)
        self.assertEqual(set(resolved), set(CORE_SKILLS))

    def test_neutral_names_do_not_overresolve(self):
        self.assertIsNone(skill_inventory.resolve_source_skill_dir(self.repo, "claude", "plan-phase"))
        self.assertIsNone(skill_inventory.resolve_source_skill_dir(self.repo, "claude", "nonexistent-skill"))

    def test_other_harnesses_resolve_too(self):
        for harness, skill in (("codex", "codex-plan-phase"), ("gemini", "gemini-phase-loop")):
            resolved = skill_inventory.resolve_source_skill_dir(self.repo, harness, skill)
            self.assertIsNotNone(resolved, f"{skill} did not resolve")
            self.assertIn("skills_bundle", str(resolved))


class SourceCheckoutFailsLoudTest(_BaseTest):
    """CR #1: in a source checkout (canonical source present) the packaged fallback is
    suppressed — an un-bootstrapped overlay must fail loud, not serve stale skills."""

    def test_fallback_suppressed_when_source_present(self):
        with (
            patch.object(skill_inventory, "_canonical_skill_source_present", return_value=True),
            patch("importlib.metadata.entry_points", return_value=[]),
        ):
            self.assertIsNone(
                skill_inventory.resolve_source_skill_dir(self.repo, "claude", "claude-phase-loop")
            )

    def test_resolve_pack_raises_loud_when_source_present(self):
        with (
            patch.object(skill_inventory, "_canonical_skill_source_present", return_value=True),
            patch("importlib.metadata.entry_points", return_value=[]),
        ):
            with self.assertRaises(SkillBundleResolutionError) as ctx:
                _resolve_pack_skill_dirs(self.repo, "claude", CORE_SKILLS)
        message = str(ctx.exception)
        self.assertIn("phase-loop-runtime/scripts/sync_skills_bundle.py", message)
        self.assertNotIn("`scripts/sync_skills_bundle.py`", message)

    def test_real_gate_detects_sibling_source_in_tree(self):
        # In this repo, phase-loop-skills/ is a real sibling -> the probe must see it.
        sibling = Path(skill_inventory.__file__).resolve().parents[2].parent / "phase-loop-skills"
        if not sibling.is_dir():
            self.skipTest("sibling phase-loop-skills/ source not present (from-wheel layout)")
        self.assertTrue(skill_inventory._canonical_skill_source_present())


class DevCheckoutSkillBundleResolutionTest(_BaseTest):
    """Consiliency/agent-harness#292: unambiguous dev checkouts resolve relative skill-source
    roots without PHASE_LOOP_RUNNER_REPO_ROOT, ambiguous nested checkouts stay fail-closed,
    remediation cites an existing script, and CLI dry-run emits a typed blocker (exit 2)."""

    def test_dev_checkout_resolves_relative_plugin_roots_without_runner_repo_env(self):
        checkout = self.repo / "agent-harness"
        (checkout / "phase-loop-skills").mkdir(parents=True)
        skill_dir = checkout / "skills-src" / "claude" / "claude-plan-phase"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("# claude-plan-phase\n", encoding="utf-8")
        fake_module = (
            checkout / "phase-loop-runtime" / "src" / "phase_loop_runtime" / "skill_inventory.py"
        )
        fake_module.parent.mkdir(parents=True)
        fake_module.write_text("# stub\n", encoding="utf-8")
        target_repo = self.repo / "external-target"
        target_repo.mkdir()

        class _EP:
            name = "dotfiles"

            def load(self):
                return lambda: {"claude": ("skills-src/claude",)}

        with (
            patch.object(skill_inventory, "__file__", str(fake_module)),
            patch("importlib.metadata.entry_points", return_value=[_EP()]),
        ):
            _clear_caches()
            resolved = skill_inventory.resolve_source_skill_dir(
                target_repo, "claude", "claude-plan-phase"
            )
        self.assertEqual(resolved, skill_dir.resolve())

    def test_ambiguous_nested_dev_checkout_refuses_to_guess_without_env_anchor(self):
        outer = self.repo / "outer"
        (outer / "phase-loop-skills").mkdir(parents=True)
        inner = outer / "inner"
        (inner / "phase-loop-skills").mkdir(parents=True)
        skill_dir = inner / "skills-src" / "claude" / "claude-plan-phase"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("# claude-plan-phase\n", encoding="utf-8")
        fake_module = (
            inner / "phase-loop-runtime" / "src" / "phase_loop_runtime" / "skill_inventory.py"
        )
        fake_module.parent.mkdir(parents=True)
        fake_module.write_text("# stub\n", encoding="utf-8")
        target_repo = self.repo / "external-target"
        target_repo.mkdir()

        class _EP:
            name = "dotfiles"

            def load(self):
                return lambda: {"claude": ("skills-src/claude",)}

        with (
            patch.object(skill_inventory, "__file__", str(fake_module)),
            patch("importlib.metadata.entry_points", return_value=[_EP()]),
        ):
            _clear_caches()
            self.assertIsNone(skill_inventory._canonical_skill_source_root())
            self.assertIsNone(
                skill_inventory.resolve_source_skill_dir(
                    target_repo, "claude", "claude-plan-phase"
                )
            )
            with self.assertRaises(SkillBundleResolutionError):
                _resolve_pack_skill_dirs(target_repo, "claude", ("claude-plan-phase",))

    def test_in_checkout_venv_wheel_does_not_load_checkout_skills_outside_wheel(self):
        """A wheel installed under `<checkout>/.venv/.../site-packages/phase_loop_runtime/`
        is NOT a source checkout: it must not resolve `skills-src/` outside the wheel."""
        checkout = self.repo / "agent-harness"
        (checkout / "phase-loop-skills").mkdir(parents=True)
        checkout_skill = checkout / "skills-src" / "claude" / "claude-plan-phase"
        checkout_skill.mkdir(parents=True)
        (checkout_skill / "SKILL.md").write_text("# checkout-copy\n", encoding="utf-8")
        wheel_pkg = (
            checkout
            / ".venv"
            / "lib"
            / "python3.12"
            / "site-packages"
            / "phase_loop_runtime"
        )
        wheel_module = wheel_pkg / "skill_inventory.py"
        wheel_bundle = wheel_pkg / "skills_bundle"
        wheel_skill = wheel_bundle / "claude-plan-phase"
        wheel_skill.mkdir(parents=True)
        (wheel_skill / "SKILL.md").write_text("# wheel-copy\n", encoding="utf-8")
        wheel_module.write_text("# wheel stub\n", encoding="utf-8")
        target_repo = self.repo / "external-target"
        target_repo.mkdir()

        class _EP:
            name = "dotfiles"

            def load(self):
                return lambda: {"claude": ("skills-src/claude",)}

        with (
            patch.object(skill_inventory, "__file__", str(wheel_module)),
            patch.object(skill_inventory, "_packaged_skills_bundle_dir", return_value=wheel_bundle),
            patch("importlib.metadata.entry_points", return_value=[_EP()]),
        ):
            _clear_caches()
            self.assertIsNone(skill_inventory._canonical_skill_source_root())
            self.assertFalse(skill_inventory._canonical_skill_source_present())
            resolved = skill_inventory.resolve_source_skill_dir(
                target_repo, "claude", "claude-plan-phase"
            )
        self.assertEqual(resolved, wheel_skill.resolve())
        self.assertNotEqual(resolved, checkout_skill.resolve())

    def test_remediation_script_path_exists_in_repo_checkout(self):
        repo_root = Path(skill_inventory.__file__).resolve().parents[2].parent
        if not (repo_root / "phase-loop-skills").is_dir():
            self.skipTest("repo checkout absent (from-wheel layout)")
        self.assertTrue((repo_root / "phase-loop-runtime" / "scripts" / "sync_skills_bundle.py").is_file())

    def test_cli_dry_run_emits_typed_blocker_instead_of_traceback(self):
        import contextlib
        import io
        import json
        import subprocess
        from phase_loop_runtime import cli

        target_repo = self.repo / "target"
        target_repo.mkdir()
        subprocess.run(["git", "-C", str(target_repo), "init", "-q"], check=True)
        roadmap = target_repo / "specs" / "phase-plans-v1.md"
        roadmap.parent.mkdir(parents=True)
        roadmap.write_text("# Roadmap\n\n## Phase 1: ALPHA\n", encoding="utf-8")

        def _raise_bundle(*_args, **_kwargs):
            raise SkillBundleResolutionError(
                "no skill sources resolved for claude bundle; run "
                "`python3 phase-loop-runtime/scripts/sync_skills_bundle.py`"
            )

        with patch.object(cli, "run_loop", side_effect=_raise_bundle):
            out_json, err_json = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_json), contextlib.redirect_stderr(err_json):
                rc_json = cli.main(
                    ["dry-run", "--repo", str(target_repo), "--roadmap", str(roadmap), "--json"]
                )
            self.assertEqual(rc_json, 2)
            payload = json.loads(out_json.getvalue())
            self.assertEqual(payload["blocker_class"], "contract_bug")
            self.assertIn("skill_bundle_resolution_failed", payload["blocker_summary"])
            self.assertIn("phase-loop-runtime/scripts/sync_skills_bundle.py", payload["blocker_summary"])
            self.assertTrue(payload["human_required"])
            self.assertEqual(err_json.getvalue(), "")
            self.assertFalse(
                (target_repo / ".phase-loop" / "state.json").exists(),
                "dry-run must not write state.json on skill-bundle blocker",
            )

            out_text, err_text = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_text), contextlib.redirect_stderr(err_text):
                rc_text = cli.main(
                    ["dry-run", "--repo", str(target_repo), "--roadmap", str(roadmap)]
                )
            self.assertEqual(rc_text, 2)
            self.assertIn("skill_bundle_resolution_failed", out_text.getvalue())
            self.assertNotIn("Traceback", out_text.getvalue() + err_text.getvalue())

            # A live `run` failure must ALSO preserve existing `.phase-loop/state.json`
            # rather than overwriting it outside the runner's dispatch lock.
            state_file = target_repo / ".phase-loop" / "state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            sentinel_state = json.dumps(
                {"roadmap": str(roadmap), "phases": {"ALPHA": "committed"}, "current_phase": "ALPHA"}
            )
            state_file.write_text(sentinel_state, encoding="utf-8")
            out_live, err_live = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_live), contextlib.redirect_stderr(err_live):
                rc_live = cli.main(
                    ["run", "--repo", str(target_repo), "--roadmap", str(roadmap), "--json"]
                )
            self.assertEqual(rc_live, 2)
            live_payload = json.loads(out_live.getvalue())
            self.assertEqual(live_payload["blocker_class"], "contract_bug")
            self.assertIn("skill_bundle_resolution_failed", live_payload["blocker_summary"])
            self.assertEqual(state_file.read_text(encoding="utf-8"), sentinel_state)

        # Top-level safety net catches SkillSourcePluginError outside run_loop too.
        with patch.object(
            cli,
            "status_snapshot",
            side_effect=skill_inventory.SkillSourcePluginError("broken plugin entry point"),
        ):
            out_top, err_top = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_top), contextlib.redirect_stderr(err_top):
                rc_top = cli.main(
                    ["status", "--repo", str(target_repo), "--roadmap", str(roadmap), "--json"]
                )
            self.assertEqual(rc_top, 2)
            top_payload = json.loads(out_top.getvalue())
            self.assertEqual(top_payload["blocker_class"], "contract_bug")
            self.assertEqual(top_payload["error_code"], "skill_source_plugin_failed")
            self.assertIn("broken plugin entry point", top_payload["blocker_summary"])
            self.assertEqual(err_top.getvalue(), "")

            out_top_txt, err_top_txt = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_top_txt), contextlib.redirect_stderr(err_top_txt):
                rc_top_txt = cli.main(
                    ["status", "--repo", str(target_repo), "--roadmap", str(roadmap)]
                )
            self.assertEqual(rc_top_txt, 2)
            self.assertIn("skill_source_plugin_failed", err_top_txt.getvalue())
            self.assertNotIn("Traceback", out_top_txt.getvalue() + err_top_txt.getvalue())


if __name__ == "__main__":
    unittest.main()
