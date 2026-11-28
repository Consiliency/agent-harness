"""Regression tests for Consiliency/agent-harness#1947.

Pin the reconciled ``advisor_board/CONTRACTS.md`` prose against runtime truth:
- IF-0-ABDFREEZE-5 distinguishes synchronous ``best_effort_forward`` (catching
  ``Exception`` only) from asynchronous ``AsyncForwardingSink`` (daemon-thread
  delivery) without claiming an arbitrary synchronous sink cannot delay its caller
  or that non-``Exception`` ``BaseException`` subclasses are swallowed.
- ``[sandbox.driver]`` names every key in ``advisor_board.config._KNOWN_DRIVER_KEYS``.
- The finite implementation supplement links directly to both live activation
  sections in ``phase-loop-runtime/openshell-private-transport.md`` rather than
  the retired "Finite implementation driver integration" section.
"""
from __future__ import annotations

import re
from pathlib import Path

from phase_loop_runtime.advisor_board import config


_CONTRACTS_PATH = Path(config.__file__).with_name("CONTRACTS.md")
_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRANSPORT_DOC = _REPO_ROOT / "phase-loop-runtime" / "openshell-private-transport.md"


def _github_heading_slug(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    return re.sub(r"\s+", "-", slug)


def test_abdfreeze5_distinguishes_sync_best_effort_forward_from_async_sink():
    text = _CONTRACTS_PATH.read_text(encoding="utf-8")
    section = text.split("## IF-0-ABDFREEZE-5", 1)[1].split("## ABDOBS", 1)[0]
    normalized = " ".join(section.split())
    assert "Forwarding is async/best-effort and can never delay or fail the native leg" not in normalized
    assert "swallows every sink error" not in normalized
    assert "never raises" not in normalized
    assert "synchronously" in normalized
    assert "catches `Exception`" in normalized
    assert "`BaseException`" in normalized
    assert "AsyncForwardingSink" in normalized
    assert "daemon thread" in normalized


def test_contracts_sandbox_driver_clause_lists_all_known_driver_keys():
    text = _CONTRACTS_PATH.read_text(encoding="utf-8")
    clause = text.split("Its only sandbox permission is `[sandbox.driver]`", 1)[1].split(
        "unknown keys and malformed", 1
    )[0]
    for key in sorted(config._KNOWN_DRIVER_KEYS):
        assert f"`{key}`" in clause, f"missing driver key {key!r} in CONTRACTS.md [sandbox.driver]"


def test_contracts_transport_section_references_match_live_headings():
    contracts = _CONTRACTS_PATH.read_text(encoding="utf-8")
    assert "Finite implementation driver integration" not in contracts
    supplement = contracts.split("**Finite implementation supplement (r54).**", 1)[1].split(
        "**Execution driver", 1
    )[0]
    assert "phase-loop-runtime/openshell-private-transport.md" in supplement

    links = re.findall(r"\[([^\]]+)\]\(([^)]+)\)", supplement)
    expected = {
        (
            "Responsibilities and evidence",
            "../../../openshell-private-transport.md#responsibilities-and-evidence",
        ),
        (
            "Remaining activation evidence and authority",
            "../../../openshell-private-transport.md#remaining-activation-evidence-and-authority",
        ),
    }
    normalized_links = {(" ".join(title.split()), target.strip()) for title, target in links}
    assert expected.issubset(normalized_links), (
        f"expected relative Markdown links {sorted(expected)}; found {sorted(normalized_links)}"
    )

    if not _TRANSPORT_DOC.is_file():
        return
    headings = {
        line.lstrip("#").strip()
        for line in _TRANSPORT_DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    }
    heading_slugs = {h: _github_heading_slug(h) for h in headings}
    for title, target in expected:
        rel_path, anchor = target.split("#", 1)
        resolved = (_CONTRACTS_PATH.parent / rel_path).resolve()
        assert resolved == _TRANSPORT_DOC.resolve(), f"link target {rel_path!r} resolved to {resolved}"
        assert title in headings, f"dead section heading {title!r}; headings={sorted(headings)}"
        assert heading_slugs[title] == anchor, (
            f"anchor mismatch for {title!r}: expected #{heading_slugs[title]}, got #{anchor}"
        )
