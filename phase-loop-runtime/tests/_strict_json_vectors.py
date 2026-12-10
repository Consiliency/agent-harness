"""Shared immutable test vectors for the Option A strict-JSON reader matrices.

All nine ``test_option_a_*_strict_json.py`` modules keep their own module lists,
public test node names, and per-module parameter rows (536 rejection rows +
67 success rows = 603 matrix items) while sharing this single vector definition.

Note: ``phase-loop-runtime/scripts/local_check.py`` does not generally map edits
to a test helper to all importing test modules; select the nine owning
``test_option_a_*_strict_json.py`` files explicitly when changing these vectors.
"""

from __future__ import annotations

STRICT_JSON_INVALID_PAYLOADS: tuple[str | bytes, ...] = (
    '{"a": 1, "a": 2}',
    '{"v": NaN}',
    '{"v": Infinity}',
    '{"v": -Infinity}',
    '{"v": 1e400}',
    "[" * 129 + "]" * 129,
    "{" * 129 + "}" * 129,
    b"\xff\xfe",
)


def assert_loads_strict_accepts_escaped_brackets(
    mod: object,
    *,
    bracket: str = "{",
    expected_number: float = 2.5,
) -> None:
    raw = '{"text": "' + (bracket * 200) + f'", "n": {expected_number}}}'
    parsed = mod._loads_strict(raw)
    assert parsed["n"] == expected_number, (
        f"{mod}: expected parsed['n'] == {expected_number!r}, got {parsed['n']!r}"
    )
    assert len(parsed["text"]) == 200, (
        f"{mod}: expected len(parsed['text']) == 200, got {len(parsed['text'])}"
    )
