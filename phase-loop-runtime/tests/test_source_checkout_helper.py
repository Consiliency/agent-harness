"""Regression tests for ``tests/source_checkout.py`` (Consiliency/agent-harness#2395)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

from source_checkout import is_source_checkout, packaged_skills_bundle_root


def test_is_source_checkout_distinguishes_source_tree_from_wheel_with_same_sparse_tree(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    # Stage a sparse skills-src directory identical to Gate A's clean room.
    sparse_skill = repo / "skills-src" / "codex" / "codex-execute-phase" / "SKILL.md"
    sparse_skill.parent.mkdir(parents=True, exist_ok=True)
    sparse_skill.write_text("# sparse fixture\n", encoding="utf-8")

    src_pkg_init = repo / "phase-loop-runtime" / "src" / "phase_loop_runtime" / "__init__.py"
    src_pkg_init.parent.mkdir(parents=True, exist_ok=True)
    src_pkg_init.write_text("", encoding="utf-8")

    wheel_pkg_init = (
        tmp_path
        / "venv"
        / "lib"
        / "python3.12"
        / "site-packages"
        / "phase_loop_runtime"
        / "__init__.py"
    )
    wheel_pkg_init.parent.mkdir(parents=True, exist_ok=True)
    wheel_pkg_init.write_text("", encoding="utf-8")

    monkeypatch.setitem(
        sys.modules,
        "phase_loop_runtime",
        SimpleNamespace(__file__=str(src_pkg_init)),
    )
    assert is_source_checkout(repo) is True
    assert packaged_skills_bundle_root() == src_pkg_init.parent / "skills_bundle"

    monkeypatch.setitem(
        sys.modules,
        "phase_loop_runtime",
        SimpleNamespace(__file__=str(wheel_pkg_init)),
    )
    assert is_source_checkout(repo) is False
    assert packaged_skills_bundle_root() == wheel_pkg_init.parent / "skills_bundle"
