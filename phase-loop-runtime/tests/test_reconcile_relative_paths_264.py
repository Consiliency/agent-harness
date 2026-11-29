"""Cross-CWD regression tests for Consiliency/agent-harness#264.

Pins the main-loop event-attribution path (shipped in 59e9a4779):
- ``runtime_paths.roadmap_paths_match`` rejects relative ``stored_repo`` / ``stored_roadmap``
  values CWD-independently while preserving ah#85(C) absolute-path relocation matching.
- ``reconcile._normalize_automation_event`` anchors relative ``automation.artifact`` paths
  to ``repo.resolve()`` (never process CWD) and refuses paths escaping ``repo.resolve()``.
- End-to-end ``reconcile()`` ignores forged bare-relative events from any CWD and normalizes
  valid repo-relative automation events identically from inside or outside the repo root.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from phase_loop_runtime.events import append_payload
from phase_loop_runtime.models import utc_now
from phase_loop_runtime.provenance import event_provenance
from phase_loop_runtime.reconcile import _normalize_automation_event, reconcile
from phase_loop_runtime.runtime_paths import roadmap_paths_match
from phase_loop_test_utils import make_repo, write_phase_plan


def _setup_repo_and_outside(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    repo = make_repo(tmp_path / "repo")
    roadmap = repo / "specs" / "phase-plans-v1.md"
    plan = write_phase_plan(repo, "RUNNER", roadmap)
    outside = tmp_path / "outside"
    outside.mkdir()
    return repo, roadmap, plan, outside


@pytest.mark.parametrize(
    ("stored_repo", "stored_roadmap"),
    [
        (".", "specs/phase-plans-v1.md"),
        ("./", "specs/phase-plans-v1.md"),
        ("repo", "repo/specs/phase-plans-v1.md"),
        ("~/repo", "~/repo/specs/phase-plans-v1.md"),
    ],
)
def test_roadmap_paths_match_rejects_relative_stored_paths_from_every_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored_repo: str,
    stored_roadmap: str,
) -> None:
    repo, roadmap, _plan, outside = _setup_repo_and_outside(tmp_path)

    for cwd in (repo, outside):
        monkeypatch.chdir(cwd)
        assert roadmap_paths_match(stored_repo, stored_roadmap, repo, roadmap) == (False, False)


def test_roadmap_paths_match_rejects_half_relative_pairs_and_preserves_relocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, _plan, outside = _setup_repo_and_outside(tmp_path)
    other_repo = make_repo(tmp_path / "relocated")
    other_roadmap = other_repo / "specs" / "phase-plans-v1.md"

    for cwd in (repo, outside):
        monkeypatch.chdir(cwd)
        # Absolute stored_repo with relative stored_roadmap -> fail closed.
        assert roadmap_paths_match(str(repo), "specs/phase-plans-v1.md", repo, roadmap) == (
            False,
            False,
        )
        # Relative/empty/malformed stored_repo with ACTIVE absolute roadmap -> fail closed.
        assert roadmap_paths_match(".", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match("./repo", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match("", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match(None, str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match("/a/re\x00po", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match(str(roadmap / "child"), str(roadmap), repo, roadmap) == (
            False,
            False,
        )
        # Valid directory `..` traversal must still match (both stored_repo and stored_roadmap).
        assert roadmap_paths_match(f"{repo / 'specs'}/..", str(roadmap), repo, roadmap) == (
            True,
            False,
        )
        assert roadmap_paths_match(
            str(repo), f"{repo / 'specs'}/../specs/phase-plans-v1.md", repo, roadmap
        ) == (True, False)
        # Trailing `/` or `/.` on a regular file is ENOTDIR (must not be erased by Path normalization).
        assert roadmap_paths_match(f"{roadmap}/.", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match(str(repo), f"{roadmap}/", repo, roadmap) == (False, False)
        # Parent-traversal (`..`) through an existing regular file must fail closed on all
        # Python versions (Python 3.12 `resolve(strict=True)` collapses `file/..` without ENOTDIR).
        assert roadmap_paths_match(f"{roadmap}/..", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match(
            str(repo), f"{roadmap}/../{roadmap.name}", repo, roadmap
        ) == (False, False)
        # Missing component + `..` backtracking (into regular file or back to active roadmap)
        # must fail closed rather than collapsing through unresolved components.
        missing_then_notdir = (
            f"{repo.parent / 'missing-root'}/../{repo.name}/specs/phase-plans-v1.md/child"
        )
        assert roadmap_paths_match(missing_then_notdir, str(roadmap), repo, roadmap) == (
            False,
            False,
        )
        missing_backtrack_to_roadmap = (
            f"{repo.parent / 'missing-root'}/../{repo.name}/specs/phase-plans-v1.md"
        )
        assert roadmap_paths_match(str(repo), missing_backtrack_to_roadmap, repo, roadmap) == (
            False,
            False,
        )
        missing_through_file_to_roadmap = (
            f"{repo.parent / 'missing-root'}/../{repo.name}/specs/phase-plans-v1.md"
            f"/../phase-plans-v1.md"
        )
        assert roadmap_paths_match(str(repo), missing_through_file_to_roadmap, repo, roadmap) == (
            False,
            False,
        )
        assert roadmap_paths_match(str(repo / ("a" * 300)), str(roadmap), repo, roadmap) == (
            False,
            False,
        )
        # Unpaired UTF-16 surrogates (high U+D800 and low U+DCFF) must fail closed without raising.
        assert roadmap_paths_match("/a/\ud800repo", str(roadmap), repo, roadmap) == (False, False)
        assert roadmap_paths_match("/nonexistent/\udcff", str(roadmap), repo, roadmap) == (
            False,
            False,
        )
        assert roadmap_paths_match(str(repo), "/a/\ud800roadmap.md", repo, roadmap) == (
            False,
            False,
        )
        assert roadmap_paths_match(str(repo), "/nonexistent/\udcff.md", repo, roadmap) == (
            False,
            False,
        )
        # Nonexistent old root for relocation still resolves cleanly (ah#85C), including
        # valid `..` traversal through a still-existing directory ahead of the deleted checkout.
        ghost_repo = tmp_path / "deleted-old-root"
        ghost_roadmap = ghost_repo / "specs" / "phase-plans-v1.md"
        assert roadmap_paths_match(str(ghost_repo), str(ghost_roadmap), repo, roadmap) == (
            True,
            True,
        )
        hop_dir = tmp_path / "hop"
        hop_dir.mkdir(exist_ok=True)
        hop_old_repo = f"{hop_dir}/../deleted-old-root"
        hop_old_roadmap = f"{hop_dir}/../deleted-old-root/specs/phase-plans-v1.md"
        assert roadmap_paths_match(hop_old_repo, hop_old_roadmap, repo, roadmap) == (True, True)
        # Relative stored_repo with a DIFFERENT absolute stored_roadmap -> fail closed.
        assert roadmap_paths_match(".", str(other_roadmap), repo, roadmap) == (False, False)
        # ah#85(C) positive controls: absolute same-root and absolute relocated root stay intact.
        assert roadmap_paths_match(str(repo), str(roadmap), repo, roadmap) == (True, False)
        assert roadmap_paths_match(str(other_repo), str(other_roadmap), repo, roadmap) == (
            True,
            True,
        )


def test_roadmap_paths_match_rejects_malformed_and_dangling_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, _plan, outside = _setup_repo_and_outside(tmp_path)
    bad_file_link = tmp_path / "bad-file-link"
    dangling_repo_link = tmp_path / "dangling-repo-link"
    try:
        bad_file_link.symlink_to(f"{roadmap}/../{roadmap.name}")
        dangling_repo_link.symlink_to(f"{tmp_path / 'missing-dir'}/../old-root")
    except OSError:
        pytest.skip("symlinks unavailable on this platform")

    for cwd in (repo, outside):
        monkeypatch.chdir(cwd)
        assert roadmap_paths_match(str(repo), str(bad_file_link), repo, roadmap) == (False, False)
        assert roadmap_paths_match(
            str(dangling_repo_link),
            str(dangling_repo_link / "specs" / "phase-plans-v1.md"),
            repo,
            roadmap,
        ) == (False, False)


def test_reconcile_ignores_relative_stored_repo_even_with_active_absolute_roadmap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, _plan, outside = _setup_repo_and_outside(tmp_path)
    prov = event_provenance(roadmap, "RUNNER")
    append_payload(
        repo,
        {
            "timestamp": utc_now(),
            "repo": ".",
            "roadmap": str(roadmap),
            "phase": "RUNNER",
            "action": "execute",
            "status": "complete",
            "source": "manual",
            "schema_version": 2,
            **prov,
        },
        roadmap=roadmap,
    )

    monkeypatch.chdir(repo)
    from_repo = reconcile(repo, roadmap, read_only=True)
    monkeypatch.chdir(outside)
    from_outside = reconcile(repo, roadmap, read_only=True)

    assert from_repo.phases.get("RUNNER") == "planned"
    assert from_outside.phases.get("RUNNER") == "planned"
    assert from_repo == from_outside


def test_reconcile_ignores_forged_relative_event_paths_regardless_of_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, _plan, outside = _setup_repo_and_outside(tmp_path)
    prov = event_provenance(roadmap, "RUNNER")
    append_payload(
        repo,
        {
            "timestamp": utc_now(),
            "repo": ".",
            "roadmap": "specs/phase-plans-v1.md",
            "phase": "RUNNER",
            "action": "execute",
            "status": "complete",
            "source": "manual",
            "schema_version": 2,
            **prov,
        },
        roadmap=roadmap,
    )

    monkeypatch.chdir(repo)
    from_repo = reconcile(repo, roadmap, read_only=True)
    monkeypatch.chdir(outside)
    from_outside = reconcile(repo, roadmap, read_only=True)

    assert from_repo.phases.get("RUNNER") == "planned"
    assert from_outside.phases.get("RUNNER") == "planned"
    assert from_repo == from_outside


def test_reconcile_preserves_absolute_relocated_event_attribution_from_every_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, _plan, outside = _setup_repo_and_outside(tmp_path)
    other_repo = make_repo(tmp_path / "moved-from")
    other_roadmap = other_repo / "specs" / "phase-plans-v1.md"
    prov = event_provenance(roadmap, "RUNNER")
    append_payload(
        repo,
        {
            "timestamp": utc_now(),
            "repo": str(other_repo),
            "roadmap": str(other_roadmap),
            "phase": "RUNNER",
            "action": "execute",
            "status": "complete",
            "source": "manual",
            "schema_version": 2,
            **prov,
        },
        roadmap=roadmap,
    )

    monkeypatch.chdir(repo)
    from_repo = reconcile(repo, roadmap, read_only=True)
    monkeypatch.chdir(outside)
    from_outside = reconcile(repo, roadmap, read_only=True)

    assert from_repo.phases.get("RUNNER") == "complete"
    assert from_outside.phases.get("RUNNER") == "complete"
    assert from_repo == from_outside


def test_normalize_automation_event_anchors_relative_artifact_to_repo_not_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, plan, outside = _setup_repo_and_outside(tmp_path)
    # Place a decoy file with the same relative path inside `outside` to verify CWD is ignored.
    decoy_plan = outside / "plans" / plan.name
    decoy_plan.parent.mkdir(parents=True)
    decoy_plan.write_text("# decoy\n", encoding="utf-8")

    prov = event_provenance(roadmap, "RUNNER")
    roadmap_sha = prov["roadmap_sha256"]
    phase_shas = {"RUNNER": prov["phase_sha256"]}
    raw_event = {
        "timestamp": "2026-07-21T00:00:00Z",
        "source": "manual",
        "automation": {
            "status": "complete",
            "artifact": f"plans/{plan.name}",
        },
    }

    monkeypatch.chdir(repo)
    norm_from_repo = _normalize_automation_event(repo, roadmap, raw_event, roadmap_sha, phase_shas)
    monkeypatch.chdir(outside)
    norm_from_outside = _normalize_automation_event(
        repo, roadmap, raw_event, roadmap_sha, phase_shas
    )

    assert norm_from_repo == norm_from_outside
    assert norm_from_repo["phase"] == "RUNNER"
    assert norm_from_repo["status"] == "complete"
    assert norm_from_repo["schema_version"] == 2
    assert norm_from_repo["repo"] == str(repo)
    assert norm_from_repo["roadmap"] == str(roadmap)


def test_normalize_automation_event_rejects_relative_escape_outside_repo_from_every_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, plan, outside = _setup_repo_and_outside(tmp_path)
    escaped_plan = outside / "plans" / plan.name
    escaped_plan.parent.mkdir(parents=True)
    escaped_plan.write_text(plan.read_text(encoding="utf-8"), encoding="utf-8")

    prov = event_provenance(roadmap, "RUNNER")
    roadmap_sha = prov["roadmap_sha256"]
    phase_shas = {"RUNNER": prov["phase_sha256"]}
    escaped_rel = os.path.relpath(escaped_plan, repo)
    assert (repo / escaped_rel).resolve() == escaped_plan.resolve()
    escape_event = {
        "timestamp": "2026-07-21T00:00:00Z",
        "source": "manual",
        "automation": {
            "status": "complete",
            "artifact": escaped_rel,
        },
    }

    for cwd in (repo, outside):
        monkeypatch.chdir(cwd)
        result = _normalize_automation_event(repo, roadmap, escape_event, roadmap_sha, phase_shas)
        assert result == escape_event
        assert "phase" not in result


def test_reconcile_automation_relative_artifact_is_cwd_independent_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, roadmap, plan, outside = _setup_repo_and_outside(tmp_path)
    append_payload(
        repo,
        {
            "timestamp": "2026-07-21T00:00:00Z",
            "source": "manual",
            "automation": {
                "status": "complete",
                "artifact": f"plans/{plan.name}",
            },
        },
        roadmap=roadmap,
    )

    monkeypatch.chdir(repo)
    from_repo = reconcile(repo, roadmap, read_only=True)
    monkeypatch.chdir(outside)
    from_outside = reconcile(repo, roadmap, read_only=True)

    assert from_repo.phases.get("RUNNER") == "complete"
    assert from_outside.phases.get("RUNNER") == "complete"
    assert from_repo == from_outside
