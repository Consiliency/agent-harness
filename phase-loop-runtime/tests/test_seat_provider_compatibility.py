import contextlib
import errno
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_seat_isolation_boundary import host  # noqa: F401

from phase_loop_runtime import (
    gemini_heartbeat, panel_invoker as panel, seat_provider_compatibility as compatibility,
)
from test_seat_codex_cli_shape import EXEC_HELP_0_167_0, FEATURES_0_167_0, TOP_HELP_0_180_0


AGY_HELP = """Usage: agy [flags]
  --input-format <format> (text, stream-json)
  --output-format <format> (text, stream-json)
  --sandbox
  --mode <mode>
  --disable-slash-commands
  --print [prompt]
  --print-timeout <duration>
"""
AGY_STREAM = ["agy", "--input-format", "stream-json", "--output-format", "stream-json"]


def test_stream_surface_ignores_version_and_additive_options():
    argv = [*AGY_STREAM, "--sandbox", "--mode", "plan", "--print=", "--print-timeout", "8s"]
    before = compatibility.observed_help(0, AGY_HELP)
    after = compatibility.observed_help(0, "agy 42.13.9-future\n" + AGY_HELP + "  --added\n")
    compatibility.require_agy(before, argv)
    compatibility.require_agy(after, argv)
    assert before.sha256 != after.sha256


@pytest.mark.parametrize(
    ("help_text", "reason"),
    [
        (AGY_HELP.replace("--sandbox", "--different"), "capability"),
        (AGY_HELP.replace("stream-json", "unknown-stream"), "transport"),
        ("missing usage", "malformed"),
        ("", "malformed"),
        (b"\xff", "malformed"),
    ],
)
def test_stream_surface_refusal_contains_only_fixed_reason(help_text, reason):
    with pytest.raises(compatibility.CompatibilityUnavailable) as error:
        observed = compatibility.observed_help(0, help_text)
        compatibility.require_agy(observed, [*AGY_STREAM, "--sandbox"])
    assert error.value.reason == reason
    detail = panel._exception_failure(error.value)
    assert panel._finalize_leg_detail(detail) == detail
    assert not panel._is_harness_code(str(detail))


def test_claude_stream_and_resume_requirements_follow_selected_cli():
    help_text = compatibility.observed_help(0, """Usage: claude
  -p, --print
  -r, --resume [id]
  --input-format <format> (text, stream-json)
  --output-format <format> (text, stream-json)
  --tools <tools>
""")
    compatibility.require_claude(help_text, ["claude", "--tools", "", "--resume", "id"])
    compatibility.require_claude(help_text, ["claude", "-p", "--output-format", "stream-json"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        compatibility.require_claude(help_text, ["claude", "-p", "--input-format", "other"])


@pytest.mark.parametrize("description", [
    "(text, json)\nExamples:\n  claude -p --input-format stream-json",
    "(text, json)  See --input-format stream-json",
    "(text, json, as with --input-format stream-json)",
    "(text, json)\n          This option does not support stream-json",
    "Output format text. Example (stream-json)",
    "Output format text. Usage example, stream-json",
    '(text, json, as with --input-format "stream-json")',
    "(text, json, as with --input-format  stream-json)",
    "(choices: text, json, as with --input-format\n          stream-json)",
    "( choices: text, json )  See stream-json examples.",
    "Choices: text, json.\n          - stream-json examples",
    "Choices: text, json\n          - stream-json examples",
    "Choices: text, json\n          Examples: stream-json",
    "Choices: text, json\n          Backward-compatibility notes: stream-json is older",
    "Choices: text, json\n          The stream-json format was removed",
    "Choices: text, json\n          JSON input: stream-json",
    "Choices: text, json\n          JSON input (legacy): stream-json",
    "(text, json)  JSON input & output, v1.2: stream-json",
    "(text, json)  JSON input (v1 (old)): stream-json",
    "(text, json; use --print --input-format stream-json)",
    "(text, json; use -i stream-json)",
    "Possible values:\n          - text\n          - json\n          - Examples: older\n          - stream-json: x",
    "Possible values:\n          - text\n          - json\n          - examples:\n          - stream-json: x",
    "Possible values:\n          - text\n          - json\n          Examples: older\n          - stream-json: x",
    "(text, json)  A stream-json example follows.",
    "(text, json)\n          A stream-json example follows.",
    "Possible values:\n          - text\n          - json\n          - Examples:\n          - stream-json",
    "Possible values:\n            - text\n            - json\n          - stream-json is older",
    "Possible values:\n          - text: plain, unlike stream-json\n          - json",
    "(text, json)? See stream-json examples.",
    "(text, json)\n\n          For stream-json output, enable verbose mode.",
    "Possible values:\n          - text\n          - json\n\n          Examples:\n          - stream-json: output",
    "Possible values:\n          - text\n          - json\n          Examples:\n          - stream-json: output",
    "Possible values:\n          - text\n          - json\n          - Examples:\n              - stream-json",
    "[possible values:\n          - text: plain, unlike stream-json\n          - json]",
    "(text, json)\n  -i <format> (choices: text, stream-json)",
    "(text, json)\n  -1 [possible values: text, stream-json]",
    pytest.param("(choices:" + " " * 65536 + "stream-json", id="unclosed-choices"),
    pytest.param("[possible values:" + " " * 65536 + "stream-json", id="unclosed-values"),
])
def test_unrelated_framing_cannot_satisfy_output_format(description):
    help_text = compatibility.observed_help(0, "  --output-format <format> " + description)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        compatibility.require_claude(help_text, ["claude", "--output-format", "stream-json"])


@pytest.mark.parametrize("description", [
    "(choices: text (default), stream-json)",
    "[possible values: text [default], stream-json]",
    "(text: plain, stream-json: structured)",
    "Choices: text, stream-json.\n          - Use with --print",
    "Possible values:\n          - text: plain\n          -  stream-json: structured",
    'Possible values:\n          - text: plain\n          - "stream-json": structured',
    "[possible values:\n          - text: plain\n          - stream-json: structured]",
    "Possible values:\n\n          - text: plain,\n            on one line\n\n          - stream-json: structured",
    "\n\n          Output format (text, stream-json)",
    "Output format (text, e.g. for people, or stream-json)",
    "Output as (newline-delimited) JSON or stream-json.",
    "Possible values: text (default) OR stream-json.",
    "Possible values: - text\n          - stream-json",
    "Set the output format. One of text, json or stream-json.",
    "Choices: text (for use with\n          Unicode terminals), stream-json",
    '"text" (default for terminals such as\n          Windows Terminal (WT)), or "stream-json"',
    "Possible values:\n          - text (on\n          Windows: plain)\n          - stream-json",
    "Possible values:\n          - text:\n              plain\n          - stream-json:\n              structured",
    "Possible values:\n          - text: plain (see (a: b))\n          - stream-json",
    "Choices: text or\n          JSON or stream-json (default: text)",
    "Choices: text (plain. Without colours), json [for\n          Some tools], stream-json",
    "Output format for\n          Claude print mode: text,\n          JSON or stream-json",
    "Possible values:\n          - text: plain\n            Examples:\n              - json\n          - stream-json",
])
def test_other_layouts_of_the_format_choices_are_read(description):
    help_text = compatibility.observed_help(0, "  --output-format <format>  " + description)
    compatibility.require_claude(help_text, ["claude", "--output-format", "stream-json"])


@pytest.mark.parametrize("brackets", ["()", "[]"])
@pytest.mark.parametrize("note", [
    "default:\n          enabled", "Heading: x", "one. Two", "a\n\n          New", "a\n          - Item: x", "a (B: c)",
])
@pytest.mark.parametrize("choices", ["(choices: {})", "Choices: {}", "Formats: {}.", "Possible values:\n          - {}"])
def test_a_note_in_brackets_never_changes_the_choices(choices, note, brackets):
    separator = "\n          - " if "- {}" in choices else ", "
    for formats, accepted in ((["text", "json", "stream-json"], True), (["text", "json"], False)):
        listed = separator.join([f"{formats[0]} {brackets[0]}{note}{brackets[1]}", *formats[1:]])
        help_text = compatibility.observed_help(0, "  --output-format <format>  " + choices.format(listed))
        with (contextlib.nullcontext() if accepted
              else pytest.raises(compatibility.CompatibilityUnavailable, match="transport")):
            compatibility.require_claude(help_text, ["claude", "--output-format", "stream-json"])


@pytest.mark.parametrize("choices", [
    f"(choices: {'a' * 200_000}: text, stream-json)", f"(choices: {'--a' * 60_000}, stream-json)",
    f"(choices: {'( ' * 100_000}, stream-json)", f"Possible values:{chr(10)}{'- ' + chr(10) * 200_000}- stream-json",
    f"Possible values:{chr(10)}- text{chr(10)}- stream-json{chr(10) * 200_000}More text",
], ids=["word", "option", "brackets", "blank-bullet", "blank-lines"])
def test_malformed_choices_are_read_in_linear_time(choices):
    help_text = compatibility.observed_help(0, "  --output-format <format>  " + choices.replace("\n", "\n          ", 3))
    started = time.process_time()
    with contextlib.suppress(compatibility.CompatibilityUnavailable):
        compatibility.require_claude(help_text, ["claude", "--output-format", "stream-json"])
    assert time.process_time() - started < 5


def test_wrapped_and_inline_format_choices():
    observation = compatibility.observed_help(0, """  --input-format <format> (choices:
                                     "text", "stream-json")
  --output-format   Output format for print mode (text, json, stream-json) (default text)
""")
    compatibility.require_agy(observation, AGY_STREAM)


@pytest.mark.parametrize("description", [
    "Input format for print mode: (text, stream-json)", "Input format for --print (text, stream-json)",
    "Input format (text, stream-json )", "Input format (text|stream-json)", "Input format (text or stream-json)",
    "Input format  (text, stream-json)", "Input format (text,  stream-json)", "Input format (text,\tstream-json)",
    "Input format (text (default), stream-json)", "Input format (default text) (text, stream-json)", "Input format (text, stream-json; default text)",
    '"text" (default), "json" (one result), or "stream-json" (as it runs)', "Input format: text or stream-json",
    "stream-json  | text", "text, json, or stream-json", "text, stream-json (default text)", "(text, stream-json)",
    "Possible values: text, json, stream-json (default text)", "Possible\n             values: text, stream-json",
    "text, stream-json", "=<format>  Input format (text, stream-json)", "string   Input format (text, stream-json)",
    "Input format for print mode (text,\n                   stream-json)",
    "\n          Input format (text, stream-json)",
])
def test_agy_formats_are_found_however_the_description_is_worded(description):
    text = f"  --input-format{'' if description[0] == '=' else '  '}{description}\n  --output-format  Output format (text, stream-json)\n"
    compatibility.require_agy(compatibility.observed_help(0, text), AGY_STREAM)
    gone = compatibility.observed_help(0, text.replace("stream-json", "json", 1) + "  --x  See stream-json\n")
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        compatibility.require_agy(gone, AGY_STREAM)


@pytest.mark.parametrize("framing, refused", [
    (["--input-format", "stream-json", "--output-format", "stream-json"], False),
    (["--input-format=stream-json", "--output-format=stream-json"], False),
    (["--input-format", "stream-json", "--output-format", "json"], True),
    (["--input-format", "stream-json", "--output-format=not-a-format"], True),
    (["--input-format", "stream-json"], True),
    (["--output-format", "stream-json"], True),
    (["--input-format", "stream-json", "--output-format", "stream-json", "--output-format", "text"], True),
])
def test_agy_framing_is_checked_as_the_command_passes_it(framing, refused):
    """agy reads streamed messages only when it also writes them."""
    help_text = compatibility.observed_help(0, """  --input-format   Input format (text, stream-json)
  --output-format  Output format (text, json, stream-json) (default text)
""")
    with (pytest.raises(compatibility.CompatibilityUnavailable, match="transport") if refused
          else contextlib.nullcontext()):
        compatibility.require_agy(help_text, ["agy", *framing])


@pytest.mark.parametrize("reason", ["timed_out", "capability", "subject_changed"])
def test_wrapped_compatibility_refusal_keeps_its_action(reason):
    from phase_loop_runtime.advisor_board.backing import CredentiallessAdapterFailure

    wrapped = CredentiallessAdapterFailure("untrusted diagnostic")
    wrapped.__cause__ = (compatibility.CompatibilityTimedOut(15) if reason == "timed_out"
                         else compatibility.CompatibilityUnavailable(reason))
    assert panel._finalize_leg_detail(panel._exception_failure(wrapped)) == (
        f"provider_compatibility_{reason} ({compatibility.ACTIONS[reason]})"
    )


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_owned_codex_exec_requires_its_selected_surface(tmp_path, monkeypatch, extra):
    executable = tmp_path / "codex"
    executable.write_bytes(b"fixture")
    monkeypatch.setattr(panel, "_seat_provider_source", lambda *a: ("codex", str(executable)))
    monkeypatch.setattr(panel, "seat_profile", lambda **kw: contextlib.nullcontext(
        (str(executable), panel.SeatProfile(env={}))))
    observed = []

    def observe(subject, env, commands, **kwargs):
        observed.append((subject, commands))
        return (compatibility.observed_help(0, TOP_HELP_0_180_0),
                compatibility.observed_help(0, EXEC_HELP_0_167_0.replace("--json", "--gone")),
                compatibility.observed_help(0, FEATURES_0_167_0))

    monkeypatch.setattr(panel, "_observe_provider_cli", observe)
    argv = ["codex", "exec", "--sandbox", "read-only", *extra]
    with panel._seat_command_profile(argv, env={}, cwd=tmp_path) as (_, profile):
        assert profile.compatibility_check is not None
        if extra:
            with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
                profile.compatibility_check(deadline_at=None, cancel=None)
        else:
            profile.compatibility_check(deadline_at=None, cancel=None)()
    assert observed == [(str(executable), compatibility.OWNED_CODEX_COMMANDS)]
    with panel._seat_command_profile(
        argv, env={}, cwd=tmp_path, role=panel.SeatLaunchRole.PROVIDER_ADMIN,
    ) as (_, profile):
        assert profile.compatibility_check is None


@pytest.mark.parametrize("words, checked", [
    (["exec", "--json"], True),
    (["e", "--json"], True),
    (["--disable", "apps", "-c", "a=b", "--ask-for-approval=never", "exec", "-"], True),
    (["--model", "exec", "e", "--json"], True),
    (["--profile", "work", "exec", "--json"], True),
    (["-p", "exec", "exec", "--json"], True),
    (["--image=file", "exec", "--json"], True),
    (["--image", "file", "--oss", "exec", "--json"], True),
    # None of these runs exec, so Codex reads it unchecked, as before.
    (["--cd", "review", "--search"], False),
    (["--cd", "exec", "--search"], False),
    (["--search", "--", "exec"], False),
    (["review", "--uncommitted"], False),
    (["resume", "exec"], False),
    (["--profile", "exec", "--search"], False),
    (["--image", "file", "exec", "--ask-for-approval", "never"], False),  # Two images.
    (["-i", "exec"], False),
    (["--help", "exec", "--ask-for-approval", "never"], False),
    (["-V", "exec", "--ask-for-approval", "never"], False),
    (["-hV", "exec", "--ask-for-approval", "never"], False),
    (["-Vv", "exec", "--ask-for-approval", "never"], False),
    (["-hmfoo", "exec", "--ask-for-approval", "never"], False),
])
def test_codex_is_asked_for_help_only_when_the_command_runs_exec(tmp_path, monkeypatch, words, checked):
    cli = tmp_path / "codex"
    cli.write_bytes(b"fixture")
    for name in ("review", "exec"):  # The folders that --cd names.
        (tmp_path / name).mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(panel, "_seat_provider_source", lambda *a: ("codex", str(cli)))
    monkeypatch.setattr(panel, "seat_profile", lambda **kw: contextlib.nullcontext(
        (str(cli), panel.SeatProfile(env={}))))
    with panel._seat_command_profile(["codex", *words], env={}, cwd=tmp_path) as (_, profile):
        assert (profile.compatibility_check is not None) is checked


@pytest.mark.parametrize("words", [
    ["exec", "review", "--uncommitted", "--json"],
    ["exec", "resume", "--last"],
    ["exec", "--experimental-json"],  # Codex accepts it but its help does not list it.
    ["exec", "--color", "never", "a prompt"],
    ["exec", "--effort", "high", "--name", "x", "--verbose", "-"],  # It writes these for Claude.
])
def test_an_option_the_runtime_does_not_write_is_left_to_codex(words):
    _require_owned_codex(compatibility.observed_help(0, EXEC_HELP_0_167_0),
                         compatibility.observed_help(0, FEATURES_0_167_0), ["codex", *words])


@pytest.mark.parametrize("words, refused", [
    (["--disable", "apps", "exec", "--json"], True),  # It would take ``exec``.
    (["--disable", "apps", "--ask-for-approval", "never", "exec", "-"], False),
    (["--disable=apps", "exec", "--json"], False),
    (["exec", "--model", "x", "a prompt"], True),
    (["exec", "-m", "x", "-"], True),
    (["exec", "-m", "x", "--json", "-"], False),
])
def test_a_codex_option_that_came_to_take_the_next_word_is_refused(words, refused):
    helps = {name: (text, text.replace(option, option + "...")) for name, text, option in (
        ("top", TOP_HELP_0_180_0, "--disable <FEATURE>"), ("exec", EXEC_HELP_0_167_0, "--model <MODEL>"))}
    features = compatibility.observed_help(0, FEATURES_0_167_0)

    def check(changed):
        assert helps["top"][0] != helps["top"][1] and helps["exec"][0] != helps["exec"][1]
        _require_owned_codex(compatibility.observed_help(0, helps["exec"][changed]), features,
                             ["codex", *words], helps["top"][changed])

    check(False)
    with (pytest.raises(compatibility.CompatibilityUnavailable, match="transport") if refused
          else contextlib.nullcontext()):
        check(True)


@pytest.mark.parametrize("vendor", ["claude", "codex"])
def test_an_option_that_came_to_need_a_second_value_is_refused(vendor):
    if vendor == "claude":
        def check(text):
            compatibility.require_claude(
                compatibility.observed_help(0, text), ["claude", "-p", "--model", "x", "--verbose"])
        text = "  -p, --print\n  --verbose\n  --model <MODEL>  The model\n"
    else:
        def check(text):
            _require_owned_codex(compatibility.observed_help(0, text), compatibility.observed_help(
                0, FEATURES_0_167_0), ["codex", "exec", "--model", "x", "--json", "-"])
        text = EXEC_HELP_0_167_0
    check(text)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        check(text.replace("--model <MODEL>", "--model <MODEL> <REVISION>"))


def test_agy_modes_are_the_known_words_in_the_description():
    help_text = compatibility.observed_help(0, """  --input-format   Input format (text, stream-json)
  --output-format  Output format (text, stream-json)
  --mode           Mode for a session (local, remote) of the agent (accept-edits, auto, plan)
""")
    compatibility.require_agy(help_text, [*AGY_STREAM, "--mode", "plan"])
    for value in ("local", "bogus"):
        with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
            compatibility.require_agy(help_text, [*AGY_STREAM, "--mode", value])
    for ending, refused in (("(auto)", True), ("(plan)", False), ("(accept-edits, plan) (beta)", False),
                            ("(beta)", False), ("(accept-edits, auto, plan). Default mode (auto).", False),
                            ("Default mode (auto).", False), ("(accept-edits, auto )", True),
                            ("(accept-edits, auto, default: auto)", True),
                            ("(auto). Default mode (auto).", True), ("(accept-edits|auto)", True),
                            ("accept-edits or auto", True), ("(edit/auto/ask)", True), ("(edit; auto; ask)", True),
                            ("edit or auto or ask", True), ("(edit OR auto OR ask)", True), ("(edit/auto/ask, see --defaults)", True),
                            (":\n          - auto: at once\n          - ask: after each change", True),
                            (":\n          - auto (at once)\n          - ask (after each change)", True),
                            ("\n          auto (at once)\n          ask (after each change)", True),
                            ("\n          auto (at once (beta))\n          ask (after each change)", True),
                            ("\n          ask\n          auto\n          edit", True),
                            ("\n          auto (at once)\n          ask  [after each change]", True),
                            (" Choices:\n          1. auto\n          2. ask, unlike plan", True),
                            (" Choices:\n          1. auto\n          2. plan", False),
                            (":\n          - auto runs at once\n          - ask asks first", True),
                            ("(edit/auto/plan)", False), ("in auto's own way", False), ("accept-edits, auto or plan", False),
                            ("(accept-edits, auto, plan). Available on (macOS, Linux).", False)):
        changed = compatibility.observed_help(0, help_text.text.replace("(accept-edits, auto, plan)", ending)
                                              .replace(" (local, remote)", ""))
        with (pytest.raises(compatibility.CompatibilityUnavailable, match="transport") if refused
              else contextlib.nullcontext()):
            compatibility.require_agy(changed, [*AGY_STREAM, "--mode", "plan"])


@pytest.mark.parametrize("names", [
    "--allowedTools, --allowed-tools",
    "--allowed-tools, --allowedTools",
])
def test_claude_accepts_comma_separated_long_aliases(names):
    help_text = compatibility.observed_help(0, f"""  -p, --print
  {names} <tools...>
  --disallowedTools, --disallowed-tools <tools...>
""")
    argv = ["claude", "-p", "--allowedTools", "Read", "--disallowedTools", "Edit"]
    compatibility.require_claude(help_text, argv)
    # Either spelling is refused when the option stops taking a value.
    switch = compatibility.observed_help(0, help_text.text.replace(" <tools...>", ""))
    for flag in ("--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools"):
        with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
            compatibility.require_claude(switch, ["claude", "-p", flag, "Read"])
    missing = compatibility.observed_help(0, help_text.text.replace("--allowedTools", "--allowedToolsExtra"))
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        compatibility.require_claude(missing, argv)


def _require_owned_codex(exec_help, features, argv, top=TOP_HELP_0_180_0):
    compatibility.require_owned_codex(compatibility.observed_help(0, top), exec_help, features, argv)


def _review_commands(tmp_path):
    from phase_loop_runtime import claude_seat_print, claude_seat_sdk, launcher, skill_eval_runner
    from phase_loop_runtime.advisor_board import research

    jail = SimpleNamespace(leg="claude", provider_argv0="/seat/bin/claude")
    seat = dict(model=None, effort=None, session_id="session")
    schema = launcher._closeout_schema_for_request(SimpleNamespace(action="review"))
    yield "claude", launcher.build_claude_command(
        tmp_path, SimpleNamespace(model="fixture", effort="high"), "prompt",
        permission_mode="plan", closeout_schema=schema, bypass_approvals=True)
    # Here the schema comes right before the prompt.
    yield "claude", launcher.build_claude_command(
        tmp_path, SimpleNamespace(model="fixture", effort="high"), "prompt",
        permission_mode="plan", closeout_schema=schema, bypass_approvals=False)
    yield "claude", panel._claude_tui_command(
        review_dir=tmp_path, repo_dir=tmp_path, model=None, effort=None, env={}, session_name="name")
    yield "claude", panel._broker_claude_tui_command(**seat, env={})
    yield "claude", panel._broker_claude_tui_command(**seat, env={}, sandboxed=jail, session_name="name")
    yield "claude", claude_seat_sdk.build_sdk_cli_argv(jail, **seat, env={}, session_name="name")
    yield "claude", claude_seat_print.print_command(jail, **seat, env={}, session_name="name")
    yield "claude", panel._claude_print_seat_command(None, None, brokered=True, env={})
    yield "claude", panel._claude_print_seat_command(
        None, None, brokered=False, env={}, add_dirs=[tmp_path], session_name="name")
    yield "gemini", panel._brokered_gemini_command(model="fixture", deadline_s=8)
    yield "gemini", panel._brokered_gemini_command(
        model="fixture", deadline_s=8, monitoring_policy="heartbeat_only")
    yield "gemini", panel._jailed_gemini_command("fixture")[2:]
    selection = SimpleNamespace(model="fixture", effort="high")
    yield "codex", launcher.build_codex_command(
        tmp_path, selection, "prompt", json_output=True, closeout_schema=schema, read_only=True)
    yield "codex", panel._brokered_codex_command(
        model=None, out_dir=tmp_path, out_file=tmp_path / "out", codex_effort_args=("-c", "a=b"))
    yield "codex", skill_eval_runner.command_for(tmp_path, SimpleNamespace(
        model="fixture", effort="high", executable=SimpleNamespace(path="/fixture/codex")), "prompt")
    yield "codex", ["codex", "--ask-for-approval", "never", "exec", *research.codex_mcp_args(
        SimpleNamespace(pmcp_command=("/fixture/pmcp",), pmcp_args=(), manifest_path=tmp_path)), "-"]


def test_every_option_a_review_command_passes_is_required(tmp_path):
    features = compatibility.observed_help(0, "\n".join(
        f"{name} stable true" for name in panel._BROKER_CODEX_DISABLED_FEATURES))
    checks = {
        "claude": compatibility.require_claude, "gemini": compatibility.require_agy,
        "codex": lambda help_text, argv: _require_owned_codex(help_text, features, argv),
    }
    shorts = {"claude": compatibility._CLAUDE_SHORTS, "codex": compatibility._CODEX_SHORTS, "gemini": {}}
    written = {"claude": compatibility.CLAUDE_OPTIONS, "codex": compatibility.CODEX_OPTIONS, "gemini": {}}
    for vendor, argv in _review_commands(tmp_path):
        assert vendor != "claude" or panel._claude_discovery_route(argv)
        before = argv[:argv.index("exec")] if vendor == "codex" else []  # See the next test.
        flags = {arg.partition("=")[0] for arg in argv[len(before):] if arg.startswith("--")}
        if vendor != "gemini":  # Its options are all checked, whatever they are.
            assert {arg for arg in argv if re.fullmatch("-[A-Za-z]", arg)} <= set(shorts[vendor])
        aliases = {long: short for short, long in shorts[vendor].items() if short in argv}
        flags |= set(aliases)

        def help_without(missing, changed=None):
            return compatibility.observed_help(0, "Options:\n" + "".join(
                f"  {aliases[flag] + ', ' if flag in aliases else ''}{flag}"
                + (" <value>" if bool(written[vendor].get(flag)) != (flag == changed) else "")
                + ("  (choices: text, json, stream-json)" if flag.endswith("-format") else "")
                + ("  (choices: read-only)" if flag == "--sandbox" and vendor == "codex" else "")
                + "\n" for flag in sorted(flags - {missing})))

        checks[vendor](help_without(None), argv)
        for flag in sorted(flags):
            with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
                checks[vendor](help_without(flag), argv)
                pytest.fail(f"{argv[0]} {flag} is passed but not required")
        if vendor == "gemini":  # agy's help does not say which options take a value.
            continue
        assert flags <= set(written[vendor])
        for flag in sorted(flags):
            with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
                checks[vendor](help_without(None, changed=flag), argv)
                pytest.fail(f"{argv[0]} {flag} changed whether it takes a value")


def test_every_change_in_what_an_option_takes_is_judged_by_the_words_after_it(tmp_path):
    """Each option of each command, against each way help can declare it. A list or an optional
    value matters only where the next word is not an option."""
    refused, accepted, after_a_word = True, False, None
    declared = {
        True: {" <v>": accepted, "  <v>": accepted, " [v]": accepted, " <v> [default: x]": accepted,
               " <v>  [default: x]": accepted, " <v>  Text (x)": accepted,
               "": refused, "  Text": refused, " <v> <w>": refused, " <v>  <w>": refused, "=<v>": refused,
               "[=<v>]": refused, " <v": refused, " [v": refused, " V": refused,
               "  <v": refused, "  [v": refused, " [v  Text": refused, " <v> Text": refused,
               "   <v": refused, "        [v  Text": refused,
               " <v>  <w": refused, " <v>   <w": refused, " <v>  [env: x,\n   y]": accepted, " <v>  [env: x": refused, " <v> ": accepted,
               " <v>...": after_a_word, " <v...>": after_a_word, " [v]...": after_a_word,
               " [v...]": after_a_word, " <v> [w]": after_a_word, " <v>  [w]": after_a_word},
        False: {"": accepted, "[=<v>]": accepted, "  Text": accepted, " [default: x]": accepted,
                "  [default: x]": accepted,
                " <v>": refused, "  <v>": refused, "=<v>": refused, " <v>...": refused, " <v": refused,
                " [v": refused, " V": refused, "  <v": refused, "  [v": refused, " [v  Text": refused,
                "  [v  Text": refused, "   <v": refused, "        [v  Text": refused, "    [v": refused, "  [env: x,\n   y]": accepted,
                "  [v ": refused, "  [v Text": refused, "  [v  Text [default: x]": refused, " ": accepted,
                " [v]": after_a_word, "  [v]": after_a_word, " [v]...": after_a_word, " [v...]": after_a_word},
    }
    lists = {"--tools", "--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools",
             "--add-dir", "--mcp-config"}
    features = compatibility.observed_help(0, "\n".join(
        f"{name} stable true" for name in panel._BROKER_CODEX_DISABLED_FEATURES))
    judged = set()
    for vendor, argv in _review_commands(tmp_path):
        if vendor == "gemini":  # agy's help does not say which options take a value.
            continue
        argv = [str(word) for word in argv]
        written = getattr(compatibility, vendor.upper() + "_OPTIONS")
        shorts = getattr(compatibility, f"_{vendor.upper()}_SHORTS")
        start = argv.index("exec") if vendor == "codex" else 0
        followed = {}  # Each option, by the help that declares it, and whether a word follows it.
        for index, word in enumerate(argv):
            name = shorts.get(word.partition("=")[0], word.partition("=")[0])
            if name in written:
                joined = "=" in word  # Written --option=value.
                after = [] if joined else argv[index + 1 + written[name]:][:1]
                word_after = bool(after) and not (after[0].startswith("-") and len(after[0]) > 1)
                key = name, vendor == "codex" and index < start, joined
                followed[key] = followed.get(key, False) or word_after

        def text(top, changed=None, form=""):
            return compatibility.observed_help(0, "Options:\n  -z, --other\n" + "".join(
                f"  {''.join(f'{short}, ' for short, long in shorts.items() if long == name)}{name}"
                + (form if (name, before, joined) == changed else " <value>" if written[name] else "")
                + ("  (choices: text, json, stream-json)" if name.endswith("-format") else "")
                + ("  (choices: read-only)" if name == "--sandbox" else "")
                + "\n" for name, before, joined in followed if before is top))

        for option, word_after in followed.items():
            for form, expected in declared[written[option[0]]].items():
                if expected is after_a_word:
                    expected = word_after and not (written[option[0]] and option[0] in lists)
                elif option[2] and form in ("=<v>", "[=<v>]"):
                    expected = accepted
                judged.add((expected, option[0]))
                try:
                    if vendor == "claude":
                        compatibility.require_claude(text(False, option, form), argv)
                    else:
                        compatibility.require_owned_codex(
                            text(True, option, form), text(False, option, form), features, argv)
                    result = accepted
                except compatibility.CompatibilityUnavailable as exc:
                    assert exc.reason == "transport"
                    result = refused
                assert result is expected, (vendor, option, form, argv)
    assert {(True, "--json-schema"), (True, "--output-last-message"), (True, "--disable")} <= judged


def test_codex_options_before_exec_are_checked_against_the_top_level_help(tmp_path):
    exec_help = compatibility.observed_help(0, EXEC_HELP_0_167_0)
    features = compatibility.observed_help(0, FEATURES_0_167_0)
    checked = set()
    for vendor, argv in _review_commands(tmp_path):
        before = argv[:argv.index("exec")] if vendor == "codex" else []
        for flag in {arg for arg in before if arg.startswith("--")}:
            checked.add(flag)
            for changed, reason in ((flag + "-gone <X>", "capability"), (flag, "transport")):
                top = re.sub(flag + " <[^>]+>", changed, TOP_HELP_0_180_0)
                assert top != TOP_HELP_0_180_0
                _require_owned_codex(exec_help, features, argv)
                with pytest.raises(compatibility.CompatibilityUnavailable, match=reason):
                    _require_owned_codex(exec_help, features, argv, top)
    assert checked == {"--ask-for-approval", "--disable"}
    # ``codex exec`` itself refuses this option.
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        _require_owned_codex(exec_help, features, ["codex", "exec", "--ask-for-approval", "never", "-"])


@pytest.mark.parametrize("option, value, text", [
    ("--permission-prompts", "none", "Who answers permission prompts on the host"),
    ("--permission-prompts", "none", "Who answers permission prompts on the host?"),
    ("--permission-prompts", "none", "Not only the host! See the guide"),
    ("--permission-prompts", "none", "Who answers permission prompts (on the host)"),
    ("--effort", "high", "Effort level (low latency available)"),
    ("--permission-prompts", "none", "Who answers on this\n      host (see the guide) for all\n      sessions"),
    ("--permission-mode", "dontAsk", "Permission mode (default manual)"),
    ("--permission-mode", "default", "Permission mode (manual, plan)"),
])
def test_plain_help_that_lists_no_choices_is_accepted(option, value, text):
    help_text = compatibility.observed_help(0, f"  {option} <value>  {text}")
    compatibility.require_claude(help_text, ["claude", option, value])


def test_plain_approval_choices_are_checked():
    features = compatibility.observed_help(0, FEATURES_0_167_0)
    exec_help = compatibility.observed_help(0, EXEC_HELP_0_167_0)
    command = ["codex", "--ask-for-approval", "never", "exec", "-"]
    text = "  -a, --ask-for-approval <POLICY>  Approval policy (untrusted, on-request, never)"
    _require_owned_codex(exec_help, features, command, text)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        _require_owned_codex(exec_help, features, command, text.replace(", never", ""))


@pytest.mark.parametrize("vendor, words, text, removed", [
    ("claude", ["-p", "--permission-prompts", "none"],
     '--print\n  --permission-prompts <target>  Who answers: "host" or "none"\n'
     '                                 (choices: "host", "none", default:\n'
     '                                 "host")', ', "none"'),
    ("claude", ["-p", "--permission-mode", "dontAsk"],
     '--print\n  --permission-mode <mode>  (choices: "manual", "dontAsk")', ', "dontAsk"'),
    ("claude", ["-p", "--permission-mode", "dontAsk"],
     "--print\n  --permission-mode <mode>  Permission mode (manual, plan, dontAsk)", ", dontAsk"),
    ("claude", ["-p", "--permission-prompts", "none"],
     "--print\n  --permission-prompts <target>  Who answers permission prompts (host, none)", ", none"),
    ("claude", ["-p", "--permission-mode", "default"],
     '--print\n  --permission-mode <mode>  (choices: "manual", "dontAsk")', '"manual", '),
    # Claude would only warn, then run at its default effort.
    ("claude", ["-p", "--effort", " High"],
     "--print\n  --effort <level>  Effort level for the current session\n"
     "                    (low, medium, high, xhigh, max)", " high,"),
    ("gemini", [*AGY_STREAM[1:], "--mode", "plan"],
     "--input-format  Input format for print mode (text, stream-json)\n"
     "  --output-format  Output format for print mode (text, json, stream-json) (default text)\n"
     "  --mode  Set the agent execution mode for this session (accept-edits, auto, plan)", ", plan"),
    ("codex", ["--ask-for-approval", "never"], None, "          - never:      Never"),
    ("codex", ["-s", "read-only"], None, "read-only, "),
])
def test_a_tool_control_needs_the_value_it_passes(vendor, words, text, removed):
    def check(text):
        if vendor == "codex":
            features = compatibility.observed_help(0, FEATURES_0_167_0)
            _require_owned_codex(compatibility.observed_help(0, EXEC_HELP_0_167_0), features,
                                 ["codex", *words, "exec", "-"], text)
        else:
            require = {"claude": compatibility.require_claude, "gemini": compatibility.require_agy}[vendor]
            require(compatibility.observed_help(0, "  -p, " + text if vendor == "claude" else "  " + text),
                    [vendor, *words])

    text = TOP_HELP_0_180_0 if text is None else text
    assert text.count(removed) == 1
    check(text)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        check(text.replace(removed, ""))


def test_an_optional_value_is_refused_only_where_it_would_take_the_prompt():
    help_text = compatibility.observed_help(0, "  -p, --print\n  --verbose [level]\n")
    compatibility.require_claude(help_text, ["claude", "--verbose", "-p", "prompt"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        compatibility.require_claude(help_text, ["claude", "-p", "--verbose", "prompt"])
    # Claude's ``-c`` is ``--continue``, not a setting.
    compatibility.require_claude(help_text, ["claude", "-p", "-c", "prompt"])


@pytest.mark.parametrize("words", [
    ["-c", "features.shell_tool=true"],
    ["-c", "features.shell_tool=false"],
    ["-cfeatures.shell_tool=true"],
    ["--config=features={shell_tool=true}"],
    ["-c", "features.shell_tool.some_setting=3"],
    ["--enable", "shell_tool"],
    ["--enable=shell_tool"],
    ["--disable", "shell_tool"],
])
def test_codex_must_list_every_feature_a_command_names(words):
    """The installed Codex refuses an unlisted feature, but can still turn on a removed one."""
    argv = ["codex", "exec", "-c", "a=b", "-c", 'web_search="disabled"', *words, "prompt"]
    help_text = compatibility.observed_help(
        0, "  -c, --config <key=value>\n  --enable <FEATURE>\n  --disable <FEATURE>\n")

    def check(row):
        _require_owned_codex(
            help_text, compatibility.observed_help(0, "apps  stable  true\n" + row), argv)

    for row in ("shell_tool  stable  false", "shell_tool  removed  true", "shell_tool  removed  false"):
        check(row)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        check("")


def test_skill_evaluation_needs_its_framing_and_read_tools(tmp_path):
    argv = next(argv for vendor, argv in _review_commands(tmp_path) if "features.shell_tool=true" in argv)
    for old, new, rows, reason in (
        ("", "", FEATURES_0_167_0, None),
        ("      --json\n", "      --json <FORMAT>\n", FEATURES_0_167_0, "transport"),
        ("", "", FEATURES_0_167_0.replace("\nshell_tool ", "\nother_tool "), "capability"),
    ):
        assert old in EXEC_HELP_0_167_0
        with (pytest.raises(compatibility.CompatibilityUnavailable, match=reason)
              if reason else contextlib.nullcontext()):
            _require_owned_codex(
                compatibility.observed_help(0, EXEC_HELP_0_167_0.replace(old, new) if old else EXEC_HELP_0_167_0),
                compatibility.observed_help(0, rows), argv)


@pytest.mark.parametrize("separator", [" ", "\n          "])
def test_codex_wrapped_reference_does_not_change_declared_alias(separator):
    extra = "\n      --check-keys\n          Fail on unknown keys from" + separator + "--config or the config file"
    help_text = compatibility.observed_help(0, EXEC_HELP_0_167_0 + extra)
    features = compatibility.observed_help(0, FEATURES_0_167_0)
    _require_owned_codex(help_text, features, ["codex", "exec", "-c", "a=b"])


@pytest.mark.parametrize("before", [True, False])
def test_wrapped_reference_cannot_override_format_choices(before):
    reference = "  --other\n          See\n          --output-format for details\n"
    declaration = "  --output-format <format> (choices: text, stream-json)\n"
    help_text = reference + declaration if before else declaration + reference
    argv = ["claude", "--output-format", "stream-json"]
    compatibility.require_claude(compatibility.observed_help(0, help_text), argv)
    changed = help_text.replace("text, stream-json", "text").replace("for details", "(choices: stream-json)")
    with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
        compatibility.require_claude(compatibility.observed_help(0, changed), argv)


def test_owned_codex_requires_selected_config_alias():
    help_text = compatibility.observed_help(0, EXEC_HELP_0_167_0.replace("-c, --config", "    --config"))
    features = compatibility.observed_help(0, FEATURES_0_167_0)
    _require_owned_codex(help_text, features, ["codex", "exec", "--config", "a=b"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        _require_owned_codex(help_text, features, ["codex", "exec", "-c", "a=b"])


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("prose", ["-c, --config or the config file", "--config, or -c, for the key"])
@pytest.mark.parametrize(("declared", "accepted"), [
    ("  -c, --config <key=value>", {"-c", "--config"}),
    ("      --config <key=value>", {"--config"}),
    ("      --other <key=value>", set()),
])
def test_wrapped_reference_never_declares_a_codex_option(before, prose, declared, accepted):
    wrapped = f"\n      --check-keys\n          Fail on unknown keys from\n          {prose}\n"
    fixture = EXEC_HELP_0_167_0.replace("  -c, --config <key=value>", declared)
    assert declared in fixture
    head, options, tail = fixture.partition("Options:\n")
    help_text = head + options + wrapped + tail if before else fixture + wrapped
    features = compatibility.observed_help(0, FEATURES_0_167_0)
    for flag in ("-c", "--config"):
        argv = ["codex", "exec", flag, "a=b"]
        observed = compatibility.observed_help(0, help_text)
        if flag in accepted:
            _require_owned_codex(observed, features, argv)
        else:
            with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
                _require_owned_codex(observed, features, argv)


def test_many_names_for_one_option_share_its_description():
    """The largest help a CLI may print stays cheap to check."""
    names = ", ".join(f"--alias{index}" for index in range(9000))
    help_text = compatibility.observed_help(0, f"  --tools, {names} <tools>\n" + "      text\n" * 9000)
    tracemalloc.start()
    try:
        compatibility.require_claude(help_text, ["claude", "--tools", "Read"])
        assert tracemalloc.get_traced_memory()[1] < 32 * 2**20
    finally:
        tracemalloc.stop()


def test_argument_prose_never_declares_an_option():
    help_text = compatibility.observed_help(0, """Arguments:
  [PROMPT]
          Read from the file named by
          --settings when set
Options:
  -p, --print
      --model <model>
""")
    compatibility.require_claude(help_text, ["claude", "-p", "--model", "m"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        compatibility.require_claude(help_text, ["claude", "-p", "--settings", "s"])


def test_short_reference_never_declares_an_alias_without_short_options():
    help_text = compatibility.observed_help(0, """Options:
  --print      Use
               -p, --print to print
""")
    compatibility.require_claude(help_text, ["claude", "--print"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        compatibility.require_claude(help_text, ["claude", "-p"])


def test_choices_after_a_bulleted_description_still_apply():
    help_text = compatibility.observed_help(0, """Options:
  -p, --print
      --output-format <format>
          Choose one:
          - text: plain
          [possible values: text, stream-json]
""")
    compatibility.require_claude(help_text, ["claude", "-p", "--output-format", "stream-json"])


def test_malformed_codex_feature_row_does_not_declare_a_capability():
    features = compatibility.observed_help(0, "hooks stable" + " " * 65536 + "unknown")
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        _require_owned_codex(
            compatibility.observed_help(0, EXEC_HELP_0_167_0), features, ["codex", "exec", "--disable", "hooks"],
        )


def test_review_budget_includes_parsing(tmp_path, monkeypatch):
    executable = tmp_path / "claude"
    executable.write_bytes(b"fixture")
    cancel = threading.Event()
    monkeypatch.setattr(compatibility, "require_claude", lambda *args: cancel.set())
    with pytest.raises(panel._ReviewOperationCancelled):
        panel._discover_review_cli(
            "claude", str(executable), ["claude", "-p"], {}, cancel=cancel, keep=[].append,
            invoke=lambda *args: subprocess.CompletedProcess([], 0, b"  -p, --print"),
        )


def test_selected_claude_print_alias_must_be_declared():
    help_text = compatibility.observed_help(0, "  --print")
    compatibility.require_claude(help_text, ["claude", "--print"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        compatibility.require_claude(help_text, ["claude", "-p"])


@pytest.mark.parametrize(("vendor", "window", "args"), [
    ("codex", "gemini", ["exec", "--sandbox", "read-only"]),
    ("gemini", "codex", ["--input-format", "stream-json", "--output-format", "stream-json"]),
])
def test_window_keeps_its_single_seat_start(tmp_path, monkeypatch, vendor, window, args):
    from phase_loop_runtime import seat_window_supply as supply

    executable = tmp_path / ("agy" if vendor == "gemini" else "codex")
    executable.write_bytes(b"fixture")
    monkeypatch.setattr(panel, "_seat_provider_source", lambda *a: (vendor, str(executable)))

    def seat_profile(**kwargs):
        assert kwargs.get("agy_stream_argv") is None
        return contextlib.nullcontext((str(executable), panel.SeatProfile(env={})))

    monkeypatch.setattr(panel, "seat_profile", seat_profile)
    argv = [executable.name, *args]
    ledger = supply.WindowLedger(tmp_path / "ledger.jsonl", supply.required_envelope(window))
    item = f"{vendor}_seat"
    with supply.ledger_scope(ledger), supply.item_scope(item):
        with supply.provider_start(argv), panel._seat_command_profile(argv, env={}, cwd=tmp_path) as (_, profile):
            assert profile.compatibility_check is None
    assert ledger.counts()[item] == 1


def test_codex_surface_reuses_jailed_contract():
    exec_help = compatibility.observed_help(0, EXEC_HELP_0_167_0)
    features = compatibility.observed_help(0, FEATURES_0_167_0)
    compatibility.require_codex(exec_help, features)
    without_json = compatibility.observed_help(0, exec_help.text.replace("--json", "--other"))
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        compatibility.require_codex(without_json, features)


@pytest.mark.parametrize("outcome", ["ready", "malformed", "timed_out", "closed_pipes", "cancelled"])
def test_bounded_capture_of_fake_executable(outcome):
    cancel = threading.Event()
    deadline = time.monotonic() + (0.15 if outcome in {"timed_out", "closed_pipes"} else 5)
    discovery = compatibility.Discovery(deadline_at=deadline, cancel=cancel)
    discovery.output_limit = 256
    code = {
        "ready": "import sys; print('stdout'); print('stderr', file=sys.stderr)",
        "malformed": "print('X' * 257)",
        "timed_out": "import time; time.sleep(30)",
        "closed_pipes": "import os, time; os.close(1); os.close(2); time.sleep(2)",
        "cancelled": "import time; time.sleep(30)",
    }[outcome]
    with subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        timer = threading.Timer(0.05, cancel.set)
        if outcome == "cancelled":
            timer.start()
        try:
            if outcome == "ready":
                assert discovery.capture(process) == (b"stdout\n", b"stderr\n")
            elif outcome == "closed_pipes":
                with pytest.raises(compatibility.CompatibilityTimedOut):
                    discovery.capture(process)
                assert process.poll() is None
            else:
                with pytest.raises(compatibility.CompatibilityUnavailable, match=outcome):
                    discovery.capture(process)
        finally:
            if timer.is_alive():
                timer.cancel()
                timer.join()
            panel._terminate_process_group(process)
        assert process.poll() is not None


# Owned Claude help starts after its review launch has checked identity.
@pytest.mark.parametrize("ended_by", ["deadline", "cancel"])
@pytest.mark.parametrize(("vendor", "stalled"), [
    ("claude", "handshake"), ("codex", "identity"), ("codex", "handshake"),
    ("gemini", "identity"), ("gemini", "handshake"), ("gemini-direct", "identity"),
])
def test_discovery_budget_covers_sandbox_startup(tmp_path, monkeypatch, vendor, stalled, ended_by):
    """A stalled sandbox start ends at the discovery deadline or cancellation, with its type."""
    owner = ["/usr/bin/bwrap", "--unshare-pid", "--"]
    stall = [sys.executable, "-c", "import time; time.sleep(30)"]
    started, launched = [], []
    cancel = threading.Event()
    timer = threading.Timer(0.3, cancel.set)

    # Time stands still until the sandbox starts, so a slow machine cannot end the check before it.
    def clock():
        return start + (real_clock() - launched[0] if launched else 0)

    def popen(*args, **kwargs):
        started.append(real_popen(*args, **kwargs))
        launched.append(real_clock())
        if ended_by == "cancel" and len(started) == 1:
            timer.start()
        return started[-1]

    real_popen, real_clock = subprocess.Popen, time.monotonic
    start = real_clock()
    monkeypatch.setattr(time, "monotonic", clock)
    monkeypatch.setattr(panel.subprocess, "Popen", popen)
    monkeypatch.setattr(panel, "_seat_owner", lambda *a, **kw: owner)
    monkeypatch.setattr(panel, "_probes_seat", lambda *a: True)
    if vendor == "gemini-direct":
        monkeypatch.setattr(panel, "_filtered_holder_namespace", lambda: None)
    else:
        monkeypatch.setattr(panel, "_seat_command_profile", lambda *a, **kw: contextlib.nullcontext(
            (["/fixture"], panel.SeatProfile(env={}))))
    if stalled == "identity":
        monkeypatch.setattr(panel, "_compose_launch_prefix", lambda *a, **kw: stall)
    else:
        # The owner holds its info pipe open without ever reporting an init.
        monkeypatch.setattr(panel, "_compose_launch_prefix", lambda *a, **kw: owner)
        monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **kw: None)
        monkeypatch.setattr(panel, "_with_bwrap_lifecycle_fds", lambda *a: stall)
    subject = tmp_path / vendor
    subject.write_bytes(b"fixture")
    options = dict(deadline_at=start + (0.3 if ended_by == "deadline" else 20), cancel=cancel)
    held = panel._EGRESS_LAUNCH_PREFIX.set(("/fixture-prefix",))
    try:
        with pytest.raises(compatibility.CompatibilityTimedOut if ended_by == "deadline"
                           else panel._ReviewOperationCancelled):
            if vendor == "gemini-direct":
                image = gemini_heartbeat.VerifiedImage.from_bytes(f"fixture {ended_by}".encode())
                with contextlib.closing(image):
                    panel._require_agy_compatibility(
                        image, {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, AGY_STREAM, **options)
            elif vendor == "gemini":
                digest = compatibility.sha256(b"fixture").hexdigest()
                panel._require_agy_compatibility(
                    SimpleNamespace(sha256=digest), {}, AGY_STREAM, **options,
                    dependency=SimpleNamespace(subject_sha256=digest, subject_source=str(subject),
                                               revalidate=lambda: None))
            else:
                invoke = None if vendor == "codex" else lambda args, discovery, held: (
                    panel._capture_compatibility_command(
                        owner, [str(subject), *args], env={}, pass_fds=(), discovery=discovery))
                panel._discover_review_cli(
                    vendor, subject, [vendor], {}, invoke=invoke, keep=[].append, **options)
    finally:
        panel._EGRESS_LAUNCH_PREFIX.reset(held)
        timer.cancel()
    assert time.monotonic() - start < 3
    assert len(started) == 1 and started[0].poll() is not None


@pytest.mark.parametrize("supervised", [False, True])
@pytest.mark.parametrize("source", ["argument", "board"])
def test_cancel_ends_the_identity_check_before_a_review(tmp_path, monkeypatch, supervised, source):
    """The review's own identity check precedes discovery and stops on the same event."""
    monkeypatch.setattr(panel, "_filtered_holder_namespace", lambda: 1)
    monkeypatch.setattr(panel, "_seat_owner", lambda *a, **kw: [])
    monkeypatch.setattr(panel, "_probes_seat", lambda *a: True)
    monkeypatch.setattr(panel, "_compose_launch_prefix", lambda *a, **kw: [
        sys.executable, "-c", "import time; time.sleep(30)"])
    cancel = threading.Event()
    timer = threading.Timer(0.3, cancel.set)
    token = panel._BOARD_CANCEL.set(cancel if source == "board" else None)
    start = time.monotonic()
    timer.start()
    try:
        with pytest.raises(panel._ReviewOperationCancelled):
            panel.launch_owned(
                ["/fixture"], role=panel.SeatLaunchRole.PROVIDER_REVIEW,
                profile=panel.SeatProfile(env={}), cwd=str(tmp_path),
                preflight_cancel=cancel if source == "argument" else None,
                **({"supervisor": lambda command, fds: command} if supervised else {}))
    finally:
        timer.cancel()
        panel._BOARD_CANCEL.reset(token)
    assert time.monotonic() - start < 3


def test_cancelled_identity_check_starts_nothing(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(panel.subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    with pytest.raises(panel._ReviewOperationCancelled):
        panel._run_identity_probe(["/fixture"], timeout=1, cancel=cancel)


@pytest.mark.parametrize("cancellable", [False, True])
def test_an_identity_probe_that_survives_its_kill_is_not_waited_for(monkeypatch, cancellable):
    cancel = threading.Event() if cancellable else None
    waits = []

    class Survivor:
        returncode = None

        def __init__(self, *args, **kwargs):
            self.stdout, self.stderr = io.StringIO(), io.StringIO()

        def communicate(self, timeout):
            if cancel is not None:
                cancel.set()
            raise subprocess.TimeoutExpired("probe", timeout)

        def kill(self):
            raise PermissionError("not permitted")

        def wait(self, timeout=None):
            assert timeout is not None, "waited without a limit"
            waits.append(self)
            raise subprocess.TimeoutExpired("probe", timeout)

    monkeypatch.setattr(panel.subprocess, "Popen", Survivor)
    with pytest.raises(panel.ProviderProcessGroupQuiescenceError):
        panel._require_seat_identity(["/fixture"], cancel=cancel,
                                     deadline_at=time.monotonic() + (30 if cancellable else 0.01))
    assert len(waits) == 1 and waits[0].stdout.closed and waits[0].stderr.closed


def test_arguments_after_the_separator_are_not_options():
    help_text = compatibility.observed_help(0, "  --model <model>\n")
    compatibility.require_claude(help_text, ["claude", "--model", "m", "--", "-p", "--prompt-text"])
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        compatibility.require_claude(help_text, ["claude", "--verbose", "--", "x"])
    codex = [compatibility.observed_help(0, text) for text in (EXEC_HELP_0_167_0, FEATURES_0_167_0)]
    _require_owned_codex(*codex, ["codex", "exec", "--json", "--", "-c", "--sandbox"])


@pytest.mark.parametrize(("option", "value", "reason"), [
    ("--sandbox", "made-up", "transport"), ("--disable", "missing_feature", "capability"),
])
@pytest.mark.parametrize("joined", [True, False])
def test_codex_option_values_are_checked_in_both_spellings(option, value, reason, joined):
    codex = [compatibility.observed_help(0, text) for text in (EXEC_HELP_0_167_0, FEATURES_0_167_0)]
    argv = ["codex", "exec", *([f"{option}={value}"] if joined else [option, value])]
    with pytest.raises(compatibility.CompatibilityUnavailable, match=reason):
        _require_owned_codex(*codex, argv)


@pytest.mark.parametrize(("harness", "args", "selected"), [
    ("claude", ["-p", "text"], True), ("claude", ["--print", "text"], True),
    ("claude", ["auth", "status"], False), ("claude", ["--", "-p"], False),
    ("gemini", ["--input-format", "stream-json"], True),
    ("gemini", ["--input-format=stream-json"], True), ("gemini", ["models"], False),
])
def test_every_review_transport_spelling_selects_discovery(tmp_path, monkeypatch, harness, args, selected):
    provider = tmp_path / {"claude": "claude", "gemini": "agy"}[harness]
    provider.write_text("#!/bin/sh\n")
    provider.chmod(0o700)
    chosen = []

    @contextlib.contextmanager
    def seat_profile(*, agy_stream_argv=None, **kwargs):
        chosen.append(agy_stream_argv is not None)
        yield "/fixture", panel.SeatProfile(env={})

    monkeypatch.setattr(panel, "seat_profile", seat_profile)
    with panel._seat_command_profile([str(provider), *args], env={"HOME": str(tmp_path)},
                                     cwd=tmp_path) as (_, profile):
        assert (profile.compatibility_check is not None or chosen == [True]) is selected


def test_direct_gemini_discovery_never_builds_a_namespace(tmp_path, monkeypatch):
    monkeypatch.setattr(panel._sandbox_egress, "isolated_network",
                        lambda **kw: pytest.fail("discovery built a namespace"))
    image = gemini_heartbeat.VerifiedImage.from_bytes(b"fixture without a namespace")
    with contextlib.closing(image), pytest.raises(
            compatibility.CompatibilityUnavailable, match="transport"):
        panel._require_agy_compatibility(
            image, {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, AGY_STREAM)


def test_owned_review_holds_its_namespace_before_discovery(tmp_path, monkeypatch):
    class Launched(Exception):
        pass

    def launch(*args, **kwargs):
        # The review's compatibility check runs inside this launch.
        assert panel._EGRESS_LAUNCH_PREFIX.get() == ("/fixture-prefix",)
        raise Launched

    monkeypatch.setattr(panel, "_seat_command_profile", lambda *a, **kw: contextlib.nullcontext(
        (["/fixture"], panel.SeatProfile(env={}))))
    monkeypatch.setattr(panel._sandbox_egress, "isolated_network",
                        lambda **kw: contextlib.nullcontext(("/fixture-prefix",)))
    monkeypatch.setattr(panel, "launch_owned", launch)
    assert not panel._EGRESS_LAUNCH_PREFIX.get()
    with pytest.raises(Launched):
        panel._run_leg_with_liveness(["agy"], cwd=tmp_path, env={}, deadline_s=5, input_text=None)


def test_sandbox_startup_failure_within_budget_keeps_its_reason():
    def invoke(args, discovery):
        raise panel._sandbox_egress.SeatIdentityUnverified("seat_owner_unavailable")

    with pytest.raises(panel._sandbox_egress.SeatIdentityUnverified, match="seat_owner_unavailable"):
        panel._observe_provider_cli(
            "/fixture", {}, (("--help",),), discovery=compatibility.Discovery(),
            revalidate=lambda: None, invoke=invoke)


def test_compatibility_timeout_preserves_subprocess_fields():
    with pytest.raises(subprocess.TimeoutExpired) as error:
        compatibility.Discovery(timeout_s=0).remaining()
    assert error.value.cmd == "provider compatibility check"
    assert error.value.timeout == 0
    assert error.value.output is error.value.stdout is error.value.stderr is None


@pytest.mark.parametrize("vendor", ["claude", "codex", "gemini"])
def test_discovery_and_review_timeouts_stay_distinct(tmp_path, monkeypatch, vendor):
    def launch(*args, **kwargs):
        raise failure

    monkeypatch.setattr(panel, "_run_leg_with_liveness", launch)
    monkeypatch.setattr(panel, "_leg_auth_ok", lambda *a, **kw: (True, ""))
    monkeypatch.setattr(panel, "_probe_codex_command_sandbox", lambda *a, **kw: None)

    def run():
        if vendor != "claude":
            return panel._exec_leg(vendor, tmp_path, tmp_path, deadline_s=60)
        return panel._run_claude_print_session(
            ["claude", "-p"], "", env={}, cwd=tmp_path, timeout_s=60, backstop_s=60,
        )[:3]

    failure = compatibility.CompatibilityTimedOut(15)
    with pytest.raises(compatibility.CompatibilityTimedOut) as error:
        run()
    assert panel._exception_failure(error.value) == (
        "provider_compatibility_timed_out (retry the provider compatibility check)"
    )
    failure = subprocess.TimeoutExpired(vendor, 60)
    assert run() == (124, "", "timeout after 60s")


def test_brokered_president_reports_discovery_failure(monkeypatch):
    from phase_loop_runtime import president_adapter
    from phase_loop_runtime.advisor_board.backing import CredentiallessAdapterFailure
    from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD

    def fail(*args):
        raise CredentiallessAdapterFailure("broker") from compatibility.CompatibilityTimedOut(15)

    president = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env={})
    monkeypatch.setattr(president, "_launch", fail)
    result = president._invoke("gemini", "prompt")
    assert result["code"] == "president_invocation_failed"
    assert result["detail"] == "provider_compatibility_timed_out (retry the provider compatibility check)"


def test_bounded_gemini_president_preserves_discovery_timeout(tmp_path, monkeypatch):
    from phase_loop_runtime import president_adapter
    from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(panel, "_run_leg_with_liveness", fail)
    monkeypatch.setattr(panel, "_broker_leg_env", lambda *args: {})
    monkeypatch.setattr(president_adapter, "_president_agy_environment", contextlib.nullcontext)
    president = president_adapter.PresidentInvoke(DEFAULT_BOARD, base_env={})
    failure = compatibility.CompatibilityTimedOut(15)
    with pytest.raises(compatibility.CompatibilityTimedOut):
        president._launch_gemini("model", "prompt", tmp_path)
    failure = subprocess.TimeoutExpired("agy", 60)
    assert president._launch_gemini("model", "prompt", tmp_path) == (
        124, "", "Gemini president deadline exceeded",
    )


@pytest.mark.parametrize("replacement", [True, False])
def test_held_subject_rejects_replacement(tmp_path, monkeypatch, replacement):
    provider = tmp_path / "claude"
    provider.write_bytes(b"original")
    monkeypatch.setattr(panel._sandbox_policy, "staging_root", lambda: tmp_path)
    revalidate, at_end = _subject(provider)
    provider.rename(tmp_path / "previous")
    if replacement:
        provider.write_bytes(b"replacement")
    with pytest.raises(compatibility.CompatibilityUnavailable, match="subject_changed"):
        revalidate()


@pytest.mark.parametrize("replaced", [True, False])
@pytest.mark.parametrize("route", ["owned", "supervised", "jailed_gemini"])
def test_executable_replaced_after_discovery_never_starts(tmp_path, monkeypatch, route, replaced):
    """The last step before a spawn checks that the discovered executable is still there."""
    from phase_loop_runtime import gemini_heartbeat, seat_jail, seat_resource_caps

    class Spawned(Exception):
        pass

    provider = tmp_path / "provider"
    provider.write_bytes(b"checked build")

    def update(*args, **kwargs):
        if replaced:
            (tmp_path / "next").write_bytes(b"unchecked build")
            (tmp_path / "next").replace(provider)

    def spawn(*args, before_spawn=None, **kwargs):
        if before_spawn is not None:
            before_spawn()
        raise Spawned

    if route == "jailed_gemini":
        image = gemini_heartbeat.VerifiedImage.from_bytes(provider.read_bytes())
        jail = seat_jail.SeatJail(
            leg="gemini", process_owner=(), path_map={}, env={}, pass_fds=(), seccomp_fd=-1,
            profile_id="", profile_digest="", filter_digest="", provider_path=str(provider))
        seat = panel._JailedGeminiSeat(
            jail, jail, 1, b"", tmp_path, tmp_path, image_sha256=image.sha256,
            compatibility_image=image, private_proxy_token=b"proxy fixture")
        monkeypatch.setattr(panel, "_require_agy_compatibility", lambda *a, **kw: None)
        monkeypatch.setattr(panel, "_require_qualified_jail", lambda *a, **kw: None)
        monkeypatch.setattr(panel, "_compose_seat_jail_prefix", lambda *a: [])
        monkeypatch.setattr(panel, "_require_jailed_seat_identity", update)
        monkeypatch.setattr(panel, "_cleanup_jailed_seat", lambda *a, **kw: None)
        monkeypatch.setattr(seat_resource_caps, "live_seat_key", lambda: "fixture")
        monkeypatch.setattr(seat_resource_caps, "capped_popen", spawn)

        def launch():
            panel._exec_jailed_gemini_leg(
                seat, deadline_s=10, model="fixture", prompt="fixture", broker_evidence=None)
    else:
        argv = [str(provider), "--tools", "Read"]

        def discover(**kwargs):
            return panel._discover_review_cli(
                "claude", str(provider), argv, {}, keep=[].append,
                invoke=lambda *a: subprocess.CompletedProcess([], 0, b"  --tools <tools>\n"))

        def supervisor(command, fds):
            update()
            return command

        monkeypatch.setattr(panel, "_filtered_holder_namespace", lambda: 1)
        monkeypatch.setattr(panel, "_seat_owner", lambda *a, **kw: [])
        monkeypatch.setattr(panel, "_probes_seat", lambda *a: False)
        monkeypatch.setattr(panel, "_compose_launch_prefix", lambda *a, **kw: [])
        monkeypatch.setattr(panel.subprocess, "Popen", spawn)

        def launch():
            panel.launch_owned(
                argv, role=panel.SeatLaunchRole.PROVIDER_REVIEW, cwd=str(tmp_path),
                profile=panel.SeatProfile(env={}, compatibility_check=discover),
                **({"supervisor": supervisor} if route == "supervised" else {"spawn_hook": update}))

    with pytest.raises(compatibility.CompatibilityUnavailable if replaced else Spawned,
                       match="subject_changed" if replaced else None):
        launch()


@pytest.mark.parametrize("vendor,supervised,change,also_input", [
    *((vendor, supervised, change, None) for vendor in ("claude", "codex")
      for supervised in (False, True) for change in ("none", "renamed", "replaced", "rewritten")),
    *(("claude", supervised, change, also_input) for supervised in (False, True)
      for change in ("replaced", "rewritten") for also_input in ("option", "file", "folder")),
    ("codex", False, "replaced", "file"), ("codex", False, "rewritten", "folder"),
])
def test_sandbox_never_opens_a_later_build(tmp_path, monkeypatch, vendor, supervised, change, also_input):
    """Bubblewrap opens its bind sources after the spawn. An update that lands in between
    must not start: the sandbox runs the checked build, also when the same file is an input."""
    runtime = tmp_path / "vendor/x86_64-unknown-linux-musl"
    provider = runtime / "bin/codex" if vendor == "codex" else tmp_path / "claude"
    (runtime / "codex-path").mkdir(parents=True)
    provider.parent.mkdir(exist_ok=True)

    def build(path, name):
        path.write_text(f"#!/bin/sh\necho {name}\n")
        path.chmod(0o755)

    build(provider, "checked")
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex/auth.json").write_text("{}")
    login = home / ".claude/.credentials.json"
    login.parent.mkdir()
    login.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fixture", "expiresAt": int((time.time() + 86400) * 1000),
        "scopes": ["user:inference"], "subscriptionType": "max"}}))
    login.chmod(0o600)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    popen = subprocess.Popen
    updates = []

    def update_then_start(command, *args, **kwargs):
        updates.append(change)
        if change == "renamed":
            provider.rename(tmp_path / "previous")
        if change == "rewritten":
            build(provider, "unchecked")
        elif change != "none":
            build(tmp_path / "next", "unchecked")
            (tmp_path / "next").replace(provider)
        return popen(command, *args, **kwargs)

    monkeypatch.setattr(panel, "_discover_review_cli", lambda harness, executable, *a, **kw:
                        panel._compatibility_subject(executable, None, keep=kw["keep"]))
    with contextlib.ExitStack() as stack:
        prefix = stack.enter_context(panel._sandbox_egress.isolated_network(timeout_s=60, required=True))
        stack.callback(panel._EGRESS_LAUNCH_PREFIX.reset, panel._EGRESS_LAUNCH_PREFIX.set(tuple(prefix)))
        command, profile = stack.enter_context(panel._seat_command_profile(
            [str(provider), "exec", "--tools", "Read",
             *(["--append-system-prompt-file", str(provider)] if also_input == "option" else [])],
            env=env, cwd=tmp_path, readonly_paths={
                "file": (provider,), "folder": (provider.parent,)}.get(also_input, ())))
        monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **kw: None)
        monkeypatch.setattr(panel.subprocess, "Popen", update_then_start)
        process = panel.launch_owned(
            command, role=panel.SeatLaunchRole.PROVIDER_REVIEW, profile=profile, cwd=str(tmp_path),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            **({"supervisor": lambda command, fds: command} if supervised else {}))
        stdout, stderr = process.communicate(timeout=30)
    assert updates == [change]
    assert not list(panel._sandbox_policy.staging_root().glob("pl-seat-output-*"))
    assert (process.returncode, stdout.strip()) == (0, "checked"), stderr


@pytest.mark.parametrize("compatible", [True, False])
@pytest.mark.parametrize("vendor", ["claude", "codex"])
def test_an_update_undone_during_discovery_cannot_answer_for_the_build_that_runs(
        tmp_path, monkeypatch, vendor, compatible):
    """The whole folder is swapped for each discovery command and swapped back after it, so
    the file at the path is unchanged at every check. Its own help must still decide."""
    live = tmp_path / "live"
    inside = "x86_64-unknown-linux-musl/bin/codex" if vendor == "codex" else "claude"
    option = "--model" if vendor == "codex" else "--tools"

    def build(folder, name, declared):
        program = folder / inside
        program.parent.mkdir(parents=True)
        if vendor == "codex":
            (program.parents[1] / "codex-path").mkdir()
        program.write_text(
            f"#!/bin/sh\ncase \"$*\" in\n*--help) echo '  {declared} <value>' ;;\n"
            f"'features list') echo 'apps  stable  true' ;;\n*) echo {name} ;;\nesac\n")
        program.chmod(0o755)

    build(live, "checked", option if compatible else "--other")
    build(tmp_path / "update", "unchecked", "--other" if compatible else option)
    login = tmp_path / "home/.claude/.credentials.json"
    login.parent.mkdir(parents=True)
    login.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fixture", "expiresAt": int((time.time() + 86400) * 1000),
        "scopes": ["user:inference"], "subscriptionType": "max"}}))
    login.chmod(0o600)
    (tmp_path / "home/.codex").mkdir()
    (tmp_path / "home/.codex/auth.json").write_text("{}")
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    popen, capture = subprocess.Popen, compatibility.Discovery.capture
    swapped = []

    def swap_then_start(command, *args, **kwargs):
        if command[-1] in ("--help", "list"):
            live.rename(tmp_path / "old")
            (tmp_path / "update").rename(live)
            swapped.append(command[-1])
        return popen(command, *args, **kwargs)

    def capture_then_restore(self, process):
        try:
            return capture(self, process)
        finally:
            live.rename(tmp_path / "update")
            (tmp_path / "old").rename(live)

    monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **kw: None)
    monkeypatch.setattr(compatibility.Discovery, "capture", capture_then_restore)
    with contextlib.ExitStack() as stack:
        prefix = stack.enter_context(panel._sandbox_egress.isolated_network(timeout_s=60, required=True))
        stack.callback(panel._EGRESS_LAUNCH_PREFIX.reset, panel._EGRESS_LAUNCH_PREFIX.set(tuple(prefix)))
        command, profile = stack.enter_context(panel._seat_command_profile(
            [str(live / inside), *(["exec"] if vendor == "codex" else []), option, "fixture"],
            env=env, cwd=tmp_path))
        monkeypatch.setattr(panel.subprocess, "Popen", swap_then_start)

        def launch():
            return panel.launch_owned(
                command, role=panel.SeatLaunchRole.PROVIDER_REVIEW, profile=profile, cwd=str(tmp_path),
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)

        if compatible:
            stdout, stderr = launch().communicate(timeout=30)
            assert stdout.strip() == "checked", stderr
        else:
            with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
                launch()
    commands = ["--help", "--help", "list"] if vendor == "codex" else ["--help"]
    assert swapped == commands  # Requirements are checked once every command has answered.
    assert not list(panel._sandbox_policy.staging_root().glob("pl-seat-output-*"))


def _subject(provider, at_end=None, **limits):
    """A subject with its private copy, and the removals it registers."""
    at_end = [] if at_end is None else at_end
    return panel._compatibility_subject(str(provider), None, keep=at_end.append, **limits), at_end


@pytest.mark.parametrize("replaced", [False, True])
def test_a_verified_digest_is_the_only_content_that_starts(tmp_path, replaced):
    """Skill evaluation pins its executable before it stages its files."""
    provider = tmp_path / "x86_64-unknown-linux-musl/bin/codex"
    provider.parent.mkdir(parents=True)
    (provider.parents[1] / "codex-path").mkdir()
    build = "#!/bin/sh\ncase \"$*\" in *--help) echo '  --model <value>' ;; *) echo 'apps  stable  true' ;; esac\n"
    provider.write_text(build)
    provider.chmod(0o755)
    pinned = hashlib.sha256(provider.read_bytes()).hexdigest()
    (tmp_path / "home/.codex").mkdir(parents=True)
    (tmp_path / "home/.codex/auth.json").write_text("{}")
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    with contextlib.ExitStack() as stack:
        prefix = stack.enter_context(panel._sandbox_egress.isolated_network(timeout_s=60, required=True))
        stack.callback(panel._EGRESS_LAUNCH_PREFIX.reset, panel._EGRESS_LAUNCH_PREFIX.set(tuple(prefix)))
        command, profile = stack.enter_context(panel._seat_command_profile(
            [str(provider), "exec", "--model", "fixture"], env=env, cwd=tmp_path, executable_sha256=pinned))
        if replaced:
            provider.write_text(build + "# another build with the same options\n")

        def check():
            return profile.compatibility_check(deadline_at=None, cancel=None)

        if replaced:
            with pytest.raises(compatibility.CompatibilityUnavailable, match="subject_changed"):
                check()
        else:
            assert Path(check().copy()).read_text() == build
    assert not list(panel._sandbox_policy.staging_root().glob("pl-seat-output-*"))


def test_only_the_mount_the_program_runs_from_is_held(tmp_path, monkeypatch):
    monkeypatch.setattr(panel._sandbox_policy, "staging_root", lambda: tmp_path)
    provider = tmp_path / "bin/claude"
    provider.parent.mkdir()
    provider.write_bytes(b"checked build")
    subject, at_end = _subject(provider)

    def held(prefix, *command):
        mounts = compatibility.held_prefix(prefix, command, subject)
        copies = {item for item in mounts if "/pl-seat-output-" in item}
        assert all(open(copy, "rb").read() == b"checked build" for copy in copies)
        return ["COPY" if item in copies else item for item in mounts]

    copy = ["--ro-bind", "COPY"]
    program, given = ["--ro-bind", str(provider), "/cli"], ["--ro-bind", str(provider), "/input"]
    around = ["--ro-bind", str(provider.parent), "/run"]
    assert held([*given, *program], "env", "/cli", "/input") == [*given, *copy, "/cli"]
    assert held([*program, *given], "/cli", "/input") == [*copy, "/cli", *given]
    assert held([*program, *program], "/cli") == [*program, *copy, "/cli"]
    assert held([*around, *given], "/run/claude") == [*around, *copy, "/run/claude", *given]
    assert held(["env"], str(provider)) == ["env"]
    with pytest.raises(compatibility.CompatibilityUnavailable, match="subject_changed"):
        held(given, "/cli")
    assert len(at_end) == len(list(tmp_path.glob("pl-seat-output-*/provider"))) == 1  # One copy for them all.
    for remove in at_end:
        remove()
    assert not list(tmp_path.glob("pl-seat-output-*"))


@pytest.mark.parametrize("noexec,ram,options,chosen", [
    ("", "", "", "cache"),
    ("cache", "", "", "temp"),
    ("cache", "", "explicit", None),  # An explicit choice is kept, not worked around.
    ("cache temp", "memory", "", "memory degraded"),
    ("cache", "temp", "", "memory"),  # Disk first, wherever it is.
    ("cache", "temp memory", "", "temp degraded"),
    ("cache", "temp memory", "refuse", None),
    ("cache temp memory", "", "", None),
])
def test_a_copy_goes_where_programs_can_run(tmp_path, monkeypatch, noexec, ram, options, chosen):
    """A host whose cache cannot run programs still starts its installed CLI."""
    policy = panel._sandbox_policy
    roots = {name: tmp_path / name for name in ("cache", "temp", "memory")}
    for root in roots.values():
        root.mkdir()
    monkeypatch.setattr(policy, "staging_root", lambda: roots["cache"])
    monkeypatch.setattr(policy, "legacy_staging_root", lambda: roots["temp"])
    monkeypatch.setattr(policy, "SHARED_MEMORY_ROOT", roots["memory"])
    monkeypatch.setattr(policy, "is_ram_backed", lambda path: Path(path).name in ram.split())
    monkeypatch.setattr(policy, "_RAM_FALLBACK_WARNED", set())
    monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(
        f_flag=os.ST_NOEXEC if Path(path).name in noexec.split() else 0))
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_STAGING_DIR", str(roots["cache"]) if options == "explicit" else "")
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_REFUSE_RAM", "1" if options == "refuse" else "")
    provider = tmp_path / "claude"
    provider.write_bytes(b"checked build")
    if chosen is None:
        with pytest.raises(compatibility.CompatibilityUnavailable, match="staging"):
            _subject(provider)
        return
    name, *degraded = chosen.split()
    with pytest.warns(RuntimeWarning, match="DEGRADED") if degraded else contextlib.nullcontext():
        subject, at_end = _subject(provider)
    assert Path(subject.copy()).parent.parent == roots[name]
    for remove in at_end:
        remove()
    assert not list(roots[name].iterdir())


@pytest.mark.parametrize("problem", ["noexec", "missing", "full"])
def test_a_copy_that_cannot_be_staged_refuses_with_its_fix(tmp_path, monkeypatch, problem):
    provider = tmp_path / "claude"
    provider.write_bytes(b"checked build")
    staging = tmp_path / "staging"
    if problem != "missing":
        staging.mkdir()
    monkeypatch.setattr(panel._sandbox_policy, "staging_root", lambda: staging)
    monkeypatch.setattr(panel._sandbox_policy, "legacy_staging_root", lambda: staging)
    monkeypatch.setattr(panel._sandbox_policy, "SHARED_MEMORY_ROOT", staging)
    if problem == "noexec":
        monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_flag=os.ST_NOEXEC))
    if problem == "full":
        def full(*args):
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(os, "sendfile", full)
    at_end = []
    with pytest.raises(compatibility.CompatibilityUnavailable, match="staging"):
        _subject(provider, at_end)
    for remove in at_end:
        remove()
    assert not staging.exists() or not list(staging.iterdir())


@pytest.mark.parametrize("vendor,supervised", [
    ("claude", False), ("claude", True), ("codex", False), ("codex", True)])
def test_held_program_can_restart_itself_and_stays_read_only(tmp_path, monkeypatch, vendor, supervised):
    """Codex starts its command sandbox, and Claude its search tools, from /proc/self/exe."""
    runtime = tmp_path / "vendor/x86_64-unknown-linux-musl"
    program = runtime / "bin/codex" if vendor == "codex" else tmp_path / "claude"
    (runtime / "codex-path").mkdir(parents=True)
    (runtime / "codex-path/rg").write_text("tool")
    program.parent.mkdir(exist_ok=True)
    # A real binary: a script's /proc/self/exe names its interpreter.
    shutil.copy2(os.path.realpath("/usr/bin/python3"), program)
    login = tmp_path / "home/.claude/.credentials.json"
    login.parent.mkdir(parents=True)
    login.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fixture", "expiresAt": int((time.time() + 86400) * 1000),
        "scopes": ["user:inference"], "subscriptionType": "max"}}))
    login.chmod(0o600)
    (tmp_path / "home/.codex").mkdir()
    (tmp_path / "home/.codex/auth.json").write_text("{}")
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    script = """import os, subprocess, sys
own = os.readlink("/proc/self/exe")
print(subprocess.run([own, "-I", "-S", "-c", "print('restarted')"], capture_output=True, text=True).stdout.strip())
for change in (lambda: os.chmod(own, 0o755), lambda: os.unlink(own), lambda: open(os.path.dirname(own) + "/new", "w")):
    try: change()
    except OSError as error: print(error.strerror)
tools = os.path.dirname(os.path.dirname(own)) + "/codex-path/rg"
print(os.path.exists(tools))
"""
    monkeypatch.setattr(panel, "_discover_review_cli", lambda harness, executable, *a, **kw:
                        panel._compatibility_subject(executable, None, keep=kw["keep"]))
    monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **kw: None)
    with contextlib.ExitStack() as stack:
        prefix = stack.enter_context(panel._sandbox_egress.isolated_network(timeout_s=60, required=True))
        stack.callback(panel._EGRESS_LAUNCH_PREFIX.reset, panel._EGRESS_LAUNCH_PREFIX.set(tuple(prefix)))
        command, profile = stack.enter_context(panel._seat_command_profile(
            [str(program), "-I", "-S", "-c", script, "exec", "--tools", "Read"], env=env, cwd=tmp_path))
        assert profile.compatibility_check is not None
        process = panel.launch_owned(
            command, role=panel.SeatLaunchRole.PROVIDER_REVIEW, profile=profile, cwd=str(tmp_path),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            **({"supervisor": lambda command, fds: command} if supervised else {}))
        stdout, stderr = process.communicate(timeout=30)
    assert stdout.splitlines() == ["restarted", *["Read-only file system"] * 3, str(vendor == "codex")], stderr
    assert not list(panel._sandbox_policy.staging_root().glob("pl-seat-output-*"))


@pytest.mark.parametrize("moment,ended_by", [
    *((moment, ended_by) for moment in ("copying", "copied", "spawning")
      for ended_by in ("cancel", "deadline")),
    ("copying", "directory"), ("copying", "fifo"), ("spawning", "directory"),
])
def test_copying_the_checked_executable_ends_typed(tmp_path, monkeypatch, moment, ended_by):
    provider = tmp_path / "claude"
    provider.write_bytes(b"checked build")
    cancel, now = threading.Event(), time.monotonic()
    monkeypatch.setattr(panel._sandbox_policy, "staging_root", lambda: tmp_path)
    at_end = []
    sendfile, copy_file = os.sendfile, compatibility.PathSubject.copy

    def interrupt():
        if ended_by == "cancel":
            cancel.set()
        elif ended_by == "deadline":
            monkeypatch.setattr(panel.time, "monotonic", lambda: now + 61)
        else:
            provider.unlink()
            provider.mkdir() if ended_by == "directory" else os.mkfifo(provider)

    def copy(*args):
        count = sendfile(*args)
        if bool(count) is (moment == "copying") and moment != "spawning":
            interrupt()
        return count

    def change_then_copy(subject):
        interrupt()
        return copy_file(subject)

    if ended_by in {"directory", "fifo"} and moment != "spawning":
        monkeypatch.setattr(compatibility.PathSubject, "copy", change_then_copy)
    else:
        monkeypatch.setattr(os, "sendfile", copy)
    before = set(os.listdir("/proc/self/fd"))
    expected, reason = {
        "cancel": (panel._ReviewOperationCancelled, "review_operation_cancelled"),
        "deadline": (compatibility.CompatibilityTimedOut, "timed_out"),
    }.get(ended_by, (compatibility.CompatibilityUnavailable, "subject_changed"))
    with pytest.raises(expected, match=reason):
        subject, _ = _subject(provider, at_end, deadline_at=now + 60, cancel=cancel)
        compatibility.held_prefix(["--ro-bind", str(provider), "/cli"], ["/cli"], subject)
        assert moment == "spawning"
        interrupt()
        subject()  # What every route runs just before its spawn.
    assert set(os.listdir("/proc/self/fd")) == before
    for remove in at_end:
        remove()
    assert not list(tmp_path.glob("pl-seat-output-*"))


def test_updated_codex_discovers_fresh_surface_and_reuses_boundary(tmp_path, monkeypatch, host):  # noqa: F811 - pytest fixture
    from phase_loop_runtime import seat_codex_credential as credential
    from phase_loop_runtime import seat_isolation_pass, seat_profile_codex, seat_route
    from phase_loop_runtime.seat_jail_qualification import QualificationError
    from phase_loop_runtime.seat_profiles import profile_for
    from test_seat_isolation_boundary import release, verifier

    monkeypatch.setattr(credential, "read_auth", lambda env: b"fixture")
    for name in ("subscription_login_problem", "token_margin_problem", "scope_problem"):
        monkeypatch.setattr(credential, name, lambda *a, **k: None)

    probes = []
    observed = []

    original_observe = panel._observe_provider_cli

    def observe(executable, env, commands, *, dependency, discovery, **kwargs):
        assert executable == dependency.subject_source
        observed.append((tuple(commands), discovery))
        return original_observe(executable, env, commands, dependency=dependency,
                                discovery=discovery, **kwargs)

    def qualify(binding):
        probes.append(binding)
        return binding, {"result": "pass"}

    monkeypatch.setattr(panel, "_observe_provider_cli", observe)
    home = tmp_path / "login"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    (codex_home / "auth.json").write_text("{}")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}

    def consume(verify, projection):
        record, live = seat_isolation_pass.ensure_boundary_pass(verify, qualify=qualify)
        seat_isolation_pass.require_launch_binding((record, live), verify)
        assert seat_profile_codex.codex_admission_gate(
            "codex", env, True, executable=projection.subject_source, dependency=projection,
        ) is None
        return record, live

    def enter(version):
        help_text = f"Codex {version}\n{EXEC_HELP_0_167_0}"
        script = (
            "#!/usr/bin/python3\n"
            "import sys\n"
            f"if sys.argv[1:] == ['exec', '--help']: print({help_text!r})\n"
            f"elif sys.argv[1:] == ['features', 'list']: print({FEATURES_0_167_0!r})\n"
            "else: sys.exit(2)\n"
        )
        subject, authority = release(tmp_path, version, binary=script.encode())
        verifier(monkeypatch, subject, authority)
        return seat_route._projection_for_launch(
            profile_for("codex"), {}, boundary_variant=None, consume=consume,
        )

    old_record, old_binding = enter("0.167.0")
    new_record, new_binding = enter("42.13.9-future")
    assert old_binding.projection_digest != new_binding.projection_digest
    assert old_binding.boundary.credential_environment == new_binding.boundary.credential_environment
    assert old_binding.boundary == new_binding.boundary
    assert old_record == new_record
    assert probes == [old_binding]
    assert [commands for commands, _ in observed] == [compatibility.CODEX_COMMANDS] * 2
    assert observed[0][1] is not observed[1][1]
    with pytest.raises(QualificationError):
        seat_isolation_pass.require_launch_binding((old_record, old_binding), lambda: new_binding)


def test_jailed_gemini_coseat_preserves_window_start_with_cold_help(tmp_path, monkeypatch):
    from phase_loop_runtime import agy_qualification, gemini_heartbeat, seat_jail, seat_window_supply as supply

    monkeypatch.setattr(agy_qualification, "_HELP_MEMO", {})
    ledger = supply.WindowLedger(tmp_path / "ledger.jsonl", supply.required_envelope("codex"))
    provider = tmp_path / "agy"
    provider.write_bytes(b"fixture")
    image = gemini_heartbeat.VerifiedImage.from_bytes(provider.read_bytes())
    jail = seat_jail.SeatJail(
        leg="gemini", process_owner=(), path_map={}, env={}, pass_fds=(),
        seccomp_fd=-1, profile_id="", profile_digest="", filter_digest="",
        provider_path=str(provider),
    )
    seat = panel._JailedGeminiSeat(
        jail, jail, 1, b"", tmp_path, tmp_path, image_sha256=image.sha256,
        compatibility_image=image, compatibility_env={"HOME": str(tmp_path)}, private_proxy_token=b"fixture",
    )

    def launch(command, **kwargs):
        assert "--help" not in command
        assert image.fd is None
        supply.provider_start(command)
        return panel._LegRun(1, "", "")

    monkeypatch.setattr(panel, "_run_leg_with_liveness", launch)
    monkeypatch.setattr(panel, "_cleanup_jailed_seat", lambda *args, **kwargs: None)
    with contextlib.closing(image), supply.ledger_scope(ledger), supply.item_scope("gemini_seat"):
        with panel._agy_jail_budget(10):
            assert panel._AGY_JAIL_BUDGET.get()[1] is False
        panel._exec_jailed_gemini_leg(
            seat, deadline_s=10, model="fixture", prompt="fixture", broker_evidence=None,
        )
    assert ledger.counts()["gemini_seat"] == 1


def test_jailed_gemini_uses_admitted_help_and_remeasures_replacement(tmp_path, monkeypatch):
    from phase_loop_runtime import agy_qualification, gemini_heartbeat, seat_jail

    monkeypatch.setattr(agy_qualification, "_HELP_MEMO", {})
    measured = []
    help_text = AGY_HELP + "  --model <model>\n  --dangerously-skip-permissions\n"

    original_measure = agy_qualification._run_help

    def measure(image, env, **kwargs):
        measured.append(image.sha256)
        return original_measure(image, env, **kwargs)

    monkeypatch.setattr(agy_qualification, "_run_help", measure)
    launched = []
    image = None
    original_launch = panel._run_leg_with_liveness

    def final_launch(command, **kwargs):
        if command[1:] == ["--help"]:
            return original_launch(command, **kwargs)
        assert image.fd is None
        launched.append(kwargs["seat_jail"].provider_path)
        return panel._LegRun(1, "", "")

    monkeypatch.setattr(panel, "_run_leg_with_liveness", final_launch)
    monkeypatch.setattr(panel, "_cleanup_jailed_seat", lambda *args, **kwargs: None)
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    credential = tmp_path / ".gemini/antigravity-cli/antigravity-oauth-token"
    credential.parent.mkdir(parents=True)
    credential.touch(mode=0o600)
    # The board leg holds the seat's namespace around this call.
    with panel._sandbox_egress.isolated_network(timeout_s=None, required=True) as prefix, \
            contextlib.ExitStack() as stack:
        stack.callback(panel._EGRESS_LAUNCH_PREFIX.reset, panel._EGRESS_LAUNCH_PREFIX.set(tuple(prefix)))
        for version in ("original", "future"):
            provider = tmp_path / version
            transcript = f"agy {version}\n{help_text}"
            script = (
                "#!/usr/bin/python3\n"
                "import sys\n"
                "if sys.argv[1:] != ['--help']: sys.exit(2)\n"
                f"print({transcript!r})\n"
            )
            provider.write_bytes(script.encode())
            image = gemini_heartbeat.VerifiedImage.from_bytes(script.encode())
            try:
                # Prime the normal admission memo only for the original image.
                if version == "original":
                    agy_qualification.measure_help(image, env, agy_qualification.agy_profile_digest())
                jail = seat_jail.SeatJail(
                    leg="gemini", process_owner=(), path_map={}, env={}, pass_fds=(),
                    seccomp_fd=-1, profile_id="", profile_digest="", filter_digest="",
                    provider_path=str(provider),
                )
                seat = panel._JailedGeminiSeat(
                    jail, jail, 1, b"", tmp_path, tmp_path, image_sha256=image.sha256,
                    compatibility_image=image, compatibility_env=env, private_proxy_token=b"proxy fixture",
                )
                panel._exec_jailed_gemini_leg(
                    seat, deadline_s=10, model="fixture", prompt="fixture", broker_evidence=None,
                )
            finally:
                image.close()
    assert len(set(measured)) == len(measured) == 2
    assert launched == [str(tmp_path / "original"), str(tmp_path / "future")]


@pytest.mark.parametrize("outcome", ["ready", "window", "replacement", "timeout", "cancel"])
def test_registered_claude_keeps_qualified_mount_and_preflight(tmp_path, monkeypatch, outcome):
    from phase_loop_runtime import seat_jail, seat_resource_caps

    provider = tmp_path / "claude"
    provider.write_bytes(b"fixture executable")
    destination = "/seat/bin/claude"
    prefix = ["--ro-bind", str(provider), destination]
    jail = seat_jail.SeatJail(
        leg="claude", process_owner=tuple(prefix), path_map={}, env={}, pass_fds=(),
        seccomp_fd=-1, profile_id="", profile_digest="", filter_digest="",
        provider_path=str(provider), provider_argv0=destination, seat_ids=(1, 1),
    )
    monkeypatch.setattr(panel, "_compose_launch_prefix", lambda *a, **k: list(prefix))
    monkeypatch.setattr(panel, "_compose_seat_jail_prefix", lambda *_: list(prefix))
    monkeypatch.setattr(panel, "_require_qualified_jail", lambda *a, **k: None)
    monkeypatch.setattr(panel, "_require_jailed_seat_identity", lambda *a, **k: None)
    monkeypatch.setattr(panel, "_require_launch_proof", lambda *a, **k: None)
    calls, copies = [], []
    cancel = threading.Event()

    def capture(owner, argv, **kwargs):
        assert (owner[0], owner[2:]) == (prefix[0], prefix[2:])
        assert open(owner[1], "rb").read() == provider.read_bytes()
        copies.append(owner[1])
        assert argv == [destination, "--help"]
        calls.append("help")
        if outcome == "replacement":
            provider.rename(tmp_path / "previous")
            provider.write_bytes(b"new image")
        help_text = b"Claude " + provider.read_bytes() + b"\nUsage: claude\n  --tools <tools>\n"
        return subprocess.CompletedProcess(argv, 0, help_text, b"")

    def final_launch(command, *, before_spawn=None, **kwargs):
        if before_spawn is not None:
            before_spawn()
        if outcome == "window":
            assert command == [*prefix, destination, "--tools", "Read"]
        else:  # A private copy of the checked file takes its place.
            assert (command[0], command[2:]) == ("--ro-bind", [*prefix[2:], destination, "--tools", "Read"])
            assert command[1] == copies[-1] != str(provider)  # The one its help came from.
            assert open(command[1], "rb").read() == provider.read_bytes()
        calls.append("review")
        return object()

    monkeypatch.setattr(panel, "_capture_compatibility_command", capture)
    monkeypatch.setattr(seat_resource_caps, "capped_popen", final_launch)
    cancel_token = panel._BOARD_CANCEL.set(cancel)
    try:
        if outcome == "cancel":
            cancel.set()
        deadline = time.monotonic() + (-1 if outcome == "timeout" else 5)

        def launch():
            return panel.launch_provider(
                [destination, "--tools", "Read"], process_owner=jail, probe_owner=jail,
                qualification_deadline_at=deadline, seat_caps="fixture",
            )

        if outcome == "ready":
            launch()
            provider.write_bytes(b"42.13.9-future")
            launch()
            assert calls == ["help", "review", "help", "review"]
        elif outcome == "window":
            from phase_loop_runtime import seat_window_supply as supply

            ledger = supply.WindowLedger(tmp_path / "ledger.jsonl", supply.required_envelope("codex"))
            with supply.ledger_scope(ledger), supply.item_scope("claude_seat"):
                launch()
            assert ledger.counts()["claude_seat"] == 1
            assert calls == ["review"]
        elif outcome == "replacement":
            with pytest.raises(compatibility.CompatibilityUnavailable, match="subject_changed"):
                launch()
            assert calls == ["help"]
        else:
            wanted = (panel._ReviewOperationCancelled if outcome == "cancel"
                      else panel._sandbox_egress.SeatIdentityUnverified)
            with pytest.raises(wanted):
                launch()
            assert not calls
    finally:
        for remove in jail.at_end:
            remove()
        panel._BOARD_CANCEL.reset(cancel_token)


@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
@pytest.mark.parametrize("provider", ["codex", "gemini"])
def test_no_dependency_read_starts_once_the_check_has_ended(tmp_path, monkeypatch, provider, ending):
    """The dependency is verified many times before its CLI starts. Ending the check at any
    one of those reads must stop the rest of them, and be reported as what it was."""
    from contextlib import closing

    from executable_dependency_test_support import build_fixture
    from phase_loop_runtime import executable_dependency

    cancel, budgets, reads, stop_at = threading.Event(), [], [], None
    make, pread = compatibility.Discovery, os.pread

    def budget(**kwargs):
        made = make(**kwargs)
        if kwargs.get("timeout_s") != float("inf"):  # The check's own, not the launch's.
            budgets.append(made)
        return made

    def read(fd, *args):
        reads.append(fd)
        if len(reads) == stop_at:
            if ending == "cancelled":
                cancel.set()
            else:
                budgets[-1].deadline_at = 0
        return pread(fd, *args)

    class Started(Exception):
        pass

    def start(*args, **kwargs):
        raise Started

    monkeypatch.setattr(compatibility, "Discovery", budget)
    monkeypatch.setattr(panel.subprocess, "Popen", start)
    monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **k: None)
    expected = (panel._ReviewOperationCancelled if ending == "cancelled"
                else compatibility.CompatibilityTimedOut)
    with closing(build_fixture(tmp_path / "cli", provider=provider)) as fixture:
        with closing(executable_dependency.admit_executable_dependency(
            fixture.requirement, fixture.authority_fd, fixture.requirement.expected_authority_sha256,
        )) as dependency:
            monkeypatch.setattr(executable_dependency.os, "pread", read)
            env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}

            def check():
                cancel.clear()
                reads.clear()
                if provider == "codex":
                    panel._discover_review_cli(
                        "codex", dependency.subject_source, [dependency.subject_source, "exec", "--json"],
                        env, dependency=dependency, cancel=cancel, keep=[].append)
                else:
                    panel._require_agy_compatibility(
                        SimpleNamespace(sha256=dependency.subject_sha256), env, [*AGY_STREAM, "--mode", "plan"],
                        dependency=dependency, cancel=cancel)

            with pytest.raises(Started):
                check()
            total = len(reads)
            assert total > 20
            for stop_at in range(1, total + 1):
                with pytest.raises(expected):
                    check()
                assert len(reads) == stop_at


def test_agy_help_from_one_dependency_never_answers_for_another(monkeypatch):
    """The other files of a dependency can change what the same agy image prints."""
    from phase_loop_runtime import agy_qualification

    memo = {}
    monkeypatch.setattr(agy_qualification, "_HELP_MEMO", memo)
    image = SimpleNamespace(sha256="a" * 64)
    argv = [*AGY_STREAM, "--mode", "plan"]
    asked = []

    def run(command, *, dependency, **kwargs):
        asked.append(dependency.projection_digest)
        text = "  --input-format (text, stream-json)\n  --output-format (text, stream-json)\n"
        if dependency.projection_digest == "b" * 64:
            text += "  --mode (auto, plan)\n"
        return subprocess.CompletedProcess(command, 0, text, "")

    monkeypatch.setattr(panel, "run_provider", run)

    def check(projection):
        panel._require_agy_compatibility(image, {}, argv, dependency=SimpleNamespace(
            subject_source="/fixture/agy", subject_sha256=image.sha256,
            projection_digest=projection, revalidate=lambda: None))

    check("b" * 64)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        check("c" * 64)
    assert asked == ["b" * 64, "c" * 64]
    # Nor does it become the measurement that admits the image, or use one.
    assert memo == {}
    memo[image.sha256, agy_qualification.agy_profile_digest()] = b"  --mode (plan)"
    with pytest.raises(compatibility.CompatibilityUnavailable, match="capability"):
        check("c" * 64)


def test_agy_help_from_one_launch_never_answers_for_another(monkeypatch):
    """The environment can change what the same image prints."""
    from phase_loop_runtime import agy_qualification

    measured = []

    def run(image, env, **kwargs):
        measured.append(env["LANG"])
        return (AGY_HELP if env["LANG"] == "C" else AGY_HELP.replace("stream-json", "other")).encode()

    monkeypatch.setattr(agy_qualification, "_HELP_MEMO", {})
    monkeypatch.setattr(agy_qualification, "_HELP_ENVIRONMENTS", {})
    monkeypatch.setattr(agy_qualification, "_run_help", run)
    argv = [*AGY_STREAM, "--mode", "plan"]
    image = SimpleNamespace(sha256="a" * 64)
    for admitted_in in ("C", "en_US.UTF-8", None):
        agy_qualification._HELP_MEMO.clear()
        measured.clear()
        if admitted_in is not None:
            agy_qualification.measure_help(image, {"LANG": admitted_in}, agy_qualification.agy_profile_digest())
        for _ in range(2):
            panel._require_agy_compatibility(image, {"LANG": "C"}, argv)
            with pytest.raises(compatibility.CompatibilityUnavailable, match="transport"):
                panel._require_agy_compatibility(image, {"LANG": "en_US.UTF-8"}, argv)
        # Only the environment that admitted the image is not measured again.
        assert measured.count("C") == (1 if admitted_in == "C" else 2)
        assert measured.count("en_US.UTF-8") == (1 if admitted_in == "en_US.UTF-8" else 2)


def test_hashing_the_agy_image_again_stops_with_its_check(monkeypatch):
    image = gemini_heartbeat.VerifiedImage.from_bytes(b"x" * (3 * 1024 * 1024))
    calls = []

    def check():
        calls.append(None)
        if len(calls) == 2:
            raise compatibility.CompatibilityUnavailable("cancelled")

    try:
        os.close(image.reopen())
        reads, pread = [], os.pread
        monkeypatch.setattr(gemini_heartbeat.os, "pread", lambda *a: reads.append(a) or pread(*a))
        with pytest.raises(compatibility.CompatibilityUnavailable, match="cancelled"):
            image.reopen(check=check)
        assert (len(calls), len(reads)) == (2, 1)
    finally:
        image.close()


def test_hashing_the_held_copy_of_a_jailed_seat_stops_with_its_launch(tmp_path, monkeypatch):
    cli, cancel, kept = tmp_path / "agy", threading.Event(), []
    cli.write_bytes(b"x" * (3 * 1024 * 1024))
    subject = panel._compatibility_subject(str(cli), None, keep=kept.append, cancel=cancel)
    seat, reads, read = SimpleNamespace(jail=SimpleNamespace(dependency=None)), [], os.read
    try:
        assert panel._window_bound_image_sha256(seat, subject) == hashlib.sha256(cli.read_bytes()).hexdigest()

        def cancelled_read(*args):
            reads.append(args)
            cancel.set()
            return read(*args)

        monkeypatch.setattr(panel.os, "read", cancelled_read)
        with pytest.raises(panel._ReviewOperationCancelled):
            panel._window_bound_image_sha256(seat, subject)
        assert len(reads) == 1
    finally:
        monkeypatch.undo()
        for remove in kept:
            remove()


@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
@pytest.mark.parametrize("route", ["claude", "codex", "gemini", "gemini_dependency", "jailed_codex"])
def test_how_a_check_ended_decides_what_it_reports(tmp_path, monkeypatch, route, ending):
    """A check that ends during a step reports that, whatever the step then does. A provider
    process that could not be proven gone is the exception: the launch must always see it."""
    from phase_loop_runtime import agy_qualification, sandbox_egress, seat_codex_credential
    from phase_loop_runtime import seat_jail, seat_profile_codex
    from phase_loop_runtime.executable_dependency import ExecutableDependencyError
    from phase_loop_runtime.seat_codex_runtime import CODEX_RUNTIME_DESTINATIONS

    cancel, budgets, make = threading.Event(), [], compatibility.Discovery

    def budget(**kwargs):
        made = make(**kwargs)
        if kwargs.get("timeout_s") != float("inf"):  # The check's own, not the launch's.
            budgets.append(made)
        return made

    budget.output_limit = make.output_limit
    monkeypatch.setattr(compatibility, "Discovery", budget)
    monkeypatch.setattr(agy_qualification, "_HELP_MEMO", {})
    monkeypatch.setattr(seat_codex_credential, "read_auth", lambda env: b"fixture")
    for name in ("subscription_login_problem", "token_margin_problem", "scope_problem"):
        monkeypatch.setattr(seat_codex_credential, name, lambda *a, **k: None)
    step = None

    def end():
        if ending == "cancelled":
            cancel.set()
        else:
            budgets[-1].deadline_at = 0

    def run(command, **kwargs):
        end()
        if isinstance(step, Exception):
            raise step
        return subprocess.CompletedProcess(command, 0, step, "")

    monkeypatch.setattr(panel, "run_provider", run)
    monkeypatch.setattr(agy_qualification, "_run_help", lambda *a, **k: run([]).stdout.encode())
    dependency = SimpleNamespace(
        subject_source="/fixture/cli", subject_sha256="a" * 64, revalidate=lambda: None,
        projection_digest="b" * 64, subject_destination=CODEX_RUNTIME_DESTINATIONS[0],
        entries=[SimpleNamespace(kind="file", destination=p) for p in CODEX_RUNTIME_DESTINATIONS])

    def check():
        cancel.clear()
        if route == "jailed_codex":
            token = panel._BOARD_CANCEL.set(cancel)
            try:
                return seat_profile_codex.codex_admission_gate(
                    "codex", {}, True, executable=Path(dependency.subject_source), dependency=dependency)
            finally:
                panel._BOARD_CANCEL.reset(token)
        if route.startswith("gemini"):
            return panel._require_agy_compatibility(
                SimpleNamespace(sha256="a" * 64), {}, [*AGY_STREAM, "--mode", "plan"], cancel=cancel,
                dependency=dependency if route == "gemini_dependency" else None)
        return panel._discover_review_cli(
            route, "/fixture/cli", ["cli", "exec", "--json"], {}, dependency=dependency,
            cancel=cancel, keep=[].append)

    expected = (panel._ReviewOperationCancelled if ending == "cancelled"
                else compatibility.CompatibilityTimedOut)
    for step in ("no options here", "", OSError("gone"), subprocess.SubprocessError(), RuntimeError("gone"),
                 ExecutableDependencyError("source_changed"), seat_jail.SeatSandboxRefused(seat_jail.refused("identity")),
                 sandbox_egress.SeatIdentityUnverified("seat_owner_unavailable"),
                 compatibility.CompatibilityUnavailable("subject_changed")):
        with pytest.raises(expected):
            check()
    assert agy_qualification._HELP_MEMO == {}  # An ended check leaves no measurement behind.
    for step in (panel.ProviderProcessGroupQuiescenceError("not proven gone"),
                 gemini_heartbeat.GeminiQuiescenceError("not proven gone")):
        for cleanup in (None, OSError("cleanup failed"), RuntimeError("cleanup failed")):
            fatal = step
            if cleanup is not None:
                cleanup.__context__ = fatal
                step = cleanup
            with pytest.raises(panel.ProviderProcessGroupQuiescenceError, match="not proven gone") as raised:
                check()
            assert fatal in (raised.value, raised.value.__cause__)
            step = fatal


@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
def test_jailed_codex_reports_an_ended_check_before_it_verifies_its_runtime(monkeypatch, ending):
    from phase_loop_runtime import seat_codex_credential, seat_profile_codex
    from phase_loop_runtime.seat_codex_runtime import AdmittedStandaloneRuntime

    monkeypatch.setattr(seat_codex_credential, "read_auth", lambda env: b"fixture")
    for name in ("subscription_login_problem", "token_margin_problem", "scope_problem"):
        monkeypatch.setattr(seat_codex_credential, name, lambda *a, **k: None)
    runtime = object.__new__(AdmittedStandaloneRuntime)
    monkeypatch.setattr(AdmittedStandaloneRuntime, "subject_source", "/fixture/codex", raising=False)
    monkeypatch.setattr(AdmittedStandaloneRuntime, "revalidate",
                        lambda self: pytest.fail("verified after the check had ended"))
    cancel = threading.Event()
    if ending == "cancelled":
        cancel.set()
    token = panel._BOARD_CANCEL.set(cancel)
    try:
        with pytest.raises(panel._ReviewOperationCancelled if ending == "cancelled"
                           else compatibility.CompatibilityTimedOut):
            seat_profile_codex.codex_admission_gate(
                "codex", {}, True, executable=Path("/fixture/codex"), runtime=runtime,
                deadline_s=None if ending == "cancelled" else 0)
    finally:
        panel._BOARD_CANCEL.reset(token)


def test_an_ended_agy_check_reports_that_before_a_changed_image():
    cancel = threading.Event()
    dependency = SimpleNamespace(subject_sha256="a" * 64)

    def check(**kwargs):
        panel._require_agy_compatibility(
            SimpleNamespace(sha256="b" * 64), {}, AGY_STREAM, dependency=dependency, **kwargs)

    with pytest.raises(compatibility.CompatibilityUnavailable, match="subject_changed"):
        check()
    with pytest.raises(compatibility.CompatibilityTimedOut):
        check(deadline_at=0)
    cancel.set()
    with pytest.raises(panel._ReviewOperationCancelled):
        check(cancel=cancel)


@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
@pytest.mark.parametrize("failing", ["before", "folder"])
def test_an_ended_launch_reports_that_when_its_copy_fails(tmp_path, monkeypatch, ending, failing):
    cancel, provider = threading.Event(), tmp_path / "claude"
    deadline = {}
    if failing == "folder":
        provider.write_bytes(b"fixture executable")

    def folder(root):
        if ending == "cancelled":
            cancel.set()
        else:
            deadline["passed"] = True
        raise OSError("no space")

    clock = time.monotonic
    monkeypatch.setattr(panel, "_seat_output_holder", folder)
    monkeypatch.setattr(compatibility.time, "monotonic",
                        lambda: clock() + (1000 if deadline.get("passed") else 0))
    if failing == "before":
        with pytest.raises(OSError):
            folder(None)
    with pytest.raises(panel._ReviewOperationCancelled if ending == "cancelled"
                       else compatibility.CompatibilityTimedOut):
        panel._discover_review_cli("claude", str(provider), ["claude", "--print"], {}, cancel=cancel,
                                   deadline_at=clock() + 500, keep=[].append)


def test_no_step_starts_once_another_has_ended_the_check(monkeypatch):
    for ends_at in (1, 2, 3):
        cancel, verified, commands = threading.Event(), [], []

        def revalidate():
            verified.append(None)
            if len(verified) == ends_at:
                cancel.set()

        def invoke(args):
            assert not cancel.is_set()
            commands.append(args)
            return subprocess.CompletedProcess(args, 0, "help", "")

        with pytest.raises(compatibility.CompatibilityUnavailable, match="cancelled"):
            compatibility.observe_commands(
                (("--help",), ("features", "list")), discovery=compatibility.Discovery(cancel=cancel),
                invoke=invoke, revalidate=revalidate)
        assert (len(verified), len(commands)) == (ends_at, ends_at - 1)

    cancel, verified = threading.Event(), []

    def parsed(*args):
        cancel.set()

    monkeypatch.setattr(compatibility, "observed_help", parsed)
    with pytest.raises(compatibility.CompatibilityUnavailable, match="cancelled"):
        compatibility.observe_commands(
            (("--help",),), discovery=compatibility.Discovery(cancel=cancel),
            invoke=lambda args: subprocess.CompletedProcess(args, 0, "help", ""),
            revalidate=lambda: verified.append(None))
    assert len(verified) == 1


def test_releasing_a_launchs_resources_never_replaces_an_unproven_teardown():
    def fail():
        raise OSError("release")

    for fatal, expected in ((panel.ProviderProcessGroupQuiescenceError("not proven gone"),) * 2,
                            (ValueError("ordinary"), None)):
        resources = panel._LaunchResources()
        resources.callback(fail)
        with pytest.raises((panel.ProviderProcessGroupQuiescenceError, OSError)) as raised:
            try:
                raise fatal
            finally:
                resources.close()
        assert (raised.value is fatal) if expected else str(raised.value) == "release"


def test_no_copying_starts_once_the_folder_step_ended_the_launch(tmp_path, monkeypatch):
    cancel, provider = threading.Event(), tmp_path / "claude"
    provider.write_bytes(b"fixture executable")

    def folder(root):
        cancel.set()
        (tmp_path / "held").mkdir()
        return tmp_path / "held"

    monkeypatch.setattr(panel, "_seat_output_holder", folder)
    with pytest.raises(panel._ReviewOperationCancelled):
        panel._discover_review_cli("claude", str(provider), ["claude", "--print"], {}, cancel=cancel,
                                   keep=[].append)
    assert (tmp_path / "held/provider").read_bytes() == b""


def test_a_check_started_while_handling_an_earlier_teardown_failure_reports_its_own():
    latch = panel._ProviderQuiescenceLatch()

    def launch():
        raise OSError("this one")

    try:
        raise panel.ProviderProcessGroupQuiescenceError("an earlier one")
    except panel.ProviderProcessGroupQuiescenceError:
        with pytest.raises(OSError, match="this one"), compatibility.Discovery().covering():
            launch()
        with pytest.raises(OSError, match="this one"):
            latch.launch(launch)
    assert not latch.is_set()


@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
def test_a_check_ended_just_before_the_gate_never_runs_its_command(monkeypatch, ending):
    cancel, opened = threading.Event(), []
    discovery = compatibility.Discovery(cancel=cancel)

    class Witness:
        def complete(self, process, *, before_gate, **kwargs):
            before_gate(process)
            opened.append(process)

    def proof(*args, **kwargs):
        if ending == "cancelled":
            cancel.set()
        else:
            discovery.deadline_at = 0

    monkeypatch.setattr(panel, "_require_launch_proof", proof)
    with pytest.raises(compatibility.CompatibilityUnavailable, match=ending):
        panel._complete_bwrap_witness(Witness(), object(), discovery=discovery)
    assert opened == []
    panel._complete_bwrap_witness(Witness(), "a launch without a check")
    assert opened == ["a launch without a check"]


@pytest.mark.parametrize("capped", [False, True])
@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
def test_a_check_ended_by_its_last_verification_starts_no_process(monkeypatch, ending, capped):
    from phase_loop_runtime import seat_resource_caps

    cancel, started = threading.Event(), []
    discovery = compatibility.Discovery(cancel=cancel)

    def end():
        if ending == "cancelled":
            cancel.set()
        else:
            discovery.deadline_at = 0

    def capped_popen(command, *, before_spawn, **kwargs):
        before_spawn()
        started.append(command)

    monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **kw: None)
    monkeypatch.setattr(seat_resource_caps, "capped_popen", capped_popen)
    monkeypatch.setattr(panel.subprocess, "Popen", lambda command, **kw: started.append(command))
    token = panel._EGRESS_LAUNCH_PREFIX.set(("fixture",))
    try:
        with pytest.raises(compatibility.CompatibilityUnavailable, match=ending):
            panel.launch_provider(["/fixture/cli", "--help"], env={"PATH": "/usr/bin"}, discovery=discovery,
                                  revalidate_subject=end, seat_caps="fixture" if capped else None)
    finally:
        panel._EGRESS_LAUNCH_PREFIX.reset(token)
    assert started == []


@pytest.mark.parametrize("cancellable", [False, True])
def test_an_identity_probe_out_of_time_is_not_started(monkeypatch, cancellable):
    clock = [time.monotonic()]

    def prefix(marker):
        clock[0] += 10
        return ("fixture",)

    monkeypatch.setattr(panel.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(panel.subprocess, "Popen", lambda *a, **kw: pytest.fail("the probe started"))
    with pytest.raises(panel._sandbox_egress.SeatIdentityUnverified, match="seat_owner_unavailable") as raised:
        panel._require_seat_identity(prefix, deadline_at=clock[0] + 5,
                                     cancel=threading.Event() if cancellable else None)
    assert isinstance(raised.value.__cause__, subprocess.TimeoutExpired)


def test_a_command_that_survives_its_teardown_is_not_waited_for(monkeypatch):
    process = subprocess.Popen(["/bin/sleep", "30"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)

    def fail(process):
        raise panel.ProviderProcessGroupQuiescenceError("not proven gone")

    monkeypatch.setattr(panel, "_terminate_process_group", fail)
    cancel = threading.Event()
    cancel.set()
    try:
        started = time.monotonic()
        with pytest.raises(panel.ProviderProcessGroupQuiescenceError), panel._discovery_process(process):
            compatibility.Discovery(cancel=cancel).capture(process)
        assert time.monotonic() - started < 10 and process.poll() is None
        assert process.stdout.closed and process.stderr.closed
    finally:
        process.kill()
        process.wait()


def test_a_review_launch_raises_an_unproven_teardown_over_its_network_cleanup(tmp_path, monkeypatch):
    from phase_loop_runtime import launcher

    @contextlib.contextmanager
    def network(**kwargs):
        try:
            yield ("fixture",)
        finally:
            raise subprocess.TimeoutExpired("namespace", 5)

    def fail(*args, **kwargs):
        raise panel.ProviderProcessGroupQuiescenceError("not proven gone")

    monkeypatch.setattr(panel._sandbox_egress, "isolated_network", network)
    monkeypatch.setattr(panel, "_seat_command_profile", fail)
    with pytest.raises(panel.ProviderProcessGroupQuiescenceError, match="not proven gone"):
        launcher.launch(["/fixture/claude", "--print"], action="review", cwd=str(tmp_path),
                        env={"HOME": str(tmp_path), "PATH": "/usr/bin"})


def test_an_agy_check_past_the_deadline_of_its_leg_is_reported_as_timed_out():
    """Also when the broker has ended the leg for that reason before the check notices."""
    clock, ended = time.monotonic(), threading.Event()
    image = SimpleNamespace(sha256="a" * 64)
    dependency = SimpleNamespace(subject_sha256=image.sha256, subject_source="/fixture/agy",
                                 revalidate=lambda: None, projection_digest="b" * 64)
    ended.set()
    with compatibility.launch_ended_by(ended, deadline_at=clock - 1):
        with pytest.raises(compatibility.CompatibilityTimedOut) as raised:
            panel._require_agy_compatibility(image, {}, AGY_STREAM, dependency=dependency)
    failure = panel._jailed_gemini_failure(raised.value)
    assert failure.template.startswith("provider_compatibility_timed_out")
    with compatibility.launch_ended_by(ended, deadline_at=clock + 60):
        with pytest.raises(panel._ReviewOperationCancelled):
            panel._require_agy_compatibility(image, {}, AGY_STREAM, dependency=dependency)


def test_the_limits_of_nested_operations_all_apply():
    outer, inner = threading.Event(), threading.Event()
    now = time.monotonic()
    with compatibility.launch_ended_by(outer, deadline_at=now + 5):
        with compatibility.launch_ended_by(inner, deadline_at=now + 9):
            discovery = compatibility.Discovery()
    assert discovery.deadline_at == now + 5 and discovery.remaining() > 0
    outer.set()
    with pytest.raises(compatibility.CompatibilityUnavailable, match="cancelled"):
        discovery.remaining()
    assert compatibility.Discovery().cancel is None


def test_a_cancelled_launch_is_reported_over_a_changed_executable(tmp_path):
    executable, cancel, kept = tmp_path / "cli", threading.Event(), []
    executable.write_bytes(b"one")
    subject = panel._compatibility_subject(str(executable), None, keep=kept.append, cancel=cancel)
    try:
        executable.write_bytes(b"another")
        with pytest.raises(compatibility.CompatibilityUnavailable, match="subject_changed"):
            subject()
        cancel.set()
        with pytest.raises(panel._ReviewOperationCancelled):
            subject()
        executable.unlink()
        with pytest.raises(panel._ReviewOperationCancelled):
            subject()
    finally:
        for remove in kept:
            remove()


@pytest.mark.parametrize("capped", [False, True])
@pytest.mark.parametrize("ending", ["cancelled", "timed_out", "broker_ended"])
@pytest.mark.parametrize("last", [1, 2])
def test_a_launch_ended_during_its_last_verification_starts_no_provider(monkeypatch, last, ending, capped):
    """After the check has passed, the launch verifies a dependency's files twice more: once
    as it is prepared and once at its spawn. The broker's own limit, or the board's
    cancellation, may be reached while it reads them."""
    from phase_loop_runtime import executable_dependency, seat_resource_caps

    clock, cancel, ended, started, reads = [time.monotonic()], threading.Event(), threading.Event(), [], []

    class Subject:
        verified = 0

        def revalidate(self):
            self.verified += 1
            for _ in range(3):
                executable_dependency.check_reads()
                reads.append(1)
                if self.verified < last:
                    continue
                if ending == "timed_out":
                    clock[0] += 10
                else:
                    (cancel if ending == "cancelled" else ended).set()

    subject = Subject()

    def capped_popen(command, *, before_spawn, **kwargs):
        before_spawn()
        started.append(command)

    monkeypatch.setattr(panel.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(panel, "_require_seat_identity", lambda *a, **kw: None)
    monkeypatch.setattr(seat_resource_caps, "capped_popen", capped_popen)
    monkeypatch.setattr(panel.subprocess, "Popen", lambda command, **kw: started.append(command))
    expected = (compatibility.CompatibilityTimedOut if ending == "timed_out"
                else panel._ReviewOperationCancelled)
    token = panel._EGRESS_LAUNCH_PREFIX.set(("fixture",))
    try:
        with compatibility.launch_ended_by(ended), pytest.raises(expected):
            panel.launch_provider(
                ["/fixture/cli", "review"], env={"PATH": "/usr/bin"}, dependency=subject,
                owned_compatibility=lambda prefix: panel._compatibility_subject(
                    "/fixture/cli", subject, keep=[].append, deadline_at=clock[0] + 5, cancel=cancel),
                seat_caps="fixture" if capped else None)
    finally:
        panel._EGRESS_LAUNCH_PREFIX.reset(token)
    assert started == [] and len(reads) == 3 * (last - 1) + 1


def test_an_outer_read_check_still_applies_inside_another():
    from phase_loop_runtime.executable_dependency import check_reads, checked_reads

    seen = []
    with checked_reads(lambda: seen.append("outer")):
        with checked_reads(lambda: seen.append("inner")):
            check_reads()
        check_reads()
    check_reads()
    assert seen == ["outer", "inner", "outer"]
