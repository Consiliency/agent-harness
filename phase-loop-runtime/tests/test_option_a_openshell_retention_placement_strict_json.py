"""Strict JSON parsing and serialization tests for openshell_journal, openshell_worker,
output_retention, phase_loop_drift_audit, phase_worktree_executor,
pipeline_adapter.merge_policy, placement_contract, and placement_lease.
"""

from __future__ import annotations

import pytest

from _strict_json_vectors import (
    STRICT_JSON_INVALID_PAYLOADS,
    assert_loads_strict_accepts_escaped_brackets,
)

from phase_loop_runtime import (
    openshell_journal,
    openshell_worker,
    output_retention,
    phase_loop_drift_audit,
    phase_worktree_executor,
    placement_contract,
    placement_lease,
)
from phase_loop_runtime.pipeline_adapter import merge_policy


MODULES = [
    openshell_journal,
    openshell_worker,
    output_retention,
    phase_loop_drift_audit,
    phase_worktree_executor,
    merge_policy,
    placement_contract,
    placement_lease,
]


@pytest.mark.parametrize("mod", MODULES)
@pytest.mark.parametrize("payload", STRICT_JSON_INVALID_PAYLOADS)
def test_loads_strict_rejects_ambiguous_or_deep_json(mod, payload):
    with pytest.raises((ValueError, UnicodeError)):
        mod._loads_strict(payload)


@pytest.mark.parametrize("mod", MODULES)
def test_loads_strict_accepts_escaped_brackets_in_strings(mod):
    assert_loads_strict_accepts_escaped_brackets(mod)


def test_merge_policy_parse_rejects_duplicate_keys_and_nan():
    with pytest.raises(merge_policy.MergePolicyParseError):
        merge_policy.parse({"merge_policy": '{"on_pass": "squash", "on_pass": "merge"}'})
    with pytest.raises(merge_policy.MergePolicyParseError):
        merge_policy.parse({"merge_policy": '{"v": NaN}'})


def test_placement_lease_read_entry_rejects_duplicate_keys_and_nan(tmp_path):
    bad = tmp_path / "lease.journal"
    bad.write_bytes(b'{"a": 1, "a": 2}\n')
    with open(bad, "rb") as fh:
        assert placement_lease._read_entry(fh.fileno()) is None

    bad.write_bytes(b'{"v": NaN}\n')
    with open(bad, "rb") as fh:
        assert placement_lease._read_entry(fh.fileno()) is None
