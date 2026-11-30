"""Consiliency/agent-harness#2389: canonical POSIX repo-relative roadmap & control paths
on Windows, external Windows drive/UNC roadmap prompt alignment, strict relative-ref
normalization, and legacy backslash manifest/approval compatibility.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

from phase_loop_runtime.discovery import (
    _is_windows_repo_path,
    _relative_repo_path,
    _resolve_roadmap_ref,
    _state_roadmap_is_superseded,
    is_windows_drive_relative_or_root_only,
    manifest_backed_roadmap,
    manifest_plan_artifact,
    normalize_roadmap_ref,
    parse_plan_ownership,
    plan_artifact_diagnostic,
    roadmap_fingerprint,
    roadmap_repo_relative_path,
)
from phase_loop_runtime.prompts import _plan_execution_body
from phase_loop_runtime.runner import _classify_dirty_paths, _roadmap_ref_matches
from phase_loop_test_utils import make_repo, write_phase_plan


class _FakeWindowsPath(PureWindowsPath):
    """PureWindowsPath test double that supports `.expanduser()`, `.exists()`, `.resolve()`, and `.cwd()`."""

    @classmethod
    def cwd(cls) -> _FakeWindowsPath:
        return cls(r"C:\work\repo")

    def expanduser(self) -> _FakeWindowsPath:
        return self

    def exists(self) -> bool:
        return False

    def resolve(self) -> _FakeWindowsPath:
        return self


class _FakePosixPath(PurePosixPath):
    """PurePosixPath test double that supports `.resolve()` cross-platform (including on Windows)."""

    def resolve(self) -> _FakePosixPath:
        return self


def _write_manifest(repo: Path, entries: list[dict[str, object]]) -> Path:
    manifest_path = repo / "plans" / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    normalized_entries: list[dict[str, object]] = []
    for raw in entries:
        item = {
            "type": "phase",
            "created_at": "2026-11-30T00:00:00Z",
            "updated_at": "2026-11-30T00:00:00Z",
            "owner_skill": "codex-phase-planner",
            "if_gates_produced": [],
            "lanes": [],
            "lifecycle": [],
            **raw,
        }
        if item.get("status") == "approved":
            item["status"] = "committed"
        if isinstance(item.get("roadmap_ref"), dict):
            item["roadmap_ref"] = {
                "slug": "phase-plans-v1",
                "type": "roadmap",
                "status": "committed",
                **item["roadmap_ref"],
            }
        normalized_entries.append(item)
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "plans": normalized_entries}, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest_path


class RoadmapRelpathWindows2389Test(unittest.TestCase):
    def test_simulated_windows_relative_to_emits_posix_and_matches_written_plan(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(repo, "SLICE", roadmap)

            fake_repo = _FakeWindowsPath(r"C:\work\repo")
            fake_roadmap = _FakeWindowsPath(r"C:\work\repo\specs\phase-plans-v1.md")

            self.assertEqual(roadmap_repo_relative_path(fake_repo, fake_roadmap), "specs/phase-plans-v1.md")
            self.assertEqual(_relative_repo_path(fake_repo, fake_roadmap), "specs/phase-plans-v1.md")

            # Simulate Windows relative_to returning PureWindowsPath on a real repo/plan diagnostic check.
            real_relative_to = Path.relative_to

            def _win_relative_to(self_path: Path, other: Path, *args, **kwargs):
                rel = real_relative_to(self_path, other, *args, **kwargs)
                return PureWindowsPath(*rel.parts)

            with mock.patch.object(Path, "relative_to", _win_relative_to):
                self.assertEqual(roadmap_repo_relative_path(repo, roadmap), "specs/phase-plans-v1.md")
                self.assertIsNone(plan_artifact_diagnostic(repo, plan, roadmap, "SLICE"))

    def test_closeout_control_paths_are_posix_on_windows_and_match_git_dirty_paths(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            plan = write_phase_plan(
                repo,
                "SLICE",
                roadmap,
                body=(
                    "# SLICE\n\n"
                    "## Lanes\n\n"
                    "### Lane A - Work\n"
                    "- **Owned files**: `src/app.py`\n"
                ),
            )
            real_relative_to = Path.relative_to

            def _win_relative_to(self_path: Path, other: Path, *args, **kwargs):
                rel = real_relative_to(self_path, other, *args, **kwargs)
                return PureWindowsPath(*rel.parts)

            with mock.patch.object(Path, "relative_to", _win_relative_to):
                ownership = parse_plan_ownership(repo, roadmap, plan)
                self.assertIn("specs/phase-plans-v1.md", ownership.control_paths)
                self.assertIn(f"plans/{plan.name}", ownership.control_paths)
                self.assertTrue(ownership.matches("specs/phase-plans-v1.md"))
                self.assertTrue(ownership.matches(f"plans/{plan.name}"))

                classified = _classify_dirty_paths(
                    repo,
                    roadmap,
                    plan,
                    pre_launch_dirty_paths=[],
                    post_launch_dirty_paths=["specs/phase-plans-v1.md", f"plans/{plan.name}"],
                    current_phase="SLICE",
                )
                self.assertEqual(classified["unowned_dirty_paths"], [])
                self.assertIn("specs/phase-plans-v1.md", classified["phase_owned_dirty_paths"])
                self.assertIn(f"plans/{plan.name}", classified["phase_owned_dirty_paths"])

    def test_external_windows_drive_and_unc_roadmaps_align_prompt_and_diagnostic(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap_disk = repo / "specs" / "phase-plans-v1.md"
            rm_hash = roadmap_fingerprint(roadmap_disk)

            for external_str in (r"C:\shared\roadmap.md", r"\\server\share\roadmap.md"):
                fake_repo = _FakeWindowsPath(r"C:\work\repo")
                fake_external = _FakeWindowsPath(external_str)
                expected = roadmap_repo_relative_path(fake_repo, fake_external)
                self.assertEqual(expected, external_str)

                # Patch prompts.Path to _FakeWindowsPath so restoring Path(...).as_posix()
                # would convert backslashes to forward slashes and fail BOTH cases on Linux too.
                self.assertNotEqual(_FakeWindowsPath(external_str).as_posix(), external_str)
                with mock.patch(
                    "phase_loop_runtime.prompts.Path",
                    _FakeWindowsPath,
                ), mock.patch(
                    "phase_loop_runtime.prompts.roadmap_fingerprint",
                    return_value=rm_hash,
                ):
                    prompt = _plan_execution_body(fake_repo, fake_external, "SLICE")
                self.assertIn(f"Use `roadmap: {external_str}`", prompt)

                plan = repo / "plans" / "phase-plan-v1-SLICE.md"
                plan.parent.mkdir(parents=True, exist_ok=True)
                plan.write_text(
                    "---\n"
                    "phase_loop_plan_version: 1\n"
                    "phase: SLICE\n"
                    f"roadmap: {external_str}\n"
                    f"roadmap_sha256: {rm_hash}\n"
                    "---\n\n# SLICE\n",
                    encoding="utf-8",
                )
                with mock.patch(
                    "phase_loop_runtime.discovery.roadmap_repo_relative_path",
                    return_value=expected,
                ), mock.patch(
                    "phase_loop_runtime.discovery.roadmap_fingerprint",
                    return_value=rm_hash,
                ):
                    self.assertIsNone(plan_artifact_diagnostic(repo, plan, roadmap_disk, "SLICE"))

    def test_normalize_roadmap_ref_safety_and_missing_key_outcomes(self):
        # Relative Windows separators normalize to POSIX without stripping ./ or collapsing ..
        self.assertEqual(normalize_roadmap_ref(r"specs\phase-plans-v1.md"), "specs/phase-plans-v1.md")
        self.assertEqual(normalize_roadmap_ref(r".\specs\phase-plans-v1.md"), "./specs/phase-plans-v1.md")
        self.assertEqual(normalize_roadmap_ref(r"specs\..\specs\phase-plans-v1.md"), "specs/../specs/phase-plans-v1.md")

        # Anchored, drive-relative, root-only, and leading-dot-slash forms never become anchored.
        for preserved in (
            r"C:foo\bar.md",
            r"\foo\bar.md",
            r"C:\shared\roadmap.md",
            r"\\server\share\roadmap.md",
            "/abs/roadmap.md",
        ):
            self.assertEqual(normalize_roadmap_ref(preserved), preserved)
        self.assertEqual(normalize_roadmap_ref("./\\foo"), ".//foo")
        self.assertEqual(normalize_roadmap_ref(r".\C:foo"), "./C:foo")
        self.assertFalse(normalize_roadmap_ref("./\\foo").startswith("/"))
        self.assertFalse(normalize_roadmap_ref(r".\C:foo").startswith("C:"))

        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"
            rm_hash = roadmap_fingerprint(roadmap)
            plan = repo / "plans" / "phase-plan-v1-SLICE.md"
            plan.parent.mkdir(parents=True, exist_ok=True)

            # Missing roadmap frontmatter key still returns mismatched_roadmap_path (no TypeError).
            plan.write_text(
                "---\n"
                "phase_loop_plan_version: 1\n"
                "phase: SLICE\n"
                f"roadmap_sha256: {rm_hash}\n"
                "---\n\n# SLICE\n",
                encoding="utf-8",
            )
            self.assertEqual(plan_artifact_diagnostic(repo, plan, roadmap, "SLICE"), "mismatched_roadmap_path")

            # Legacy Windows relative roadmap frontmatter is accepted.
            plan.write_text(
                "---\n"
                "phase_loop_plan_version: 1\n"
                "phase: SLICE\n"
                "roadmap: specs\\phase-plans-v1.md\n"
                f"roadmap_sha256: {rm_hash}\n"
                "---\n\n# SLICE\n",
                encoding="utf-8",
            )
            self.assertIsNone(plan_artifact_diagnostic(repo, plan, roadmap, "SLICE"))

            # Discovery exact comparison rejects relative traversal (specs\..\specs\phase-plans-v1.md).
            plan.write_text(
                "---\n"
                "phase_loop_plan_version: 1\n"
                "phase: SLICE\n"
                "roadmap: specs\\..\\specs\\phase-plans-v1.md\n"
                f"roadmap_sha256: {rm_hash}\n"
                "---\n\n# SLICE\n",
                encoding="utf-8",
            )
            self.assertEqual(plan_artifact_diagnostic(repo, plan, roadmap, "SLICE"), "mismatched_roadmap_path")

            # Manifest entry with roadmap_ref=None is skipped cleanly without raising.
            plan_valid = write_phase_plan(repo, "SLICE", roadmap)
            _write_manifest(
                repo,
                [
                    {
                        "slug": "no-roadmap-ref",
                        "file": f"plans/{plan_valid.name}",
                        "phase_alias": "SLICE",
                        "status": "approved",
                        "updated_at": "2026-11-30T00:00:00Z",
                    }
                ],
            )
            manifest_plan, conflict = manifest_plan_artifact(repo, "SLICE", roadmap=roadmap)
            self.assertIsNone(manifest_plan)
            self.assertIsNone(conflict)

            # Manifest entry with traversal roadmap_ref is rejected; legacy backslash relative is accepted.
            _write_manifest(
                repo,
                [
                    {
                        "slug": "traversal-ref",
                        "file": f"plans/{plan_valid.name}",
                        "phase_alias": "SLICE",
                        "status": "approved",
                        "updated_at": "2026-11-30T00:00:00Z",
                        "roadmap_ref": {"file": r"specs\..\specs\phase-plans-v1.md"},
                    }
                ],
            )
            manifest_plan, _ = manifest_plan_artifact(repo, "SLICE", roadmap=roadmap)
            self.assertIsNone(manifest_plan)

            _write_manifest(
                repo,
                [
                    {
                        "slug": "legacy-win-ref",
                        "file": f"plans/{plan_valid.name}",
                        "phase_alias": "SLICE",
                        "status": "approved",
                        "updated_at": "2026-11-30T00:00:00Z",
                        "roadmap_ref": {"file": r"specs\phase-plans-v1.md"},
                    }
                ],
            )
            manifest_plan, conflict = manifest_plan_artifact(repo, "SLICE", roadmap=roadmap)
            self.assertEqual(manifest_plan, plan_valid.resolve())
            self.assertIsNone(conflict)

    def test_approval_matching_traversal_and_windows_drive_relative_or_root_only_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            repo = make_repo(Path(td))
            roadmap = repo / "specs" / "phase-plans-v1.md"

            # POSIX repo: accepts legacy backslash relative, ./ relative, and intentional resolve() traversal;
            # accepts POSIX absolute path; rejects Windows drive-relative and backslash root-only refs.
            self.assertTrue(_roadmap_ref_matches(repo, roadmap, r"specs\phase-plans-v1.md"))
            self.assertTrue(_roadmap_ref_matches(repo, roadmap, r".\specs\phase-plans-v1.md"))
            self.assertTrue(_roadmap_ref_matches(repo, roadmap, r"specs\..\specs\phase-plans-v1.md"))
            self.assertTrue(_roadmap_ref_matches(repo, roadmap, str(roadmap.resolve())))
            self.assertFalse(_roadmap_ref_matches(repo, roadmap, r"C:specs\phase-plans-v1.md"))
            self.assertFalse(_roadmap_ref_matches(repo, roadmap, r"\specs\phase-plans-v1.md"))

            # Double-leading-slash POSIX repo path must still be classified as POSIX, NOT Windows UNC.
            self.assertFalse(_is_windows_repo_path(PurePosixPath("//tmp/project")))
            fake_double_slash_repo = _FakePosixPath("//tmp/project")
            fake_abs_roadmap = _FakePosixPath("/abs/roadmap.md")
            self.assertFalse(_is_windows_repo_path(fake_double_slash_repo))
            self.assertTrue(_roadmap_ref_matches(fake_double_slash_repo, fake_abs_roadmap, "/abs/roadmap.md"))
            self.assertEqual(_resolve_roadmap_ref(fake_double_slash_repo, "/abs/roadmap.md"), fake_abs_roadmap)
            if os.name != "nt":
                double_slash_repo = Path("//" + str(repo.resolve()).lstrip("/"))
                self.assertFalse(_is_windows_repo_path(double_slash_repo))
                self.assertTrue(_roadmap_ref_matches(double_slash_repo, roadmap, str(roadmap.resolve())))
                self.assertEqual(_resolve_roadmap_ref(double_slash_repo, str(roadmap.resolve())), roadmap.resolve())

        # Windows repo flavor: verify same-drive C:specs\..., \repo\..., and /repo/... are rejected BEFORE resolve().
        win_repo = _FakeWindowsPath(r"C:\repo")
        win_roadmap = _FakeWindowsPath(r"C:\repo\specs\phase-plans-v1.md")
        win_root_repo = _FakeWindowsPath("C:\\")
        win_root_roadmap = _FakeWindowsPath(r"C:\specs\phase-plans-v1.md")

        # Confirm Python's PureWindowsPath join would have matched without our explicit guard:
        self.assertEqual(win_repo / r"C:specs\phase-plans-v1.md", win_roadmap)
        self.assertEqual(win_repo / "/repo/specs/phase-plans-v1.md", win_roadmap)
        self.assertEqual(win_root_repo / r"\specs\phase-plans-v1.md", win_root_roadmap)

        self.assertTrue(_is_windows_repo_path(win_repo))
        self.assertTrue(is_windows_drive_relative_or_root_only(r"C:specs\phase-plans-v1.md", windows_repo=True))
        self.assertTrue(is_windows_drive_relative_or_root_only(r"\specs\phase-plans-v1.md", windows_repo=True))
        self.assertTrue(is_windows_drive_relative_or_root_only("/repo/specs/phase-plans-v1.md", windows_repo=True))
        self.assertFalse(is_windows_drive_relative_or_root_only("/abs/roadmap.md", windows_repo=False))
        self.assertFalse(is_windows_drive_relative_or_root_only(r"C:\repo\specs\phase-plans-v1.md", windows_repo=True))
        self.assertFalse(is_windows_drive_relative_or_root_only(r"\\server\share\roadmap.md", windows_repo=True))
        self.assertFalse(is_windows_drive_relative_or_root_only("//server/share/roadmap.md", windows_repo=True))

        # Rejected before joining/resolving on Windows repos:
        self.assertFalse(_roadmap_ref_matches(win_repo, win_roadmap, r"C:specs\phase-plans-v1.md"))
        self.assertFalse(_roadmap_ref_matches(win_repo, win_roadmap, r"\repo\specs\phase-plans-v1.md"))
        self.assertFalse(_roadmap_ref_matches(win_repo, win_roadmap, "/repo/specs/phase-plans-v1.md"))
        self.assertFalse(_roadmap_ref_matches(win_root_repo, win_root_roadmap, r"\specs\phase-plans-v1.md"))
        self.assertIsNone(_resolve_roadmap_ref(win_repo, r"C:specs\phase-plans-v1.md"))
        self.assertIsNone(_resolve_roadmap_ref(win_repo, r"\repo\specs\phase-plans-v1.md"))
        self.assertIsNone(_resolve_roadmap_ref(win_repo, "/repo/specs/phase-plans-v1.md"))

        # Accepted on Windows repos: fully qualified drive-absolute (backslash & forward-slash), UNC, and relative:
        self.assertTrue(_roadmap_ref_matches(win_repo, win_roadmap, r"C:\repo\specs\phase-plans-v1.md"))
        self.assertTrue(_roadmap_ref_matches(win_repo, win_roadmap, "C:/repo/specs/phase-plans-v1.md"))
        self.assertEqual(_resolve_roadmap_ref(win_repo, "C:/repo/specs/phase-plans-v1.md"), win_roadmap)
        self.assertTrue(_roadmap_ref_matches(win_repo, win_roadmap, r"specs\phase-plans-v1.md"))
        self.assertTrue(_roadmap_ref_matches(win_repo, win_roadmap, "specs/phase-plans-v1.md"))
        unc_roadmap = _FakeWindowsPath(r"\\server\share\roadmap.md")
        self.assertTrue(_roadmap_ref_matches(win_repo, unc_roadmap, r"\\server\share\roadmap.md"))
        self.assertEqual(_resolve_roadmap_ref(win_repo, "//server/share/roadmap.md"), unc_roadmap)

    def test_legacy_backslash_manifest_roadmap_selection_containment_and_superseded_check(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = make_repo(root / "repo")
            roadmap = repo / "specs" / "phase-plans-v1.md"
            write_phase_plan(repo, "SLICE", roadmap)
            outside = root / "outside.md"
            outside.write_text("# Outside\n", encoding="utf-8")

            # 1. manifest_backed_roadmap selects legacy backslash repo-relative entry.
            _write_manifest(
                repo,
                [
                    {
                        "slug": "active-win-ref",
                        "file": "plans/phase-plan-v1-SLICE.md",
                        "phase_alias": "SLICE",
                        "status": "approved",
                        "updated_at": "2026-11-30T00:00:00Z",
                        "roadmap_ref": {"file": r"specs\phase-plans-v1.md"},
                    }
                ],
            )
            self.assertEqual(manifest_backed_roadmap(repo), roadmap.resolve())
            self.assertFalse(_state_roadmap_is_superseded(repo, roadmap))

            # 2. Containment check still rejects ..\outside.md.
            _write_manifest(
                repo,
                [
                    {
                        "slug": "escape-ref",
                        "file": "plans/phase-plan-v1-SLICE.md",
                        "phase_alias": "SLICE",
                        "status": "approved",
                        "updated_at": "2026-11-30T00:00:00Z",
                        "roadmap_ref": {"file": r"..\outside.md"},
                    }
                ],
            )
            self.assertIsNone(manifest_backed_roadmap(repo))

            # 3. Retired-roadmap check catches legacy backslash entry.
            _write_manifest(
                repo,
                [
                    {
                        "slug": "retired-win-ref",
                        "file": "plans/phase-plan-v1-SLICE.md",
                        "phase_alias": "SLICE",
                        "status": "completed",
                        "updated_at": "2026-11-30T00:00:00Z",
                        "roadmap_ref": {"file": r"specs\phase-plans-v1.md"},
                    }
                ],
            )
            self.assertTrue(_state_roadmap_is_superseded(repo, roadmap))


if __name__ == "__main__":
    unittest.main()
