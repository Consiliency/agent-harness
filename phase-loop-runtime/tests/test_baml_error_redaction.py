"""The BAML error texts remove a credential in every shape that the shared redaction knows."""
from __future__ import annotations

import pytest

from phase_loop_runtime import baml_modular, credential_redaction

VALUE = "Plc3s-Holder7s-Value9s"
_PEM = " ".join(("RSA", "PRIVATE", "KEY"))
FORMATS = {
    "key=value": "password={v}",
    "key: value": "api_key: {v}",
    "environment": "GITHUB_TOKEN={v}",
    "bearer header": "Authorization: Bearer {v}",
    "basic header": "Authorization: Basic {v}",
    "json": '{{"token": "{v}"}}',
    "quoted": "client_secret='{v}'",
    "flag with a space": "--api-key {v}",
    "flag with an equals sign": "--db-password={v}",
    "user part of a url": "https://user:{v}@example.invalid/path",
    "cookie": "Cookie: session={v}",
    "pem": f"-----BEGIN {_PEM}-----\n{{v}}\n-----END {_PEM}-----",
}


@pytest.mark.parametrize("name", FORMATS)
def test_no_part_of_a_credential_is_left(name):
    out = baml_modular._sanitize_error(ValueError("native error: " + FORMATS[name].format(v=VALUE)))
    assert out.startswith("native error: ")
    assert [VALUE[i:i + 4] for i in range(len(VALUE) - 3) if VALUE[i:i + 4] in out] == [], out


def test_the_rest_of_an_error_stays_readable(monkeypatch):
    monkeypatch.setattr(credential_redaction, "redaction_identity", lambda: (("/home/runner",), ("runner",)))
    message = "runner failed: no worker at /usr/lib/python3/worker.py, line 7"
    assert baml_modular._sanitize_error(ValueError(message)) == message


def test_a_path_in_a_home_folder_is_left_out_like_in_other_messages():
    assert baml_modular._sanitize_error(ValueError("no worker at /home/someone/bin/worker")) == (
        "no worker at <redacted>")
