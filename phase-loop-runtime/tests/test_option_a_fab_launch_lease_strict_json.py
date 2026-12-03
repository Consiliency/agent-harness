"""Strict JSON parsing and serialization tests for fab_gate, fab_producer,
fab_provenance, jevdrill_queue, lane_launch, launch_openshell,
launch_settings, and lease_store.
"""

from __future__ import annotations

import pytest

from phase_loop_runtime import (
    fab_gate,
    fab_producer,
    fab_provenance,
    jevdrill_queue,
    lane_launch,
    launch_openshell,
    launch_settings,
    lease_store,
)


MODULES = [
    fab_gate,
    fab_producer,
    fab_provenance,
    jevdrill_queue,
    lane_launch,
    launch_openshell,
    launch_settings,
    lease_store,
]


@pytest.mark.parametrize("mod", MODULES)
@pytest.mark.parametrize(
    "payload",
    [
        '{"a": 1, "a": 2}',
        '{"v": NaN}',
        '{"v": Infinity}',
        '{"v": -Infinity}',
        '{"v": 1e400}',
        "[" * 129 + "]" * 129,
        "{" * 129 + "}" * 129,
        b"\xff\xfe",
    ],
)
def test_loads_strict_rejects_ambiguous_or_deep_json(mod, payload):
    with pytest.raises((ValueError, UnicodeError)):
        mod._loads_strict(payload)


@pytest.mark.parametrize("mod", MODULES)
def test_loads_strict_accepts_escaped_brackets_in_strings(mod):
    raw = '{"text": "' + ("{" * 200) + '", "n": 2.5}'
    parsed = mod._loads_strict(raw)
    assert parsed["n"] == 2.5
    assert len(parsed["text"]) == 200


def test_fab_provenance_parse_json_rejects_nan_and_deep_nesting():
    with pytest.raises(fab_provenance.ProvenanceInvalid):
        fab_provenance._load_json_fail_closed('{"v": NaN}', max_bytes=4096)
    with pytest.raises(fab_provenance.ProvenanceInvalid):
        fab_provenance._load_json_fail_closed("{" * 129 + "}" * 129, max_bytes=4096)
    with pytest.raises(fab_provenance.ProvenanceInvalid):
        fab_provenance._load_json_fail_closed('{"a": 1, "a": 2}', max_bytes=4096)


def test_fab_gate_ledger_parse_rejects_nan_and_duplicate_keys(tmp_path):
    ledger = fab_gate.seat_outcomes_path_for_run(tmp_path, "run-1")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"v": NaN}\n', encoding="utf-8")
    with pytest.raises(fab_provenance.ProvenanceInvalid):
        fab_gate.read_seat_outcomes(tmp_path, "run-1")

    ledger.write_text('{"a": 1, "a": 2}\n', encoding="utf-8")
    with pytest.raises(fab_provenance.ProvenanceInvalid):
        fab_gate.read_seat_outcomes(tmp_path, "run-1")
