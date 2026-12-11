"""Strict JSON parsing and serialization tests for _baml_worker,
advisor_board.backing_omnigent, advisor_board.research,
conformance.outside_agent_imports, conformance.outside_agent_schema,
jevdrill_adapter, launch_process_contract, and launch_routes.
"""

from __future__ import annotations

import pytest

from _strict_json_vectors import (
    STRICT_JSON_INVALID_PAYLOADS,
    assert_loads_strict_accepts_escaped_brackets,
)

from phase_loop_runtime import (
    _baml_worker,
    jevdrill_adapter,
    launch_process_contract,
    launch_routes,
)
from phase_loop_runtime.advisor_board import backing_omnigent, research
from phase_loop_runtime.conformance import (
    outside_agent_imports,
    outside_agent_schema,
)


MODULES = [
    _baml_worker,
    backing_omnigent,
    research,
    outside_agent_imports,
    outside_agent_schema,
    jevdrill_adapter,
    launch_process_contract,
    launch_routes,
]


@pytest.mark.parametrize("mod", MODULES)
@pytest.mark.parametrize("payload", STRICT_JSON_INVALID_PAYLOADS)
def test_loads_strict_rejects_ambiguous_or_deep_json(mod, payload):
    with pytest.raises((ValueError, UnicodeError)):
        mod._loads_strict(payload)


@pytest.mark.parametrize("mod", MODULES)
def test_loads_strict_accepts_escaped_brackets_in_strings(mod):
    assert_loads_strict_accepts_escaped_brackets(mod)


def test_oa_imports_parse_json_bytes_rejects_duplicate_keys_and_nan():
    with pytest.raises(ValueError):
        outside_agent_imports._parse_json_bytes(b'{"a": 1, "a": 2}')
    with pytest.raises(ValueError):
        outside_agent_imports._parse_json_bytes(b'{"v": NaN}')


def test_launch_routes_canonical_object_rejects_deep_nesting_and_overflow():
    with pytest.raises(launch_routes.TemplateRefused):
        launch_routes._canonical_object(b"{" * 129 + b"}" * 129, "bad_json", "not_canon")
    with pytest.raises(launch_routes.TemplateRefused):
        launch_routes._canonical_object(b'{"v":1e400}', "bad_json", "not_canon")
