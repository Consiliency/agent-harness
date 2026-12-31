"""A seat's own credential is removed from its output in its usual encoded forms too."""
from __future__ import annotations

import base64
import json
import urllib.parse

import pytest

from phase_loop_runtime import panel_invoker as pi

TOKEN = "synthetic/grok+bearer=token~7"
FORMS = {
    "as it is": TOKEN,
    "json with an escaped slash": TOKEN.replace("/", "\\/"),
    "percent": urllib.parse.quote(TOKEN, safe=""),
    "percent, lower case": urllib.parse.quote(TOKEN, safe="").replace("%2F", "%2f").replace("%2B", "%2b").replace("%3D", "%3d"),
    "percent, slash kept": urllib.parse.quote(TOKEN),
    "hex": TOKEN.encode().hex(),
    "hex, upper case": TOKEN.encode().hex().upper(),
    **{f"base64 after {pad}": base64.b64encode(b"Q" * pad + TOKEN.encode()).decode() for pad in range(3)},
    **{f"base64url after {pad}": base64.urlsafe_b64encode(b"Q" * pad + TOKEN.encode()).decode() for pad in range(3)},
}


def _redacted(text, *secrets):
    marker = pi._SEAT_REDACTIONS.set(pi._seat_redaction_forms(secrets))
    try:
        return pi._redact_seat_credentials(text)
    finally:
        pi._SEAT_REDACTIONS.reset(marker)


@pytest.fixture
def profile(tmp_path):
    auth = tmp_path / "operator/.grok/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"https://auth.example::id": {"key": TOKEN}}))
    (auth.parent / "agent_id").write_text("synthetic-agent")
    with pi.seat_profile(harness="grok", executable="/usr/bin/true",
                         env={"HOME": str(tmp_path / "operator")}, cwd=tmp_path):
        yield


@pytest.mark.parametrize("name", FORMS)
def test_an_encoded_credential_is_removed_from_the_output(profile, name):
    out = pi._redact_seat_credentials(f"REVIEW {FORMS[name]} END")
    assert "[credential redacted]" in out and out.startswith("REVIEW ") and out.endswith(" END")
    left = out.replace("[credential redacted]", "").removeprefix("REVIEW ").removesuffix(" END")
    assert len(left) <= 8, "at most the ends that base64 mixes with what stands beside the value"


def test_a_quote_and_a_backslash_are_found_as_json_writes_them():
    secret = 'synthetic"quoted\\value'
    assert _redacted(json.dumps({"reply": secret}), secret) == '{"reply": "[credential redacted]"}'


def test_a_letter_outside_ascii_is_found_as_json_and_a_url_write_it():
    secret = "synthetic-\u00fcber-value"
    assert _redacted(json.dumps(secret) + urllib.parse.quote(secret), secret) == (
        '"[credential redacted]"[credential redacted]')


def test_a_short_value_is_removed_only_as_it_is():
    assert _redacted("line 6162 of ab%2Fcd, ab/cd", "ab", "ab/cd") == (
        "line 6162 of [credential redacted]%2Fcd, [credential redacted]")


def test_an_empty_value_removes_nothing():
    assert _redacted("a review", "", "synthetic-value") == "a review"


def test_ordinary_text_is_left_alone(profile):
    text = "See src/a.py:12, commit 0b3e55ce7f12, https://example.invalid/a%2Fb and c3ludGhldGlj."
    assert pi._redact_seat_credentials(text) == text


def test_the_whole_value_goes_before_a_part_of_it():
    assert _redacted("t=synthetic/value-with-an-end k=with-an-end", "with-an-end", "synthetic/value-with-an-end") == (
        "t=[credential redacted] k=[credential redacted]")
