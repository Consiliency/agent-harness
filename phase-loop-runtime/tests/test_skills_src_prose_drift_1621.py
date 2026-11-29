"""Regression tests for Consiliency/agent-harness#1621.

Guard against dead documentation links and wrong installer paths in both
``skills-src/`` / ``phase-loop-skills/`` (in source checkouts) and the
packaged ``skills_bundle/`` (including standalone-from-wheel Gate A runs):
- no references to nonexistent ``docs/phase-loop/branchgov-preflight.md`` or
  ``docs/phase-loop/runtime-boundary.md``;
- no references to ``scripts/install-agent-harness.sh`` (the script lives at
  repo root ``install-agent-harness.sh``);
- every literal ``docs/phase-loop/<name>.md`` citation in ``skills-src/``
  and ``phase-loop-skills/`` resolves to an existing file in ``docs/phase-loop/``.
"""
from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SKILLS_SRC = _REPO_ROOT / "skills-src"
_PHASE_LOOP_SKILLS = _REPO_ROOT / "phase-loop-skills"
_DOCS_PHASE_LOOP = _REPO_ROOT / "docs" / "phase-loop"

_FORBIDDEN_SNIPPETS = (
    "docs/phase-loop/branchgov-preflight.md",
    "docs/phase-loop/runtime-boundary.md",
    "scripts/install-agent-harness.sh",
)

_DOCS_PHASE_LOOP_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(docs/phase-loop/[A-Za-z0-9._-]+\.md)"
)


def _iter_packaged_skill_texts():
    root = resources.files("phase_loop_runtime").joinpath("skills_bundle")
    stack = [root]
    while stack:
        node = stack.pop()
        if node.is_dir():
            stack.extend(node.iterdir())
        elif node.name.endswith((".md", ".py", ".sh")):
            yield str(node), node.read_text(encoding="utf-8")


def test_packaged_skills_bundle_has_no_known_dead_doc_or_installer_paths():
    offenders: list[str] = []
    seen = 0
    for name, text in _iter_packaged_skill_texts():
        seen += 1
        for snippet in _FORBIDDEN_SNIPPETS:
            if snippet in text:
                offenders.append(f"{name}: contains {snippet!r}")
    assert seen > 0, "expected packaged skills_bundle files"
    assert not offenders, offenders


def test_skills_src_and_generated_trees_have_no_dead_docs_phase_loop_refs():
    if not _SKILLS_SRC.is_dir() or not _DOCS_PHASE_LOOP.is_dir():
        pytest.skip("source-tree skills-src/ or docs/phase-loop/ absent (from-wheel layout)")
    offenders: list[str] = []
    seen = 0
    roots = [r for r in (_SKILLS_SRC, _PHASE_LOOP_SKILLS) if r.is_dir()]
    for tree in roots:
        for path in sorted(tree.rglob("*")):
            if not path.is_file() or path.suffix not in {".md", ".py", ".sh"}:
                continue
            seen += 1
            rel = path.relative_to(_REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            for snippet in _FORBIDDEN_SNIPPETS:
                if snippet in text:
                    offenders.append(f"{rel}: contains {snippet!r}")
            for match in _DOCS_PHASE_LOOP_REF_RE.finditer(text):
                target = match.group(1)
                if not (_REPO_ROOT / target).is_file():
                    offenders.append(f"{rel}: nonexistent doc {target!r}")
    assert seen > 0, "expected skill source files"
    assert not offenders, offenders
