"""Strict JSON parsing and serialization tests for advisor_board.backing, baml_modular,
launcher, openshell_transport, and sandbox_placement.
"""

from __future__ import annotations

import pytest

from _strict_json_vectors import (
    STRICT_JSON_INVALID_PAYLOADS,
    assert_loads_strict_accepts_escaped_brackets,
)

from phase_loop_runtime import (
    baml_modular,
    launcher,
    openshell_transport,
    sandbox_placement,
)
from phase_loop_runtime.advisor_board import backing


MODULES = [
    backing,
    baml_modular,
    launcher,
    openshell_transport,
    sandbox_placement,
]


@pytest.mark.parametrize("mod", MODULES)
@pytest.mark.parametrize("payload", STRICT_JSON_INVALID_PAYLOADS)
def test_loads_strict_rejects_ambiguous_or_deep_json(mod, payload):
    with pytest.raises((ValueError, UnicodeError)):
        mod._loads_strict(payload)


@pytest.mark.parametrize("mod", MODULES)
def test_loads_strict_accepts_escaped_brackets_in_strings(mod):
    assert_loads_strict_accepts_escaped_brackets(mod)


def test_launcher_parse_json_object_rejects_duplicate_keys_and_nan():
    assert launcher._parse_json_object('{"a": 1, "a": 2}') is None
    assert launcher._parse_json_object('{"v": NaN}') is None
    assert launcher._parse_json_object("{" * 129 + "}" * 129) is None
    assert launcher._parse_json_object('{"ok": true}') == {"ok": True}


def test_baml_modular_decode_outcome_rejects_duplicate_keys_and_nan():
    op = next(k for k, v in baml_modular._OUTCOMES_BY_OP.items() if "ok" in v and k != "env")
    with pytest.raises(ValueError):
        baml_modular._decode_outcome(op, "ok", '{"a": 1, "a": 2}')
    req_op = next(k for k, v in baml_modular._OUTCOMES_BY_OP.items() if "request" in v)
    with pytest.raises(ValueError):
        baml_modular._decode_outcome(req_op, "request", '{"body": "{\\"x\\": NaN}"}')
