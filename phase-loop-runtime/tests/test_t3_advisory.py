"""Offline contract, lifecycle and cleanup checks for standalone advice."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from threading import Event
from types import SimpleNamespace

import pytest

from fixtures.t3_advisory_peer import Clock, ScriptedPeer
from phase_loop_runtime import credential_redaction, panel_invoker
from phase_loop_runtime.advisor_board import backing, t3_advisory as advisory
from phase_loop_runtime.advisor_board.advisory_contract import (
    ADVISORY_CONTRACT, ADVISORY_CONTRACT_DIGESTS, ADVISORY_CONTRACT_ID, ADVISORY_CONTRACT_SHA256,
)
from phase_loop_runtime.governed_review import run_mode_scope


DOCUMENT = "# Synthetic decision memo\n\nCompare a paper notebook with a whiteboard.\n"
TOKEN = "sk-proj-" + "A1b2C3d4" * 10


@pytest.fixture(autouse=True)
def local_slots(monkeypatch):
    # Unconfirmed stops deliberately retain their process-local slot.
    monkeypatch.setattr(advisory, "_PROJECT_SLOTS", {})


@pytest.fixture
def scenario():
    clock = Clock()
    return SimpleNamespace(
        peer=ScriptedPeer(), clock=clock,
        config=advisory.AdvisoryConfig(
            target="synthetic-host", project_id="review-project", instance_id="review-instance",
            model="synthetic-model", lane_project_id="lane-project", lane_instance_id="lane-instance",
            authentication="codex_subscription", supervised=True,
        ),
        request=advisory.AdvisoryRequest(
            DOCUMENT, contract_id=ADVISORY_CONTRACT_ID, contract_sha256=ADVISORY_CONTRACT_SHA256, opt_in=True,
        ),
        control=advisory.AdvisoryControl(deadline=clock() + 60),
    )


def run(scenario, *, mode="autonomous", **overrides):
    context = run_mode_scope(mode) if mode else nullcontext()
    with context:
        return advisory.run_advisory(**{
            "request": scenario.request, "config": scenario.config, "transport": scenario.peer,
            "control": scenario.control, "clock": scenario.clock, **overrides,
        })


def withheld(result, disposition, code=None):
    assert (result.disposition, result.code, result.payload) == (disposition, code, None)


def test_canonical_prompt_and_bound_outcome(scenario, monkeypatch):
    calls = []
    renderer = panel_invoker._render_broker_inline_prompt
    preflight = panel_invoker.preflight_broker_review_input

    def spy(artifact, instructions, *, mode, staged_tree):
        calls.append((artifact, instructions, mode, staged_tree))
        return renderer(artifact, instructions, mode=mode, staged_tree=staged_tree)

    preflights = []

    def preflight_spy(artifact, instructions, *, inline_artifact):
        preflights.append((artifact, instructions, inline_artifact))
        return preflight(artifact, instructions, inline_artifact=inline_artifact)

    monkeypatch.setattr(panel_invoker, "_render_broker_inline_prompt", spy)
    monkeypatch.setattr(panel_invoker, "preflight_broker_review_input", preflight_spy)
    result = run(scenario)
    assert calls == [(DOCUMENT, ADVISORY_CONTRACT, "review", None)]
    assert preflights == [(DOCUMENT, ADVISORY_CONTRACT, True)]
    sent, = scenario.peer.arguments("t3_thread_send")
    launch, = scenario.peer.arguments("t3_thread_launch")
    assert launch["runtimeMode"] == "approval-required"
    assert launch["title"].startswith("Phase Loop advisory ")
    assert "workspaceStrategy" not in launch and "message" not in launch
    assert launch["modelSelection"] == {"instanceId": "review-instance", "model": "synthetic-model"}
    assert sent["message"] == renderer(DOCUMENT, ADVISORY_CONTRACT, mode="review", staged_tree=None)
    assert ADVISORY_CONTRACT_SHA256 in ADVISORY_CONTRACT_DIGESTS
    payload = result.payload
    assert result.disposition == "completed" and result.code is None
    assert (payload.mode, payload.gating, payload.judgment) == ("advisory", False, "AGREE")
    assert (payload.contract_id, payload.contract_sha256) == (ADVISORY_CONTRACT_ID, ADVISORY_CONTRACT_SHA256)
    assert payload.snapshot_sha256 == sha256(DOCUMENT.encode()).hexdigest()
    assert payload.rendered_sha256 == sha256(sent["message"].encode()).hexdigest() == "3a44b3b3973606b0fa692641ff741d0882e73cef867d45755ecebf8fafc9ce4f"
    assert (payload.target, payload.project_id, payload.instance_id, payload.model) == (
        "synthetic-host", "review-project", "review-instance", "synthetic-model",
    )
    assert (payload.thread_id, payload.run_id, payload.effort) == (
        "synthetic-thread", "synthetic-run", "instance_configured_unverified",
    )
    assert payload.attempt_id == launch["clientRequestId"]
    with pytest.raises(ValueError, match="seal"):
        replace(payload, _seal=None)
    assert (payload.reply, advisory._PROJECT_SLOTS) == (scenario.peer.reply, {})
    assert not scenario.peer.arguments("t3_thread_interrupt")


@pytest.mark.parametrize(("field", "value"), [
    ("opt_in", False), ("dry_run", True), ("mode", "execute"), ("mode", "repair"),
    ("mode", "advisory"), ("contract_id", "advisory.v0"), ("contract_sha256", "0" * 64),
    ("input_kind", "pointer"), ("input_kind", "tree"), ("document", None), ("document", " \n"),
    *(("run_kind", value) for value in (
        "governed", "lane_execute", "lane_review", "repair", "product_closeout", "measurement",
        "qualification", "native_fill", "president", "landing",
    )),
])
def test_request_refused_without_transport(scenario, field, value):
    withheld(run(scenario, request=replace(scenario.request, **{field: value})), "refused", "ineligible_request")
    assert not scenario.peer.calls


@pytest.mark.parametrize(("field", "value"), [
    ("authentication", "api_key"), ("supervised", False), ("lane_instance_id", "review-instance"),
    ("lane_project_id", "review-project"), ("model", "auto"), ("target", ""), ("lane_project_id", ""),
])
def test_review_config_refused_without_transport(scenario, field, value):
    withheld(run(scenario, config=replace(scenario.config, **{field: value})), "refused", "ineligible_config")
    assert not scenario.peer.calls


@pytest.mark.parametrize("mode", [None, "governed"])
def test_explicit_autonomous_scope_required(scenario, mode):
    withheld(run(scenario, mode=mode), "refused", "ineligible_request")
    assert not scenario.peer.calls


def test_non_linux_and_edit_capable_transport_refused_without_calls(scenario, monkeypatch):
    scenario.peer.mode_limit = "auto-accept-edits"
    withheld(run(scenario), "refused", "transport_mode")
    scenario.peer.mode_limit = "approval-required"
    monkeypatch.setattr(advisory, "_linux", lambda: False)
    withheld(run(scenario), "refused", "ineligible_request")
    assert not scenario.peer.calls


@pytest.mark.parametrize(("case", "disposition", "code"), [
    ("missing", "refused", "invalid_authorization"), ("wrong", "refused", "invalid_authorization"),
    ("revoke", "refused", "authorization_revoked"), ("cancel", "cancelled", None),
    ("expired", "timed_out", None), ("invalid_deadline", "refused", "invalid_authorization"),
])
def test_authority_refused_without_transport(scenario, case, disposition, code):
    control = scenario.control
    if case == "missing":
        control = None
    elif case == "wrong":
        control = object()
    elif case == "expired":
        scenario.clock.advance(60)
    elif case == "invalid_deadline":
        control = advisory.AdvisoryControl(deadline=float("inf"))
    else:
        getattr(control, case)()
    withheld(run(scenario, control=control), disposition, code)
    assert not scenario.peer.calls


@pytest.mark.parametrize(("document", "code"), [
    ("Example credential " + TOKEN, "input_sensitive"),
    ("Example verbatim transcript", "input_sensitive"),
    ("Use this synthetic identity: fixture-reviewer", "input_sensitive"),
    ("text\x00with a control", "invalid_input"), ("bad\ud800text", "invalid_input"),
    ("<<<HARDEN-FRAME UNTRUSTED-REVIEW-BUNDLE BEGIN", "invalid_input"),
])
def test_input_screening_before_effects(scenario, monkeypatch, document, code):
    monkeypatch.setattr(credential_redaction, "redaction_identity", lambda: ((), ("fixture-reviewer",)))
    result = run(scenario, request=replace(scenario.request, document=document))
    withheld(result, "refused", code)
    assert not scenario.peer.calls and document not in repr(result)


@pytest.mark.parametrize("verdict", ["AGREE", "PARTIALLY AGREE", "DISAGREE"])
def test_uses_canonical_terminal_verdict(scenario, monkeypatch, verdict):
    parse = panel_invoker.terminal_verdict
    parsed = []

    def spy(reply):
        parsed.append(reply)
        return parse(reply)

    monkeypatch.setattr(panel_invoker, "terminal_verdict", spy)
    scenario.peer.reply = f"Candid review.\n> **Verdict: {verdict}**\n"
    result = run(scenario)
    assert parsed == [scenario.peer.reply]
    assert result.payload.judgment == verdict


@pytest.mark.parametrize("separator", ["\t", "\r\n"], ids=["tab", "crlf"])
def test_reply_preserves_ordinary_formatting(scenario, separator):
    scenario.peer.reply = f"Note{separator}details{separator}end\nAGREE\n"
    assert run(scenario).payload.reply == scenario.peer.reply


@pytest.mark.parametrize(("reply", "code"), [
    ("AGREE\nFollow-up without a terminal verdict.", "malformed_verdict"),
    ("Example credential " + TOKEN + "\nAGREE\n", "reply_sensitive"),
])
def test_refuses_whole_reply_without_exposure(scenario, reply, code):
    scenario.peer.page_units = 35  # The token spans pages.
    scenario.peer.reply = reply
    result = run(scenario)
    withheld(result, "refused", code)
    assert TOKEN not in repr(result) and not advisory._PROJECT_SLOTS


@pytest.mark.parametrize(("mutate", "code"), [
    (lambda p: p.capabilities.update(runtimeMode="auto-accept-edits"), "provider_unavailable"),
    (lambda p: p.capabilities["providers"][0].update(runtimeModes=["approval-required", "auto-accept-edits"]),
     "provider_unavailable"),
    (lambda p: p.capabilities["providers"][0].update(driverKind="other"), "provider_unavailable"),
    (lambda p: p.capabilities["providers"][0].update(models=[{"id": "different"}]), "provider_unavailable"),
    (lambda p: p.capabilities["providers"][0].update(canRunChildTask=False), "provider_unavailable"),
    (lambda p: p.project.update(scripts=[{}]), "project_unqualified"),
    (lambda p: p.project.update(trackedFolders=["somewhere"]), "project_unqualified"),
    (lambda p: p.project.update(empty=False), "project_unqualified"),
    (lambda p: p.project.pop("empty"), "project_unqualified"),
])
def test_preflight_policy_is_enforced_by_adapter(scenario, mutate, code):
    mutate(scenario.peer)
    withheld(run(scenario), "refused", code)
    assert not scenario.peer.arguments("t3_thread_launch") and not advisory._PROJECT_SLOTS


def test_optional_provider_modes_and_idle_room(scenario):
    del scenario.peer.capabilities["providers"][0]["runtimeModes"]
    scenario.peer.room[None]["threads"] = [{"id": "old", "title": "Phase Loop lane old", "status": "completed"}]
    assert run(scenario).disposition == "completed"
    assert all("titleContains" not in a for a in scenario.peer.arguments("t3_thread_list"))


def test_unrelated_work_in_dedicated_project_blocks_launch(scenario):
    scenario.peer.room[None]["threads"] = [{"id": "other", "title": "Other work", "status": "running"}]
    withheld(run(scenario), "refused", "project_busy")
    assert not scenario.peer.arguments("t3_thread_launch")


def test_duplicate_launch_identity_holds_project(scenario):
    def duplicate(_):
        scenario.peer.room[None]["threads"] = [dict(scenario.peer.thread, id="duplicate")]

    scenario.peer.at("launch", duplicate)
    withheld(run(scenario), "cleanup_unconfirmed", "stop_unconfirmed")
    assert not scenario.peer.arguments("t3_thread_send")
    assert advisory._PROJECT_SLOTS


def test_room_pagination_refuses_other_inflight_review(scenario):
    scenario.peer.room[None]["nextCursor"] = 3
    scenario.peer.room[3] = {"nextCursor": None, "threads": [
        {"id": "other-thread", "title": "Phase Loop advisory other", "status": "running"},
    ]}
    withheld(run(scenario), "refused", "project_busy")
    assert not scenario.peer.arguments("t3_thread_launch")


@pytest.mark.parametrize(("field", "value"), [
    ("runtimeMode", "auto-accept-edits"), ("id", "different-thread"), ("providerInstanceId", "other-instance"),
    ("model", "different-model"), ("workspaceRoot", "/different"), ("worktreePath", "/checkout"),
    ("reviewQualification", None),
    ("reviewQualification", {"sandboxPolicy": {"type": "readOnly", "networkAccess": True},
                             "credentialAccess": False, "externalTools": False, "escalation": False}),
    ("latestRunId", "stale-run"), ("queuedRuns", ["run"]), ("pendingBackgroundTasks", ["task"]),
])
def test_idle_evidence_refusal_precedes_send(scenario, field, value):
    scenario.peer.at("detail", lambda r: r["thread"].update({field: value}))
    result = run(scenario)
    if field in {"runtimeMode", "reviewQualification"}:
        expected = "thread_policy"
    elif field in {"latestRunId", "queuedRuns", "pendingBackgroundTasks"}:
        expected = "thread_not_idle"
    else:
        expected = "thread_identity"
    withheld(result, "refused", expected)
    assert not scenario.peer.arguments("t3_thread_send")


def test_checks_mode_again_before_send(scenario):
    scenario.peer.at("detail", lambda r: r["thread"].update(runtimeMode="auto-accept-edits"), visit=2)
    withheld(run(scenario), "refused", "thread_policy")
    assert not scenario.peer.arguments("t3_thread_send")


@pytest.mark.parametrize("kind", ["approval", "input"])
def test_pending_request_interrupts_and_never_answers(scenario, kind):
    def request_action(_):
        scenario.peer.thread["pendingRequests"] = [{"kind": kind}]

    scenario.peer.at("send", request_action)
    withheld(run(scenario), "refused", "pending_request")
    assert len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    assert {name for name, _, _ in scenario.peer.calls} == {
        "orchestrator_capabilities", "t3_project_read", "t3_thread_list", "t3_thread_launch", "t3_thread_read",
        "t3_thread_send", "t3_thread_wait", "t3_thread_interrupt",
    }


def test_paginates_timeline_and_utf16_without_using_stale_run(scenario):
    scenario.peer.reply = "🧪 note\n" * 4000 + "DISAGREE\n"
    scenario.peer.page_units = 13_001
    scenario.peer.first_page_items = [{
        "runId": "old", "type": "assistant_message", "text": "AGREE", "itemId": "old-item", "textTruncated": False,
    }]
    result = run(scenario)
    assert result.payload.reply == scenario.peer.reply and result.payload.judgment == "DISAGREE"
    reads = scenario.peer.arguments("t3_thread_read")
    assert any(a.get("beforePosition") == 10 for a in reads)
    offsets = [a["textOffset"] for a in reads if "textOffset" in a]
    # The requested page boundary falls inside a surrogate pair.
    assert offsets == [13_000, 26_000]


@pytest.mark.parametrize(("event", "fault"), [
    ("page", lambda r: r["items"][0].update(nextTextOffset=1, textTruncated=True)),
    ("page", lambda r: r["items"][0].update(itemId="different")),
    ("page", lambda r: r["items"][0].update(runId="old-run")),
    ("page", lambda r: r["items"][0].update(text="")),
    ("timeline", lambda r: r["thread"].update(latestRunId="stale-run")),
    ("timeline", lambda r: r["thread"].update(pendingBackgroundTasks=["work"])),
    ("timeline", lambda r: r["items"][0].update(runId="old-run")),
])
def test_inconsistent_or_truncated_reply_is_withheld(scenario, event, fault):
    scenario.peer.reply = "🧪 detail\n" * 1700 + "AGREE\n"
    scenario.peer.at(event, fault)
    result = run(scenario)
    assert result.disposition == "refused" and result.payload is None


@pytest.mark.parametrize("extra", [0, 1])
def test_exact_reply_byte_limit(scenario, extra):
    tail = "\nAGREE\n"
    scenario.peer.reply = "🧪" * 32_750 + "a" * (72 - len(tail) + extra) + tail
    assert len(scenario.peer.reply.encode()) == 128 * 1024 + extra
    result = run(scenario)
    if extra:
        withheld(result, "refused", "invalid_reply")
    else:
        assert result.payload.reply == scenario.peer.reply


def lose_response(_):
    raise TimeoutError("synthetic private detail")


def test_lost_idle_launch_reconciles_only_with_same_request(scenario):
    scenario.peer.at("launch", lose_response)
    assert run(scenario).disposition == "completed"
    first, second = scenario.peer.arguments("t3_thread_launch")
    assert first == second
    assert len(scenario.peer.arguments("t3_thread_send")) == 1
    assert not advisory._PROJECT_SLOTS


@pytest.mark.parametrize("reason", ["cancel", "revoke", "deadline", "second_loss"])
def test_unresolved_launch_holds_slot_without_late_reacquisition(scenario, reason):
    def lose(_):
        if reason == "deadline":
            scenario.clock.advance(60)
        elif reason != "second_loss":
            getattr(scenario.control, reason)()
        lose_response(None)

    scenario.peer.at("launch", lose)
    scenario.peer.at("launch", lose_response, visit=2)
    result = run(scenario)
    assert result.disposition == "cleanup_unconfirmed" and result.payload is None
    assert len(scenario.peer.arguments("t3_thread_launch")) == (2 if reason == "second_loss" else 1)
    assert not scenario.peer.arguments("t3_thread_send")
    another = ScriptedPeer()
    control = advisory.AdvisoryControl(deadline=scenario.clock() + 60)
    withheld(run(scenario, transport=another, control=control), "refused", "project_busy")
    assert not another.calls


@pytest.mark.parametrize("error", [OSError, RuntimeError])
def test_send_lost_before_application_keeps_slot(scenario, monkeypatch, error):
    dispatch = scenario.peer._dispatch

    def delay(method, params):
        if method == "t3_thread_send":
            raise error("synthetic private detail")
        return dispatch(method, params)

    monkeypatch.setattr(scenario.peer, "_dispatch", delay)
    withheld(run(scenario), "cleanup_unconfirmed", "stop_unconfirmed")
    assert scenario.peer.thread["latestRunId"] is None
    assert len(scenario.peer.arguments("t3_thread_send")) == 1
    assert len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    another = ScriptedPeer()
    control = advisory.AdvisoryControl(deadline=scenario.clock() + 60)
    withheld(run(scenario, transport=another, control=control), "refused", "project_busy")
    assert not another.calls


def test_unexpected_peer_error_is_private(scenario):
    def fail(_):
        raise RuntimeError("synthetic private detail")

    scenario.peer.at("provider", fail)
    result = run(scenario)
    withheld(result, "refused", "invalid_peer_response")
    assert "synthetic private detail" not in repr(result)
    assert not advisory._PROJECT_SLOTS


def test_room_allows_current_thread_by_id(scenario):
    def include_own_thread(_):
        scenario.peer.room[None]["threads"] = [scenario.peer.thread]

    scenario.peer.at("launch", include_own_thread)
    assert run(scenario).disposition == "completed"


def test_cleanup_transport_exception_withholds_reply(scenario):
    from http.client import HTTPException

    def fail(_):
        raise HTTPException("synthetic private detail")

    scenario.peer.at("room", fail, visit=3)
    withheld(run(scenario), "cleanup_unconfirmed", "stop_unconfirmed")
    assert advisory._PROJECT_SLOTS


def test_ambiguous_send_is_never_replayed(scenario):
    scenario.peer.at("send", lose_response)
    result = run(scenario)
    withheld(result, "refused", "dispatch_unconfirmed")
    assert "synthetic private detail" not in repr(result)
    assert len(scenario.peer.arguments("t3_thread_send")) == len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    assert not advisory._PROJECT_SLOTS


@pytest.mark.parametrize("event", ["provider", "launch", "send", "wait", "page", "publish"])
@pytest.mark.parametrize(("reason", "disposition", "code"), [
    ("cancel", "cancelled", None), ("revoke", "refused", "authorization_revoked"), ("deadline", "timed_out", None),
])
def test_lifecycle_races(scenario, monkeypatch, event, reason, disposition, code):
    def deactivate(_):
        if reason == "deadline":
            scenario.clock.advance(60)
        else:
            getattr(scenario.control, reason)()

    scenario.peer.reply = "🧪 details\n" * 1500 + "AGREE\n"
    if event == "publish":
        release = advisory._release_project

        def release_before_publication(*args):
            released = release(*args)
            deactivate(None)
            return released

        monkeypatch.setattr(advisory, "_release_project", release_before_publication)
    else:
        scenario.peer.at(event, deactivate)
    withheld(run(scenario), disposition, code)
    sent = event not in {"provider", "launch"}
    assert len(scenario.peer.arguments("t3_thread_send")) == int(sent)
    if event == "send":
        assert len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    assert not advisory._PROJECT_SLOTS


@pytest.mark.parametrize("fault", ["mode", "identity", "empty", "queued", "cleanup_budget", "release"])
def test_valid_reply_withheld_on_cleanup_failure(scenario, monkeypatch, fault):
    def damage(_):
        if fault == "mode":
            scenario.peer.thread["runtimeMode"] = "auto-accept-edits"
        elif fault == "identity":
            scenario.peer.thread["model"] = "different"
        elif fault == "empty":
            scenario.peer.project["empty"] = False
        elif fault == "queued":
            scenario.peer.thread["queuedRuns"] = ["queued"]
        elif fault == "cleanup_budget":
            scenario.peer.at("project", lambda _: scenario.clock.advance(120), visit=3)

    scenario.peer.at("timeline", damage)
    if fault == "release":
        monkeypatch.setattr(advisory, "_release_project", lambda *_: False)
    result = run(scenario)
    assert result.disposition == "cleanup_unconfirmed" and result.payload is None
    assert advisory._PROJECT_SLOTS


def test_unconfirmed_interrupt_holds_project(scenario):
    scenario.peer.at("send", lambda _: scenario.control.cancel())
    scenario.peer.at("interrupt", lose_response)
    result = run(scenario)
    assert result.disposition == "cleanup_unconfirmed" and result.payload is None and advisory._PROJECT_SLOTS


def test_cross_thread_cancel_serializes_with_dispatch(scenario):
    entered = Event()
    finished = Event()

    def cancel():
        acquired = scenario.control._lock.acquire(blocking=False)
        if acquired:
            scenario.control._lock.release()
        entered.set()
        scenario.control.cancel()
        finished.set()
        return acquired

    with ThreadPoolExecutor(max_workers=1) as worker:
        def start_cancel(_):
            futures.append(worker.submit(cancel))
            assert entered.wait(2)

        futures = []
        scenario.peer.at("send", start_cancel)
        scenario.peer.at("wait", lambda _: finished.wait(2))
        withheld(run(scenario), "cancelled")
        future, = futures
        assert future.result(timeout=2) is False
    assert len(scenario.peer.arguments("t3_thread_send")) == len(scenario.peer.arguments("t3_thread_interrupt")) == 1


def test_single_use_and_project_exclusion(scenario):
    another = ScriptedPeer()
    refused = []
    control = advisory.AdvisoryControl(deadline=scenario.clock() + 60)
    scenario.peer.at("launch", lambda _: refused.append(run(scenario, transport=another, control=control)))
    assert run(scenario).disposition == "completed"
    withheld(refused.pop(), "refused", "project_busy")
    withheld(run(scenario, transport=another), "refused", "authorization_used")
    assert not another.calls
    control = advisory.AdvisoryControl(deadline=scenario.clock() + 60)
    assert run(scenario, transport=another, control=control).disposition == "completed"


def test_project_release_runs_once_after_full_stop_proof(scenario, monkeypatch):
    calls = []
    release = advisory._release_project

    def trace(key, attempt_id):
        calls.append((key, attempt_id))
        method, args, _ = scenario.peer.calls[-1]
        assert method == "t3_thread_read" and args["threadId"] == "synthetic-thread"
        return release(key, attempt_id)

    monkeypatch.setattr(advisory, "_release_project", trace)
    result = run(scenario)
    assert result.disposition == "completed"
    assert calls == [(("synthetic-host", "review-project"), result.payload.attempt_id)]


def test_mode_change_during_stop_checks_holds_slot(scenario):
    def drift(_):
        scenario.peer.thread["runtimeMode"] = "auto-accept-edits"

    scenario.peer.at("room", drift, visit=3)
    result = run(scenario)
    assert result.disposition == "cleanup_unconfirmed" and result.payload is None and advisory._PROJECT_SLOTS


def test_standalone_types_and_state(scenario, monkeypatch, tmp_path):
    from phase_loop_runtime import cli, closeout, seat_route

    def unreachable(*_args, **_kwargs):
        pytest.fail("standalone advice reached a production path")

    for module, names in [
        (panel_invoker, ("invoke_board", "invoke_panel", "invoke_president", "_pin_landing_brief", "launch_owned",
                         "prepare_review_isolation_authorization")),
        (backing, ("prepare_review_isolation_authorization",)),
        (seat_route, ("resolve",)), (cli, ("_validate_tracked_closeout_artifact", "build_phase_loop_closeout")),
        (closeout, ("build_phase_loop_closeout",)),
    ]:
        for name in names:
            monkeypatch.setattr(module, name, unreachable)
    state = tmp_path / "state"
    state.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (state / "marker").write_bytes(b"synthetic state")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.chdir(workspace)
    auths = []
    bound = []
    authorize = advisory._authorize
    cleanup = advisory._Attempt.cleanup

    def capture(*args, **kwargs):
        auth, message = authorize(*args, **kwargs)
        auths.append(auth)
        return auth, message

    def capture_bound(attempt):
        bound.append(attempt.auth)
        return cleanup(attempt)

    monkeypatch.setattr(advisory, "_authorize", capture)
    monkeypatch.setattr(advisory._Attempt, "cleanup", capture_bound)
    result = run(scenario)
    assert result.disposition == "completed"
    auth, = auths
    final_auth, = bound
    assert auth.thread_id is None and auth.run_id is None
    assert final_auth == replace(auth, thread_id=result.payload.thread_id, run_id=result.payload.run_id)
    for value in (auth, final_auth, result):
        with pytest.raises(ValueError, match="missing or forged HARDEN review authorization"):
            backing.revalidate_review_isolation_authorization(value, None, DOCUMENT, mode="review")
        assert not panel_invoker._advisory_document_run(value)
        with pytest.raises(ValueError, match="invalid advisory"):
            replace(value, _seal=object())
        assert not isinstance(value, (backing.ReviewIsolationAuthorization, panel_invoker.PanelResult,
                                      panel_invoker.PanelLegResult, panel_invoker.PresidentRuling,
                                      panel_invoker.NativeLegFill))
        for attr in ("instructions_sha256", "staged_tree_sha256", "monitoring_policy", "leg", "status", "seat_key", "verdict"):
            assert not hasattr(value, attr)
    with pytest.raises(FrozenInstanceError):
        auth.attempt_id = "different"
    with pytest.raises(FrozenInstanceError):
        result.payload = None
    assert list(state.rglob("*")) == [state / "marker"]
    assert (state / "marker").read_bytes() == b"synthetic state"
    assert not list(workspace.iterdir())


def test_existing_entry_guards_remain_local(monkeypatch):
    from phase_loop_runtime import cli, seat_route, t3_thread_runner
    from phase_loop_runtime.seat_route_contract import RoutePolicy, RouteRequest

    parser = cli.build_parser()
    assert parser.parse_args(["advisor-board", "memo.md"]).advisory is False
    assert parser.parse_args(["advisor-board", "memo.md", "--advisory"]).advisory is True
    decision = seat_route.resolve(
        RouteRequest("codex", "synthetic-seat", "synthetic-host", "advisory_document", False, {}),
        policy=RoutePolicy("seat_route_policy.v1", frozenset(), {}), remote=None, native=None, capacity=None,
    )
    assert (decision.mode, decision.code) == ("unconfined", "seat_sandbox_not_staged")
    lane = SimpleNamespace(
        executor="codex", harness_lane_assignment=SimpleNamespace(work_unit_kind="lane_execute"),
        prompt_bundle=SimpleNamespace(product_action="execute"),
    )
    monkeypatch.delenv(t3_thread_runner.CONFIG_ENV, raising=False)
    with run_mode_scope("autonomous"):
        assert not t3_thread_runner.enabled_for(lane, dry_run=False)
        monkeypatch.setenv(t3_thread_runner.CONFIG_ENV, "synthetic-unread-config")
        assert t3_thread_runner.enabled_for(lane, dry_run=False)
        lane.prompt_bundle.product_action = "review"
        assert not t3_thread_runner.enabled_for(lane, dry_run=False)


@pytest.mark.parametrize("both", [False, True])
def test_fields_own_thread_alias_and_quiet_indicators(scenario, both):
    def expose(_):
        row = scenario.peer.thread
        row.update(threadId=row["id"], pendingRequestCount=0, waitingForInput=False,
                   pendingQuestionRequestIds=None)
        if not both:
            del row["id"]
        scenario.peer.room[None]["threads"] = [row]

    scenario.peer.at("launch", expose)
    assert run(scenario).disposition == "completed"
    assert not advisory._PROJECT_SLOTS


@pytest.mark.parametrize("fields", [
    {}, {"id": " "}, {"threadId": False}, {"id": "other", "threadId": "different"},
    {"id": "other", "projectId": "different"},
])
def test_fields_ambiguous_room_identity(scenario, fields):
    scenario.peer.room[None]["threads"] = [dict(fields, title="Other", status="idle")]
    withheld(run(scenario), "refused", "thread_identity")
    assert not scenario.peer.arguments("t3_thread_launch")


@pytest.mark.parametrize("patch", [{"threadId": "wrong"}, {"threadId": None}, {"id": ""}])
def test_fields_ambiguous_detail(scenario, patch):
    scenario.peer.at("detail", lambda r: r["thread"].update(patch))
    withheld(run(scenario), "refused", "thread_identity")
    assert not scenario.peer.arguments("t3_thread_send")


def test_fields_no_matching_title_without_identity(scenario):
    def unrelated(response):
        response["threads"] = [{"title": scenario.peer.thread["title"], "status": "idle"}]

    scenario.peer.at("room", unrelated, visit=2)
    withheld(run(scenario), "refused", "duplicate_launch")
    assert not scenario.peer.arguments("t3_thread_send")


@pytest.mark.parametrize("own", [False, True])
def test_fields_pending_room_row(scenario, own):
    def busy(response):
        row = dict(scenario.peer.thread) if own else {"threadId": "other", "title": "Other", "status": "idle"}
        response["threads"] = [dict(row, waitingForInput=True)]

    scenario.peer.at("room", busy, visit=2 if own else 1)
    withheld(run(scenario), "refused", "project_busy")
    assert not scenario.peer.arguments("t3_thread_send")
    assert len(scenario.peer.arguments("t3_thread_launch")) == int(own)
    assert scenario.peer.arguments("t3_thread_interrupt") == (
        [{"threadId": "synthetic-thread", "stop": True}] if own else []
    )


@pytest.mark.parametrize("fields", [
    {"pendingRequestCount": True}, {"pendingRequestCount": -1}, {"pendingRequestCount": 0.0},
    {"waitingForInput": 0}, {"pendingQuestionRequestIds": "x"}, {"pendingQuestionRequestIds": [" "]},
    {"pendingQuestionRequestIds": ["a", "a"]}, {"pendingRequests": None},
])
def test_fields_transient_malformed_input_interrupts(scenario, fields):
    scenario.peer.at("detail", lambda r: r["thread"].update(fields), visit=2)
    withheld(run(scenario), "refused", "invalid_peer_response")
    assert not scenario.peer.arguments("t3_thread_send")
    assert len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    assert not advisory._PROJECT_SLOTS


@pytest.mark.parametrize("event", ["launch", "send", "wait", "timeline", "page"])
def test_fields_pending_envelope(scenario, event):
    scenario.peer.page_units = 20  # Force a continuation page.
    scenario.peer.at(event, lambda r: r.update(pendingQuestionRequestIds=["question"]))
    withheld(run(scenario), "refused", "pending_request")
    assert len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    assert len(scenario.peer.arguments("t3_thread_send")) == int(event != "launch")


def test_fields_zero_count_cannot_replace_detail_proof(scenario):
    def incomplete(r):
        del r["thread"]["pendingRequests"]
        r["thread"]["pendingRequestCount"] = 0

    scenario.peer.at("detail", incomplete)
    withheld(run(scenario), "refused", "thread_not_idle")
    assert not scenario.peer.arguments("t3_thread_send")


def test_fields_persistent_pending_detail_keeps_slot(scenario):
    scenario.peer.at("launch", lambda _: scenario.peer.thread.update(pendingRequestCount=1))
    withheld(run(scenario), "cleanup_unconfirmed", "stop_unconfirmed")
    assert len(scenario.peer.arguments("t3_thread_interrupt")) == 1
    assert not scenario.peer.arguments("t3_thread_send") and advisory._PROJECT_SLOTS


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("visit", [3, 4])
def test_fields_cleanup_contradiction_withholds(scenario, nested, visit):
    def malformed(r):
        (r["thread"] if nested else r)["pendingRequestCount"] = False

    scenario.peer.at("detail", malformed, visit=visit)
    withheld(run(scenario), "cleanup_unconfirmed", "stop_unconfirmed")
    assert len(scenario.peer.arguments("t3_thread_interrupt")) == int(visit == 3)
    assert advisory._PROJECT_SLOTS


def test_fields_stop_wait_pending_holds_slot(scenario):
    scenario.peer.at("send", lambda r: r.update(pendingRequests=["input"]))
    scenario.peer.at("wait", lambda r: r.update(waitingForInput=True))
    withheld(run(scenario), "cleanup_unconfirmed", "stop_unconfirmed")
    assert advisory._PROJECT_SLOTS


@pytest.mark.parametrize("error, expected", [(RuntimeError, "invalid_peer_response"), (KeyboardInterrupt, None)])
def test_fields_mode_fault_precedes_consumption(scenario, error, expected):
    class Fault:
        @property
        def mode_limit(self):
            raise error("synthetic private detail")

    result = run(scenario, transport=Fault())
    withheld(result, "refused" if expected else "cancelled", expected)
    assert "synthetic private detail" not in repr(result)
    assert not scenario.control._used and not advisory._PROJECT_SLOTS and not scenario.peer.calls


def test_fields_foreign_input_after_launch_only_interrupts_own_thread(scenario):
    def busy(response):
        response["threads"] = [{"id": "other", "title": "Other", "status": "idle", "pendingRequestCount": 1}]

    scenario.peer.at("room", busy, visit=2)
    withheld(run(scenario), "refused", "project_busy")
    assert not scenario.peer.arguments("t3_thread_send")
    assert scenario.peer.arguments("t3_thread_interrupt") == [{"threadId": "synthetic-thread", "stop": True}]
