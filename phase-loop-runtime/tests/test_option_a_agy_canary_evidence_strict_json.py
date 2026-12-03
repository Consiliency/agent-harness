"""Strict JSON parsing and serialization tests for agy_canary_evidence."""

from __future__ import annotations

import pytest

from phase_loop_runtime import agy_canary_evidence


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
def test_loads_strict_rejects_ambiguous_or_deep_json(payload):
    with pytest.raises((ValueError, UnicodeError)):
        agy_canary_evidence._loads_strict(payload)


def test_loads_strict_accepts_escaped_brackets_in_strings():
    raw = '{"text": "' + ("{" * 200) + '", "n": 2.5}'
    parsed = agy_canary_evidence._loads_strict(raw)
    assert parsed["n"] == 2.5
    assert len(parsed["text"]) == 200


def test_parse_policy_and_canonical_json_reject_ambiguous_or_nan():
    with pytest.raises(agy_canary_evidence.AgyCanaryEvidenceError):
        agy_canary_evidence._parse_policy(b'{"a": 1, "a": 2}')
    with pytest.raises(agy_canary_evidence.AgyCanaryEvidenceError):
        agy_canary_evidence._parse_policy(b'{"v": NaN}')
    with pytest.raises(ValueError):
        agy_canary_evidence._canonical_json({"v": float("nan")})
