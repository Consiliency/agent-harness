"""Strict JSON parsing and serialization tests for advisor_board.backing, baml_modular,
launcher, openshell_transport, and sandbox_placement.
"""

from __future__ import annotations

import pytest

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
