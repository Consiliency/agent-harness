"""The BAML error texts remove a credential in every shape that the shared redaction knows."""
from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import _baml_worker, baml_modular, credential_redaction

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


def _fault(text):
    """The fault frame that the worker sends for an error with ``text``."""
    def fails(**_args):
        raise RuntimeError(text)

    sent = []
    worker = _baml_worker._Worker(-1, True)
    worker.send, worker.fns = sent.append, {"parse_closeout": fails}
    worker.handle(b'{"id":1,"op":"parse_closeout","args":{"raw":"x"}}')
    return sent[0]


def _shown(frame, monkeypatch):
    """The message that the client makes of a worker's fault frame."""
    client, shown = baml_modular._Client(test_mode=True), []
    client.gen = SimpleNamespace(state="busy", pending_id=1)
    monkeypatch.setattr(client, "_fail", lambda _gen, _kind, message: shown.append(message))
    client._on_frame(client.gen, json.dumps(frame).encode())
    return shown[0]


SPACED = {"quoted words": 'password="{v}"', "words after a flag": "--password '{v}'"}


@pytest.mark.parametrize("name", [*FORMATS, *SPACED])
def test_a_long_error_of_the_worker_is_not_cut_inside_a_value(name, monkeypatch):
    value = VALUE if name in FORMATS else "Plc3s Holder7s Value9s"
    shape = {**FORMATS, **SPACED}[name].format(v=value)
    for kept in range(1, len(shape) + 1):  # where the limit falls in the shape
        frame = _fault("first line".ljust(499 - kept) + "\n" + shape + " and more" * 99)
        out = _shown({**frame, "fingerprint": None}, monkeypatch)
        assert "first line" in out and len(frame["fault"]) <= 500 + len("builtins.RuntimeError: ")
        # Only a key block has lines of its own; the client knows a block without its end.
        for text in (out,) if name == "pem" else (frame["fault"], out):
            assert [value[i:i + 4] for i in range(len(value) - 3) if value[i:i + 4] in text] == [], text


def test_the_length_limit_of_a_worker_error():
    def text(message):
        return _fault(message)["fault"].removeprefix("builtins.RuntimeError: ")

    assert text("a" * 500) == "a" * 500
    assert text("a" * 500 + "\n" + "b") == "a" * 500
    assert text("one\ntwo\n" + "b" * 500) == "one\ntwo"
    assert text("a" * 501) == text("\n" + "a" * 501) == "(the message is too long)"


@pytest.mark.parametrize("quote", ("'", '"'))
def test_a_line_end_in_a_quoted_error_is_a_line_end(quote):
    def text(message, end=quote):
        message = message.replace("Q", quote) + "b" * 600 + end
        return _fault(message)["fault"].removeprefix("builtins.RuntimeError: ").replace(quote, "Q")

    assert text("E: Qone\\ntwo") == "E: Qone"
    assert text("E: Q" + "a" * 496 + "\\n") == "E: Q" + "a" * 496
    assert text("E: Q" + "a" * 497 + "\\n") == "(the message is too long)"
    assert text("E: Qone\\ntwo\n") == "E: Qone\\ntwo"
    assert text("one\nE: Qtwo\\n") == "one\nE: Qtwo"
    assert text("E: Qone\\ntwo\\\\n") == "E: Qone"  # a written backslash, then an "n"
    other = {"'": '"', '"': "'"}[quote]
    assert text(f"E: Qone {other}two{other}\\nthree") == f"E: Qone {other}two{other}"
    # Not quoted: there a backslash and an "n" can be part of a value.
    assert text("one\\ntwo") == text("one\\ntwo", end="") == "(the message is too long)"
    assert text("canQt one\\ntwo", end="") == "(the message is too long)"


@pytest.mark.parametrize("quoted", (json.dumps, repr))
@pytest.mark.parametrize("name", [*FORMATS, *SPACED])
def test_a_long_quoted_error_is_not_cut_inside_a_value(name, quoted, monkeypatch):
    value = VALUE if name in FORMATS else "Plc3s Holder7s Value9s"
    shape = {**FORMATS, **SPACED}[name].format(v=value)
    for kept in range(1, len(quoted(shape)) - 1):
        frame = _fault("P: " + quoted("first line".ljust(493 - kept) + "\n" + shape + " and more" * 99))
        out = _shown({**frame, "fingerprint": None}, monkeypatch)
        assert "first line" in out and len(frame["fault"]) <= 500 + len("builtins.RuntimeError: ")
        for text in (out,) if name == "pem" else (frame["fault"], out):
            assert [value[i:i + 4] for i in range(len(value) - 3) if value[i:i + 4] in text] == [], text


BROKEN = {
    '"': "class {{{\n" * 9,
    "'": "class Bad {\n" + "".join(f"  f{n}: nope{n}\n" for n in range(30)) + "}\n",
}


@pytest.mark.parametrize("quote", BROKEN)
def test_the_real_worker_names_the_place_of_a_broken_source(quote, tmp_path):
    files = baml_modular._read_baml_files()
    name = sorted(files)[0]
    files[name] = BROKEN[quote] + files[name]
    env = baml_modular._worker_env()
    request = {"id": 1, "op": "init", "files": files, "sys_path": baml_modular._worker_sys_path(),
               "test_mode": True}
    done = subprocess.run(
        [sys.executable, "-I", "-S", _baml_worker.__file__, str(os.getpid()), ",".join(sorted(env))],
        input=json.dumps(request).encode() + b"\n", env=env, cwd=tmp_path, capture_output=True, timeout=60)
    fault = json.loads(done.stdout)["fault"]
    assert f": {quote}{name}:" in fault and "too long" not in fault and 100 < len(fault) < 600


def test_the_text_of_a_worker_fault_is_redacted_like_every_other_message(monkeypatch):
    frame = {"id": 1, "fingerprint": None, "fault": "E: " + FORMATS["cookie"].format(v=VALUE)}
    assert _shown(frame, monkeypatch) == "worker fault: E: Cookie: <redacted>"


def _tail(data: bytes) -> str:
    with tempfile.TemporaryFile() as file:
        file.write(data)
        return baml_modular._stderr_tail(file)


@pytest.mark.parametrize("name", FORMATS)
def test_the_kept_end_of_the_error_output_does_not_start_inside_a_value(name):
    shape = FORMATS[name].format(v=VALUE).encode()
    for cut in range(1, len(shape)):
        out = _tail(b"before\n" + shape + b"\n" + b"z " * ((2048 - cut) // 2))
        assert [VALUE[i:i + 4] for i in range(len(VALUE) - 3) if VALUE[i:i + 4] in out] == [], out


def test_the_end_of_a_large_error_output_starts_at_a_whole_line():
    limit = baml_modular._STDERR_FILTER_BYTES
    assert _tail(b"password=" + b"x" * limit) == ""
    assert _tail(b"password=" + b"x" * limit + b"\nlast line\n") == "last line"


def test_the_length_limit_of_the_kept_error_output():
    assert _tail(b"one line") == "one line"
    assert _tail(b"old\n" * 9 + b"new\n" * (2048 // 4)) == ("new " * 512)[:497] + "..."


def test_a_long_run_of_names_is_filtered_fast():
    started = time.monotonic()
    assert _tail(b"api-key-" * 2048)
    assert baml_modular._redact_secrets("api-key-" * 24576) == "api-key-" * 24576  # names without a value
    assert time.monotonic() - started < 5


def test_the_start_of_a_longer_name_is_kept():
    assert baml_modular._redact_secrets("my-api-key-two=" + VALUE) == "my-api-key=<redacted>"


def test_the_key_pattern_finds_what_a_plain_search_finds():
    plain = re.compile(
        r"(?i)(api[_-]?key|authorization|token|secret|password|passwd|credential)[\w-]*"
        r"(?P<value>[\"']?\s*[:=]\s*[\"']?(?:bearer\s+)?[^\s,;\"']*|\s+bearer\s+[^\s,;\"']*)")
    parts = ("api", "key", "api_key", "API-KEY", "token", "Secret", "pass", "password", "passwd", "credential",
             "authorization", "-", "_", "=", ":", " ", "\n", "'", '"', ",", ";", "bearer ", "x", "1", "\u00e9", "\u017fecret")
    choose = random.Random(1)
    found = 0
    for _ in range(20_000):
        text = "".join(choose.choices(parts, k=choose.randint(2, 12)))
        wanted = plain.sub(lambda m: m.group(1) + "=<redacted>", text)
        assert baml_modular._SECRET_KV_RE.sub(
            lambda m: m["before"] + m["key"] + "=<redacted>", text) == wanted, ascii(text)
        found += wanted != text
    assert found > 1000
