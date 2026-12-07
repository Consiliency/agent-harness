"""Regression tests for the Gemini half of Consiliency/agent-harness#2473.

A jailed agy run that ends before it writes one stream event used to be retained as
``provider_stream_outcome=session_reset`` (the stream parser's name for "not exactly one
conversation"), with its stderr discarded. These tests pin: the empty stream has its own
outcome, a real conversation change keeps ``session_reset``, the native exit keeps a
bounded, redacted stderr tail in the private per-leg log only, and native exits keep their own failure reason when a cancellation flag is set.
"""
from __future__ import annotations

from dataclasses import replace
import json
import re
import signal
import stat
import threading
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from phase_loop_runtime import leg_log_runs, panel_invoker as pi, president_adapter
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
from phase_loop_runtime.advisor_board.matrix import default_matrix
from .harden_tdd_guard import invoke_sanctioned_board_control
from .test_broker_socket_path_2131 import _board_run

_NATIVE_EXIT = "Gemini broker native exit without an accepted review"
_BEARER = ".".join(("ya" + "29", "fixture-bearer-2473"))
_PROXY = "-".join(("proxy", "fixture", "2473"))
_STDERR_SENTINEL = "agy: PRIVATE_SENTINEL_2473 could not start the conversation"


def _jailed_seat(tmp_path):
    jail = SimpleNamespace(
        env={"HOME": str(tmp_path), "HTTPS_PROXY": "http://127.0.0.1:3128"},
        profile_digest="d" * 64,
        profile_id="gemini-jailed-v1",
        filter_digest="f" * 64,
        redacted_owner=lambda: ("bwrap",),
    )
    return SimpleNamespace(
        token=_BEARER.encode(),
        private_proxy_token=_PROXY.encode(),
        jail=jail,
        probe_jail=None,
        holder_pid=1,
        review_dir=tmp_path / "review",
        seat_dir=tmp_path / "seat",
        image_sha256="a" * 64,
        notices=[],
        admission_class="release_qualified",
        expires_at=None,
    )


def _run_jailed(monkeypatch, tmp_path, *, returncode, stdout, stderr, review_monitor=None,
                run=None, seat=None, late_cancel=None, use_sink=True):
    seat = _jailed_seat(tmp_path) if seat is None else seat
    def cleanup(*_args, **_kwargs):
        if late_cancel is not None:
            late_cancel.set()

    monkeypatch.setattr(pi, "_cleanup_jailed_seat", cleanup)

    def fake_run(*_args, native_run=None, **_kwargs):
        if native_run is not None:
            native_run.update(
                native_exit_code=returncode if returncode >= 0 else None,
                native_signal=-returncode if returncode < 0 else None,
                native_stdout_bytes=len(stdout.encode("utf-8")),
                native_stderr_bytes=len(stderr.encode("utf-8")),
            )
        return pi._LegRun(returncode, stdout, stderr)

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_run)
    evidence: dict[str, object] = {}
    sink: list[pi._LegFailure] = []
    def leg(_vendor):
        status, text = pi._exec_jailed_gemini_leg(
            seat, deadline_s=60, model="gemini-4-argon", prompt="review this bundle",
            broker_evidence=evidence, failure_detail_sink=sink if use_sink else None,
            review_monitor=review_monitor,
        )
        pi._project_agy_run_fields(evidence, pi._EXEC_OBSERVATION.get())
        return status, text, sink[-1] if sink else None

    if run is None:
        status, text, _ = leg("gemini")
        return status, text, sink, evidence

    monkeypatch.setattr(president_adapter, "private_record_root", lambda: tmp_path / "records")
    token = pi._GEMINI_PRIVATE_LOG_RUN.set(run.directory_fd)
    try:
        spawned = pi._retained_leg_exec(leg)("gemini")
    finally:
        pi._GEMINI_PRIVATE_LOG_RUN.reset(token)
    (path,) = (tmp_path / "records").glob("leg-*.json")
    return spawned, json.loads(path.read_bytes())


@pytest.fixture
def private_run(tmp_path, monkeypatch):
    monkeypatch.setattr(leg_log_runs, "runs_parent", lambda: tmp_path / "board-runs")
    run = leg_log_runs.LegLogRun.start()
    assert run is not None
    try:
        yield run
    finally:
        if run.directory_fd is not None:
            run.finish([])



def test_private_record_distinguishes_empty_stream_from_a_session_reset(monkeypatch, tmp_path, private_run):
    spawned, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr="", run=private_run,
    )
    assert record["provider_stream_outcome"] == "no_stream_events"
    assert spawned.leg_exec_metadata["gemini_run"]["provider_stream_outcome"] == "session_reset"


def test_native_exit_before_any_event_is_not_recorded_as_a_session_reset(monkeypatch, tmp_path):
    """The production shape: exit 1, no stdout, a short stderr, stage ``launch``."""
    stderr = _STDERR_SENTINEL + "\n"
    status, text, sink, evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=stderr,
    )
    assert (status, text) == ("DEGRADED", "")
    assert sink[-1].template == _NATIVE_EXIT
    assert evidence["native_exit_code"] == 1
    assert evidence["native_stdout_bytes"] == 0
    assert evidence["native_stderr_bytes"] == len(stderr.encode())
    assert evidence["provider_stage_reached"] == "launch"
    assert evidence["provider_stream_incoming_event_count"] == 0
    assert evidence["provider_stream_outcome"] == "session_reset"
    assert sink[-1].raw == ""
    assert str(sink[-1].rendered()) == _NATIVE_EXIT
    assert "PRIVATE_SENTINEL_2473" not in json.dumps(evidence, default=str)
    assert "PRIVATE_SENTINEL_2473" not in repr(sink[-1])


def test_a_changed_conversation_is_still_a_session_reset(monkeypatch, tmp_path):
    stdout = "\n".join((
        json.dumps({"event": "init", "conversation_id": "c1"}),
        json.dumps({"event": "result", "result": {
            "status": "SUCCESS", "conversation_id": "c2", "response": "Consistent.\nAGREE"}}),
    )) + "\n"
    status, text, sink, evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=0, stdout=stdout, stderr="",
    )
    assert (status, text) == ("DEGRADED", "")
    assert sink[-1].template == "Gemini broker stream changed or omitted its conversation"
    assert evidence["provider_stream_outcome"] == "session_reset"
    assert sink[-1].raw == ""


def test_native_exit_after_events_keeps_the_parser_outcome(monkeypatch, tmp_path):
    stdout = json.dumps({"event": "init", "conversation_id": "c1"}) + "\n"
    _status, _text, sink, evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout=stdout, stderr=_STDERR_SENTINEL,
    )
    assert sink[-1].template == _NATIVE_EXIT
    assert evidence["provider_stage_reached"] == "first_incoming_event"
    assert evidence["provider_stream_outcome"] == "result_count_mismatch"


def test_native_exit_stderr_tail_is_bounded(monkeypatch, tmp_path, private_run):
    stderr = "HEAD_MARKER " + ("x" * 100_000) + " PARTIAL_LINE\n"
    stderr += ("ordinary status\n" * 400) + "TAIL_MARKER\n"
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=stderr, run=private_run,
    )
    header, _, tail = (private_run.path / record["native_stderr_log"]).read_text().partition("\n")
    assert "stderr_tail_truncated=true" in header
    assert len(tail.encode()) <= pi._GEMINI_NATIVE_STDERR_TAIL_BYTES
    assert "TAIL_MARKER" in tail
    assert "HEAD_MARKER" not in tail and "PARTIAL_LINE" not in tail


def test_native_exit_without_stderr_keeps_no_private_text(monkeypatch, tmp_path):
    _status, _text, sink, evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=-signal.SIGKILL, stdout="", stderr="",
    )
    assert sink[-1].template == _NATIVE_EXIT
    assert sink[-1].raw == ""
    assert evidence["native_signal"] == signal.SIGKILL
    assert evidence["provider_stream_outcome"] == "session_reset"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    assert pi._resolve_leg_detail(sink[-1], run_dir, "gemini:fixture") is sink[-1]
    assert not (run_dir / "leg-logs").exists()


def test_a_seat_secret_in_stderr_is_refused_before_any_tail_is_kept(monkeypatch, tmp_path):
    for secret in (_BEARER, _PROXY):
        status, text, sink, evidence = _run_jailed(
            monkeypatch, tmp_path, returncode=1, stdout="", stderr=f"agy: failed with {secret}\n",
        )
        assert (status, text) == ("DEGRADED", "")
        assert sink[-1].template == "gemini_seat_token_in_output"
        assert sink[-1].raw == ""
        assert secret not in json.dumps(evidence, default=str)


def test_private_record_keeps_one_log_through_settlement(monkeypatch, tmp_path, private_run):
    spawned, record = _run_jailed(
        monkeypatch, tmp_path, returncode=-signal.SIGTERM, stdout="",
        stderr=_STDERR_SENTINEL + "\n", run=private_run,
    )
    ref = record["native_stderr_log"]
    assert spawned.leg_exec_metadata["native_stderr_log"] == ref
    assert record["reason"] == _NATIVE_EXIT
    assert record["signal"] == "SIGTERM"
    for _ in range(2):
        detail = pi._resolve_leg_detail(spawned[2], private_run.path, "gemini:fixture")
        assert str(pi._finalize_leg_detail(detail)) == _NATIVE_EXIT
    assert private_run.finish([str(detail)], private_refs=[ref]) == private_run.path
    (log,) = (private_run.path / "leg-logs").iterdir()
    assert log == private_run.path / ref
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700
    body = log.read_text()
    assert body.startswith("gemini native exit: signal=SIGTERM ")
    assert "PRIVATE_SENTINEL_2473" in body
    assert "PRIVATE_SENTINEL_2473" not in json.dumps(record)
    assert ref not in str(detail)


def test_advisor_board_keeps_private_gemini_log_through_settlement(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "board_preflight_requalify", lambda *a, **k: None)

    @pi._retained_leg_exec
    def spawn(leg):
        status, text, sink, _ = _run_jailed(
            monkeypatch, tmp_path, returncode=1, stdout="", stderr=_STDERR_SENTINEL + "\n",
        )
        return status, text, sink[-1]

    out, err = _board_run(
        tmp_path / "board", monkeypatch, failing=set(),
        spawn_gemini=lambda: spawn("gemini"), json_output=True,
    )
    leg, = (leg for leg in json.loads(out)["legs"] if leg["leg"] == "gemini")
    assert (leg["status"], leg["detail"], leg["text"]) == ("DEGRADED", _NATIVE_EXIT, "")
    run, = (path for path in leg_log_runs.runs_parent().iterdir() if path.is_dir())
    log, = (run / "leg-logs").iterdir()
    assert re.fullmatch(r"gemini-[a-f0-9]{24}\.log", log.name)
    assert sorted(path.name for path in run.iterdir()) == [".done", "leg-logs"]
    assert (run / ".done").stat().st_size == 0
    assert stat.S_IMODE(run.stat().st_mode) == stat.S_IMODE(log.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE((run / ".done").stat().st_mode) == stat.S_IMODE(log.stat().st_mode) == 0o600
    assert _STDERR_SENTINEL in log.read_text()
    assert _STDERR_SENTINEL not in out + err and log.name not in out + err


@pytest.mark.parametrize("kind", ["jwt", "assignment", "kept_id", "mixed_percent"])
def test_private_log_redacts_stderr_values(monkeypatch, tmp_path, private_run, kind):
    seat = _jailed_seat(tmp_path)
    if kind == "jwt":
        value = ".".join(("ey" + "J" + "FixtureHead", "FixturePayload", "FixtureSignature"))
        line = value
    elif kind == "assignment":
        value = "arbitrary-fixture-value"
        line = "KEY=" + value
    elif kind == "kept_id":
        value = "-".join(("opaque", "fixture-identity"))
        seat.delivered_copy = json.dumps({"token": {"id_token": value}}).encode()
        line = value[:9] + "\x1b[31m" + value[9:]
    else:
        value = _BEARER
        line = f"%{ord(value[0]):02x}" + value[1:]
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=f"{line}\nordinary error\n",
        seat=seat, run=private_run,
    )
    log = (private_run.path / record["native_stderr_log"]).read_text()
    assert value not in log and line not in log
    assert "ordinary error" in log and "<redacted>" in log
    if kind == "kept_id":
        assert value[:9] not in log and value[9:] not in log


@pytest.mark.parametrize("depth", [1, 2])
def test_private_log_omits_a_url_with_encoded_proxy_userinfo(monkeypatch, tmp_path, private_run, depth):
    seat = _jailed_seat(tmp_path)
    userinfo = ":".join(("fixture-user", "fixture@pass"))
    url = "http://" + quote(userinfo, safe="") + "@127.0.0.1:3128"
    seat.jail.env["HTTPS_PROXY"] = url
    for _ in range(depth):
        url = quote(url, safe="")
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=f"proxy reply from {url}\n",
        seat=seat, run=private_run,
    )
    assert record["reason"] == _NATIVE_EXIT
    assert "native_stderr_log" not in record
    assert not (private_run.path / "leg-logs").exists()


@pytest.mark.parametrize("placement", ["foreign_url", "before_window"])
def test_private_log_omits_userinfo_independently_of_seat_credentials(
    monkeypatch, tmp_path, private_run, placement,
):
    userinfo = ":".join(("fixture-user", "fixture-password"))
    url = "http://" + userinfo + "@example.invalid/"
    stderr = f"connection failed via {url}\n"
    if placement == "before_window":
        stderr = stderr.replace("@", "%40", 1) + "ordinary diagnostic\n" * 4600
        assert "%40" not in stderr[-pi._LEG_LOG_MAX_BYTES:]
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=stderr, run=private_run,
    )
    assert record["reason"] == _NATIVE_EXIT
    assert "native_stderr_log" not in record
    assert not (private_run.path / "leg-logs").exists()


@pytest.mark.parametrize("control", ["\x00", "\r", "\b", "\t", "\v", "\x1f", "\x7f", "\x9b"])
def test_private_log_omits_proxy_credential_split_by_control(monkeypatch, tmp_path, private_run, control):
    left, right = _PROXY[:9], _PROXY[9:]
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=f"diagnostic {left}{control}{right}\n",
        run=private_run,
    )
    assert record["reason"] == _NATIVE_EXIT
    assert "native_stderr_log" not in record
    assert not (private_run.path / "leg-logs").exists()


@pytest.mark.parametrize("separator", ["\t", "\x1b[1C", "\x1b[0m"])
def test_private_log_omits_a_credential_header_separated_by_a_control(
    monkeypatch, tmp_path, private_run, separator,
):
    value = "-".join(("foreign", "fixture", "credential"))
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=f"Bearer{separator}{value}\n",
        run=private_run,
    )
    assert record["reason"] == _NATIVE_EXIT
    assert "native_stderr_log" not in record


def test_private_log_keeps_coloured_ordinary_stderr(monkeypatch, tmp_path, private_run):
    _, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="",
        stderr="\x1b[31merror:\x1b[0m ordinary diagnostic\n", run=private_run,
    )
    log = (private_run.path / record["native_stderr_log"]).read_text()
    assert "ordinary diagnostic" in log and "\x1b" not in log


def test_native_exit_survives_a_stderr_screening_error(monkeypatch, tmp_path, private_run):
    def screening_error(*_args):
        raise RuntimeError("fixture screening fault")

    monkeypatch.setattr(pi, "_gemini_native_exit_log", screening_error)
    spawned, record = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=_STDERR_SENTINEL, run=private_run,
    )
    assert spawned[0] == "DEGRADED" and spawned[2].template == _NATIVE_EXIT
    assert record["reason"] == _NATIVE_EXIT
    assert "native_stderr_log" not in record


@pytest.mark.parametrize("monitored", [False, True])
@pytest.mark.parametrize("case", ["violation", "expiry", "late_exit", "signal", "secret"])
def test_native_exit_keeps_its_diagnosis_with_cancellation(monkeypatch, tmp_path, case, monitored):
    cancel = threading.Event()
    review_monitor = SimpleNamespace(cancel=cancel, record={}) if monitored else None
    seat = _jailed_seat(tmp_path)
    stdout = ""
    stderr = _STDERR_SENTINEL
    expected = _NATIVE_EXIT
    expected_outcome = "session_reset"
    if case == "violation":
        stdout = json.dumps({"event": "unexpected", "conversation_id": "c1"}) + "\n"
        stderr = "Error: timeout waiting for response"
        expected_outcome = "parse_error"
    elif case == "expiry":
        seat.expires_at = 0
        expected = "gemini_seat_token_expired"
    elif case == "secret":
        stderr = _BEARER
        expected = "gemini_seat_token_in_output"
    token = pi._BOARD_CANCEL.set(cancel)
    try:
        status, text, sink, evidence = _run_jailed(
            monkeypatch, tmp_path, returncode=-signal.SIGTERM if case == "signal" else 1,
            stdout=stdout, stderr=stderr, seat=seat, late_cancel=cancel,
            review_monitor=review_monitor,
        )
    finally:
        pi._BOARD_CANCEL.reset(token)
    assert (status, text) == ("DEGRADED", "")
    assert [failure.template for failure in sink] == [expected]
    if case != "secret":
        assert evidence["provider_stream_outcome"] == expected_outcome
        expected_error = {"violation": "timeout", "expiry": "auth_expired"}.get(case, "unknown")
        assert evidence["provider_error_class"] == expected_error


def test_monitored_stop_returns_the_detail_without_a_sink(monkeypatch, tmp_path):
    cancel = threading.Event()
    monitor = SimpleNamespace(cancel=cancel, record={"terminal_reason": "user_cancel"})
    status, text, sink, _ = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr="review_operation_cancelled",
        review_monitor=monitor, late_cancel=cancel, use_sink=False,
    )
    assert (status, text, sink) == ("UNAVAILABLE", "review_operation_cancelled", [])


@pytest.mark.parametrize("refusal", [
    _NATIVE_EXIT, "gemini_seat_token_in_output", "gemini_seat_token_expired", None,
])
def test_policy_board_keeps_gemini_failure_on_late_cancel(monkeypatch, tmp_path, refusal):
    board = replace(DEFAULT_BOARD, seats=tuple(
        seat for seat in DEFAULT_BOARD.seats if seat.harness == "gemini"
    ))
    cancel = threading.Event()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", lambda *a, **k: None)

    @pi._retained_leg_exec
    def provider_exit(leg):
        assert leg == "gemini"
        pi._note_exec_result(1 if refusal else 0, ["agy"], {}, actual=True)
        if refusal is None:
            return "OK", "Fixture review.\nAGREE"
        pi._note_exec_refusal_code(refusal)
        return "DEGRADED", "", pi._LegFailure(template=refusal)

    def spawn(leg, _artifact, *, review_monitor, **_kwargs):
        assert review_monitor.cancel is cancel and not cancel.is_set()
        result = provider_exit(leg)
        cancel.set()
        return result

    monkeypatch.setattr(pi, "_default_spawn_via_provider", spawn)
    result = invoke_sanctioned_board_control(
        board, "fixture artifact", repo_dir=tmp_path, stream_dir=tmp_path / "monitor",
        matrix=default_matrix(env={}, probe=lambda *_args: True), base_env={},
        cancel_event=cancel, monitoring_policy="heartbeat_only",
    )
    leg, = result.legs
    assert cancel.is_set()
    assert leg.review_monitoring["terminal_reason"] == "user_cancel"
    assert (leg.status, leg.detail, leg.text) == (
        ("DEGRADED", refusal, "") if refusal else ("UNAVAILABLE", "review_operation_cancelled", "")
    )


def test_managed_log_run_keeps_existing_logs_with_a_dotfiles_checkout(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(leg_log_runs, "runs_parent", lambda: tmp_path / "board-runs")
    run = leg_log_runs.LegLogRun.start()
    assert run is not None
    ref = pi._write_private_leg_log(run.path, "codex", "fixture diagnostic")
    assert ref is not None
    assert run.finish([f"unknown failure; CLI output: {ref}"]) == run.path
