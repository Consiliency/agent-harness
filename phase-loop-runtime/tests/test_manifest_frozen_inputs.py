"""Active manifest pins track the current bytes unless marked historical."""

import json
import re
from hashlib import sha256
from pathlib import Path

import pytest

from phase_loop_runtime.plan_manifest import PLAN_STATUSES, TRANSITIONS

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "plans/manifest.json"
PLAN = "plans/phase-plan-v1-seats-TEAMHOST.md"
CONTRACT = "plans/seats-teamhost-contract.md"

requires_manifest = pytest.mark.skipif(
    not MANIFEST.is_file(), reason="planning artifacts absent in clean-room"
)


def _documents_historical_seal(repo, row, path):
    statement = rf"\bThe `{re.escape(path)}` seal\b[^.!?]*\bis historical\."
    for field in ("file", "amends"):
        if field in row:
            document = repo / row[field]
            if document.is_file() and re.search(statement, document.read_text(encoding="utf-8")):
                return True
    return False


def _active_pin_errors(repo, entries):
    errors = []
    for row in entries:
        if row["status"] in PLAN_STATUSES - TRANSITIONS.keys():
            continue
        for path, seal in row.get("frozen_inputs", {}).items():
            artifact = repo / path
            label = f"{row['slug']} ({row['file']}) pins {path}"
            if not artifact.is_file():
                errors.append(f"{label}, but the input file is missing")
                continue
            digest = sha256(artifact.read_bytes()).hexdigest()
            if seal.get("historical") is True:
                if seal["sha256"] == digest:
                    errors.append(f"{label} as historical, but the pin matches live bytes")
                if not _documents_historical_seal(repo, row, path):
                    errors.append(f"{label} as historical without a historical seal statement in its plan")
            elif seal["sha256"] != digest:
                errors.append(f"{label} at {seal['sha256']}, live SHA-256 is {digest}")
    return errors


@requires_manifest
def test_active_manifest_pins_match_live_inputs():
    entries = json.loads(MANIFEST.read_bytes())["plans"]
    errors = _active_pin_errors(REPO, entries)
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize(
    ("live_bytes", "documented", "expected"),
    [
        (None, True, "input file is missing"),
        (b"snapshot", True, "pin matches live bytes"),
        (b"updated", False, "without a historical seal statement"),
    ],
)
def test_historical_active_pin_rejects_invalid_exemption(tmp_path, live_bytes, documented, expected):
    path = "input.md"
    row = {
        "slug": "example",
        "status": "committed",
        "file": "plan.md",
        "frozen_inputs": {path: {"sha256": sha256(b"snapshot").hexdigest(), "historical": True}},
    }
    if live_bytes is not None:
        (tmp_path / path).write_bytes(live_bytes)
    plan = f"The `{path}` seal is historical." if documented else (
        f"The `{path}` seal tracks the live file. The previous plan is historical."
    )
    (tmp_path / row["file"]).write_text(plan, encoding="utf-8")

    errors = _active_pin_errors(tmp_path, [row])

    assert len(errors) == 1
    assert expected in errors[0]


@requires_manifest
def test_teamhost_plan_pin_matches_live_contract():
    digest = sha256((REPO / CONTRACT).read_bytes()).hexdigest()
    plan_text = (REPO / PLAN).read_text(encoding="utf-8")
    assert f"`{CONTRACT}` is normative for every interface below\n(§1–§8) at sha256 `{digest}`" in plan_text
