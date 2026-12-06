"""Regression tests for the Gemini half of Consiliency/agent-harness#2473.

A jailed agy run that ends before it writes one stream event used to be retained as
``provider_stream_outcome=session_reset`` (the stream parser's name for "not exactly one
conversation"), with its stderr discarded. These tests pin: the empty stream has its own
outcome, a real conversation change keeps ``session_reset``, the native exit keeps a
bounded, redacted stderr tail in the private per-leg log only, and a bounded board's
cancellation is typed as the operation's cancellation instead of a native exit.
"""
from __future__ import annotations

import json
import os
import signal
import stat
import threading
from types import SimpleNamespace

from phase_loop_runtime import panel_invoker as pi

_NATIVE_EXIT = "Gemini broker native exit without an accepted review"
_STDERR_SENTINEL = "agy: PRIVATE_SENTINEL_2473 could not start the conversation"


def _jailed_seat(tmp_path):
    jail = SimpleNamespace(
        env={"HOME": str(tmp_path), "HTTPS_PROXY": "http://u:proxy-secret-2473@127.0.0.1:3128"},
        profile_digest="d" * 64,
        profile_id="gemini-jailed-v1",
        filter_digest="f" * 64,
        redacted_owner=lambda: ("bwrap",),
    )
    return SimpleNamespace(
        token=b"ya29.secret-token-2473",
        private_proxy_token=b"proxy-secret-2473",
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


def _run_jailed(monkeypatch, tmp_path, *, returncode, stdout, stderr, review_monitor=None):
    seat = _jailed_seat(tmp_path)
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", lambda *a, **k: None)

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
    status, text = pi._exec_jailed_gemini_leg(
        seat, deadline_s=60, model="gemini-4-argon", prompt="review this bundle",
        broker_evidence=evidence, failure_detail_sink=sink, review_monitor=review_monitor,
    )
    return status, text, sink, evidence


def test_no_stream_events_is_a_registered_run_outcome():
    assert "no_stream_events" in pi._AGY_STREAM_OUTCOMES
    assert pi._validated_agy_run_fields(
        {"provider_stream_outcome": "no_stream_events"},
    ) == {"provider_stream_outcome": "no_stream_events"}
    assert pi._validated_agy_run_fields({"provider_stream_outcome": "not_an_outcome"}) == {}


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
    assert evidence["provider_stream_outcome"] == "no_stream_events"
    # The stderr text is in the failure's private raw only: never the detail or evidence.
    assert "PRIVATE_SENTINEL_2473" in sink[-1].raw
    assert sink[-1].raw.startswith(
        f"gemini native exit: exit_code=1 stdout_bytes=0 stderr_bytes={len(stderr.encode())} "
        "stderr_tail_truncated=false\n"
    )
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


def test_native_exit_stderr_tail_is_bounded(monkeypatch, tmp_path):
    stderr = "HEAD_MARKER_2473 " + ("x" * 20000) + " TAIL_MARKER_2473\n"
    _status, _text, sink, _evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=stderr,
    )
    header, _, tail = sink[-1].raw.partition("\n")
    assert "stderr_tail_truncated=true" in header
    assert len(tail.encode()) <= pi._GEMINI_NATIVE_STDERR_TAIL_BYTES
    assert "TAIL_MARKER_2473" in tail
    assert "HEAD_MARKER_2473" not in tail


def test_native_exit_without_stderr_keeps_no_private_text(monkeypatch, tmp_path):
    _status, _text, sink, evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=-signal.SIGKILL, stdout="", stderr="",
    )
    assert sink[-1].template == _NATIVE_EXIT
    assert sink[-1].raw == ""
    assert evidence["native_signal"] == signal.SIGKILL
    assert evidence["provider_stream_outcome"] == "no_stream_events"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    assert pi._resolve_leg_detail(sink[-1], run_dir, "gemini:fixture") is sink[-1]
    assert not (run_dir / "leg-logs").exists()


def test_a_seat_secret_in_stderr_is_refused_before_any_tail_is_kept(monkeypatch, tmp_path):
    for secret in ("ya29.secret-token-2473", "proxy-secret-2473"):
        status, text, sink, evidence = _run_jailed(
            monkeypatch, tmp_path, returncode=1, stdout="", stderr=f"agy: failed with {secret}\n",
        )
        assert (status, text) == ("DEGRADED", "")
        assert sink[-1].template == "gemini_seat_token_in_output"
        assert sink[-1].raw == ""
        assert secret not in json.dumps(evidence, default=str)


def test_private_leg_log_holds_the_tail_and_the_detail_is_unchanged(monkeypatch, tmp_path):
    _status, _text, sink, _evidence = _run_jailed(
        monkeypatch, tmp_path, returncode=1, stdout="", stderr=_STDERR_SENTINEL + "\n",
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    resolved = pi._resolve_leg_detail(sink[-1], run_dir, "gemini:gemini-4-argon:medium:lens")
    assert str(pi._finalize_leg_detail(resolved)) == _NATIVE_EXIT
    logs = list((run_dir / "leg-logs").iterdir())
    assert len(logs) == 1 and logs[0].name.startswith("gemini-")
    assert stat.S_IMODE(os.stat(logs[0]).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(run_dir / "leg-logs").st_mode) == 0o700
    body = logs[0].read_text()
    assert body.startswith("gemini native exit: exit_code=1 ")
    assert "PRIVATE_SENTINEL_2473" in body
    assert len(body.encode()) <= pi._LEG_LOG_MAX_BYTES


def test_other_gemini_details_never_retain_a_private_tail(tmp_path):
    for code in ("Gemini broker deadline exceeded", "Gemini broker native print timeout",
                 "gemini_seat_token_in_output", "review_operation_cancelled"):
        failure = pi._LegFailure(template=code, raw="must not be written")
        run_dir = tmp_path / code.replace(" ", "_")
        run_dir.mkdir()
        assert pi._resolve_leg_detail(failure, run_dir, "gemini:fixture") is failure
        assert not (run_dir / "leg-logs").exists()


def test_bounded_board_cancellation_is_not_a_native_exit(monkeypatch, tmp_path):
    cancel = threading.Event()
    cancel.set()
    token = pi._BOARD_CANCEL.set(cancel)
    try:
        status, text, sink, evidence = _run_jailed(
            monkeypatch, tmp_path, returncode=-signal.SIGTERM, stdout="",
            stderr=_STDERR_SENTINEL,
        )
    finally:
        pi._BOARD_CANCEL.reset(token)
    assert (status, text) == ("UNAVAILABLE", "")
    assert [failure.template for failure in sink] == ["review_operation_cancelled"]
    assert sink[-1].raw == ""
    assert "provider_error_class" not in evidence


def test_a_signal_exit_without_cancellation_stays_a_native_exit(monkeypatch, tmp_path):
    cancel = threading.Event()  # never set
    token = pi._BOARD_CANCEL.set(cancel)
    try:
        status, _text, sink, evidence = _run_jailed(
            monkeypatch, tmp_path, returncode=-signal.SIGTERM, stdout="",
            stderr=_STDERR_SENTINEL,
        )
    finally:
        pi._BOARD_CANCEL.reset(token)
    assert status == "DEGRADED"
    assert sink[-1].template == _NATIVE_EXIT
    assert evidence["native_signal"] == signal.SIGTERM


def test_cancellation_does_not_discard_an_accepted_review(monkeypatch, tmp_path):
    """A board cancellation only retypes a failed native exit: it never hides output that
    the containment checks would refuse, and never invents a failure for exit 0."""
    cancel = threading.Event()
    cancel.set()
    token = pi._BOARD_CANCEL.set(cancel)
    try:
        status, _text, sink, _evidence = _run_jailed(
            monkeypatch, tmp_path, returncode=-signal.SIGTERM, stdout="",
            stderr="agy: ya29.secret-token-2473\n",
        )
    finally:
        pi._BOARD_CANCEL.reset(token)
    assert status == "DEGRADED"
    assert sink[-1].template == "gemini_seat_token_in_output"
