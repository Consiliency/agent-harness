"""Stage 1b: headless `claude -p --output-format stream-json` is the default Claude seat route.

The PTY TUI adapter stays as the explicit fallback (`PHASE_LOOP_PANEL_CLAUDE_ROUTE=tui`).
The print route proves in-band that it runs on subscription OAuth: the first `system/init`
must report `apiKeySource == "none"`, and an auth or billing `system/api_retry` ends the run.

The session tests launch a REAL child (a POSIX `sh` script printing scripted stream-json)
through the owned seat launch, as the TUI liveness tests do; the leg tests replace the session.
"""
from __future__ import annotations

import json
import shutil
import signal
import threading
import time
import types
from pathlib import Path
from unittest.mock import patch

import pytest

import phase_loop_runtime.panel_invoker as pi
from phase_loop_runtime import president_adapter
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD

_ROUTE_ENV = "PHASE_LOOP_PANEL_CLAUDE_ROUTE"
_BROKER_DENY = "Bash,Read,Edit,Write,WebFetch,WebSearch,Task,NotebookEdit"
_SETTINGS_128K = '{"apiKeyHelper": "", "env": {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": "128000"}}'


def _event(**fields) -> str:
    return json.dumps(fields)


_INIT_OAUTH = _event(type="system", subtype="init", apiKeySource="none", tools=[])
_INIT_KEY = _event(type="system", subtype="init", apiKeySource="ANTHROPIC_API_KEY", tools=[])


def _result(text: str) -> str:
    return _event(type="result", subtype="success", result=text, permission_denials=[])


def _script(*lines: str, then: str = "") -> list[str]:
    body = "".join(f"printf '%s\\n' {_sh_quote(line)}; " for line in lines)
    return ["sh", "-c", "cat >/dev/null; " + body + then]


def _sh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def _stage(tmp_path: Path) -> tuple[Path, Path]:
    review_dir = tmp_path / "review"
    review_dir.mkdir()
    (review_dir / "review-bundle.md").write_text("bundle", encoding="utf-8")
    (review_dir / "review-instructions.md").write_text("instructions", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    return review_dir, out_dir


@pytest.fixture
def ready_host(monkeypatch):
    """A supported, subscription-authed host outside Claude Code (the gates pass)."""
    monkeypatch.delenv(_ROUTE_ENV, raising=False)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "supported"))
    monkeypatch.setattr(pi, "_claude_subscription_auth_ok", lambda env: (True, ""))


# --- argv golden -----------------------------------------------------------------------


def _without_session(command: list[str]) -> list[str]:
    index = command.index("--session-id")
    return command[:index + 1] + ["<SESSION>"] + command[index + 2:]


def test_brokered_print_argv_golden():
    command = pi._claude_print_seat_command("claude-opus-5-5", None, brokered=True, env={})
    assert _without_session(command) == [
        "claude", "-p", "--verbose", "--output-format", "stream-json", "--input-format", "text",
        "--safe-mode", "--model", "claude-opus-5-5", "--effort", "high",
        "--permission-mode", "dontAsk", "--permission-prompts", "none",
        "--setting-sources", "", "--settings", _SETTINGS_128K, "--strict-mcp-config",
        "--mcp-config", '{"mcpServers": {}}', "--agents", "{}",
        "--no-chrome", "--disable-slash-commands", "--no-session-persistence",
        "--session-id", "<SESSION>",
        "--tools", "", "--disallowedTools", _BROKER_DENY,
    ]


def test_direct_print_argv_golden(tmp_path):
    review_dir = tmp_path / "review"
    command = pi._claude_print_seat_command(
        None, None, brokered=False, add_dirs=[review_dir], env={},
    )
    assert _without_session(command) == [
        "claude", "-p", "--verbose", "--output-format", "stream-json", "--input-format", "text",
        "--safe-mode", "--model", pi.DEFAULT_LEG_MODELS["claude"], "--effort", "high",
        "--permission-mode", "dontAsk", "--permission-prompts", "none",
        "--setting-sources", "", "--settings", _SETTINGS_128K, "--strict-mcp-config",
        "--mcp-config", '{"mcpServers": {}}', "--agents", "{}",
        "--no-chrome", "--disable-slash-commands", "--no-session-persistence",
        "--session-id", "<SESSION>",
        "--add-dir", str(review_dir), "--tools", "Read", "--allowedTools", "Read",
    ]


@pytest.mark.parametrize("brokered", [True, False])
def test_print_argv_disables_session_persistence_and_never_bare(brokered):
    command = pi._claude_print_seat_command(None, None, brokered=brokered)
    assert "--no-session-persistence" in command
    assert "--bare" not in command


@pytest.mark.parametrize("brokered", [True, False])
def test_print_argv_never_bare_and_session_is_fresh(brokered):
    first = pi._claude_print_seat_command(None, None, brokered=brokered)
    second = pi._claude_print_seat_command(None, None, brokered=brokered)
    assert "--bare" not in first
    assert "--permission-prompts" in first
    assert first[first.index("--session-id") + 1] != second[second.index("--session-id") + 1]


def test_brokered_leg_puts_prompt_on_stdin_with_no_add_dir(tmp_path, monkeypatch, ready_host):
    review_dir, out_dir = _stage(tmp_path)
    seen = {}

    def fake_session(command, prompt, **kwargs):
        seen.update(command=list(command), prompt=prompt, kwargs=kwargs)
        kwargs["observed"]["api_key_source"] = "none"
        return 0, "Reviewed.\nAGREE", pi._HarnessCode("claude_print_result"), ""

    monkeypatch.setattr(pi, "_run_claude_print_session", fake_session)
    evidence: dict[str, object] = {}
    sealed = "SEALED-REVIEW-MATERIAL-1b"
    status, text = pi._exec_claude_tui_leg(
        review_dir, out_dir, 60, "bundle", broker_prompt=sealed, broker_evidence=evidence,
    )
    assert (status, text) == ("OK", "Reviewed.\nAGREE")
    assert seen["command"][:2] == ["claude", "-p"]
    assert "--add-dir" not in seen["command"]
    assert not any(sealed in part for part in seen["command"]), "the prompt never rides argv"
    assert seen["prompt"] == pi._BROKER_CLAUDE_DIRECT_REQUEST + sealed
    assert seen["kwargs"]["cwd"] == out_dir.resolve()
    assert evidence["claude_route"] == "print"
    assert evidence["claude_api_key_source"] == "none"
    assert evidence["provider_prompt_transport"] == "stdin"
    assert "<STDIN_SEALED_INLINE_PROMPT>" in evidence["provider_argv_shape"]
    assert "<CLAUDE_SESSION_ID>" in evidence["provider_argv_shape"]
    assert evidence["claude_session_resume_forbidden"] is True
    assert evidence["claude_session_persistence"] is False
    for key in ("claude_session_id_sha256", "provider_liveness_profile",
                "provider_liveness_stall_threshold_s", "provider_liveness_prompt_bytes"):
        assert key in evidence, key
    # No session transcript exists on this route, so none is bound or cleaned up.
    assert not any(key.startswith("claude_transcript_") for key in evidence)
    assert list(out_dir.iterdir()) == []


def test_direct_leg_prompt_drops_the_file_handoff_and_keeps_the_verdict(
    tmp_path, monkeypatch, ready_host,
):
    review_dir, out_dir = _stage(tmp_path)
    seen = {}

    def fake_session(command, prompt, **kwargs):
        seen.update(command=list(command), prompt=prompt)
        return 0, "Fine.\nPARTIALLY AGREE", pi._HarnessCode("claude_print_result"), ""

    monkeypatch.setattr(pi, "_run_claude_print_session", fake_session)
    status, _text = pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", repo_dir=review_dir)
    assert status == "OK"
    assert "panel-claude.txt" not in seen["prompt"]
    assert "Write tool" not in seen["prompt"]
    assert "AGREE, PARTIALLY AGREE, or DISAGREE" in seen["prompt"]
    assert seen["command"][seen["command"].index("--add-dir") + 1] == str(review_dir)
    assert seen["command"][-4:] == ["--tools", "Read", "--allowedTools", "Read"]


# --- session: the drift guard, the text, the stall --------------------------------------


@pytest.fixture
def owned_session(request):
    if shutil.which("sh") is None:
        pytest.skip("needs POSIX sh")
    request.getfixturevalue("owned_review_network")
    request.getfixturevalue("live_seat_attempt")


def _session(command, tmp_path, **kwargs):
    observed: dict[str, object] = {}
    kwargs.setdefault("timeout_s", 30)
    result = pi._run_claude_print_session(
        command, "review this", env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path,
        observed=observed, **kwargs,
    )
    return result, observed


def _spy_group_kill(monkeypatch) -> list:
    killed: list = []
    real = pi._terminate_process_group

    def spy(proc, **kwargs):
        killed.append(proc)
        return real(proc, **kwargs)

    monkeypatch.setattr(pi, "_terminate_process_group", spy)
    return killed


def test_api_key_source_fails_closed_and_kills_the_group(tmp_path, monkeypatch, owned_session):
    killed = _spy_group_kill(monkeypatch)
    start = time.monotonic()
    (rc, text, log, _tail), observed = _session(
        _script(_INIT_KEY, then="sleep 60"), tmp_path, stall_s=30,
    )
    assert time.monotonic() - start < 20, "the guard must not wait for the child"
    assert (rc != 0, text, log) == (True, "", "claude_print_subscription_unproven")
    assert observed["api_key_source"] == "ANTHROPIC_API_KEY"
    assert killed, "the process group was not terminated"
    assert all(not pi._process_group_exists(proc.pid) for proc in killed)


@pytest.mark.parametrize("error", sorted(pi._CLAUDE_PRINT_AUTH_DRIFT_ERRORS))
def test_auth_or_billing_retry_is_auth_drift(tmp_path, monkeypatch, owned_session, error):
    killed = _spy_group_kill(monkeypatch)
    retry = _event(type="system", subtype="api_retry", attempt=1, error=error)
    (rc, text, log, _tail), _observed = _session(
        _script(_INIT_OAUTH, retry, then="sleep 60"), tmp_path, stall_s=30,
    )
    assert (rc != 0, text, log) == (True, "", "claude_print_auth_drift")
    assert killed and all(not pi._process_group_exists(proc.pid) for proc in killed)


def test_a_transient_retry_is_not_drift(tmp_path, owned_session):
    retry = _event(type="system", subtype="api_retry", attempt=1, error="overloaded")
    (rc, text, log, _tail), _observed = _session(
        _script(_INIT_OAUTH, retry, _result("ok\nAGREE")), tmp_path,
    )
    assert (rc, text, log) == (0, "ok\nAGREE", "claude_print_result")


def test_missing_init_fails_closed(tmp_path, owned_session):
    (rc, text, log, _tail), observed = _session(_script(_result("AGREE")), tmp_path)
    assert (rc != 0, text, log) == (True, "", "claude_print_subscription_unproven")
    assert observed["api_key_source"] is None


def test_happy_path_result_text_classifies_ok(tmp_path, owned_session):
    assistant = _event(type="assistant", message={"content": [{"type": "text", "text": "x"}]})
    (rc, text, log, _tail), observed = _session(
        _script(_INIT_OAUTH, assistant, _result("The change is sound.\nAGREE")), tmp_path,
    )
    assert (rc, text, log) == (0, "The change is sound.\nAGREE", "claude_print_result")
    assert observed["api_key_source"] == "none"
    assert pi._classify_leg(rc, text, log) == "OK"


def test_silence_is_claude_print_stalled(tmp_path, owned_session):
    start = time.monotonic()
    (rc, text, log, _tail), _observed = _session(
        _script(_INIT_OAUTH, then="sleep 60"), tmp_path, stall_s=1, backstop_s=30,
    )
    assert time.monotonic() - start < 20
    assert (rc != 0, text, log) == (True, "", "claude_print_stalled")


# --- leg status mapping ----------------------------------------------------------------


@pytest.mark.parametrize("code", ["claude_print_subscription_unproven", "claude_print_auth_drift"])
def test_guard_codes_end_the_leg_unavailable(tmp_path, monkeypatch, ready_host, code):
    review_dir, out_dir = _stage(tmp_path)
    monkeypatch.setattr(
        pi, "_run_claude_print_session",
        lambda *a, **k: (1, "", pi._HarnessCode(code), ""),
    )
    assert pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle") == ("UNAVAILABLE", code)
    assert code in pi._TYPED_UNAVAILABLE_DETAILS


def test_stall_ends_the_leg_degraded_with_no_text(tmp_path, monkeypatch, ready_host):
    review_dir, out_dir = _stage(tmp_path)
    monkeypatch.setattr(
        pi, "_run_claude_print_session",
        lambda *a, **k: (1, "", pi._HarnessCode("claude_print_stalled"), ""),
    )
    assert pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle") == ("DEGRADED", "")


# --- route selection and gates ---------------------------------------------------------


def test_route_selector(monkeypatch):
    monkeypatch.delenv(_ROUTE_ENV, raising=False)
    assert pi._panel_claude_route() == "print"
    monkeypatch.setenv(_ROUTE_ENV, "")
    assert pi._panel_claude_route() == "print"
    monkeypatch.setenv(_ROUTE_ENV, "tui")
    assert pi._panel_claude_route() == "tui"
    monkeypatch.setenv(_ROUTE_ENV, "print")
    assert pi._panel_claude_route() == "print"
    monkeypatch.setenv(_ROUTE_ENV, "sdk")
    assert pi._panel_claude_route() is None


def _forbid_launches(monkeypatch) -> list:
    launched: list = []
    for name in ("_run_claude_print_session", "_run_claude_tui_session", "_run_leg_with_liveness"):
        monkeypatch.setattr(pi, name, lambda *a, _n=name, **k: launched.append(_n))
    return launched


def test_default_route_runs_print_and_tui_route_runs_tui(tmp_path, monkeypatch, ready_host):
    review_dir, out_dir = _stage(tmp_path)
    launched: list = []
    monkeypatch.setattr(
        pi, "_run_claude_print_session",
        lambda *a, **k: launched.append("print") or (0, "AGREE", "claude_print_result", ""),
    )
    monkeypatch.setattr(
        pi, "_run_claude_tui_session",
        lambda **k: launched.append("tui") or (0, "AGREE", "claude_tui_file_output", ""),
    )
    pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle")
    monkeypatch.setenv(_ROUTE_ENV, "tui")
    pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle")
    assert launched == ["print", "tui"]


def test_invalid_route_fails_closed_without_launching(tmp_path, monkeypatch, ready_host):
    review_dir, out_dir = _stage(tmp_path)
    launched = _forbid_launches(monkeypatch)
    monkeypatch.setenv(_ROUTE_ENV, "Print-ish")
    assert pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle") == (
        "UNAVAILABLE", "panel_claude_route_invalid",
    )
    assert launched == []


def test_under_claude_code_defers_before_the_route_is_read(tmp_path, monkeypatch):
    review_dir, out_dir = _stage(tmp_path)
    launched = _forbid_launches(monkeypatch)
    monkeypatch.setenv(_ROUTE_ENV, "not-a-route")
    status = pi._exec_claude_tui_leg(
        review_dir, out_dir, 60, "bundle", env={"CLAUDECODE": "1"},
    )
    assert status == ("UNAVAILABLE", "under_claude_code")
    assert launched == []


class _Reached(Exception):
    pass


@pytest.mark.parametrize("route", ["print", "tui", "president"])
@pytest.mark.parametrize("printed", ["2.1.100 (Claude Code)", "99.0.0 (Claude Code)", "next"])
def test_the_claude_version_never_decides(tmp_path, monkeypatch, route, printed):
    """The CLI's own help decides, at the launch every one of these routes reaches."""
    monkeypatch.setenv(_ROUTE_ENV, "tui" if route == "tui" else "print")
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_claude_subscription_auth_ok", lambda env: (True, ""))
    monkeypatch.setattr(
        pi, "run_provider",
        lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=printed, stderr=""))
    launched: list = []

    def reached(command=None, *args, **kwargs):
        launched.append(kwargs.get("command", command))
        raise _Reached()

    monkeypatch.setattr(
        pi, "_run_claude_tui_session" if route == "tui" else "_run_claude_print_session", reached)
    if route == "president":
        president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={}
        )("fable", "F001: [fable] the dispatch lock is never released")
    else:
        with pytest.raises(_Reached):
            pi._exec_claude_tui_leg(*_stage(tmp_path), 60, "bundle")
    (command,) = launched
    assert pi._claude_discovery_route(command)
    assert pi._claude_code_support_status() == (
        True, f"claude_code_version:{printed.split()[0] if printed != 'next' else 'unknown'}")


# --- president -------------------------------------------------------------------------


def test_president_fable_rung_runs_the_print_session_by_default(tmp_path, monkeypatch, ready_host):
    calls: list = []

    def spy_print(command, prompt, **kwargs):
        calls.append((list(command), prompt, kwargs))
        raise _Reached()

    def forbid_tui(*args, **kwargs):
        raise AssertionError("the president's default Claude route is print, not the TUI")

    with patch.object(pi, "_run_claude_print_session", spy_print), patch.object(
        pi, "_run_claude_tui_session", forbid_tui
    ):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={}
        )
        # A raising route is a typed rung failure; the spy records that it was reached.
        seam("fable", "F001: [fable] the dispatch lock is never released")
    (command, prompt, kwargs), = calls
    assert command[:2] == ["claude", "-p"] and "--bare" not in command
    assert command[command.index("--tools") + 1] == ""
    assert prompt.startswith(pi._BROKER_CLAUDE_DIRECT_REQUEST)
    assert kwargs["mode"] == "president"


def test_president_invalid_route_fails_without_launching(tmp_path, monkeypatch):
    monkeypatch.setenv(_ROUTE_ENV, "bogus")
    launched = _forbid_launches(monkeypatch)
    seam = president_adapter.build_president_invoke(
        DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={}
    )
    response = seam("fable", "F001: [fable] the dispatch lock is never released")
    assert response["status"] == "failed"
    assert "panel_claude_route_invalid" in response["detail"]
    assert launched == []


@pytest.mark.parametrize("gate,code", [
    ("_claude_code_support_status", "claude_version_probe_failed"),
    ("_claude_subscription_auth_ok", "subscription_auth_unproven"),
])
def test_president_print_gates_fail_before_launching(tmp_path, monkeypatch, ready_host, gate, code):
    seen: list = []

    def refuse(*args, **kwargs):
        seen.append(kwargs)
        return False, code

    monkeypatch.setattr(pi, gate, refuse)
    launched = _forbid_launches(monkeypatch)
    seam = president_adapter.build_president_invoke(
        DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={}
    )
    response = seam("fable", "F001: [fable] the dispatch lock is never released")
    assert response["status"] == "failed"
    assert response["code"] == "president_invocation_failed"
    assert code in response["detail"]
    assert launched == []
    if gate == "_claude_code_support_status":
        assert seen == [{}]


# --- the pre-launch gates, driven through the real probe seam (advisor board F001) ------
#
# `claude auth status --json` runs inside the owned seat profile, which delivers the login's
# access token on CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR under a private config dir. There
# Claude Code reports this shape (observed on Claude Code 2.1.295), not the host's
# `claude.ai` one. These tests drive `run_provider` with it rather than stubbing the gates.
_IN_SEAT_STATUS = {"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty"}


@pytest.fixture
def subscription_login(tmp_path, monkeypatch):
    """The login the seat's credential is drawn from shows a subscription (agent-harness#1444):
    the seat's own status proves none, so the gate reads the login store. The process home is
    a fresh one holding that store, and the fixture returns a leg env naming it; without it
    these tests would pass or fail on the developer's own login."""
    home = tmp_path / "login-home"
    store = home / ".claude" / ".credentials.json"
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-login-access-" + "a" * 24, "expiresAt": 4_102_444_800_000,
        "scopes": ["user:inference"], "subscriptionType": "max"}}), encoding="utf-8")
    store.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return {"CLAUDE_CONFIG_DIR": str(store.parent)}


def _seat_probes(monkeypatch, status: dict | str = _IN_SEAT_STATUS) -> list:
    seen: list = []

    def run_provider(argv, **kwargs):
        argv = list(argv)
        seen.append((argv, kwargs.get("env")))
        if argv == ["claude", "--version"]:
            return types.SimpleNamespace(returncode=0, stdout="2.1.295 (Claude Code)", stderr="")
        if argv == ["claude", "auth", "status", "--json"]:
            raw = status if isinstance(status, str) else json.dumps(status)
            return types.SimpleNamespace(returncode=0, stdout=raw, stderr="")
        raise AssertionError(f"unexpected provider probe {argv}")

    monkeypatch.setattr(pi, "run_provider", run_provider)
    return seen


def test_president_print_route_launches_on_the_seat_profile_credential(
        tmp_path, monkeypatch, subscription_login):
    monkeypatch.delenv(_ROUTE_ENV, raising=False)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    probes = _seat_probes(monkeypatch)
    calls: list = []

    def spy_print(command, prompt, **kwargs):
        calls.append(list(command))
        raise _Reached()

    with patch.object(pi, "_run_claude_print_session", spy_print):
        seam = president_adapter.build_president_invoke(
            DEFAULT_BOARD, repo_dir=str(tmp_path), base_env={}
        )
        response = seam("fable", "F001: [fable] the dispatch lock is never released")
    assert calls, response
    assert [argv for argv, _env in probes] == [
        ["claude", "--version"], ["claude", "auth", "status", "--json"],
    ]


def test_panel_print_leg_launches_on_the_seat_profile_credential(
        tmp_path, monkeypatch, subscription_login):
    review_dir, out_dir = _stage(tmp_path)
    monkeypatch.delenv(_ROUTE_ENV, raising=False)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    _seat_probes(monkeypatch)
    monkeypatch.setattr(
        pi, "_run_claude_print_session",
        lambda *a, **k: (0, "Sound.\nAGREE", pi._HarnessCode("claude_print_result"), ""),
    )
    for broker_prompt in (None, "SEALED"):
        assert pi._exec_claude_tui_leg(
            review_dir, out_dir, 60, "bundle", env={}, broker_prompt=broker_prompt,
        ) == ("OK", "Sound.\nAGREE")


@pytest.mark.parametrize("status", [
    {"loggedIn": True, "authMethod": "apiKey", "apiProvider": "firstParty"},
    {"loggedIn": True, "authMethod": "console", "apiProvider": "firstParty"},
    {"authMethod": "oauth_token", "apiProvider": "firstParty"},
    {"loggedIn": False, "authMethod": "oauth_token", "apiProvider": "firstParty"},
    {"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "bedrock"},
    {"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "vertex"},
    {"loggedIn": True, "authMethod": "oauth_token"},
    {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"},
], ids=["api-key", "console", "no-loggedIn", "logged-out", "bedrock", "vertex",
        "no-provider", "claude.ai-without-subscription"])
def test_unproven_seat_status_shapes_are_refused(monkeypatch, status, subscription_login):
    # The login is proven, so each refusal here is the seat's own report.
    probes = _seat_probes(monkeypatch, status)
    assert pi._claude_subscription_auth_ok(subscription_login) == (
        False, "subscription_auth_unproven",
    )
    assert len(probes) == 1


def test_the_seat_shape_alone_is_not_proof_of_a_subscription(tmp_path, monkeypatch):
    """agent-harness#1444: a seat that reports the runtime's own delivery, on a host whose
    login store shows no subscription, is refused and never probed."""
    home = tmp_path / "plain-home"
    store = home / ".claude" / ".credentials.json"
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "fake-login-access-" + "a" * 24, "expiresAt": 4_102_444_800_000,
        "scopes": ["user:inference"]}}), encoding="utf-8")
    store.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    probes = _seat_probes(monkeypatch)
    for env in ({}, {"CLAUDE_CONFIG_DIR": str(store.parent)}):
        assert pi._claude_subscription_auth_ok(env) == (False, "subscription_auth_unproven")
    assert probes == []


@pytest.mark.parametrize("key", [
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
    "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
])
def test_a_caller_supplied_token_voids_the_in_seat_shape(monkeypatch, key, subscription_login):
    # The login is proven and the seat reports the runtime's delivery: the caller's own
    # credential is the only reason for this refusal, and the seat is never probed.
    probes = _seat_probes(monkeypatch)
    assert pi._claude_subscription_auth_ok(subscription_login) == (True, "")
    del probes[:]
    assert pi._claude_subscription_auth_ok({**subscription_login, key: "caller-value"}) == (
        False, "subscription_auth_unproven",
    )
    assert probes == []
    # agent-harness#1444: a seat cannot report the host's own `claude.ai` shape (the owner's
    # private config dir holds no login store), and one that does is refused with or
    # without a caller credential.
    _seat_probes(monkeypatch, {**_IN_SEAT_STATUS, "authMethod": "claude.ai", "subscriptionType": "max"})
    for env in (subscription_login, {**subscription_login, key: "caller-value"}):
        assert pi._claude_subscription_auth_ok(env) == (False, "subscription_auth_unproven")


def test_a_caller_token_refuses_the_panel_print_leg_before_launch(
        tmp_path, monkeypatch, subscription_login):
    review_dir, out_dir = _stage(tmp_path)
    monkeypatch.delenv(_ROUTE_ENV, raising=False)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    _seat_probes(monkeypatch)
    launched = _forbid_launches(monkeypatch)
    # `scrub_subscription_env` keeps CLAUDE_CODE_OAUTH_TOKEN, so the gate refuses it itself.
    assert pi._exec_claude_tui_leg(
        review_dir, out_dir, 60, "bundle", env={"CLAUDE_CODE_OAUTH_TOKEN": "caller"},
    ) == ("UNAVAILABLE", "subscription_auth_unproven")
    assert launched == []


def test_the_seat_settings_carry_the_caller_output_budget(tmp_path, monkeypatch, ready_host):
    review_dir, out_dir = _stage(tmp_path)
    commands: list = []
    monkeypatch.setattr(
        pi, "_run_claude_print_session",
        lambda command, prompt, **k: commands.append(list(command))
        or (0, "AGREE", pi._HarnessCode("claude_print_result"), ""),
    )
    pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", broker_prompt="SEALED",
                            env={"CLAUDE_CODE_MAX_OUTPUT_TOKENS": "96000"})
    settings = json.loads(commands[0][commands[0].index("--settings") + 1])
    assert settings == {"apiKeyHelper": "", "env": {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": "96000"}}
    assert "--safe-mode" in commands[0]


def test_no_result_event_is_never_ok(tmp_path, owned_session):
    assistant = _event(type="assistant", message={"content": [{"type": "text", "text": "Mid-turn.\nAGREE"}]})
    (rc, text, log, _tail), _observed = _session(_script(_INIT_OAUTH, assistant), tmp_path)
    assert (rc, text) == (0, "")
    assert pi._classify_leg(rc, text, log) != "OK"


# --- seat session names (agent-harness#1404), mirrored from the TUI builders -------------

_LABEL = "agent-harness · review · claude · 2026-10-09 12:00Z"


def test_the_direct_print_builder_adds_the_name_and_is_otherwise_unchanged(tmp_path):
    plain = _without_session(pi._claude_print_seat_command(None, None, brokered=False, env={}))
    named = _without_session(
        pi._claude_print_seat_command(None, None, brokered=False, env={}, session_name=_LABEL))
    assert named == [*plain, "--name", _LABEL] and "--name" not in plain


def test_the_brokered_print_argv_is_never_renamed():
    """Like the sealed TUI argv: the HARDEN verifier holds it token for token."""
    named = pi._claude_print_seat_command(None, None, brokered=True, env={}, session_name=_LABEL)
    assert "--name" not in named


def test_the_print_leg_passes_the_name_to_a_direct_seat_only(tmp_path, monkeypatch, ready_host):
    review_dir, out_dir = _stage(tmp_path)
    commands: list = []
    monkeypatch.setattr(
        pi, "_run_claude_print_session",
        lambda command, prompt, **k: commands.append(list(command))
        or (0, "AGREE", pi._HarnessCode("claude_print_result"), ""),
    )
    pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", session_name=_LABEL)
    pi._exec_claude_tui_leg(review_dir, out_dir, 60, "bundle", session_name=_LABEL,
                            broker_prompt="SEALED")
    direct, brokered = commands
    assert direct[-2:] == ["--name", _LABEL]
    assert "--name" not in brokered


# --- post-result bounded grace period (agent-harness#1459) ------------------------------
# Named mutation:
#   * M-NOGRACE: disable post-result grace handling (`_CLAUDE_PRINT_POST_RESULT_GRACE_S = None`)
#     -> a provider that lingers after emitting `result` under `heartbeat_only` waits until
#     operator cancel and discards the already-received result, turning
#     `test_lingering_provider_after_result_finishes_within_grace_under_heartbeat_only` red.


def _heartbeat_monitor(tmp_path: Path, cancel: threading.Event) -> pi._ReviewMonitor:
    return pi._ReviewMonitor(
        tmp_path / "monitor.json", "inv-1459", 0, cancel, stall_notice_s=60.0,
    )


def _run_lingering_after_result_assertion(
    tmp_path: Path,
    monkeypatch,
    *,
    safety_cancel_s: float = 15.0,
    observed_outcome: list | None = None,
) -> None:
    """Shared assertion for a provider that lingers after `result` under `heartbeat_only`,
    exercising the default `_CLAUDE_PRINT_POST_RESULT_GRACE_S` setting."""
    killed = _spy_group_kill(monkeypatch)
    cancel = threading.Event()
    safety_cancel = threading.Timer(safety_cancel_s, cancel.set)
    safety_cancel.daemon = True
    safety_cancel.start()
    monitor = _heartbeat_monitor(tmp_path, cancel)
    start = time.monotonic()
    try:
        (rc, text, log, tail), observed = _session(
            _script(_INIT_OAUTH, _result("Sound review.\nAGREE"), then="sleep 60"),
            tmp_path,
            review_monitor=monitor,
        )
    finally:
        safety_cancel.cancel()
    if observed_outcome is not None:
        observed_outcome.append((rc, text, log, tail))
    elapsed = time.monotonic() - start
    assert elapsed < 10.0, f"lingering provider was not reclaimed within grace: {elapsed:.2f}s"
    assert not cancel.is_set(), "safety cancel fired before post-result grace reclaimed the seat"
    assert (rc, text, log, tail) == (0, "Sound review.\nAGREE", "claude_print_result", "")
    assert type(log) is pi._HarnessCode
    assert observed["api_key_source"] == "none"
    assert pi._classify_leg(rc, text, log) == "OK"
    assert monitor.record["terminal_reason"] != "user_cancel"
    assert killed and all(not pi._process_group_exists(proc.pid) for proc in killed)


def test_lingering_provider_after_result_finishes_within_grace_under_heartbeat_only(
    tmp_path, monkeypatch, owned_session,
):
    """Under heartbeat_only monitoring, a provider that lingers after emitting a validated
    terminal `result` finishes with that result within the default bounded grace period and
    its process group is ended through normal cleanup."""
    assert isinstance(pi._CLAUDE_PRINT_POST_RESULT_GRACE_S, (int, float))
    assert 0.0 < pi._CLAUDE_PRINT_POST_RESULT_GRACE_S <= 10.0
    monkeypatch.setattr(pi, "_CLAUDE_PRINT_POST_RESULT_GRACE_S", 0.3)
    _run_lingering_after_result_assertion(tmp_path, monkeypatch)


def test_lingering_provider_after_result_finishes_within_grace_without_monitor(
    tmp_path, monkeypatch, owned_session,
):
    """Without a review_monitor, a lingering provider is still reclaimed within the bounded
    grace period and its outer quiescence latch is released cleanly."""
    killed = _spy_group_kill(monkeypatch)
    outer_latch = pi._ProviderQuiescenceLatch()
    start = time.monotonic()
    (rc, text, log, tail), observed = _session(
        _script(_INIT_OAUTH, _result("Checked.\nAGREE"), then="sleep 60"),
        tmp_path,
        stall_s=30,
        backstop_s=60,
        post_result_grace_s=0.3,
        quiescence_latch=outer_latch,
    )
    elapsed = time.monotonic() - start
    assert elapsed < 10.0, f"lingering provider waited past grace: {elapsed:.2f}s"
    assert (rc, text, log, tail) == (0, "Checked.\nAGREE", "claude_print_result", "")
    assert observed["api_key_source"] == "none"
    assert outer_latch.is_quiescent()
    assert killed and all(not pi._process_group_exists(proc.pid) for proc in killed)


def test_named_mutation_m_nograce_reproduces_hang_and_result_loss(
    tmp_path, monkeypatch, owned_session,
):
    """Named mutation M-NOGRACE: setting `_CLAUDE_PRINT_POST_RESULT_GRACE_S = None` turns
    the exact positive lingering-provider regression assertion red because the session waits
    until operator cancel and discards the result it had already emitted."""
    monkeypatch.setattr(pi, "_CLAUDE_PRINT_POST_RESULT_GRACE_S", None)
    outcome: list = []
    start = time.monotonic()
    with pytest.raises(AssertionError):
        _run_lingering_after_result_assertion(
            tmp_path, monkeypatch, safety_cancel_s=1.2, observed_outcome=outcome,
        )
    assert time.monotonic() - start >= 1.0
    assert outcome == [(1, "", "review_operation_cancelled", "")]


def test_provider_exiting_within_grace_preserves_its_own_exit_status(tmp_path, owned_session):
    """A provider that exits on its own inside the grace window keeps its own return code."""
    (rc_ok, text_ok, log_ok, tail_ok), _ = _session(
        _script(_INIT_OAUTH, _result("Clean exit.\nAGREE"), then="sleep 0.1"),
        tmp_path,
        post_result_grace_s=5.0,
    )
    assert (rc_ok, text_ok, log_ok, tail_ok) == (
        0, "Clean exit.\nAGREE", "claude_print_result", "",
    )

    (rc_fail, text_fail, log_fail, _tail_fail), _ = _session(
        _script(_INIT_OAUTH, _result("Crashed after result.\nAGREE"), then="exit 1"),
        tmp_path,
        post_result_grace_s=5.0,
    )
    assert rc_fail == 1
    assert text_fail == "Crashed after result.\nAGREE"
    assert log_fail == ""


@pytest.mark.parametrize(("exit_code", "reclaimed", "status", "outcome"), [
    (-signal.SIGKILL, True, "OK", "leg_execution_harness_ended"),
    (-signal.SIGTERM, True, "OK", "leg_execution_harness_ended"),
    (-signal.SIGKILL, False, "ERROR", "leg_execution_failed"),
    (7, True, "ERROR", "leg_execution_failed"),
], ids=["grace-sigkill", "grace-sigterm", "provider-signal", "provider-exit"])
def test_print_retains_the_exit_disposition(
    tmp_path, monkeypatch, exit_code, reclaimed, status, outcome,
):
    record_root = tmp_path / "seat-records"
    monkeypatch.setattr(president_adapter, "private_record_root", lambda: record_root)
    review = "Checked the fixture.\nAGREE"

    def fake_run(command, *, env, stdout_guard, quiescence_latch, **kwargs):
        assert not stdout_guard((_INIT_OAUTH + "\n" + _result(review) + "\n").encode())
        quiescence_latch.reclaimed_after_result = reclaimed
        # The liveness runner may already have retained the native wait status.
        pi._note_exec_result(exit_code, command, env, actual=True)
        return pi._LegRun(exit_code, "", "")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_run)

    @pi._retained_leg_exec
    def run(vendor):
        (rc, text, detail, _), _observed = _session([vendor, "-p"], tmp_path)
        return pi._classify_leg(rc, text, detail), text, detail

    result = run("claude")
    assert result[:2] == (status, review)
    path, = record_root.glob("leg-*.json")
    record = json.loads(path.read_text())
    assert record["exit_code"] == exit_code
    assert record["signal"] == (signal.Signals(-exit_code).name if exit_code < 0 else None)
    assert record["signal_inferred"] is None
    assert record["outcome"] == outcome


@pytest.mark.parametrize("exit_code", [1, 137, 143])
def test_genuine_nonzero_exit_racing_with_grace_timer_is_not_coerced_to_zero(
    tmp_path, monkeypatch, exit_code,
):
    """If the provider exits with an ordinary non-zero status (including ambiguous 137/143)
    racing against grace cleanup, `_run_claude_print_session` preserves that status instead
    of coercing it to 0."""
    def fake_run(cmd, *, stdout_guard=None, quiescence_latch=None, **kwargs):
        assert stdout_guard is not None and quiescence_latch is not None
        stdout_guard((_INIT_OAUTH + "\n" + _result("Raced exit.\nAGREE") + "\n").encode("utf-8"))
        # Simulate the race where the grace timer saw a live process before the provider
        # exited with an ordinary non-zero status rather than dying from SIGTERM/SIGKILL.
        quiescence_latch.reclaimed_after_result = True
        return pi._LegRun(exit_code, "", f"provider exited {exit_code}")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_run)
    (rc, text, log, tail), observed = _session(
        ["claude", "-p"], tmp_path, post_result_grace_s=5.0,
    )
    assert rc == exit_code
    assert text == "Raced exit.\nAGREE"
    assert log == ""
    assert f"provider exited {exit_code}" in tail
    assert observed["api_key_source"] == "none"


def test_error_result_exiting_zero_on_sigterm_still_returns_nonzero_and_never_ok(
    tmp_path, monkeypatch, owned_session,
):
    """A lingering provider that emits an explicit error `result` (even with text ending in
    a valid verdict) and handles `SIGTERM` by exiting 0 must still fail with a non-zero
    return code and never classify as OK."""
    import contextlib
    import subprocess
    import sys

    error_with_verdict = _event(
        type="result", subtype="error_during_execution", is_error=True,
        result="Error details.\n\nAGREE",
    )
    # 1. Real owned session where the provider exits 0 immediately after an error result.
    (rc_clean, text_clean, log_clean, _tail_clean), _ = _session(
        _script(_INIT_OAUTH, error_with_verdict, then="exit 0"),
        tmp_path,
        post_result_grace_s=5.0,
    )
    assert rc_clean != 0
    assert text_clean == "Error details.\n\nAGREE"
    assert log_clean == ""
    assert pi._classify_leg(rc_clean, text_clean, log_clean) != "OK"

    # 2. Lingering stand-in that genuinely catches SIGTERM and exits 0 during grace cleanup.
    sigterm_zero_script = (
        "import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_a: sys.exit(0))\n"
        "sys.stdin.read()\n"
        f"sys.stdout.write({_INIT_OAUTH!r} + '\\n' + {error_with_verdict!r} + '\\n')\n"
        "sys.stdout.flush()\n"
        "while True:\n"
        "    time.sleep(0.05)\n"
    )
    observed_raw_rcs: list[int] = []
    real_run_leg = pi._run_leg_with_liveness

    @contextlib.contextmanager
    def fake_profile(command, **kwargs):
        yield list(command), types.SimpleNamespace(evidence={})

    def direct_launch(command, **kwargs):
        for key in ("role", "profile", "retain_caps", "seat_caps", "child_scratch",
                    "qualification_deadline_at", "preflight_cancel"):
            kwargs.pop(key, None)
        return subprocess.Popen(command, **kwargs)

    def spy_run_leg(*args, **kwargs):
        res = real_run_leg(*args, **kwargs)
        observed_raw_rcs.append(res.returncode)
        return res

    monkeypatch.setattr(pi, "_seat_command_profile", fake_profile)
    monkeypatch.setattr(pi, "launch_owned", direct_launch)
    monkeypatch.setattr(pi, "_run_leg_with_liveness", spy_run_leg)
    cancel = threading.Event()
    safety_cancel = threading.Timer(15.0, cancel.set)
    safety_cancel.daemon = True
    safety_cancel.start()
    monitor = _heartbeat_monitor(tmp_path, cancel)
    try:
        (rc_trap, text_trap, log_trap, _tail_trap), _ = _session(
            [sys.executable, "-c", sigterm_zero_script],
            tmp_path,
            review_monitor=monitor,
            post_result_grace_s=0.3,
        )
    finally:
        safety_cancel.cancel()
    assert not cancel.is_set()
    assert observed_raw_rcs == [0], f"stand-in did not exit 0 on SIGTERM: {observed_raw_rcs!r}"
    assert rc_trap != 0
    assert text_trap == "Error details.\n\nAGREE"
    assert log_trap == ""
    assert pi._classify_leg(rc_trap, text_trap, log_trap) != "OK"


def test_nonzero_leader_exit_with_noisy_descendant_is_reclaimed_preserving_exit_status(
    tmp_path, monkeypatch, owned_session,
):
    """When the leader exits non-zero after `result` while a descendant keeps an inherited
    pipe open and noisy, the grace bound still reclaims the group while preserving the
    leader's non-zero exit status."""
    killed = _spy_group_kill(monkeypatch)
    cancel = threading.Event()
    safety_cancel = threading.Timer(15.0, cancel.set)
    safety_cancel.daemon = True
    safety_cancel.start()
    monitor = _heartbeat_monitor(tmp_path, cancel)
    noisy_then = "(while true; do printf 'still-open\\n' >&2; sleep 0.05; done) & exit 1"
    start = time.monotonic()
    try:
        (rc, text, log, _tail), _ = _session(
            _script(_INIT_OAUTH, _result("Leader exited 1.\nAGREE"), then=noisy_then),
            tmp_path,
            review_monitor=monitor,
            post_result_grace_s=0.3,
        )
    finally:
        safety_cancel.cancel()
    elapsed = time.monotonic() - start
    assert elapsed < 10.0, f"noisy descendant defeated post-result grace: {elapsed:.2f}s"
    assert not cancel.is_set()
    assert rc == 1
    assert text == "Leader exited 1.\nAGREE"
    assert log == ""
    assert killed and all(not pi._process_group_exists(proc.pid) for proc in killed)


@pytest.mark.parametrize(
    ("error_event", "expected_text"),
    [
        (
            _event(
                type="result", subtype="error_during_execution", is_error=True,
                result="execution failed",
            ),
            "execution failed",
        ),
        (
            _event(
                type="result", subtype="error_during_execution", is_error=True,
                errors=["tool execution failed"],
            ),
            "",
        ),
    ],
    ids=["with-result-string", "errors-list-without-result-string"],
)
def test_lingering_provider_with_error_result_finishes_without_claiming_ok(
    tmp_path, monkeypatch, owned_session, error_event, expected_text,
):
    """An error `result` event (with or without a `result` string) ends a lingering process
    within grace but never reports rc=0."""
    killed = _spy_group_kill(monkeypatch)
    cancel = threading.Event()
    safety_cancel = threading.Timer(15.0, cancel.set)
    safety_cancel.daemon = True
    safety_cancel.start()
    monitor = _heartbeat_monitor(tmp_path, cancel)
    start = time.monotonic()
    try:
        (rc, text, log, _tail), _ = _session(
            _script(_INIT_OAUTH, error_event, then="sleep 60"),
            tmp_path,
            review_monitor=monitor,
            post_result_grace_s=0.3,
        )
    finally:
        safety_cancel.cancel()
    assert time.monotonic() - start < 10.0
    assert not cancel.is_set()
    assert rc != 0
    assert text == expected_text
    assert log == ""
    assert killed and all(not pi._process_group_exists(proc.pid) for proc in killed)


def test_provider_without_result_keeps_heartbeat_only_wait_until_cancel(
    tmp_path, owned_session,
):
    """A process that never emits `result` keeps heartbeat_only waiting (no silence deadline)."""
    cancel = threading.Event()
    operator_cancel = threading.Timer(1.2, cancel.set)
    operator_cancel.daemon = True
    operator_cancel.start()
    monitor = _heartbeat_monitor(tmp_path, cancel)
    assistant = _event(type="assistant", message={"content": [{"type": "text", "text": "thinking"}]})
    start = time.monotonic()
    try:
        (rc, text, log, _tail), _ = _session(
            _script(_INIT_OAUTH, assistant, then="sleep 60"),
            tmp_path,
            review_monitor=monitor,
            post_result_grace_s=0.2,
        )
    finally:
        operator_cancel.cancel()
    elapsed = time.monotonic() - start
    assert elapsed >= 1.0, f"seat without result exited early after {elapsed:.2f}s"
    assert (rc, text, log) == (1, "", "review_operation_cancelled")


def test_in_band_guards_still_fail_closed_when_lingering_after_result(
    tmp_path, monkeypatch, owned_session,
):
    """The subscription guard and auth-drift guard stay fail-closed even with a lingering
    process and a short post-result grace period."""
    retry_drift = _event(type="system", subtype="api_retry", attempt=1, error="authentication_failed")
    (rc_drift, text_drift, log_drift, _), _ = _session(
        _script(_INIT_OAUTH, _result("ok\nAGREE"), retry_drift, then="sleep 60"),
        tmp_path,
        post_result_grace_s=0.3,
    )
    assert (rc_drift != 0, text_drift, log_drift) == (True, "", "claude_print_auth_drift")

    (rc_key, text_key, log_key, _), observed_key = _session(
        _script(_INIT_KEY, _result("ok\nAGREE"), then="sleep 60"),
        tmp_path,
        post_result_grace_s=0.3,
    )
    assert (rc_key != 0, text_key, log_key) == (True, "", "claude_print_subscription_unproven")
    assert observed_key["api_key_source"] == "ANTHROPIC_API_KEY"

    (rc_no_init, text_no_init, log_no_init, _), observed_no_init = _session(
        _script(_result("ok\nAGREE"), then="sleep 60"),
        tmp_path,
        stall_s=1,
        backstop_s=30,
        post_result_grace_s=0.2,
    )
    assert rc_no_init != 0 and text_no_init == ""
    assert log_no_init in ("claude_print_stalled", "claude_print_subscription_unproven")
    assert observed_no_init["api_key_source"] is None
