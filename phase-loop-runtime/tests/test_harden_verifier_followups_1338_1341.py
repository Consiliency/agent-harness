"""Regression tests for HARDEN verifier deferred board findings.

Covers Consiliency/agent-harness#1338, Consiliency/agent-harness#1339,
Consiliency/agent-harness#1340, and Consiliency/agent-harness#1341 without
modifying any path in verify_harden_evidence.FROZEN_SL0_PATHS.
"""

from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest


VERIFIER_REL = "phase-loop-runtime/scripts/verify_harden_evidence.py"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_verifier() -> Any:
    path = _repo_root() / VERIFIER_REL
    spec = importlib.util.spec_from_file_location("harden_verifier_followups", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return completed.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Harden Test")
    _git(repo, "config", "user.email", "harden-test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")


def _commit_files(repo: Path, message: str, files: dict[str, str]) -> str:
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _merge_unrelated_orphan_root_first_parent(
    repo: Path, second_parent: str, *, label: str
) -> tuple[str, str]:
    """Create a parentless orphan commit and merge second_parent as parent #2.

    The resulting merge descends from second_parent, while its --first-parent
    history from second_parent..merge includes the parentless orphan root.
    """
    tree = _git(repo, "rev-parse", f"{second_parent}^{{tree}}")
    orphan_root = _git(
        repo,
        "commit-tree",
        tree,
        "-m",
        f"unrelated orphan root ({label})",
    )
    merge_commit = _git(
        repo,
        "commit-tree",
        tree,
        "-p",
        orphan_root,
        "-p",
        second_parent,
        "-m",
        f"merge unrelated orphan root ({label})",
    )
    return orphan_root, merge_commit


def test_parentless_first_parent_commit_raises_evidence_error(
    tmp_path: Path,
) -> None:
    """Consiliency/agent-harness#1341: parentless commits raise EvidenceError, not IndexError."""
    V = _load_verifier()
    orphan_root_dir = tmp_path / "orphan-baseline"
    orphan_root_dir.mkdir()
    repo, reviewed, landing, verified, _expected = V._self_historical_baseline_chain(
        orphan_root_dir
    )
    orphan_root, orphan_merge = _merge_unrelated_orphan_root_first_parent(
        repo, landing, label="baseline-range"
    )
    assert V.commit_parents(repo, orphan_root, "orphan check") == ()

    with pytest.raises(V.EvidenceError, match="lacks a first parent"):
        V._first_parent(repo, orphan_root, "HARDEN historical baseline landing")

    # Point historical_input_commit at a commit whose first parent is orphan_merge
    # (which merges landing as parent #2 onto an unrelated parentless orphan_root).
    # Then landing..historical_parent under --first-parent walks through orphan_root,
    # reaching line-level first-parent indexing inside _historical_frozen_baseline.
    landing_tree = _git(repo, "rev-parse", f"{landing}^{{tree}}")
    historical_input = _git(
        repo,
        "commit-tree",
        landing_tree,
        "-p",
        orphan_merge,
        "-m",
        "historical input descending from orphan merge",
    )
    _git(repo, "checkout", "-q", verified)
    _git(
        repo,
        "merge",
        "--no-ff",
        "-s",
        "ours",
        "-q",
        "-m",
        "attach orphan-backed historical input",
        historical_input,
    )
    manifest = V.strict_json_loads(
        (repo / "plans/manifest.json").read_bytes(),
        "orphan-test manifest",
    )
    row = next(
        item for item in manifest["plans"] if item.get("phase_alias") == "HARDEN"
    )
    row["lifecycle"][0]["metadata"]["historical_input_commit"] = historical_input
    (repo / "plans/manifest.json").write_bytes(V.canonical_bytes(manifest))
    _git(repo, "add", "plans/manifest.json")
    _git(repo, "commit", "-q", "-m", "point historical_input_commit at orphan-backed merge")
    verified_with_orphan = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(
        V.EvidenceError,
        match="HARDEN historical baseline landing lacks a first parent",
    ):
        V._historical_frozen_baseline(
            repo,
            reviewed,
            landing,
            verified_with_orphan,
            set(V.FROZEN_SL0_PATHS),
        )


def test_hermetic_merge_base_ignores_forged_shallow_file(tmp_path: Path) -> None:
    """Consiliency/agent-harness#1338: merge-base runs through hermetic_git_authority."""
    V = _load_verifier()
    repo = tmp_path / "shallow-merge-base"
    _init_repo(repo)

    plan = "plans/phase-plan-v10-HARDEN.md"
    sl0 = "phase-loop-runtime/tests/test_sl0.py"
    sl4 = "phase-loop-runtime/tests/test_harden_evidence_producer.py"
    sl5 = "phase-loop-runtime/scripts/build_harden_evidence.py"
    plan_body = (
        "# HARDEN\n"
        "### SL-4\n"
        f"- **Owned files**: `{sl4}`\n"
        "### SL-5\n"
        f"- **Owned files**: `{sl5}`\n"
    )
    base = _commit_files(
        repo,
        "landing",
        {plan: plan_body, sl0: "def test_sl0(): pass\n", sl5: "VALUE = 0\n"},
    )
    _git(repo, "checkout", "-q", "-b", "sl4-branch", base)
    sl4_head = _commit_files(repo, "SL-4 producer tests", {sl4: "def test_sl4(): pass\n"})
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "-m", "Merge SL-4", "sl4-branch")
    sl4_landing = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-q", "-b", "sl5-candidate", sl4_landing)
    candidate = _commit_files(repo, "SL-5 candidate", {sl5: "VALUE = 1\n"})
    _git(repo, "checkout", "-q", "main")
    unrelated = _commit_files(repo, "unrelated main commit", {"README.md": "hello\n"})
    _git(repo, "merge", "--no-ff", "-q", "-m", "Merge SL-5 candidate", "sl5-candidate")
    canonical_main = _git(repo, "rev-parse", "HEAD")

    # Verify control without shallow file.
    expected_fork, expected_parent = V.canonical_candidate_fork(
        repo, candidate, canonical_main
    )
    assert expected_fork == sl4_landing
    assert expected_parent == unrelated
    V.validate_sl4_boundary(
        repo, base, expected_fork, canonical_main, candidate=candidate
    )

    # Forge a shallow boundary in the source repo at both candidate and sl4_head
    # so direct `git -C repo merge-base` cannot find a common ancestor.
    shallow_path = Path(V.git_scalar(repo, "rev-parse", "--git-path", "shallow"))
    if not shallow_path.is_absolute():
        shallow_path = repo / shallow_path
    shallow_path.write_text(f"{candidate}\n{sl4_head}\n", encoding="ascii")
    try:
        # Prove the shallow file genuinely breaks direct source-repo merge-base.
        with pytest.raises(V.EvidenceError):
            V.git_scalar(repo, "merge-base", candidate, unrelated)
        with pytest.raises(V.EvidenceError):
            V.git_scalar(repo, "merge-base", base, sl4_head)

        # Hermetic merge-base ignores the source repo's shallow boundary and
        # returns the exact unchanged fork and accepts the SL-4 boundary.
        fork_after, parent_after = V.canonical_candidate_fork(
            repo, candidate, canonical_main
        )
        assert fork_after == expected_fork
        assert parent_after == expected_parent
        V.validate_sl4_boundary(
            repo, base, fork_after, canonical_main, candidate=candidate
        )
    finally:
        shallow_path.unlink(missing_ok=True)


def test_repair_and_disposition_overlap_reports_overlap_diagnostic_first(
    tmp_path: Path,
) -> None:
    """Consiliency/agent-harness#1339: overlapping repair/disposition hits overlap diagnostic first."""
    V = _load_verifier()
    mixed_dir = tmp_path / "mixed-overlap"
    mixed_dir.mkdir()
    repo, reviewed, landing, verified, _paths = V._self_mixed_disposition_repair_chain(
        mixed_dir,
        mutation="overlapping-paths",
    )
    with pytest.raises(
        V.EvidenceError,
        match="HARDEN repair and disposition paths overlap",
    ):
        V._historical_frozen_baseline(
            repo,
            reviewed,
            landing,
            verified,
            set(V.FROZEN_SL0_PATHS),
        )


def test_registry_self_test_rejections_assert_diagnostics_and_survive_symlinked_tmpdir(
    tmp_path: Path,
) -> None:
    """Consiliency/agent-harness#1340: registry self-test cases pin diagnostics and handle symlinked TMPDIR."""
    verifier_path = _repo_root() / VERIFIER_REL
    tree = ast.parse(verifier_path.read_text(encoding="utf-8"), filename=VERIFIER_REL)

    registry_direct_calls: dict[str, bool] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "direct_rejected"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value.startswith("reuse-registry-")
        ):
            has_expected = len(node.args) >= 3 or any(
                kw.arg == "expected" and not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
                for kw in node.keywords
            )
            registry_direct_calls[node.args[0].value] = has_expected

    assert len(registry_direct_calls) >= 8
    missing_expected = [
        name for name, has_expected in sorted(registry_direct_calls.items()) if not has_expected
    ]
    assert missing_expected == [], f"registry direct_rejected cases missing expected=: {missing_expected}"

    # Verify a symlinked TMPDIR resolves cleanly inside self_test() so every
    # registry rejection reaches its named condition rather than failing early on
    # the symlinked TMPDIR component.
    real_tmp = tmp_path / "real-tmp"
    real_tmp.mkdir()
    link_tmp = tmp_path / "link-tmp"
    link_tmp.symlink_to(real_tmp, target_is_directory=True)
    assert link_tmp.is_symlink()

    probe = (
        "import os, tempfile\n"
        "from pathlib import Path\n"
        "import importlib.util\n"
        "spec = importlib.util.spec_from_file_location('vh', os.environ['VH_PATH'])\n"
        "V = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(V)\n"
        "with tempfile.TemporaryDirectory(prefix='symlink-tmpdir-') as tmp:\n"
        "    unresolved = Path(tmp) / 'registry.json'\n"
        "    resolved = Path(tmp).resolve(strict=True) / 'registry.json'\n"
        "    schema = {'schema': 'harden_evidence_registry.v1', 'evidence_ids': [], 'operation_nonces': []}\n"
        "    resolved.write_bytes(V.canonical_bytes(schema))\n"
        "    # Unresolved symlinked TMPDIR path is rejected up front by O_NOFOLLOW.\n"
        "    try:\n"
        "        V.claim_reuse_registry(unresolved, '1' * 64, {'2' * 64})\n"
        "    except V.EvidenceError as exc:\n"
        "        assert 'external reuse registry cannot record completion' in str(exc)\n"
        "    else:\n"
        "        raise AssertionError('unresolved symlinked TMPDIR path was accepted')\n"
        "    # Resolved canonical path succeeds cleanly.\n"
        "    V.claim_reuse_registry(resolved, '1' * 64, {'2' * 64})\n"
        "    # Parent traversal through resolved root hits the named traversal diagnostic.\n"
        "    try:\n"
        "        V.claim_reuse_registry(resolved.parent / 'sub' / '..' / 'registry.json', '3' * 64, {'4' * 64})\n"
        "    except V.EvidenceError as exc:\n"
        "        assert 'external reuse registry contains parent traversal' in str(exc)\n"
        "    else:\n"
        "        raise AssertionError('lexical parent traversal was accepted')\n"
    )
    env = dict(os.environ)
    env["TMPDIR"] = str(link_tmp)
    env["VH_PATH"] = str(verifier_path)
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
