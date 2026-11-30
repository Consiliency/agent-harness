"""Shared layout helpers for distinguishing source-tree runs from Gate A wheel clean rooms.

Keying skips on ``phase_loop_runtime.__file__`` rather than ``path.is_dir()`` ensures:
- Source-checkout CI (``pytest (py3.12)``) never silently skips when a repo file or
  committed bundle directory is missing.
- Gate A standalone-from-wheel runs (which stage a sparse ``skills-src/`` tree while
  importing ``phase_loop_runtime`` from an installed wheel) skip repo-only assertions
  while keeping every wheel/packaged-bundle assertion active.
"""
from __future__ import annotations

from pathlib import Path


def is_source_checkout(repo_root: Path | None = None) -> bool:
    """True iff ``phase_loop_runtime`` is imported from ``<repo>/phase-loop-runtime/src``."""
    import phase_loop_runtime

    root = (
        Path(__file__).resolve().parents[2]
        if repo_root is None
        else Path(repo_root).resolve()
    )
    return Path(phase_loop_runtime.__file__).resolve().is_relative_to(
        root / "phase-loop-runtime" / "src"
    )


def packaged_skills_bundle_root() -> Path:
    """Return the ``skills_bundle`` directory shipped inside the imported ``phase_loop_runtime``."""
    import phase_loop_runtime

    return Path(phase_loop_runtime.__file__).resolve().parent / "skills_bundle"
