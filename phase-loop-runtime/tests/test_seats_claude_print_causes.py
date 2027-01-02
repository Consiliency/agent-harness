"""A failed jailed ``print`` review names its cause (agent-harness#1820).

Every test enters through ``_default_spawn`` and the real ``claude_seat_print.run_jailed`` and
leg runner. A small script stands in for the CLI, started without a jail, and a broker with a
hand-driven clock for the real one. The frames follow the vendor's public documentation; none
is a recorded ``print`` stream.
"""

from __future__ import annotations

import contextvars
import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import claude_seat_print as cp
from phase_loop_runtime import claude_seat_transport as ct
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_credentials, seat_jail

from .test_jailed_claude_broker_disposition import (
    _load_retained_leg_record,
    _patch_jailed_claude_spawn_env,
    _patch_jailed_seat_io,
)

SESSION = "11111111-2222-4333-8444-555555555555"
REVIEW = "The change is sound.\n\nAGREE"
RESETS_AT = 1790877600  # 2026-10-01T18:00:00Z
LIMITED = "claude_seat_usage_limited: usage_limit (resets 18:00, Oct 1 2026)"
LOGIN, OVERRIDE = seat_credentials.SOURCE_LOGIN, seat_credentials.SOURCE_OVERRIDE
LEAK = "sk-ant-oat01-" + "TESTSECRETTOKENVALUE1234567890"  # the made-up token of _FakeSeat
THROTTLE = ("API Error: Server is temporarily limiting requests (not your usage limit) · "
            "Rate limited")
TALK = ("Usage limit reached. You've hit your usage limit. Not logged in, please run /login. "
        "401 unauthorized, rate limit exceeded")


def frame(kind, **fields):
    return {"type": kind, "session_id": SESSION, **fields}


INIT = frame("system", subtype="init", apiKeySource="none", model="claude-opus-5-5")
GOOD = frame("result", subtype="success", is_error=False, result=REVIEW)
REJECTED_WINDOW = frame("rate_limit_event", rate_limit_info={
    "status": "rejected", "resetsAt": RESETS_AT})


def failed(text="", **fields):
    return frame("result", subtype="success", is_error=True, result=text, **fields)


def retry(error):
    return frame("system", subtype="api_retry", attempt=1, max_retries=10, retry_delay_ms=1,
                 error=error)


def said(text, model="claude-opus-5-5", **fields):
    return frame("assistant", message={"role": "assistant", "model": model,
                                       "content": [{"type": "text", "text": text}]}, **fields)


class _Broker:
    """The broker's side of one leg. ``ends`` is how it ends its wait: ``None`` when the leg
    does, else its disposition, once the CLI has written everything it will write."""

    ends: str | None = None
    written: threading.Event
    wired: list

    def __init__(self, *args, **kwargs):
        self.evidence: dict[str, object] = {}
        self._cancel_event = threading.Event()
        self._shutdown_disposition: str | None = None

    def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
        type(self).wired.append(cancel_event)
        out: list = []
        context = contextvars.copy_context()

        def serve():
            try:
                out.append(context.run(adapter.invoke))
            except BaseException as exc:
                out.append(exc)

        thread = threading.Thread(target=serve)
        thread.start()
        if self.ends is not None:
            assert self.written.wait(20)
            if self.ends == "operation_cancelled":
                assert cancel_event is not None, "the board's cancel never reaches this leg"
                cancel_event.set()
            self._shutdown_disposition = self.ends
            adapter.cancel()
        thread.join(30)
        assert not thread.is_alive()
        if isinstance(out[0], BaseException):
            raise ValueError("credentialless broker client failed") from out[0]
        if self.ends is not None:
            self.evidence["broker_failure_disposition"] = self.ends
            raise ValueError("credentialless broker client failed")
        status, text = out[0]
        return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence

    def close(self):
        pass


def review(monkeypatch, tmp_path, *frames, rc=1, stderr="", hang=False, ends=None, tail="",
           source=LOGIN, expires_in=3600.0, stall_s=30.0, deadline_s=60, transport="print"):
    """One brokered review whose CLI writes ``frames`` and then exits ``rc``, or hangs."""
    written = threading.Event()
    broker = type("Broker", (_Broker,), {"ends": ends, "written": written, "wired": []})
    seat = _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=broker)
    _patch_jailed_seat_io(monkeypatch)
    seat.source, seat.expires_at = source, time.time() + expires_in
    monkeypatch.setattr(ct, "resolve_jailed_claude_transport", lambda env=None: (transport, None))
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: ["claude"])
    monkeypatch.setattr(cp, "uuid", SimpleNamespace(uuid4=lambda: SESSION))
    monkeypatch.setattr(pi, "_broker_claude_stall_threshold", lambda *a, **k: stall_s)
    script = tmp_path / "cli.py"
    script.write_text(
        "import sys, time\nsys.stdin.read()\n"
        f"sys.stderr.write({stderr!r}); sys.stderr.flush()\n"
        f"sys.stdout.write({''.join(json.dumps(f) + chr(10) for f in frames) + tail!r})\n"
        "sys.stdout.flush()\n"
        + ("time.sleep(60)\n" if hang else "") + f"sys.exit({rc})\n")
    expected = len("".join(json.dumps(f) + "\n" for f in frames) + tail)
    real_feed = cp.StreamAdmission.feed

    def feed(self, chunk):
        stop = real_feed(self, chunk)
        if stop or self.bytes >= expected:
            written.set()
        return stop

    monkeypatch.setattr(cp.StreamAdmission, "feed", feed)
    monkeypatch.setattr(pi, "launch_provider", lambda command, **k: subprocess.Popen(
        [sys.executable, "-I", str(script)], stdin=k["stdin"], stdout=k["stdout"],
        stderr=k["stderr"], start_new_session=True, env={"PATH": os.environ["PATH"]}))
    board_cancel = threading.Event()
    token = pi._BOARD_CANCEL.set(board_cancel)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            timeout_s=deadline_s, review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path)
    finally:
        pi._BOARD_CANCEL.reset(token)
    assert broker.wired == [board_cancel]
    detail = spawned[2] if len(spawned) > 2 else None  # an accepted leg has none
    detail = getattr(detail, "template", detail)
    return SimpleNamespace(
        status=spawned[0], text=spawned[1], detail=detail, notices=tuple(spawned.seat_notices),
        evidence=spawned.harden_isolation_evidence, spawned=spawned)


def ended(leg):
    return leg.status, leg.text, leg.detail


def failed_as(code, *notices):
    def check(leg):
        assert ended(leg) == ("DEGRADED", "", code)
        assert set(leg.notices) == set(notices)
        assert pi._detail_is_valid(leg.detail)
        # The admission's own record does not change with the reason.
        assert leg.evidence["claude_admission"]["outcome"] != "admitted"
    return check


UNPROVEN = failed_as(cp.RESULT_UNPROVEN, cp.RESULT_UNPROVEN)


# -- a used-up limit ---------------------------------------------------------------------

@pytest.mark.parametrize("source, notice", [
    (LOGIN, "claude_seat_login_rate_limited"), (OVERRIDE, "claude_seat_token_rate_limited")])
def test_a_used_up_plan_names_the_limit_and_its_reset(monkeypatch, tmp_path, source, notice):
    """Also in the middle of a review: the status is the CLI's own field."""
    failed_as(LIMITED, notice)(review(
        monkeypatch, tmp_path, INIT, said("reading"), REJECTED_WINDOW,
        said("You've hit your weekly limit", model="<synthetic>", error="rate_limit"),
        failed("You've hit your weekly limit · resets 6pm (UTC)", api_error_status=429),
        source=source))


@pytest.mark.parametrize("window, code", [
    (None, "claude_seat_rate_limited"),
    ({"status": "allowed_warning", "resetsAt": RESETS_AT}, "claude_seat_rate_limited"),
    ({"status": "rejected"}, "claude_seat_usage_limited"),
    ({"status": "rejected", "resetsAt": "soon, says /home/someone"}, "claude_seat_usage_limited"),
    ("not an object", "claude_seat_rate_limited"),
])
def test_a_limit_without_a_usable_reset_time_has_none(monkeypatch, tmp_path, window, code):
    events = [] if window is None else [frame("rate_limit_event", rate_limit_info=window)]
    failed_as(code, "claude_seat_login_rate_limited")(review(
        monkeypatch, tmp_path, INIT, *events, failed("x", api_error_status=429), rc=0))


@pytest.mark.parametrize("last", [(), (failed("x"),), (failed("x", api_error_status=None),)],
                         ids=["no-result", "result-without-a-status", "null-status"])
def test_retries_that_never_succeed_name_the_limit(monkeypatch, tmp_path, last):
    failed_as("claude_seat_rate_limited", "claude_seat_login_rate_limited")(review(
        monkeypatch, tmp_path, INIT, retry("rate_limit"), retry("rate_limit"), *last))


def test_a_limit_on_stderr_before_any_turn_is_named(monkeypatch, tmp_path):
    failed_as("usage_limit", "claude_seat_login_rate_limited")(review(
        monkeypatch, tmp_path, INIT, stderr="Usage limit reached\n"))


LIMIT_PHRASES = [("usage limit reached", "usage_limit"), ("Usage limit exceeded", "usage_limit"),
                 ("Rate limit exceeded", "claude_seat_rate_limited")]


@pytest.mark.parametrize("text, code", LIMIT_PHRASES)
@pytest.mark.parametrize("source, notice", [
    (LOGIN, "claude_seat_login_rate_limited"), (OVERRIDE, "claude_seat_token_rate_limited")])
def test_a_limit_without_a_status_is_no_rejected_login(monkeypatch, tmp_path, text, code, source,
                                                       notice):
    failed_as(code, notice)(review(monkeypatch, tmp_path, INIT, failed(text), source=source))


@pytest.mark.parametrize("window, code, notices", [
    (None, "claude_seat_provider_api_error", ()),
    (REJECTED_WINDOW, LIMITED, ("claude_seat_login_rate_limited",))], ids=["plain", "used-up"])
@pytest.mark.parametrize("before, fields", [
    ((), {"api_error_status": 429}), ((retry("rate_limit"),), {})], ids=["status", "retry"])
def test_a_throttle_of_the_server_is_not_the_users_limit(monkeypatch, tmp_path, window, code,
                                                         notices, before, fields):
    """Unless the plan's own window is used up, which is a field and not a text."""
    events = [] if window is None else [window]
    failed_as(code, *notices)(review(
        monkeypatch, tmp_path, INIT, *events, *before, failed(THROTTLE, **fields)))


@pytest.mark.parametrize("text", [THROTTLE + ": rate limit exceeded",
                                  "Rate limit exceeded (not your usage limit)"])
def test_a_throttle_without_a_status_is_not_the_users_limit_either(monkeypatch, tmp_path, text):
    failed_as("claude_seat_provider_api_error")(review(monkeypatch, tmp_path, INIT, failed(text)))


# -- a rejected or expired credential ----------------------------------------------------

@pytest.mark.parametrize("source, code", [
    (LOGIN, "claude_seat_login_rejected"), (OVERRIDE, "claude_seat_token_rejected")])
@pytest.mark.parametrize("frames", [
    (INIT, failed("Failed to authenticate.", api_error_status=401)),
    (INIT, said("reading"), failed("Failed to authenticate.", api_error_status=401)),
    (INIT, failed("Not logged in · Please run /login")),
    (INIT, said("Not logged in · Please run /login", model="<synthetic>"),
     failed("Not logged in · Please run /login")),
], ids=["at-once", "after-a-turn", "text-only", "the-clis-own-message"])
@pytest.mark.parametrize("rc", [0, 1])
def test_a_rejected_credential_is_named(monkeypatch, tmp_path, frames, source, code, rc):
    failed_as(code, code)(review(monkeypatch, tmp_path, *frames, source=source, rc=rc))


@pytest.mark.parametrize("frames", [
    (INIT, said("reading"), failed("x", api_error_status=401)),
    (INIT, retry("authentication_failed")),
], ids=["error-result", "retry"])
def test_a_login_past_its_expiry_is_named_as_expired(monkeypatch, tmp_path, frames):
    code = "claude_seat_login_token_expired"
    failed_as(code, code)(review(monkeypatch, tmp_path, *frames, expires_in=-1.0))


@pytest.mark.parametrize("error, expires_in", [
    ("authentication_failed", 3600.0), ("billing_error", 3600.0), ("billing_error", -1.0),
    ("oauth_org_not_allowed", 3600.0)])
def test_an_auth_retry_keeps_its_own_code(monkeypatch, tmp_path, error, expires_in):
    failed_as(cp.AUTH_DRIFT)(review(
        monkeypatch, tmp_path, INIT, retry(error), GOOD, expires_in=expires_in))


# -- a hang, the deadline and a cancel ---------------------------------------------------

def test_a_hang_is_named(monkeypatch, tmp_path):
    failed_as(cp.STALLED)(review(
        monkeypatch, tmp_path, INIT, said("reading"), hang=True, stall_s=1.0))


CUT = '{"type":"assistant","mess'


@pytest.mark.parametrize("tail", [CUT, '{"type":"assistant","message":"\u20ac'])
def test_a_hang_in_the_middle_of_a_line_is_a_hang(monkeypatch, tmp_path, tail):
    failed_as(cp.STALLED)(review(
        monkeypatch, tmp_path, INIT, said("reading"), hang=True, stall_s=1.0, tail=tail))


@pytest.mark.parametrize("tail", [
    '{"a":1}} garbage {', '{"a":1 "b":2}', '{"a":tru}', '{"a":"x"e', '{"a":"\\q"}', '{"a":1}\n{"b" 1',
    "[1}"])
def test_a_fault_before_the_end_of_the_last_line_is_no_cut(monkeypatch, tmp_path, tail):
    failed_as(cp.STREAM_UNSAFE, cp.STREAM_UNSAFE)(review(
        monkeypatch, tmp_path, INIT, hang=True, stall_s=1.0, tail=tail))


def test_every_beginning_of_a_line_is_a_cut_and_a_fault_in_it_is_none():
    line = ('{"a": [true, false, null, -1.5e-3, 0, 12E+4], "\u20ac": "x\\n\\u00e9\\"\\\\ \u20ac", '
            '"c": {"d": {}, "e": []}, "f": ""}').encode()
    json.loads(line)
    for end in range(1, len(line)):
        assert cp._only_cut(line[:end]), line[:end]
        assert not cp._only_cut(line[:end] + b"\xff" + line[end:]), end
    for raw in (b'{"a":"\x01', b'{"a":1}\xe2', b'{"a":1,}', b'{"a":"\\u12x4"', b'{"a":nulx', b"{a",
                b'{"a":"\\a', b'{"a":"\\d1'):
        assert not cp._only_cut(raw), raw
    assert cp._only_cut(b"no frame \xe2\x82") and not cp._only_cut(b"no frame \xff")


def test_a_cut_line_is_read_as_far_as_it_goes(monkeypatch, tmp_path):
    escaped = "".join(f"\\u{ord(c):04x}" for c in LEAK)
    for tail in ('{"type":"result","result":"' + escaped, '{"type":"assistant","x":"\\/' + escaped + ' \\'):
        failed_as(cp.TOKEN_IN_OUTPUT, cp.TOKEN_IN_OUTPUT)(review(
            monkeypatch, tmp_path, INIT, hang=True, stall_s=1.0, tail=tail))


def test_the_escapes_of_a_cut_line_are_resolved_once(monkeypatch, tmp_path):
    seen, real = [], cp._unescaped
    monkeypatch.setattr(cp, "_unescaped", lambda raw: seen.append(raw) or real(raw))
    failed_as("claude_print_stalled")(review(
        monkeypatch, tmp_path, INIT, hang=True, stall_s=1.0, tail=CUT))
    assert seen == [CUT.encode()]


def test_a_line_that_the_cli_itself_left_unfinished_stays_unsafe(monkeypatch, tmp_path):
    failed_as(cp.STREAM_UNSAFE, cp.STREAM_UNSAFE)(review(
        monkeypatch, tmp_path, INIT, said("reading"), tail=CUT))


@pytest.mark.parametrize("code, last", [
    (cp.TOKEN_IN_OUTPUT, '{"type":"assistant","mess' + LEAK),
    (cp.TOKEN_IN_OUTPUT, json.dumps(failed("".join(f"\\u{ord(c):04x}" for c in LEAK))).replace(
        "\\\\u", "\\u")),
    (cp.API_KEY_SOURCE, json.dumps({**INIT, "apiKeySource": "user"})),
    (cp.STREAM_UNSAFE, json.dumps({**GOOD, "result": "\ud800"})),
    (cp.STREAM_UNSAFE, '{"a":' + "[" * 70),
    (cp.STREAM_UNSAFE, "note " + json.dumps(GOOD)),
], ids=["token", "escaped-token", "key-source", "bad-text", "nesting", "embedded"])
def test_a_security_ending_in_the_last_line_wins_over_a_hang(monkeypatch, tmp_path, code, last):
    """The line has no line end, but all that is wrong with it is there."""
    frames = () if code == cp.API_KEY_SOURCE else (INIT,)
    failed_as(code, code)(review(
        monkeypatch, tmp_path, *frames, hang=True, stall_s=1.0, tail=last))


def test_a_rejected_login_that_then_hangs_is_named(monkeypatch, tmp_path):
    code = "claude_seat_login_rejected"
    failed_as(code, code)(review(
        monkeypatch, tmp_path, INIT, failed("x", api_error_status=401), hang=True, stall_s=1.0))


def test_a_hang_while_it_waits_for_a_limit_names_the_limit(monkeypatch, tmp_path):
    failed_as("claude_seat_rate_limited", "claude_seat_login_rate_limited")(review(
        monkeypatch, tmp_path, INIT, retry("rate_limit"), hang=True, stall_s=1.0))


@pytest.mark.parametrize("more", ["", "x" * 5000], ids=["short", "past-the-kept-text"])
def test_the_cli_cannot_claim_a_hang(monkeypatch, tmp_path, more):
    mark = "\n[leg-liveness] stalled: no output/CPU for 30s" + more
    UNPROVEN(review(monkeypatch, tmp_path, INIT, stderr=mark))
    failed_as(cp.STREAM_UNSAFE, cp.STREAM_UNSAFE)(review(
        monkeypatch, tmp_path, INIT, stderr=mark, tail=CUT))


def test_a_mark_in_two_pieces_is_still_the_clis():
    cause = cp._Cause(SESSION)
    for piece in ("\n[leg-live", "ness] stalled: no output"):
        cause.stderr(piece.encode())
    run = SimpleNamespace(stderr="\n[leg-liveness] stalled: no output")
    assert not cause.stalled(run) and cp._Cause(SESSION).stalled(run)


@pytest.mark.parametrize("tail", ["", '{"type":"assistant","mess'])
@pytest.mark.parametrize("ends, deadline_s, detail", [
    ("deadline_exceeded", 60, "claude leg deadline exceeded"), (None, 2, "timeout")],
    ids=["brokers-clock", "runners-clock"])
def test_the_deadline_is_a_timeout(monkeypatch, tmp_path, ends, deadline_s, detail, tail):
    """Whichever of the two clocks is first, and also when it cuts a line in two."""
    leg = review(monkeypatch, tmp_path, INIT, said("reading"), hang=True, ends=ends,
                 deadline_s=deadline_s, tail=tail)
    assert ended(leg) == ("TIMEOUT", "", detail)


@pytest.mark.parametrize("tail", ["", CUT])
def test_a_board_cancel_ends_the_seat(monkeypatch, tmp_path, tail):
    leg = review(monkeypatch, tmp_path, INIT, said("reading"), hang=True, tail=tail,
                 ends="operation_cancelled")
    assert ended(leg) == ("UNAVAILABLE", "", "review_operation_cancelled")


# -- a security ending wins --------------------------------------------------------------

@pytest.mark.parametrize("ends", [None, "deadline_exceeded", "operation_cancelled"])
@pytest.mark.parametrize("code, frames", [
    (cp.TOKEN_IN_OUTPUT, (INIT, retry("rate_limit"), REJECTED_WINDOW, said(LEAK))),
    (cp.API_KEY_SOURCE, ({**INIT, "apiKeySource": "user"},
                         failed("x", api_error_status=429))),
    (cp.STREAM_UNSAFE, (INIT, retry("rate_limit"), {**GOOD, "result": "\ud800"})),
], ids=["token", "key-source", "unsafe"])
def test_a_security_ending_wins(monkeypatch, tmp_path, ends, code, frames):
    leg = review(monkeypatch, tmp_path, *frames, ends=ends, hang=ends is not None,
                 expires_in=-1.0)
    failed_as(code, code)(leg)


def test_a_token_beside_a_limit_in_one_result_wins(monkeypatch, tmp_path):
    failed_as(cp.TOKEN_IN_OUTPUT, cp.TOKEN_IN_OUTPUT)(review(
        monkeypatch, tmp_path, INIT,
        failed(LEAK, api_error_status=429)))


# -- what is not a cause, and what still admits ------------------------------------------

@pytest.mark.parametrize("frames, stderr", [
    ((INIT, said(TALK)), ""),
    ((INIT, said(TALK), failed(TALK)), ""),
    ((INIT, said("reading")), TALK),
    ((INIT, failed(TALK, stop_reason="refusal")), ""),
    ((INIT, said("x", error="rate_limit")), ""),
    ((INIT, REJECTED_WINDOW), ""),
    ((INIT, retry("rate_limit"), said("it went on")), ""),
    ((INIT, retry("rate_limit"), GOOD), ""),
    ((INIT, retry("rate_limit"), failed("x", api_error_status=500)), ""),
    ((INIT, retry("overloaded")), ""),
    *(((INIT, failed(text, api_error_status=status)), "")
      for text in ("usage limit reached", "Rate limit exceeded", "Not logged in")
      for status in (500, 529)),
    ((INIT, said("reading"), failed("Rate limit exceeded")), ""),
    ((INIT, failed("x", api_error_status=[429])), ""),
    ((INIT, {**failed(TALK, api_error_status=429), "session_id": "another"}), ""),
    (({**INIT, "session_id": "another"}, failed(TALK, api_error_status=429)), ""),
    ((failed(TALK, api_error_status=429),), ""),
    ((INIT, failed("x", api_error_status=429), GOOD), ""),
], ids=["talk", "talk-as-an-error", "talk-on-stderr", "refusal", "assistant-field", "event-alone",
        "retry-then-turn", "retry-then-result-and-exit-1", "another-status", "overloaded",
        *(f"{text}-of-the-server-{status}" for text in ("usage", "rate", "login")
          for status in (500, 529)), "limit-after-a-turn", "not-a-status", "other-session", "other-session-init", "no-init", "limit-then-result"])
def test_what_proves_no_cause_stays_unproven(monkeypatch, tmp_path, frames, stderr):
    UNPROVEN(review(monkeypatch, tmp_path, *frames, stderr=stderr))


def test_a_result_without_a_verdict_that_talks_about_limits_is_unproven(monkeypatch, tmp_path):
    UNPROVEN(review(monkeypatch, tmp_path, INIT, {**GOOD, "result": TALK}, rc=0))


@pytest.mark.parametrize("before", [(), (retry("rate_limit"), REJECTED_WINDOW), (said(TALK),)],
                         ids=["plain", "limit-then-good", "talk"])
def test_a_good_result_still_admits(monkeypatch, tmp_path, before):
    text = f"{TALK}\n\nAGREE"
    leg = review(monkeypatch, tmp_path, INIT, *before, {**GOOD, "result": text}, rc=0,
                 expires_in=-1.0)
    assert ended(leg) == ("OK", text, None) and leg.notices == ()
    assert leg.evidence["claude_admission"] == {"outcome": "admitted", "code": "none"}


def test_no_provider_text_reaches_the_result(monkeypatch, tmp_path):
    marker = "zq-provider-text"
    leg = review(monkeypatch, tmp_path, INIT, frame("rate_limit_event", rate_limit_info={
        "status": "rejected", "resetsAt": marker}), failed(marker, api_error_status=429),
        stderr=marker)
    assert marker not in repr((leg.detail, leg.notices, leg.evidence, leg.spawned))


# -- the record --------------------------------------------------------------------------

def test_the_version_is_in_the_evidence_the_record_and_the_board_field(monkeypatch, tmp_path):
    leg = review(monkeypatch, tmp_path, INIT, GOOD, rc=0)
    assert leg.evidence["claude_code_version"] == "2.1.337"
    record = _load_retained_leg_record(tmp_path / "state", leg.spawned.leg_exec_metadata)
    assert record["claude_code_version"] == "2.1.337"
    result = pi.PanelLegResult("claude", "OK", leg.text)
    object.__setattr__(result, "_harden_isolation_evidence", leg.evidence)
    assert result.claude_code_version == "2.1.337"


def test_the_advice_for_an_unknown_ending_names_usage_and_login_first():
    fix = ct.CODES[cp.RESULT_UNPROVEN][3]
    assert fix.index("usage") < fix.index("login") < fix.index("re-run")
    assert cp.RESULT_UNPROVEN not in seat_jail.NOTICES
