"""Regression tests for Consiliency/agent-harness#1947.

Pin the reconciled ``advisor_board/CONTRACTS.md`` prose against runtime truth:
- IF-0-ABDFREEZE-5 distinguishes synchronous ``best_effort_forward`` from
  asynchronous ``AsyncForwardingSink`` without claiming an arbitrary synchronous
  sink cannot delay its caller.
- ``[sandbox.driver]`` names every key in ``advisor_board.config._KNOWN_DRIVER_KEYS``.
- The finite implementation supplement references live headings in
  ``phase-loop-runtime/openshell-private-transport.md`` rather than the retired
  "Finite implementation driver integration" section.
"""
from __future__ import annotations

import re
from pathlib import Path

from phase_loop_runtime.advisor_board import config


_CONTRACTS_PATH = Path(config.__file__).with_name("CONTRACTS.md")
_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRANSPORT_DOC = _REPO_ROOT / "phase-loop-runtime" / "openshell-private-transport.md"


def test_abdfreeze5_distinguishes_sync_best_effort_forward_from_async_sink():
    text = _CONTRACTS_PATH.read_text(encoding="utf-8")
    section = text.split("## IF-0-ABDFREEZE-5", 1)[1].split("## ABDOBS", 1)[0]
    assert "Forwarding is async/best-effort and can never delay or fail the native leg" not in section
    assert "synchronously" in section
    assert "AsyncForwardingSink" in section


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
    if not _TRANSPORT_DOC.is_file():
        return
    headings = {
        line.lstrip("#").strip()
        for line in _TRANSPORT_DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    }
    supplement = contracts.split("**Finite implementation supplement (r54).**", 1)[1].split(
        "**Execution driver", 1
    )[0]
    assert "phase-loop-runtime/openshell-private-transport.md" in supplement
    referenced = re.findall(r'"([^"]+)"', supplement.split("openshell-private-transport.md", 1)[1])
    assert referenced, "expected explicit section titles for openshell-private-transport.md"
    for title in referenced:
        normalized = " ".join(title.split())
        assert normalized in headings, f"dead section reference {normalized!r}; headings={sorted(headings)}"
