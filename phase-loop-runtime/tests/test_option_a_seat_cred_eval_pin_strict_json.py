"""Strict JSON parsing and serialization tests across qualification_alarm,
review_runner_pin, run_status_projection, schema_export, seat_codex_credential,
seat_uid, skill_eval, and supervised_launch.
"""

from __future__ import annotations

import pytest

from phase_loop_runtime import (
    qualification_alarm,
    review_runner_pin,
    run_status_projection,
    schema_export,
    seat_codex_credential,
    seat_uid,
    skill_eval,
    supervised_launch,
)


DEEP_LIST = "[" * 129 + "]" * 129
DEEP_OBJ = "{" * 129 + "}" * 129


@pytest.mark.parametrize(
    "payload",
    [
        b'{"a": 1, "a": 2}',
        b'{"v": NaN}',
        b'{"v": Infinity}',
        b'{"v": 1e400}',
        DEEP_LIST.encode(),
        DEEP_OBJ.encode(),
        b"\xff\xfe",
    ],
)
def test_strict_loaders_reject_ambiguous_or_deep_json(payload):
    with pytest.raises((ValueError, UnicodeError)):
        seat_uid._loads_strict(payload)
    with pytest.raises((ValueError, UnicodeError)):
        seat_codex_credential._loads_strict(payload)
    with pytest.raises((ValueError, UnicodeError)):
        skill_eval.parse_json(payload)
    with pytest.raises((ValueError, UnicodeError)):
        schema_export._loads_strict(payload)
    with pytest.raises(qualification_alarm.AlarmStateError):
        qualification_alarm._loads_strict_json(payload, "fixture")
    with pytest.raises((supervised_launch._Refusal, ValueError, UnicodeError)):
        supervised_launch._json(payload)
    assert run_status_projection._strict(payload) is None


def test_seat_codex_credential_document_rejects_nan_and_deep_json():
    assert seat_codex_credential._document(b'{"v": NaN}') is None
    assert seat_codex_credential._document(DEEP_OBJ.encode()) is None
    assert seat_codex_credential._document(b'{"a": 1, "a": 2}') is None


def test_skill_eval_canonical_rejects_nan():
    with pytest.raises(ValueError):
        skill_eval.canonical({"v": float("nan")})


def test_schema_export_check_rejects_duplicate_keys_and_nan(tmp_path):
    bad = tmp_path / "schema.json"
    bad.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    findings = schema_export.check(bad)
    assert findings and "could not read/parse supplied artifact" in findings[0]
    with pytest.raises(ValueError):
        schema_export.render({"v": float("nan")})


def test_review_runner_pin_schema_loads_cleanly():
    doc = review_runner_pin._schema()
    assert isinstance(doc, dict)
    assert "$schema" in doc or "type" in doc
