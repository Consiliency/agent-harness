"""CANON / IF-0-CANON-2 — hard parity gate for the committed skill bundle.

Asserts the committed ``phase-loop-skills/`` is byte-identical to a fresh
``build_bundle(<canonical skills-src sources>)``. An edit to a skill source
under ``skills-src/`` that is not followed by
``scripts/regenerate_skills_bundle.py`` cannot ship a stale committed bundle with
green CI, and a hand-edit to ``phase-loop-skills/`` that diverges from the sources
is likewise caught.

This is the upstream half of the bundle pipeline (the downstream
``phase-loop-skills/`` -> packaged ``skills_bundle/`` half is guarded by
``test_skills_bundle_drift.py``).

SELF-CONTAINED: reads only in-repo paths (``skills-src/`` + ``phase-loop-skills/``),
no dotfiles checkout. It is intentionally NOT marked ``dotfiles_integration`` so it
runs on every CI lane. It IS skipped in the standalone-from-wheel clean-room, where
the sibling sources are isolated away (same gate the sync-drift test uses).

README NOTE: ``phase-loop-skills/README.md`` is a hand-authored bundle index, NOT
``build_bundle`` output, so it is excluded from the byte-for-byte comparison
below. Everything ``build_bundle`` *does* own (every ``<skill>/`` tree) is
compared exactly.
"""
from __future__ import annotations

import tempfile
import shutil
import unittest
from pathlib import Path

from phase_loop_runtime.build_bundle import DEFAULT_SOURCES, build_bundle

PKG = Path(__file__).resolve().parents[1]      # phase-loop-runtime/
REPO = PKG.parent                              # agent-harness/
SKILLS_SRC = {harness: REPO / rel for harness, rel in DEFAULT_SOURCES.items()}
COMMITTED_BUNDLE = REPO / "phase-loop-skills"

# Hand-authored, not build_bundle output. Excluded from parity (see module docstring).
NON_GENERATED = {"README.md"}


def _bundle_files(root: Path) -> dict[Path, Path]:
    out: dict[Path, Path] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        rel = path.relative_to(root)
        if rel.as_posix() in NON_GENERATED:
            continue
        out[rel] = path
    return out


class SkillsCanonParityTest(unittest.TestCase):
    def test_authored_provider_publication_requirements_are_retained(self):
        self._require_sources()
        for harness, root in SKILLS_SRC.items():
            detailed = (root / f"{harness}-execute-detailed" / "SKILL.md").read_text()
            phase = (root / f"{harness}-execute-phase" / "SKILL.md").read_text()
            for snippet in ("pr_body=<body>", "commit_message=<subject>",
                            "phase-loop-pr-text/<run-id>/body.md", "file 0600",
                            "do not reformat an admitted transaction"):
                self.assertIn(snippet, detailed, harness)
            for snippet in ("recorded by URL", "gh pr view <pr> --json title,body",
                            "append to the latest body", "human-changed title",
                            "description refresh failed", "failed edit does not change its draft status"):
                self.assertIn(snippet, phase, harness)
            self.assertGreaterEqual(phase.count("(#pr-descriptions-on-the-interactive-path)"), 2)

    def test_pr_writing_reference_resolves_for_every_installed_provider(self):
        self._require_sources()
        from phase_loop_runtime.skill_install import REQUIRED_SKILLS, install_skills

        authored = SKILLS_SRC["claude"] / "claude-execute-detailed" / "references" / "pr-writing.md"
        with tempfile.TemporaryDirectory() as td:
            for harness in SKILLS_SRC:
                staged = Path(td) / f"{harness}-source"
                for skill in REQUIRED_SKILLS:
                    shutil.copytree(PKG / "src" / "phase_loop_runtime" / "skills_bundle" / f"{harness}-{skill}",
                                    staged / skill)
                destination = Path(td) / harness
                install_skills(harness=harness, source=staged,
                               destination=destination, mode="copy", apply=True)
                detailed = destination / f"{harness}-execute-detailed"
                phase = destination / f"{harness}-execute-phase"
                self.assertEqual((detailed / "references" / "pr-writing.md").read_bytes(),
                                 authored.read_bytes())
                self.assertIn("references/pr-writing.md", (detailed / "SKILL.md").read_text())
                self.assertIn(f"`{harness}-execute-detailed`", (phase / "SKILL.md").read_text())
                self.assertIn("pr_body=<body>", (detailed / "SKILL.md").read_text())
                self.assertIn("description refresh failed", (phase / "SKILL.md").read_text())

    def _require_sources(self) -> None:
        if not all(root.is_dir() for root in SKILLS_SRC.values()):
            self.skipTest("canonical skills-src/ sources absent (from-wheel layout)")
        if not COMMITTED_BUNDLE.is_dir():
            self.skipTest("committed phase-loop-skills/ absent (from-wheel layout)")

    def test_committed_bundle_is_byte_identical_to_canonical_build(self):
        self._require_sources()
        with tempfile.TemporaryDirectory() as td:
            fresh_root = Path(td) / "phase-loop-skills"
            result = build_bundle(SKILLS_SRC, fresh_root, dry_run=False, apply=True, force=True)
            self.assertEqual(
                [s.skill for s in result.skills_skipped],
                [],
                "build_bundle skipped skills; a canonical source root is missing a SKILL.md",
            )

            committed = _bundle_files(COMMITTED_BUNDLE)
            fresh = _bundle_files(fresh_root)
            self.assertEqual(
                set(committed),
                set(fresh),
                "phase-loop-skills/ file set drifted from build_bundle(skills-src/); "
                "run scripts/regenerate_skills_bundle.py",
            )
            for rel, cpath in committed.items():
                with self.subTest(path=str(rel)):
                    self.assertEqual(
                        cpath.read_bytes(),
                        fresh[rel].read_bytes(),
                        f"phase-loop-skills/{rel} drifted from its skills-src source; "
                        "run scripts/regenerate_skills_bundle.py",
                    )

    def test_regenerate_script_is_a_noop_on_committed_tree(self):
        """The documented one-command regenerate must rewrite no SKILL.md / override
        on a parity-clean tree (the script is wired correctly and reaches parity).

        NB: ``BuildResult.files_written`` is NOT a clean would-change signal for the
        aux subdirs (``scripts/``/``references/``/``assets/``) — ``build_bundle``
        appends those paths unconditionally whether or not their content changed. The
        sound no-op signals are ``skills_regenerated`` (base ``SKILL.md`` rewrites) and
        ``overrides_written`` (per-harness override rewrites); aux-content drift is
        covered byte-for-byte by ``test_committed_bundle_is_byte_identical_to_canonical_build``.
        """
        self._require_sources()
        import importlib.util

        script = PKG / "scripts" / "regenerate_skills_bundle.py"
        spec = importlib.util.spec_from_file_location("regenerate_skills_bundle_under_test", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        result = mod.regenerate(dry_run=True)
        self.assertEqual(
            (result.skills_regenerated, result.overrides_written),
            ([], []),
            "regenerate_skills_bundle.py --dry-run would rewrite a SKILL.md/override; "
            "committed phase-loop-skills/ is stale vs skills-src/ — run the regenerate",
        )

    def test_advisor_board_is_required_and_packaged_from_canonical_source(self):
        self._require_sources()
        from phase_loop_runtime.skill_install import REQUIRED_SKILLS

        self.assertIn("advisor-board", REQUIRED_SKILLS)
        for harness, root in SKILLS_SRC.items():
            with self.subTest(source_harness=harness):
                self.assertTrue((root / f"{harness}-advisor-board" / "SKILL.md").is_file())
        committed = COMMITTED_BUNDLE / "advisor-board" / "SKILL.md"
        self.assertTrue(committed.is_file())
        committed_text = committed.read_text(encoding="utf-8")
        self.assertIn("phase_loop_runtime.panel_invoker", committed_text)
        self.assertNotIn("run_cli_panels.sh", committed_text)
        packaged_root = PKG / "src" / "phase_loop_runtime" / "skills_bundle"
        for harness in SKILLS_SRC:
            with self.subTest(packaged_harness=harness):
                packaged = packaged_root / f"{harness}-advisor-board" / "SKILL.md"
                self.assertTrue(packaged.is_file())
                text = packaged.read_text(encoding="utf-8")
                self.assertIn("phase_loop_runtime.panel_invoker", text)
                self.assertNotIn("run_cli_panels.sh", text)
                for literal in (
                    "Claude Opus 5.6",
                    "claude-opus-5-6",
                    "claude-opus-5-5",
                    "GPT-6.3 Astra",
                    "gpt-6.3-astra",
                    "gpt-6.2-astra",
                    "gpt-6-astra",
                    "Grok 4.7",
                    "grok-4.7",
                    "Gemini 4 NEON",
                    "gemini-4-neon",
                    "Gemini 4 Argon",
                    "gemini-4-argon",
                    "gemini-3.8-flash",
                ):
                    self.assertIn(literal, text, f"{packaged}: lost concrete model {literal}")
                self.assertNotIn("Harness Fable", text)
                self.assertNotIn("Harness Opus", text)
                self.assertNotIn("Harness 4 NEON", text)
                self.assertNotIn("<harness>-4-neon", text)
                self.assertNotIn("Harness 4 Argon", text)
                self.assertNotIn("<harness>-4-argon", text)
                self.assertNotIn("<harness>-3.8-flash", text)

    def test_installed_bundle_preserves_concrete_harness_literals(self):
        """CR blind-spot gate: parity (committed == build) does NOT catch a
        neutralizer that corrupts concrete harness literals — both sides agree on
        the *corrupt* token. This asserts the INSTALLED body instead.

        ``_neutralize_skill`` collapses harness-VARIANT tokens (skill names,
        config dirs) to ``<harness>-`` and there is NO install-time body
        re-expansion (``skill_install._rewrite_skill_name`` only touches the
        ``name:`` frontmatter). So a concrete Claude identifier that leaked into
        the neutralizer would install literally as ``<harness>-opus-4-8`` /
        ``<harness>-in-chrome`` — which denote nothing — a content regression in
        released fleet skills. Assert the real literals survive, and that no
        ``<harness>-``-corrupted form of a preserved literal remains.

        NB: skill-name refs such as ``<harness>-execute-phase`` in the installed
        body are BY DESIGN (the shared base is harness-neutral); this gate must
        NOT assert anything about those.
        """
        self._require_sources()
        import tempfile

        from phase_loop_runtime.build_bundle import PRESERVE_LITERALS
        from phase_loop_runtime.skill_install import install_skills

        # The Claude-installed bundle carries every preserved cross-vendor literal
        # through its advisor-board skill, plus Claude-only model/tool literals.
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)
            install_skills(
                harness="claude",
                source=COMMITTED_BUNDLE,
                destination=dest,
                mode="copy",
                apply=True,
            )
            installed = "\n".join(
                p.read_text(encoding="utf-8") for p in sorted(dest.rglob("SKILL.md"))
            )
        for literal in PRESERVE_LITERALS:
            with self.subTest(literal=literal):
                self.assertIn(
                    literal,
                    installed,
                    f"installed claude bundle lost concrete literal {literal!r} "
                    "(neutralizer corrupted it to a <harness>- form)",
                )
                # The corrupted form depends on the literal's shape: a provider-ID
                # token collapses to `<harness>-X`, while a provider display name
                # collapses to `Harness X` via the brand regex.
                if literal.startswith("claude-"):
                    corrupted = literal.replace("claude-", "<harness>-", 1)
                elif literal.startswith("gemini-"):
                    corrupted = literal.replace("gemini-", "<harness>-", 1)
                elif literal.startswith("Gemini"):
                    corrupted = literal.replace("Gemini", "Harness", 1)
                else:
                    corrupted = literal.replace("Claude", "Harness", 1)
                self.assertNotIn(
                    corrupted,
                    installed,
                    f"installed claude bundle contains corrupted {corrupted!r}; "
                    f"the literal {literal!r} must survive neutralization verbatim",
                )

    def test_neutralize_preserves_concrete_literals_but_collapses_variant_tokens(self):
        """Unit contract on ``_neutralize_skill``: concrete Claude identifiers
        survive verbatim; harness-VARIANT tokens (skill names, config dirs, brand)
        still collapse to ``<harness>``. Locks the preserve-vs-collapse boundary
        directly, independent of the full bundle round-trip."""
        from phase_loop_runtime.build_bundle import _neutralize_skill

        sample = (
            "Run `claude-execute-phase`; route via `claude-config/claude-skills`. "
            "Models: claude-opus-5, claude-sonnet-5, claude-haiku-5-5, claude-haiku-4-5-20251001. "
            "Screenshot with claude-in-chrome. Claude Code drives it."
        )
        out = _neutralize_skill(sample, harness="claude", skill="execute-phase")
        # Concrete literals preserved verbatim.
        for literal in (
            "claude-opus-5", "claude-sonnet-5", "claude-haiku-5-5", "claude-haiku-4-5-20251001", "claude-in-chrome",
        ):
            self.assertIn(literal, out, f"{literal} must survive neutralization")
        # Harness-variant tokens collapsed.
        self.assertIn("<harness>-execute-phase", out)
        self.assertIn("<harness>-config", out)
        self.assertNotIn("claude-execute-phase", out)
        self.assertNotIn("claude-config", out)
        # Brand prose collapsed; but never a corrupted model/tool form.
        self.assertNotIn("<harness>-opus-5", out)
        self.assertNotIn("<harness>-in-chrome", out)

    def test_other_harnesses_do_not_leak_claude_only_skillname_refs(self):
        """Guard the converse: the claude-specific *tool* literal (claude-in-chrome,
        a real cross-harness tool name with no per-harness variant) legitimately
        appears in every harness's shared base, but a claude *skill-name* ref must
        never leak un-neutralized into another harness's installed body."""
        self._require_sources()
        import tempfile

        for harness in ("codex", "gemini", "opencode"):
            with tempfile.TemporaryDirectory() as td:
                dest = Path(td)
                install_skills_other = __import__(
                    "phase_loop_runtime.skill_install", fromlist=["install_skills"]
                ).install_skills
                install_skills_other(
                    harness=harness,
                    source=COMMITTED_BUNDLE,
                    destination=dest,
                    mode="copy",
                    apply=True,
                )
                installed = "\n".join(
                    p.read_text(encoding="utf-8") for p in sorted(dest.rglob("SKILL.md"))
                )
            with self.subTest(harness=harness):
                # No leaked claude skill-name prefix (a real cross-harness bug if present).
                self.assertNotIn(
                    "claude-execute-phase",
                    installed,
                    f"{harness} installed body leaked claude skill-name ref",
                )

    # ----------------------------------------------------------------------
    # PRESERVE_LITERALS enumeration backstop (#26 item 4).
    #
    # PRESERVE_LITERALS is a hardcoded tuple. A NEW concrete `claude-…` literal
    # (a future model id like `claude-haiku-9-0`, an `@anthropic-ai/claude-foo`
    # package, etc.) that lands in skills-src but is NOT added to the tuple would
    # be silently collapsed to `<harness>-…` by the neutralizer — a content
    # regression the parity gate cannot see (both committed + build agree on the
    # corrupt token). The install-output gate (test above) catches it ONLY for the
    # specific literals already enumerated. This lint is the missing backstop: it
    # flags any `claude-[a-z]` token in skills-src that is neither a known
    # harness-VARIANT token (skill names / config dirs that SHOULD collapse) nor a
    # preserved literal — i.e. a candidate new concrete literal a maintainer must
    # consciously triage (add to PRESERVE_LITERALS, or to the variant allowlist).
    # ----------------------------------------------------------------------

    # Harness-VARIANT stems: tokens that legitimately become `<harness>-…` per
    # harness (skill-name dirs, config/skill roots, bundle/code prefixes). A token
    # is "known-collapsible" iff it starts with one of these.
    _VARIANT_STEMS = (
        "claude-advisor-",
        "claude-execute-",
        "claude-plan-",
        "claude-phase-",
        "claude-run-",
        "claude-skill-",
        "claude-skills",
        "claude-task-",
        "claude-config",
        "claude-code-",
        "claude-bundle",
    )

    import re as _re

    _CLAUDE_TOKEN = _re.compile(r"claude-[a-z][a-z0-9-]*")

    def _claude_tokens_in_skills_src(self) -> set[str]:
        from phase_loop_runtime.build_bundle import PRESERVE_LITERALS

        preserved = {lit for lit in PRESERVE_LITERALS if lit.startswith("claude-")}
        unexpected: set[str] = set()
        for skill_md in sorted((SKILLS_SRC["claude"]).rglob("SKILL.md")):
            text = skill_md.read_text(encoding="utf-8")
            for tok in self._CLAUDE_TOKEN.findall(text):
                tok = tok.rstrip("-")  # `claude-skill-editor-` etc.
                if tok in preserved:
                    continue
                if any(tok.startswith(stem) for stem in self._VARIANT_STEMS):
                    continue
                unexpected.add(tok)
        return unexpected

    def test_no_unguarded_claude_literal_in_skills_src(self):
        """No `claude-…` token in skills-src outside the variant allowlist or
        PRESERVE_LITERALS. A failure means a new concrete Claude literal landed and
        must be triaged: add it to PRESERVE_LITERALS (so it survives neutralization)
        or extend ``_VARIANT_STEMS`` (if it is genuinely a per-harness variant)."""
        self._require_sources()
        unexpected = self._claude_tokens_in_skills_src()
        self.assertEqual(
            set(),
            unexpected,
            "unguarded claude-* literal(s) in skills-src/claude/: "
            f"{sorted(unexpected)} — add to PRESERVE_LITERALS in build_bundle.py "
            "(if a concrete literal that must survive) or to the variant allowlist "
            "in this test (if a per-harness skill/config token).",
        )

    def test_lint_fires_on_an_injected_unguarded_literal(self):
        """Negative control: the lint MUST catch a new concrete literal. Inject a
        fake `claude-frobnicate` into a temp skills-src/claude tree and assert the
        scan reports it (a lint that cannot fail is no backstop)."""
        self._require_sources()
        with tempfile.TemporaryDirectory() as td:
            fake_src = Path(td) / "claude" / "claude-execute-phase"
            fake_src.mkdir(parents=True)
            (fake_src / "SKILL.md").write_text(
                "Use the claude-frobnicate model for this step.\n", encoding="utf-8"
            )
            tokens = {
                tok.rstrip("-")
                for skill_md in fake_src.rglob("SKILL.md")
                for tok in self._CLAUDE_TOKEN.findall(
                    skill_md.read_text(encoding="utf-8")
                )
            }
            # The injected literal is neither a preserved literal nor a variant stem.
            self.assertIn("claude-frobnicate", tokens)
            self.assertFalse(
                any("claude-frobnicate".startswith(stem) for stem in self._VARIANT_STEMS),
                "test bug: the injected literal must not match a variant stem",
            )

    @staticmethod
    def _linked_file_ships_directly(packaged: Path, skill_name: str, rel: str, owner: str) -> tuple[bool, str]:
        """agent-harness#1646 / agent-harness#1649: accept only canonical direct regular files
        resolving directly under `<owner>/{references,assets}/`."""
        from phase_loop_runtime.build_bundle import canonical_direct_aux_path

        resolved_owner = owner or skill_name
        owner_parts = Path(resolved_owner).parts
        if (
            len(owner_parts) != 1
            or resolved_owner in ("", ".", "..")
            or "/" in resolved_owner
            or "\\" in resolved_owner
        ):
            return False, f"{skill_name} link {rel!r} names invalid owner directory {resolved_owner!r}"
        canonical = canonical_direct_aux_path(rel)
        if canonical is None:
            return (
                False,
                f"{skill_name} link {rel!r} does not resolve directly under {resolved_owner}/references/ or assets/",
            )
        subdir, filename = canonical.split("/")
        packaged_real = packaged.resolve()
        owner_path = packaged / resolved_owner
        if owner_path.is_symlink() or not owner_path.is_dir():
            return False, f"{skill_name} owner directory skills_bundle/{resolved_owner} is missing or a symlink"
        if owner_path.resolve().parent != packaged_real:
            return False, f"{skill_name} owner directory {resolved_owner!r} escapes {packaged_real}"
        category_path = owner_path / subdir
        if category_path.is_symlink() or not category_path.is_dir():
            return False, f"{skill_name} category directory skills_bundle/{resolved_owner}/{subdir} is missing or a symlink"
        expected_dir = packaged_real / resolved_owner / subdir
        if category_path.resolve() != expected_dir:
            return False, f"{skill_name} category directory {category_path} escapes {expected_dir}"
        candidate = category_path / filename
        if candidate.is_symlink():
            return False, f"{skill_name} link {rel!r} in skills_bundle/{resolved_owner} is a symlink"
        if not candidate.is_file():
            return False, f"{skill_name} links {rel} but skills_bundle/{resolved_owner} does not ship it"
        resolved = candidate.resolve()
        if resolved.parent != expected_dir:
            return (
                False,
                f"{skill_name} link {rel!r} resolves to {resolved}, outside direct {expected_dir}",
            )
        return True, ""

    def test_every_linked_reference_and_asset_ships_with_its_harness(self):
        """agent-harness#1358 / agent-harness#1646 / agent-harness#1649: a SKILL.md that links
        `references/<file>` or `assets/<file>` must resolve directly under its packaged skill
        dir's `references/` or `assets/`, for every harness. Progressive disclosure is only safe
        if the linked file travels directly under that directory without traversal or symlink
        escape. A link followed by "from the installed `<skill>` directory" resolves directly
        under that sibling skill's directory instead (execute-phase reads execute-detailed's
        pr-writing.md)."""
        self._require_sources()
        from phase_loop_runtime.build_bundle import iter_skill_aux_links

        packaged = PKG / "src" / "phase_loop_runtime" / "skills_bundle"
        checked = 0
        for harness, root in SKILLS_SRC.items():
            for skill_md in sorted(root.glob("*/SKILL.md")):
                for rel, owner in iter_skill_aux_links(skill_md.read_text(encoding="utf-8")):
                    checked += 1
                    with self.subTest(skill=skill_md.parent.name, link=rel):
                        ok, reason = self._linked_file_ships_directly(
                            packaged, skill_md.parent.name, rel, owner
                        )
                        self.assertTrue(ok, reason)
        self.assertGreater(checked, 0, "no references/ or assets/ links found; the link regex is broken")

    def test_linked_reference_ship_check_rejects_traversal_nesting_and_symlinks(self):
        """agent-harness#1646: negative controls for the direct-under-references/ link check."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packaged = root / "skills_bundle"
            outside = root / "outside"
            (outside / "references").mkdir(parents=True)
            (outside / "references" / "escaped.md").write_text("# escaped\n", encoding="utf-8")

            active = packaged / "claude-plan-phase"
            sibling = packaged / "claude-other-skill"
            sym_cat_skill = packaged / "claude-symlink-refs"
            (active / "references" / "nested").mkdir(parents=True)
            (sibling / "references").mkdir(parents=True)
            (sym_cat_skill / "assets").mkdir(parents=True)
            (active / "SKILL.md").write_text("# active\n", encoding="utf-8")
            (active / "references" / "ok.md").write_text("# ok\n", encoding="utf-8")
            (active / "references" / "nested" / "deep.md").write_text("# deep\n", encoding="utf-8")
            (sibling / "references" / "other.md").write_text("# other\n", encoding="utf-8")
            (active / "references" / "symlink-escape.md").symlink_to(active / "SKILL.md")
            # Symlinked category directory (`references/` -> `assets/`) and symlinked owner dir.
            (sym_cat_skill / "assets" / "trick.md").write_text("# trick\n", encoding="utf-8")
            (sym_cat_skill / "references").symlink_to(sym_cat_skill / "assets", target_is_directory=True)
            (packaged / "claude-symlink-owner").symlink_to(outside, target_is_directory=True)

            ok, reason = self._linked_file_ships_directly(
                packaged, "claude-plan-phase", "references/ok.md", ""
            )
            self.assertTrue(ok, reason)

            for bad_skill, bad_rel, bad_owner in (
                ("claude-plan-phase", "references/../SKILL.md", ""),
                ("claude-plan-phase", "../references/../SKILL.md", ""),
                ("claude-plan-phase", "../references/ok.md", ""),
                ("claude-plan-phase", "references/./ok.md", ""),
                ("claude-plan-phase", "references//ok.md", ""),
                ("claude-plan-phase", "references/../../claude-other-skill/references/other.md", ""),
                ("claude-plan-phase", "references/nested/deep.md", ""),
                ("claude-plan-phase", "references/symlink-escape.md", ""),
                ("claude-plan-phase", "references/missing.md", ""),
                ("claude-symlink-refs", "references/trick.md", ""),
                ("claude-symlink-owner", "references/escaped.md", ""),
                ("claude-plan-phase", "references/escaped.md", "../outside"),
            ):
                with self.subTest(skill=bad_skill, rel=bad_rel, owner=bad_owner):
                    ok, _ = self._linked_file_ships_directly(
                        packaged, bad_skill, bad_rel, bad_owner
                    )
                    self.assertFalse(ok, f"expected ({bad_skill!r}, {bad_rel!r}, {bad_owner!r}) to be rejected")

            # End-to-end extraction -> validation negative controls: escaping and
            # non-canonical Markdown links must be captured by `iter_skill_aux_links`
            # and rejected by `_linked_file_ships_directly` (agent-harness#1649).
            from phase_loop_runtime.build_bundle import iter_skill_aux_links

            for snippet, expected_rel in (
                ("[doc](../references/../SKILL.md)", "../references/../SKILL.md"),
                ("[doc](.././references/../SKILL.md)", ".././references/../SKILL.md"),
                ("[doc](./../references/../SKILL.md)", "./../references/../SKILL.md"),
                ("[doc](../references/ok.md)", "../references/ok.md"),
                ("Read `references/./ok.md`.", "references/./ok.md"),
                ("Read `references//ok.md`.", "references//ok.md"),
            ):
                with self.subTest(snippet=snippet):
                    extracted = iter_skill_aux_links(snippet)
                    self.assertEqual(extracted, [(expected_rel, "")])
                    ok, _ = self._linked_file_ships_directly(
                        packaged, "claude-plan-phase", expected_rel, ""
                    )
                    self.assertFalse(ok, f"expected extracted {expected_rel!r} to be rejected")

            # Explicit destinations with spaces or balanced parens must be extracted as
            # complete tokens so parity fails when the actual target is missing even if
            # a prefix file (`references/foo`) exists (agent-harness#1649).
            (active / "references" / "foo").write_text("prefix only\n", encoding="utf-8")
            for snippet, expected_rel in (
                ("[doc](<references/foo bar.md>)", "references/foo bar.md"),
                ("[doc](references/foo(bar).md)", "references/foo(bar).md"),
            ):
                with self.subTest(complete_dest=snippet):
                    self.assertEqual(iter_skill_aux_links(snippet), [(expected_rel, "")])
                    ok, _ = self._linked_file_ships_directly(
                        packaged, "claude-plan-phase", expected_rel, ""
                    )
                    self.assertFalse(ok, f"expected missing {expected_rel!r} to be rejected")

    def test_harness_only_references_do_not_leak_into_other_harnesses(self):
        """A reference only Claude's SKILL.md links ships in the claude overlay, not
        the shared base, so codex/gemini/opencode installs do not carry it."""
        self._require_sources()
        packaged = PKG / "src" / "phase_loop_runtime" / "skills_bundle"
        self.assertTrue((packaged / "claude-plan-phase" / "references").is_dir())
        self.assertFalse((COMMITTED_BUNDLE / "plan-phase" / "references").exists())
        for harness in ("codex", "gemini", "opencode"):
            with self.subTest(harness=harness):
                self.assertFalse((packaged / f"{harness}-plan-phase" / "references").exists())
        # A reference every harness links stays shared.
        for harness in SKILLS_SRC:
            with self.subTest(shared_for=harness):
                self.assertTrue(
                    (packaged / f"{harness}-task-contextualizer" / "references" / "task-templates.md").is_file()
                )

    def test_build_bundle_places_references_by_who_links_them(self):
        """Fixture: claude and codex each ship their own `references/own.md`, and
        claude ships `references/shared.md` that gemini also links. Each own.md lands
        in its harness overlay (neither is dropped); shared.md lands in the base."""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            for harness in SKILLS_SRC:
                skill = src / harness / f"{harness}-plan-phase"
                skill.mkdir(parents=True)
                body = f"---\nname: {harness}-plan-phase\n---\n"
                if harness in ("claude", "codex"):
                    body += "Read `references/own.md`.\n"
                    (skill / "references").mkdir()
                    (skill / "references" / "own.md").write_text(f"{harness} only\n", encoding="utf-8")
                if harness == "gemini":
                    body += "Read `references/shared.md`.\n"
                (skill / "SKILL.md").write_text(body, encoding="utf-8")
            (src / "claude" / "claude-plan-phase" / "references" / "shared.md").write_text("shared\n", encoding="utf-8")

            out = Path(td) / "out"
            build_bundle({h: src / h for h in SKILLS_SRC}, out, dry_run=False, apply=True, force=True)
            skill_out = out / "plan-phase"
            self.assertEqual((skill_out / "_overrides" / "claude" / "references" / "own.md").read_text(), "claude only\n")
            self.assertEqual((skill_out / "_overrides" / "codex" / "references" / "own.md").read_text(), "codex only\n")
            self.assertEqual((skill_out / "references" / "shared.md").read_text(), "shared\n")
            self.assertFalse((skill_out / "references" / "own.md").exists())

            # Placement flips on rebuild leave no stale copy (shared -> override -> shared).
            gemini_md = src / "gemini" / "gemini-plan-phase" / "SKILL.md"
            gemini_md.write_text("---\nname: gemini-plan-phase\n---\n", encoding="utf-8")
            build_bundle({h: src / h for h in SKILLS_SRC}, out, dry_run=False, apply=True, force=True)
            self.assertFalse((skill_out / "references" / "shared.md").exists())
            self.assertTrue((skill_out / "_overrides" / "claude" / "references" / "shared.md").is_file())
            gemini_md.write_text("---\nname: gemini-plan-phase\n---\nRead `references/shared.md`.\n", encoding="utf-8")
            build_bundle({h: src / h for h in SKILLS_SRC}, out, dry_run=False, apply=True, force=True)
            self.assertTrue((skill_out / "references" / "shared.md").is_file())
            self.assertFalse((skill_out / "_overrides" / "claude" / "references" / "shared.md").exists())

    def test_build_bundle_uses_parity_link_grammar_for_references_placement(self):
        """agent-harness#1649: raw substring hits (prefixed/suffixed/non-canonical paths or
        links attributed to a different installed skill) must not promote a harness-only
        reference into the shared base, while valid non-`.md` / uppercase-extension / `./` /
        self-owned links share and validate consistently."""
        from phase_loop_runtime.build_bundle import iter_skill_aux_links, linked_own_aux_paths

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            for harness in SKILLS_SRC:
                skill = src / harness / f"{harness}-plan-phase"
                skill.mkdir(parents=True)
                body = f"---\nname: {harness}-plan-phase\n---\n"
                if harness == "claude":
                    refs = skill / "references"
                    refs.mkdir()
                    for name in (
                        "cross-skill.md",
                        "cross-bare.md",
                        "cross-anchor.md",
                        "cross-title.md",
                        "cross-angle.md",
                        "prefixed.md",
                        "suffixed.md",
                        "parent-dir.md",
                        "dot-seg.md",
                        "double-slash.md",
                        "dot-rel.md",
                        "self-owned.md",
                        "notes.txt",
                        "UPPER.MD",
                        "LICENSE",
                        "cmd-ref.md",
                        "foo",
                        "foo bar.md",
                        "foo(bar).md",
                    ):
                        (refs / name).write_text(f"{name}\n", encoding="utf-8")
                    body += (
                        "Read `references/cross-skill.md`, `references/cross-bare.md`, "
                        "`references/cross-anchor.md`, `references/cross-title.md`, "
                        "`references/cross-angle.md`, `references/prefixed.md`, "
                        "`references/suffixed.md`, `references/parent-dir.md`, "
                        "`references/dot-seg.md`, `references/double-slash.md`, "
                        "`references/dot-rel.md`, `references/self-owned.md`, "
                        "`references/notes.txt`, `references/UPPER.MD`, `references/LICENSE`, "
                        "`references/cmd-ref.md`, `references/foo`, "
                        "`references/foo bar.md`, and `references/foo(bar).md`.\n"
                    )
                elif harness == "gemini":
                    body += (
                        "Read `references/cross-skill.md` from the installed `gemini-execute-detailed` directory.\n"
                        "Read references/cross-bare.md from the installed `gemini-execute-detailed` directory.\n"
                        "Read `references/cross-anchor.md#top%20sec` from the installed `gemini-execute-detailed` directory.\n"
                        "Read [titled](references/cross-title.md \"Guide\") from the installed `gemini-execute-detailed` directory.\n"
                        "Read [titled2](references/cross-title.md#sec 'Guide') from the installed `gemini-execute-detailed` directory.\n"
                        "Read [titled3](references/cross-title.md (Guide)) from the installed `gemini-execute-detailed` directory.\n"
                        "Read [angle](<references/cross-angle.md>) from the installed `gemini-execute-detailed` directory.\n"
                        "Read [angle2](<references/cross-angle.md#foo%20bar> \"T\") from the installed `gemini-execute-detailed` directory.\n"
                        "Ignore `my-references/prefixed.md` and `other/references/parent-dir.md` "
                        "and `../references/parent-dir.md` and `.././references/parent-dir.md`.\n"
                        "Ignore `references/suffixed.md.bak` and `references/suffixed.mdx` "
                        "and `references/suffixed.md+draft` and `references/suffixed.md/extra`.\n"
                        "Ignore non-canonical `references/./dot-seg.md` and `references//double-slash.md`.\n"
                        "Read [dot relative](./references/dot-rel.md#top).\n"
                        "Read [self](references/self-owned.md#sec \"Own\") from the installed `gemini-plan-phase` directory.\n"
                        "Read `references/notes.txt`, `references/UPPER.MD`, and [license](references/LICENSE).\n"
                        "Run `cat references/cmd-ref.md`.\n"
                        "Read [spaced](<references/foo bar.md>) and [parens](references/foo(bar).md).\n"
                    )
                (skill / "SKILL.md").write_text(body, encoding="utf-8")

            gemini_text = (src / "gemini" / "gemini-plan-phase" / "SKILL.md").read_text(encoding="utf-8")
            self.assertEqual(
                iter_skill_aux_links(gemini_text),
                [
                    (".././references/parent-dir.md", ""),
                    ("../references/parent-dir.md", ""),
                    ("references/./dot-seg.md", ""),
                    ("references//double-slash.md", ""),
                    ("references/LICENSE", ""),
                    ("references/UPPER.MD", ""),
                    ("references/cmd-ref.md", ""),
                    ("references/cross-anchor.md", "gemini-execute-detailed"),
                    ("references/cross-angle.md", "gemini-execute-detailed"),
                    ("references/cross-bare.md", "gemini-execute-detailed"),
                    ("references/cross-skill.md", "gemini-execute-detailed"),
                    ("references/cross-title.md", "gemini-execute-detailed"),
                    ("references/dot-rel.md", ""),
                    ("references/foo bar.md", ""),
                    ("references/foo(bar).md", ""),
                    ("references/notes.txt", ""),
                    ("references/self-owned.md", "gemini-plan-phase"),
                    ("references/suffixed.md+draft", ""),
                    ("references/suffixed.md.bak", ""),
                    ("references/suffixed.md/extra", ""),
                    ("references/suffixed.mdx", ""),
                ],
            )
            self.assertEqual(
                linked_own_aux_paths(gemini_text, skill_name="gemini-plan-phase"),
                {
                    "references/LICENSE",
                    "references/UPPER.MD",
                    "references/cmd-ref.md",
                    "references/dot-rel.md",
                    "references/foo bar.md",
                    "references/foo(bar).md",
                    "references/notes.txt",
                    "references/self-owned.md",
                    "references/suffixed.md+draft",
                    "references/suffixed.md.bak",
                    "references/suffixed.mdx",
                },
            )

            out = Path(td) / "out"
            build_bundle({h: src / h for h in SKILLS_SRC}, out, dry_run=False, apply=True, force=True)
            skill_out = out / "plan-phase"
            for harness_only in (
                "cross-skill.md",
                "cross-bare.md",
                "cross-anchor.md",
                "cross-title.md",
                "cross-angle.md",
                "prefixed.md",
                "suffixed.md",
                "parent-dir.md",
                "dot-seg.md",
                "double-slash.md",
                "foo",
            ):
                with self.subTest(harness_only=harness_only):
                    self.assertFalse((skill_out / "references" / harness_only).exists())
                    self.assertTrue((skill_out / "_overrides" / "claude" / "references" / harness_only).is_file())
            for shared in ("dot-rel.md", "self-owned.md", "notes.txt", "UPPER.MD", "LICENSE", "cmd-ref.md", "foo bar.md", "foo(bar).md"):
                with self.subTest(shared=shared):
                    self.assertTrue((skill_out / "references" / shared).is_file())
                    self.assertFalse((skill_out / "_overrides" / "claude" / "references" / shared).exists())

    def test_plan_phase_skills_publish_falsifier_grammar(self):
        from .proofgate_content_tdd_adapter import ProofgateMissingCapabilityError, guard_proofgate_nodeid, run_proofgate_contract
        nodeid = "phase-loop-runtime/tests/test_skills_canon_parity.py::SkillsCanonParityTest::test_plan_phase_skills_publish_falsifier_grammar"
        if not guard_proofgate_nodeid(nodeid):
            return

        def _contract():
            canonical_skills = [
                SKILLS_SRC["claude"] / "claude-plan-phase" / "SKILL.md",
                SKILLS_SRC["codex"] / "codex-plan-phase" / "SKILL.md",
                SKILLS_SRC["gemini"] / "gemini-plan-phase" / "SKILL.md",
                SKILLS_SRC["opencode"] / "opencode-plan-phase" / "SKILL.md",
            ]
            for spath in canonical_skills:
                if not spath.exists():
                    raise ProofgateMissingCapabilityError(f"Canonical skill source missing: {spath}")
                stxt = spath.read_text(encoding="utf-8")
                if "falsified by" not in stxt and "Falsifier:" not in stxt:
                    raise ProofgateMissingCapabilityError(f"Canonical skill source {spath.name} missing falsifier grammar")

            committed_plan_skill = COMMITTED_BUNDLE / "plan-phase" / "SKILL.md"
            if not committed_plan_skill.exists():
                raise FileNotFoundError("plan-phase SKILL.md missing from committed phase-loop-skills/")

            if not all(root.is_dir() for root in SKILLS_SRC.values()):
                raise FileNotFoundError("Missing canonical skills source directory root")

            with tempfile.TemporaryDirectory() as td:
                fresh_root = Path(td) / "phase-loop-skills"
                build_bundle(SKILLS_SRC, fresh_root, dry_run=False, apply=True, force=True)
                for gen_file in fresh_root.rglob("*"):
                    if gen_file.is_file() and "__pycache__" not in gen_file.parts and not gen_file.name.endswith(".pyc"):
                        rel = gen_file.relative_to(fresh_root)
                        com_file = COMMITTED_BUNDLE / rel
                        self.assertTrue(com_file.is_file(), f"Committed file missing for generated {rel}")
                        self.assertEqual(
                            gen_file.read_bytes(),
                            com_file.read_bytes(),
                            f"Generated and committed {rel} must have byte parity",
                        )

            txt = committed_plan_skill.read_text(encoding="utf-8")
            required_literals = [
                "Acceptance Criteria",
                "production construction site",
                "path-entered control",
            ]
            for lit in required_literals:
                self.assertIn(lit, txt, f"plan-phase SKILL.md missing required literal: {lit!r}")

            self.assertTrue("Falsifier:" in txt or "falsified by" in txt, "plan-phase SKILL.md missing item-leading falsifier grammar")

        run_proofgate_contract(nodeid, _contract)



if __name__ == "__main__":
    unittest.main()
