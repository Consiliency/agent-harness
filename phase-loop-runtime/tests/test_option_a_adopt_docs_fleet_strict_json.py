"""Strict JSON parsing and serialization tests for adoption_bundle, consiliency_ingest,
consiliency_layout, consiliency_scaffold, docs_audit, entry_doc_check, fleet_map,
and fleet_metrics.
"""

from __future__ import annotations

import pytest

from phase_loop_runtime import (
    adoption_bundle,
    consiliency_ingest,
    consiliency_layout,
    consiliency_scaffold,
    docs_audit,
    entry_doc_check,
    fleet_map,
    fleet_metrics,
)


MODULES = [
    adoption_bundle,
    consiliency_ingest,
    consiliency_layout,
    consiliency_scaffold,
    docs_audit,
    entry_doc_check,
    fleet_map,
    fleet_metrics,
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


def test_fleet_map_scan_pin_json_ignores_duplicate_keys_and_nan(tmp_path):
    bad_dup = tmp_path / "dup.json"
    bad_dup.write_text('{"repo": "a", "repo": "b"}', encoding="utf-8")
    assert fleet_map._scan_pin_json(bad_dup, tmp_path, "self", {"a", "b"}) == []

    bad_nan = tmp_path / "nan.json"
    bad_nan.write_text('{"v": NaN}', encoding="utf-8")
    assert fleet_map._scan_pin_json(bad_nan, tmp_path, "self", {"a"}) == []


def test_fleet_metrics_read_skips_duplicate_key_and_nan_lines(tmp_path):
    metrics_file = fleet_metrics.fleet_metrics_path(tmp_path)
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    metrics_file.write_text(
        '{"event_kind": "fleet_metric", "a": 1, "a": 2}\n'
        '{"event_kind": "fleet_metric", "v": NaN}\n'
        '{"event_kind": "fleet_metric", "metric": "ok"}\n',
        encoding="utf-8",
    )
    records = fleet_metrics.read_fleet_metrics(tmp_path)
    assert records == [{"event_kind": "fleet_metric", "metric": "ok"}]


def test_docs_audit_and_consiliency_layout_fail_closed_on_ambiguous_json(tmp_path):
    decisions = tmp_path / ".doc-decisions.json"
    decisions.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    assert docs_audit.load_decisions(decisions) == {}

    manifest = tmp_path / ".consiliency" / "manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('{"v": NaN}', encoding="utf-8")
    assert consiliency_layout.load_consiliency_manifest(tmp_path) is None


def test_adoption_bundle_load_committed_rejects_duplicate_keys(tmp_path):
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"version": "v1", "version": "v2"}', encoding="utf-8")
    with pytest.raises(ValueError):
        adoption_bundle._load_committed_bundle(bundle)
