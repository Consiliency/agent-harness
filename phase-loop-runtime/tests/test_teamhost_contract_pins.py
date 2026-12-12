"""The active TEAMHOST plan tracks the current contract bytes."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "plans/manifest.json"
PLAN = "plans/phase-plan-v1-seats-TEAMHOST.md"
CONTRACT = "plans/seats-teamhost-contract.md"

pytestmark = pytest.mark.skipif(not MANIFEST.is_file(), reason="planning artifacts absent in clean-room")


def test_teamhost_manifest_pin_matches_live_contract():
    entries = json.loads(MANIFEST.read_bytes())["plans"]
    entry, = (row for row in entries if row["file"] == PLAN)
    digest = sha256((REPO / CONTRACT).read_bytes()).hexdigest()
    assert entry["frozen_inputs"][CONTRACT]["sha256"] == digest


def test_teamhost_plan_pin_matches_live_contract():
    digest = sha256((REPO / CONTRACT).read_bytes()).hexdigest()
    plan_text = (REPO / PLAN).read_text(encoding="utf-8")
    assert f"`{CONTRACT}` is normative for every interface below\n(§1–§8) at sha256 `{digest}`" in plan_text
