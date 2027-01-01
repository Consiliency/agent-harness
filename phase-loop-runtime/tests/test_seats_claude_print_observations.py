"""SEATS CLAUDE lane B: the print transport's observations are bounded and metadata-only,
and never change admission."""

from __future__ import annotations

import json

import pytest

from phase_loop_runtime import claude_print_observations as obs
from phase_loop_runtime import claude_seat_print as cp

TOKEN = b"fake-seat-token-" + b"o" * 32
SESSION = "s-1"
SECRET_TEXT = "private review body that names /home/someone/project"


def _frames(*events) -> bytes:
    return b"".join(json.dumps(event).encode() + b"\n" for event in events)


def _init(**extra):
    return {"type": "system", "subtype": "init", "apiKeySource": "none",
            "session_id": SESSION, "model": "claude-opus-5-5", **extra}


def _assistant(content, **extra):
    return {"type": "assistant", "session_id": SESSION,
            "message": {"role": "assistant", "model": "claude-opus-5-5", "content": content},
            **extra}


def _user(content):
    return {"type": "user", "session_id": SESSION, "message": {"role": "user", "content": content}}


def _result(text="Fine.\n\nAGREE"):
    return {"type": "result", "subtype": "success", "is_error": False, "result": text,
            "session_id": SESSION}


def _admission(data: bytes, observations) -> tuple:
    stream = cp.StreamAdmission(token=TOKEN, session_id=SESSION, observations=observations)
    stream.feed(data)
    stream.finish()
    return (stream.violation, stream.admitted(0), stream.result_text, stream.results)


def _observations():
    return obs.ClaudePrintObservations(SESSION, "claude-opus-5-5", lambda _t: "unknown")


READ = [{"type": "tool_use", "id": "toolu_1", "name": "Read",
         "input": {"file_path": "/seat/tree/a.txt"}}]
READ_DONE = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": SECRET_TEXT}]


def test_a_completed_read_of_the_staged_tree_is_observed_as_a_digest_only():
    data = _frames(_init(), _assistant(READ), _user(READ_DONE),
                   _assistant([{"type": "text", "text": SECRET_TEXT}]), _result())
    observations = _observations()
    assert _admission(data, observations)[:2] == (None, True)
    snapshot = observations.snapshot()
    assert snapshot["model_status"] == "match"
    assert snapshot["tools"][0]["read_completed"] is True
    rendered = json.dumps(snapshot)
    for leaked in (SECRET_TEXT, "/seat/tree/a.txt", "toolu_1", "someone"):
        assert leaked not in rendered


@pytest.mark.parametrize("events", [
    # malformed and replayed observation frames
    (_init(), _assistant(READ), _assistant(READ), _result()),
    (_init(), _user(READ_DONE), _result()),
    (_init(), _assistant([{"type": "mystery"}]), _result()),
    (_init(), _assistant(READ, parent_tool_use_id="toolu_9"), _result()),
    (_init(), {"type": "assistant", "session_id": SESSION, "message": "not a dict"}, _result()),
    (_init(), _assistant(READ, uuid="u-1"), _user(READ_DONE) | {"uuid": "u-1"}, _result()),
])
def test_invalid_observations_never_change_admission(events):
    data = _frames(*events)
    with_obs = _admission(data, _observations())
    without = _admission(data, None)
    assert with_obs == without
    assert with_obs[:2] == (None, True)


def test_a_wrong_model_is_a_diagnostic_never_a_refusal():
    other = {"role": "assistant", "model": "claude-haiku-4-5", "content": [{"type": "text", "text": "x"}]}
    data = _frames(_init(model="claude-haiku-4-5"),
                   _assistant([]) | {"message": other}, _result())
    observations = _observations()
    assert _admission(data, observations)[:2] == (None, True)
    assert observations.snapshot()["model_status"] == "mismatch"


def test_observations_are_bounded():
    observations = _observations()
    frames = [_init()] + [_assistant([{"type": "text", "text": f"n{i}"}])
                          for i in range(obs.MAX_EVENTS + 20)] + [_result()]
    _admission(_frames(*frames), observations)
    snapshot = observations.snapshot()
    assert snapshot["truncated"] is True and snapshot["valid"] is False
    assert snapshot["event_count"] <= obs.MAX_EVENTS
    assert len(json.dumps(snapshot)) < 64 << 10


def test_an_observation_crash_is_contained():
    class Broken(obs.ClaudePrintObservations):
        def event(self, event):
            raise RuntimeError("observer bug")

    observations = Broken(SESSION, "claude-opus-5-5", lambda _t: "unknown")
    data = _frames(_init(), _result())
    assert _admission(data, observations)[:2] == (None, True)
    assert observations.snapshot()["valid"] is False


def test_the_fable_model_family_is_a_known_model():
    observations = obs.ClaudePrintObservations(SESSION, "claude-fable-5-1", lambda _t: "unknown")
    _admission(_frames(_init(model="claude-fable-5-1"),
                       _assistant([{"type": "text", "text": "x"}]) | {
                           "message": {"role": "assistant", "model": "claude-fable-5-1",
                                       "content": [{"type": "text", "text": "x"}]}},
                       _result()), observations)
    assert observations.snapshot()["model_status"] == "match"


# -- the forms of Claude Code 2.1.358 ------------------------------------------------------

DIRECT = {"type": "direct"}
IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}


def _tool(n=1, name="Read", **extra):
    return {"type": "tool_use", "id": f"toolu_{n}", "name": name,
            "input": {"file_path": "/seat/tree/a.txt"}, "caller": DIRECT, **extra}


def _done(content, n=1, **extra):
    return [{"type": "tool_result", "tool_use_id": f"toolu_{n}", "content": content, **extra}]


def _observed(*events):
    observations = _observations()
    assert _admission(_frames(_init(), *events, _result()), observations)[:2] == (None, True)
    return observations.snapshot()


def _reason(*events):
    snapshot = _observed(*events)
    assert snapshot["valid"] is (snapshot["first_invalid_reason"] is None)
    assert snapshot["first_invalid_reason"] in obs.INVALID_REASONS | {None}
    if not snapshot["valid"]:
        assert snapshot["model_status"] == "unproven"
        assert not any(tool["read_completed"] for tool in snapshot["tools"])
    return snapshot["first_invalid_reason"]


def test_a_direct_tool_call_proves_the_model_and_the_read():
    snapshot = _observed(_assistant([_tool()]), _user(_done("x")))
    assert snapshot["valid"] is True and snapshot["model_status"] == "match"
    assert snapshot["tools"][0]["read_completed"] is True


@pytest.mark.parametrize("caller", [
    None, "direct", {}, {"type": "other"}, {"type": "direct", "tool_id": "srvtoolu_1"},
    {"type": "code_execution_20260120", "tool_id": "srvtoolu_1"}])
def test_any_other_caller_proves_nothing(caller):
    assert _reason(_assistant([_tool(caller=caller)]), _user(_done("x"))) == "tool_caller"


@pytest.mark.parametrize("block, reason", [
    (_tool(extra=1), "block_shape"),
    ({"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {},
      "caller": DIRECT}, "block_shape"),
    ({"type": "text", "text": "x", "caller": DIRECT}, "block_shape"),
    ({"type": "redacted_thinking", "data": "x"}, "block_kind"),
    ("text", "block_shape"),
])
def test_an_unknown_field_or_block_stays_invalid(block, reason):
    assert _reason(_assistant([block])) == reason


@pytest.mark.parametrize("name, part", [
    ("Read", IMAGE), ("ToolSearch", {"type": "tool_reference", "tool_name": "WebFetch"}),
    ("Read", {"type": "text", "text": "x"})])
def test_the_known_parts_of_a_tool_result_are_read(name, part):
    snapshot = _observed(_assistant([_tool(name=name)]), _user(_done([part])))
    assert snapshot["valid"] is True
    assert snapshot["tools"][0]["read_completed"] is (name == "Read")


@pytest.mark.parametrize("part", [
    "text", {"type": "document"}, {**IMAGE, "title": "x"}, {"type": "image", "source": "x"},
    {"type": "image", "source": {**IMAGE["source"], "type": "url"}},
    {"type": "image", "source": {**IMAGE["source"], "media_type": "text/html"}},
    {"type": "image", "source": {**IMAGE["source"], "media_type": []}},
    {"type": "image", "source": {**IMAGE["source"], "data": 1}},
    {"type": "image", "source": {**IMAGE["source"], "more": 1}},
    {"type": "text", "text": "x", "more": 1}, {"type": "text", "text": 1},
    {"type": "tool_reference", "tool_name": 1},
    {"type": "tool_reference", "tool_name": "WebFetch", "more": 1}])
def test_any_other_part_of_a_tool_result_stays_invalid(part):
    assert _reason(_assistant([_tool(name="Other")]), _user(_done([part]))) == "result_part"


def test_a_tool_name_is_no_content_of_a_read():
    part = {"type": "tool_reference", "tool_name": "WebFetch"}
    assert _reason(_assistant([_tool()]), _user(_done([part]))) == "result_part"


def test_a_long_review_stays_within_the_limits():
    events = []
    for n in range(200):
        events += [_assistant([_tool(n)]), _user(_done(f"{n}" + "x" * 200_000 * (n == 7), n))]
    events += [_assistant([{"type": "text", "text": f"n{n}"}]) for n in range(243)]
    snapshot = _observed(*events)
    assert snapshot["valid"] is True and snapshot["truncated"] is False
    assert len(snapshot["tools"]) == 200 and snapshot["event_count"] == 645


@pytest.mark.parametrize("events, reason", [
    ([_assistant([{"type": "text", "text": f"n{n}"}]) for n in range(obs.MAX_EVENTS)],
     "event_limit"),
    ([_assistant([_tool(n)]) for n in range(obs.MAX_TOOLS + 1)], "tool_limit"),
    ([_assistant([_tool()]), _user(_done("x" * obs.MAX_FINGERPRINT_BYTES))], "content_limit"),
    # Within the limit as text, over it once encoded.
    ([_assistant([_tool()]), _user(_done("\u20ac" * (obs.MAX_FINGERPRINT_BYTES // 4)))],
     "content_limit"),
])
def test_each_limit_has_its_own_label(events, reason):
    snapshot = _observed(*events)
    assert (snapshot["truncated"], snapshot["first_invalid_reason"]) == (True, reason)
    assert len(json.dumps(snapshot)) < 64 << 10


def _retry(**extra):
    return {"type": "system", "subtype": "api_retry", "error": "overloaded",
            "session_id": SESSION, **extra}


def test_several_retries_of_one_category_are_no_replay():
    text = _assistant([{"type": "text", "text": "x"}])
    snapshot = _observed(_retry(uuid="u-1", attempt=1), _retry(uuid="u-2", attempt=2), text)
    assert snapshot["model_status"] == "match" and snapshot["error_count"] == 2
    assert _reason(_retry(uuid="u-1"), _retry(uuid="u-1"), text) == "uuid_replay"
    assert _reason(_retry(), _retry(), text) == "retry_replay"
