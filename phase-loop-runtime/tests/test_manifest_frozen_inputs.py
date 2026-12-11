"""Active manifest pins track the current bytes unless marked historical."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "plans/manifest.json"
PLAN = "plans/phase-plan-v1-seats-TEAMHOST.md"
CONTRACT = "plans/seats-teamhost-contract.md"

pytestmark = pytest.mark.skipif(not MANIFEST.is_file(), reason="planning artifacts absent in clean-room")


def test_active_manifest_pins_match_live_inputs():
    entries = json.loads(MANIFEST.read_bytes())["plans"]
    errors = []
    for row in entries:
        if row["status"] == "completed":
            continue
        for path, seal in row.get("frozen_inputs", {}).items():
            # A historical pin attests to the bytes of an earlier revision.
            if seal.get("historical") is True:
                continue
            artifact = REPO / path
            label = f"{row['slug']} ({row['file']}) pins {path}"
            if not artifact.is_file():
                errors.append(f"{label}, but the input file is missing")
                continue
            digest = sha256(artifact.read_bytes()).hexdigest()
            if seal["sha256"] != digest:
                errors.append(f"{label} at {seal['sha256']}, live SHA-256 is {digest}")
    assert not errors, "\n".join(errors)


def test_teamhost_plan_pin_matches_live_contract():
    digest = sha256((REPO / CONTRACT).read_bytes()).hexdigest()
    plan_text = (REPO / PLAN).read_text(encoding="utf-8")
    assert f"`{CONTRACT}` is normative for every interface below\n(§1–§8) at sha256 `{digest}`" in plan_text
