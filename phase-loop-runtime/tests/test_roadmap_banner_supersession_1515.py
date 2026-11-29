"""Regression tests for Consiliency/agent-harness#1515:
supersession banner patterns accept any ``specs/phase-plans-v<N>.md`` successor
(positive integer N) without pinning repository-specific roadmap versions in product code."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from phase_loop_runtime import roadmap_lint


def _doc(banner: str) -> str:
    return f"# Roadmap\n\n{banner}\n\n## Body\n"


@pytest.mark.parametrize(
    "banner",
    [
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v1.md` (2026-10-11)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v2.md` (2026-10-11)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v10.md` (2026-07-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v11.md` (2026-10-08)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v12.md` (2026-11-04)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v99.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED into `specs/phase-plans-v10.md` (assessed 2026-07-29; corrected after CR)",
        "> # SUPERSEDED — ABSORBED into `specs/phase-plans-v14.md` (assessed 2026-11-29; corrected after CR)",
    ],
)
def test_supersession_banner_accepts_any_positive_integer_successor(banner: str) -> None:
    assert (
        roadmap_lint.parse_roadmap_banner_status(_doc(banner), "specs/phase-plans-v1.md")
        == "superseded"
    )


@pytest.mark.parametrize(
    "banner",
    [
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v0.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v01.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v1a.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v12-extra.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `../specs/phase-plans-v12.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/sub/phase-plans-v12.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v12.md` (2026-02-30)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v12.md` (2026-11-29) — ACTIVE",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v1\u0662.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v1\uff12.md` (2026-11-29)",
        "> # SUPERSEDED — ABSORBED into `specs/phase-plans-v0.md` (assessed 2026-11-29; corrected after CR)",
        "> # SUPERSEDED — ABSORBED into `specs/phase-plans-v1\u0662.md` (assessed 2026-11-29; corrected after CR)",
        "> # SUPERSEDED — ABSORBED into `specs/phase-plans-v1\uff12.md` (assessed 2026-11-29; corrected after CR)",
    ],
)
def test_supersession_banner_rejects_malformed_or_noncanonical_successor(banner: str) -> None:
    with pytest.raises(roadmap_lint.RoadmapStatusError):
        roadmap_lint.parse_roadmap_banner_status(_doc(banner), "specs/phase-plans-v1.md")


def test_banner_patterns_do_not_pin_repo_specific_roadmap_versions() -> None:
    superseded_patterns = [
        pattern.pattern
        for status, pattern in roadmap_lint._BANNER_PATTERNS
        if status == "superseded"
    ]
    assert superseded_patterns
    for raw in superseded_patterns:
        assert "phase-plans-v10" not in raw
        assert "phase-plans-v11" not in raw


def test_status_coherence_accepts_superseded_roadmap_pointing_to_future_version(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    specs = repo / "specs"
    specs.mkdir(parents=True)
    (specs / "phase-plans-v1.md").write_text(
        _doc("> # SUPERSEDED — ABSORBED INTO `specs/phase-plans-v12.md` (2026-11-29)"),
        encoding="utf-8",
    )
    (specs / "phase-plans-v12.md").write_text(
        _doc("> **Status (2026-11-29): ACTIVE — created this date, nothing executed yet.**"),
        encoding="utf-8",
    )
    (specs / "roadmap-status.json").write_text(
        json.dumps(
            {
                "schema": "roadmap_status_manifest.v1",
                "selected_roadmap": "specs/phase-plans-v12.md",
                "roadmaps": [
                    {"path": "specs/phase-plans-v1.md", "status": "superseded"},
                    {"path": "specs/phase-plans-v12.md", "status": "active"},
                ],
            }
        ),
        encoding="utf-8",
    )
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.email", "test@example.invalid"),
        ("config", "user.name", "Test"),
        ("config", "commit.gpgsign", "false"),
        ("add", "."),
        ("commit", "-q", "-m", "init"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    data = roadmap_lint.validate_roadmap_status_coherence(repo, required=True)
    assert data is not None
    assert data["selected_roadmap"] == "specs/phase-plans-v12.md"
    assert {entry["path"]: entry["status"] for entry in data["roadmaps"]} == {
        "specs/phase-plans-v1.md": "superseded",
        "specs/phase-plans-v12.md": "active",
    }
    assert roadmap_lint.declared_active_roadmap(repo) == (specs / "phase-plans-v12.md").resolve()
