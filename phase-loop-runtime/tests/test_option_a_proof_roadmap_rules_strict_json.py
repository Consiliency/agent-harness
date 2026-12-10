"""Strict JSON parsing and serialization tests for proof_stages, reflection_corpus,
repo_validation, roadmap_authority, roadmap_lint, roadmap_ownership,
roadmap_reseal, and rule_enforcement.
"""

from __future__ import annotations

import pytest

from _strict_json_vectors import (
    STRICT_JSON_INVALID_PAYLOADS,
    assert_loads_strict_accepts_escaped_brackets,
)

from phase_loop_runtime import (
    proof_stages,
    reflection_corpus,
    repo_validation,
    roadmap_authority,
    roadmap_lint,
    roadmap_ownership,
    roadmap_reseal,
    rule_enforcement,
)


MODULES = [
    proof_stages,
    reflection_corpus,
    repo_validation,
    roadmap_authority,
    roadmap_lint,
    roadmap_ownership,
    roadmap_reseal,
    rule_enforcement,
]


@pytest.mark.parametrize("mod", MODULES)
@pytest.mark.parametrize("payload", STRICT_JSON_INVALID_PAYLOADS)
def test_loads_strict_rejects_ambiguous_or_deep_json(mod, payload):
    with pytest.raises((ValueError, UnicodeError)):
        mod._loads_strict(payload)


@pytest.mark.parametrize("mod", MODULES)
def test_loads_strict_accepts_escaped_brackets_in_strings(mod):
    assert_loads_strict_accepts_escaped_brackets(mod)


def test_roadmap_authority_and_lint_reject_duplicate_keys_and_nan(tmp_path):
    auth = tmp_path / "authority.json"
    auth.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    with pytest.raises(roadmap_authority.RoadmapAuthorityError):
        roadmap_authority._read_authority(auth)

    auth.write_text('{"v": NaN}', encoding="utf-8")
    with pytest.raises(roadmap_authority.RoadmapAuthorityError):
        roadmap_authority._read_authority(auth)

    with pytest.raises(roadmap_lint.MalformedRegistryError):
        roadmap_lint.parse_roadmap_status_manifest('{"schema": "x", "schema": "y"}')
    with pytest.raises(roadmap_lint.MalformedRegistryError):
        roadmap_lint.parse_roadmap_status_manifest('{"v": NaN}')


def test_rule_enforcement_load_registry_rejects_duplicate_keys(tmp_path):
    reg = tmp_path / "rules.json"
    reg.write_text('{"schema": "x", "schema": "y"}', encoding="utf-8")
    with pytest.raises(ValueError):
        rule_enforcement.load_registry(reg)
