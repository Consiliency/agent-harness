"""A submission that satisfies the schema is still refused when a text holds a token."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from copy import deepcopy

import pytest

from phase_loop_runtime.conformance.outside_agent_core import (
    OutsideAgentVerdictStatus,
    validate_outside_agent_submission,
)
from phase_loop_runtime.conformance.outside_agent_provenance import normalize_outside_agent_ref
from phase_loop_runtime.conformance.outside_agent_redaction import holds_a_credential

from _outside_agent_canonical import valid_submission_entries, vector_payload

# Built from parts, so that this file holds no text of the shape it tests.
_MIXED = "a1B2" * 40
_LINE = "MIIEow" + "a1B2" * 14
_HEAD, _TAIL = "-----BEGIN ", "PRIVATE KEY-----"
TOKENS = {
    "github": "gh" + "p_" + _MIXED[:36],
    "github-app": "gh" + "s_" + _MIXED[:36],
    "github-fine": "github" + "_pat_" + _MIXED[:22] + "_" + _MIXED[:59],
    "gitlab": "gl" + "pat-" + _MIXED[:20],
    "slack": "xo" + "xb-" + "1234567890" + "-" + "1234567890" + "-" + _MIXED[:24],
    "slack-rotated": "xo" + "xp-1-" + _MIXED[:120],
    "openai": "s" + "k-" + _MIXED[:48],
    "hex-key": "s" + "k-" + "0a1b2c3d" * 4,
    "session": "se" + "ss-" + _MIXED[:40],
    "session-that-begins-like-an-id": "se" + "ss-" + "0a1b2c3d" * 4 + "Zz9",
    "openai-project": "s" + "k-proj-" + _MIXED[:20] + "-_" + _MIXED[:30],
    "anthropic": "s" + "k-ant-api03-" + _MIXED[:93],
    "openrouter": "s" + "k-or-v1-" + "0a1b2c3d" * 8,
    "stripe": "s" + "k_live_" + _MIXED[:24],
    "xai": "xa" + "i-" + _MIXED[:80],
    "hugging-face": "h" + "f_" + _MIXED[:34],
    "aws": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
    "aws-session": "AS" + "IA" + "ABCDEFGHIJKLMNOP",
    "google-key": "AI" + "za" + _MIXED[:35],
    "openai-project-without-a-digit": "s" + "k-proj-" + "aBcD" * 18 + "T3Blbk" + "FJ" + "aBcD" * 18,
    "google-access": "ya" + "29." + _MIXED[:60],
    "google-service-account": "ya" + "29.c." + _MIXED[:120],
    "google-federated": "ya" + "29.d." + _MIXED[:120],
    "google-refresh": "1/" + "/0" + _MIXED[:43],
    "signed-web-token": "ey" + "J" + _MIXED[:30] + ".ey" + "J" + _MIXED[:40] + "." + _MIXED[:43],
    "private-key": f"{_HEAD}{_TAIL}\n{_LINE}\n",
    "rsa-key": f"{_HEAD}RSA {_TAIL}\n{_LINE}\n",
    "escaped-key": f"{_HEAD}EC {_TAIL}\\n{_LINE}\\n",
    "encrypted-key": (
        f"{_HEAD}RSA {_TAIL}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,00FF\n\n{_LINE}\n"
    ),
    "encrypted-key-with-crlf": (
        f"{_HEAD}RSA {_TAIL}\r\nProc-Type: 4,ENCRYPTED\r\nDEK-Info: AES-128-CBC,00\r\n\r\n{_LINE}\r\n"
    ),
    "encrypted-key-on-one-line": (
        f"{_HEAD}RSA {_TAIL} Proc-Type: 4,ENCRYPTED DEK-Info: AES-128-CBC,00FF  {_LINE} {_LINE}"
    ),
    "encrypted-key-indented": (
        f"{_HEAD}RSA {_TAIL}\n{' ' * 12}Proc-Type: 4,ENCRYPTED\n{' ' * 12}DEK-Info: AES,00\n"
        f"{' ' * 12}\n{' ' * 12}{_LINE}\n"
    ),
    **{
        f"key-indented-by-{n}": f"key: |\n{' ' * n}{_HEAD}{_TAIL}\n{' ' * n}{_LINE}\n"
        for n in (4, 8, 12, 40)
    },
    "key-indented-by-tabs": f"{_HEAD}{_TAIL}\n\t\t\t{_LINE}\n",
    "escaped-key-indented": f"{_HEAD}{_TAIL}\\n{' ' * 8}{_LINE}\\n",
    "key-with-five-attributes": f"{_HEAD}{_TAIL}\n" + "Ab: c\n" * 5 + f"\n{_LINE}\n",
    "key-after-a-header-alone": f"write {_HEAD}{_TAIL} first, then {_HEAD}{_TAIL}\n{_LINE}\n",
    "pgp-key": f"{_HEAD}PGP {_TAIL[:-5]} BLOCK-----\nVersion: 1\n\n{_LINE}\n",
}
ORDINARY = (
    "reorder the task-list",
    "a risk-based plan",
    "desk-side",
    "fix the Traceback handling",
    "\nDEBUG lines are too long",
    "use sk-learn-projects-with-a-long-name-version-2 for the model",
    "move sk-proj-notes-from-the-planning-meeting-of-week-12-to-docs",
    "rename docs/task-1a2b3c4d5e6f1a2b3c4d5e6f1a2b3c4d5e6f.md",
    "redact values that start with " + "gh" + "p_ or " + "s" + "k-ant-",
    "replace " + "gh" + "p_" + "x" * 36 + " by a real token",
    "replace " + "s" + "k-" + "x" * 48 + " by a real key",
    "move sk-proj-Notes-from-the-planning-meeting-of-the-whole-team-to-docs",
    "ASIAPACIFICREGIONSALESTEAMREPORT is the name of the sheet",
    "see https://files.example/1/" + "/0" + _MIXED[:43],
    f"refuse a text with {_HEAD}RSA {_TAIL} in it",
    f"{_HEAD}{_TAIL}\nNote: the key is missing. Owner: team. Reason: none. Next: ask. Step: one.",
    f"{_HEAD}{_TAIL}\n" + "Ab: c\n" * 6 + f"\n{_LINE}",
    "se" + "ss-" + "0a1b2c3d" * 4,
    "se" + "ss-" + "0a1b2c3d" * 8 + " is the session",
    "ya" + "29.c.then-the-rest-of-the-token-that-the-service-gives-you",
    "commit " + "0a1b2c3d" * 5 + " and digest sha256:" + "0a1b2c3d" * 8,
    "Basic authentication and bearer authentication stay",
    "password=correct-horse is only an example",
)


def _submission(kind: str = "work_request") -> dict:
    for entry in valid_submission_entries():
        payload = vector_payload(entry)
        if payload["submission_kind"] == kind:
            return deepcopy(payload)
    raise AssertionError(kind)


def _run(command: str, submission: dict, tmp_path, *more: str) -> tuple[int, dict, str]:
    source, output = tmp_path / "submission.json", tmp_path / "verdict.json"
    source.write_text(json.dumps(submission), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "phase_loop_runtime.cli", command, str(source)]
        + ["--output", str(output), *more],
        capture_output=True,
        text=True,
        timeout=120,
    )
    written = output.read_text(encoding="utf-8")
    return result.returncode, json.loads(written), result.stdout + result.stderr + written


@pytest.mark.parametrize("name", TOKENS)
def test_a_token_in_the_summary_is_refused(name: str) -> None:
    submission = _submission()
    submission["summary"] = f"Call the service with '{TOKENS[name]}' first."
    verdict = validate_outside_agent_submission(submission)
    assert verdict.status is OutsideAgentVerdictStatus.BLOCKED
    assert [(b.code, b.ref) for b in verdict.blockers] == [
        ("secret_like_value_present", "/summary")
    ]
    assert TOKENS[name] not in repr(verdict.blockers)


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text_passes(text: str) -> None:
    submission = _submission()
    submission["summary"] = submission["work_request"]["goal"] = text
    assert validate_outside_agent_submission(submission).blockers == ()


def test_every_text_of_every_kind_is_read() -> None:
    token = TOKENS["github"]

    def texts(value, path=()):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        for key, child in items:
            if isinstance(child, (dict, list)):
                yield from texts(child, (*path, key))
            elif isinstance(child, str):
                yield (*path, key)

    refused = set()
    for kind in ("work_request", "implementation_submission", "ambiguity_report"):
        for path in texts(_submission(kind)):
            submission = _submission(kind)
            parent = submission
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = token
            (blocker,) = validate_outside_agent_submission(submission).blockers
            if blocker.code == "secret_like_value_present":
                assert blocker.ref == "/" + "/".join(map(str, path))
                refused.add(path[-1] if isinstance(path[-1], str) else path[-2])
    assert {
        "submission_id", "summary", "agent_name", "agent_version", "repo_name", "bundle_id",
        "repo_relative_path", "goal", "change_summary", "ambiguity_summary", "questions",
    } <= refused  # fmt: skip


def test_the_schema_is_checked_first() -> None:
    submission = _submission()
    submission["summary"] = TOKENS["github"]
    submission["raw_payload"] = TOKENS["github"]
    codes = [b.code for b in validate_outside_agent_submission(submission).blockers]
    assert codes and "secret_like_value_present" not in codes


@pytest.mark.parametrize("command", ("outside-agent-validate", "outside-agent-preflight"))
@pytest.mark.parametrize("name", ("github", "aws"))
def test_the_commands_exit_with_3_and_do_not_show_the_token(command, name, tmp_path) -> None:
    submission = _submission()
    submission["summary"] = TOKENS[name]
    submission["evidence_refs"][0]["repo_relative_path"] = f"docs/{TOKENS[name]}.md"
    code, verdict, shown = _run(command, submission, tmp_path)
    assert (code, verdict["status"]) == (3, "blocked")
    assert sorted(b["ref"] for b in verdict["blockers"]) == [
        "/evidence_refs/0/repo_relative_path",
        "/summary",
    ]
    assert {b["code"] for b in verdict["blockers"]} == {"secret_like_value_present"}
    assert TOKENS[name] not in shown


def test_a_token_that_a_path_would_spell_differently_is_not_shown(tmp_path) -> None:
    token = TOKENS["google-refresh"]
    submission = _submission()
    code, verdict, shown = _run(
        "outside-agent-validate", submission, tmp_path, "--submitted-ref", token
    )
    assert (code, verdict["submitted_refs"]) == (0, ["[redacted]"])
    assert token[4:] not in shown
    for path in (token, f"docs/{token}.md"):
        submission["evidence_refs"][0]["repo_relative_path"] = path
        for command in ("outside-agent-validate", "outside-agent-preflight"):
            code, verdict, shown = _run(command, submission, tmp_path)
            assert code == 2
            assert token[4:] not in shown


def test_a_token_in_a_path_keeps_a_spelling_that_the_output_filter_knows() -> None:
    refresh = TOKENS["google-refresh"]
    for ref in (refresh, refresh.replace("/", "\\"), TOKENS["escaped-key"], f"docs/{refresh}.md"):
        assert holds_a_credential(normalize_outside_agent_ref(ref))


@pytest.mark.parametrize("ref", ("docs//a.md", "docs/a.md/", "docs\\a.md", "docs/1//0.md"))
def test_an_ordinary_path_is_still_normalised(ref: str) -> None:
    assert "//" not in normalize_outside_agent_ref(ref)
    assert "\\" not in normalize_outside_agent_ref(ref)


@pytest.mark.parametrize("command", ("outside-agent-validate", "outside-agent-preflight"))
def test_the_commands_accept_words_and_paths_that_only_look_similar(command, tmp_path) -> None:
    submission = _submission()
    submission["summary"] = "reorder the task-list"
    submission["evidence_refs"][0]["repo_relative_path"] = "docs/task-1.md"
    code, verdict, _ = _run(command, submission, tmp_path)
    assert (code, verdict["status"], verdict["blockers"]) == (0, "pass", [])


# Repeated to any length, each of these begins a shape again and again and never completes it.
PIECES = {
    "github": "gh" + "p_", "anthropic": "s" + "k-ant-", "openai": "s" + "k-", "project": "s" + "k-proj-A",
    "session": "se" + "ss-", "session-hex": "se" + "ss-0a1b", "slack": "xo" + "xb-1", "aws": "AK" + "IA",
    "google-key": "AI" + "zaA.", "google-access": "ya" + "29.c.", "google-refresh": "1/" + "/0",
    "web-token": "ey" + "JaaaaaaaaaaaA.", "web-token-dashes": "ey" + "J-",
    "web-token-blocks": ("ey" + "J-") * 250 + ".ey" + "J" + "-" * 16380 + " ",
    "words": "the quick brown fox 12 ", "dashes": "a-", "escapes": "\\n", "blanks": " ",
    "open-header": _HEAD, "wide-header": _HEAD + "A" * 40, "headers": f"{_HEAD}{_TAIL}\n",
    "headers-in-a-line": f"{_HEAD}{_TAIL} ab: ", "headers-and-attributes": f"{_HEAD}{_TAIL}\nAb: c\n",
    "headers-and-blanks": f"{_HEAD}{_TAIL}" + " " * 3000 + "Ab: " + " " * 3000,
}  # fmt: skip
# After ONE header line: every way to divide these between names, values and blanks is possible.
AFTER_A_HEADER = {
    "names": "ab: ", "names-and-wide-blanks": "ab:         ", "names-and-very-wide-blanks": "ab: " + " " * 60,
    "names-and-breaks": "ab: \n", "names-and-many-breaks": "ab: " + "\n" * 8, "names-and-escapes": "ab: \\n",
    "names-and-crlf": "ab: \r\n", "deep-indent": "\n" + " " * 64, "deep-indent-and-names": "\n" + " " * 64 + "ab: ",
    "blanks": " ", "escapes": "\\n", "short-material": "\n" + "A" * 39,
}  # fmt: skip


def _long_text(name: str, length: int) -> str:
    if name in PIECES:
        return PIECES[name] * (length // len(PIECES[name]) + 1)
    piece = AFTER_A_HEADER[name.removeprefix("header-then-")]
    return f"{_HEAD}{_TAIL}\n" + piece * (length // len(piece) + 1)


LONG = [*PIECES, *(f"header-then-{name}" for name in AFTER_A_HEADER)]


@pytest.mark.parametrize("name", LONG)
def test_the_time_for_a_text_grows_with_its_length(name: str) -> None:
    def seconds(length: int) -> float:
        text = _long_text(name, length)
        started = time.process_time()
        assert not holds_a_credential(text)
        return time.process_time() - started

    # a search that tries every way to divide the text fails here, before it would run for ever
    assert all(seconds(length) < 1 for length in (100, 200, 400, 800, 1_600))
    one, two, four = seconds(100_000), seconds(200_000), seconds(400_000)
    # generous: the machine may be busy; twice the length would cost four times, or far more
    assert two < 3 * one + 0.1 and four < 6 * one + 0.2, (one, two, four)
    assert four < 5


@pytest.mark.parametrize("command", ("outside-agent-validate", "outside-agent-preflight"))
def test_the_commands_read_long_texts_quickly(command: str, tmp_path) -> None:
    submission = _submission("ambiguity_report")
    for length in (2_000, 100_000):
        submission["ambiguity_report"]["questions"] = [_long_text(name, length) for name in LONG]
        started = time.monotonic()
        code, _, _ = _run(command, submission, tmp_path)
        assert code == 0
        assert time.monotonic() - started < 60
