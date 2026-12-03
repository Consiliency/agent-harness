"""Strict JSON parsing and serialization tests for gates, readiness, docs_freshness,
roadmap_assumptions, patch_return, and outside_agent_vectors.
"""

from __future__ import annotations

import pytest

from phase_loop_runtime import (
    activate_readiness,
    consiliency_gates,
    docs_freshness,
    roadmap_assumptions,
)
from phase_loop_runtime.conformance import outside_agent_vectors
from phase_loop_runtime.convergence.adapters import patch_return


MODULES = [
    activate_readiness,
    consiliency_gates,
    docs_freshness,
    roadmap_assumptions,
    patch_return,
    outside_agent_vectors,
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
    raw = '{"text": "' + ("[" * 200) + '", "n": 1.5}'
    parsed = mod._loads_strict(raw)
    assert parsed["n"] == 1.5
    assert len(parsed["text"]) == 200


def test_activate_readiness_read_json_rejects_duplicate_keys(tmp_path):
    target = tmp_path / "receipt.json"
    target.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    data, err = activate_readiness._read_regular_json_no_symlink(tmp_path, "receipt.json")
    assert data is None
    assert err == "invalid_json"


def test_docs_freshness_rejects_duplicate_key_and_nan_catalog(tmp_path):
    catalog = tmp_path / ".claude" / "docs-catalog.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text('[{"path": "README.md", "path": "README.md"}]', encoding="utf-8")
    assert docs_freshness.docs_catalog_entry_count(tmp_path) == 0
    result = docs_freshness.check_catalog(tmp_path)
    assert result.exit_code == 1
    assert any("malformed catalog JSON" in f for f in result.findings)


def test_roadmap_assumptions_sidecar_rejects_duplicate_keys(tmp_path):
    sidecar = tmp_path / "specs" / "roadmap-assumption-probes-v10.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text('{"schema": "x", "schema": "y"}', encoding="utf-8")
    with pytest.raises(roadmap_assumptions.RoadmapAssumptionError) as exc_info:
        roadmap_assumptions.load_probe_sidecar(tmp_path)
    assert exc_info.value.code == "malformed_sidecar"


def test_patch_return_settings_rejects_duplicate_keys_and_nan():
    with pytest.raises(ValueError):
        patch_return._settings(b'{"worker_audit_entry_cap": 1, "worker_audit_entry_cap": 2}')
    with pytest.raises(ValueError):
        patch_return._settings(b'{"worker_audit_entry_cap": NaN}')


def test_outside_agent_vectors_load_manifest_rejects_nan_and_duplicate_keys(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"manifest_schema_version": "a", "manifest_schema_version": "b"}', encoding="utf-8")
    with pytest.raises(ValueError):
        outside_agent_vectors._load_manifest(manifest)
    with pytest.raises(ValueError):
        outside_agent_vectors._load_manifest({"bad": float("nan")})
