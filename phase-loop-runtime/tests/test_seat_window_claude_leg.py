"""Claude's own row window with its real board leg (K-1 §5.4 and §9.2, agent-harness#1820).

The window kit's ``qualify``, its ledger, ``window_board_launch``, the board's workers, the
dispatch ``_default_spawn``, the observer, the ``print`` transport, its leg runner and the kit's
verifier are the real ones. Stand-ins: the Claude supplier and its window data, which do not
exist yet; the control launches and the containment reducer, as in every row-window test; the
owner's grant; the prepared seat and its jail; the login check; the proxy, its fence and the
bridge; the watch; the other three board legs and the president. A small script stands in for
the CLI. No jail and no provider starts.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    agy_qualification, claude_seat_print, claude_seat_transport, panel_invoker as panel,
    president_adapter, seat_profiles, seat_window_supply)
from claude_seat_fakes import seat_proxy
from harden_tdd_guard import invoke_sanctioned_board_control
from president_fakes import deferring_president

from .test_jailed_claude_broker_disposition import (
    _patch_jailed_claude_spawn_env, _patch_jailed_seat_io)
from .test_seat_window_vendor_neutral import (
    _agreeing, _fixture_boundary, _fixture_supplier, _fixture_window_data, _guard_provider_spawns,
    _post_train_a_grok, _row_world, _run_row)
from .test_seats_claude_print_causes import GOOD, INIT, SESSION, _Broker, frame, said

IMAGE = b"the CLI that the jail binds"
READ = [
    frame("assistant", message={"role": "assistant", "model": "claude-opus-5-5", "content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Read",
         "input": {"file_path": "/seat/tree/README.md"}}]}),
    frame("user", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "text"}]}),
]


@pytest.fixture
def claude_window(monkeypatch):
    """What Claude's adapter will register, as the kit's tests do it for another vendor."""
    import phase_loop_runtime
    module = _fixture_supplier("claude")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(phase_loop_runtime, module.__name__.rsplit(".", 1)[1], module,
                        raising=False)
    monkeypatch.setattr(seat_profiles, "_WINDOW_DATA", {
        vendor: data for vendor, data in seat_profiles._WINDOW_DATA.items()
        if vendor != "claude"})
    seat_profiles.register_window_data(_fixture_window_data("claude"))
    return module


def _claude_leg(monkeypatch, tmp_path, dispatch, outer, frames):
    """Claude's board leg through the real dispatch, on a prepared seat that is a stand-in."""
    _patch_jailed_claude_spawn_env(
        monkeypatch, tmp_path, broker_cls=type("Broker", (_Broker,), {"wired": []}))
    _patch_jailed_seat_io(monkeypatch)
    seat = panel._prepare_jailed_claude()
    provider = tmp_path / "claude"
    provider.write_bytes(IMAGE)
    seat.image_sha256 = seat.admission_class = None  # as the production prepare leaves them
    seat.jail.provider_path, seat.jail.profile_digest = str(provider), "7" * 64

    def route(*_args, **_kwargs):
        panel._window_note_route(SimpleNamespace(mode="jailed", exception=None, code=None))
        return SimpleNamespace(jailed=True, lease=SimpleNamespace(seat_id=7)), [], None

    def login(*_args, **_kwargs):
        seat_profiles.window_provider_start(["claude", "-p", "login"])
        return SimpleNamespace(as_evidence=lambda: {"claude_login_proven": True})

    script = tmp_path / "cli.py"
    script.write_text("import sys\nsys.stdin.read()\nsys.stdout.write("
                      f"{''.join(json.dumps(item) + chr(10) for item in frames)!r})\n")

    def launch(command, **kwargs):
        seat_profiles.window_provider_start(command)
        return subprocess.Popen(
            [sys.executable, "-I", str(script)], stdin=kwargs["stdin"], stdout=kwargs["stdout"],
            stderr=kwargs["stderr"], start_new_session=True, env={"PATH": os.environ["PATH"]})

    proxy = seat_proxy(tmp_path, socket="fixture", allowlist_digest="6" * 64,
                       allowlist_sha256="6" * 64)
    monkeypatch.setattr(panel._seat_egress_proxy, "start_private_proxy",
                        lambda **_kwargs: contextlib.nullcontext(proxy))
    monkeypatch.setattr(panel, "_seat_route_for_spawn", route)
    monkeypatch.setattr(panel, "_jailed_claude_login_proof", login)
    monkeypatch.setattr(panel, "launch_provider", launch)
    monkeypatch.setattr(claude_seat_transport, "resolve_jailed_claude_transport",
                        lambda env=None: ("print", None))
    monkeypatch.setattr(claude_seat_print, "uuid", SimpleNamespace(uuid4=lambda: SESSION))
    return dispatch(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6", timeout_s=60,
        review_authorization=outer, canonical_repo_authority=tmp_path)


def _window(monkeypatch, tmp_path, supplier, frames):
    """One whole row window for Claude. Returns its outcome, its world and its ledger lines."""
    _post_train_a_grok(monkeypatch)
    monkeypatch.setattr(panel._seat_jail, "seat_sandbox_capable", lambda: None)
    board_launch = panel.window_board_launch
    dispatch = panel._default_spawn  # the sanctioned protocol puts a guard in its place
    world = _row_world(tmp_path, monkeypatch, vendor="claude",
                       board_input=panel.window_board_input_sha256())
    world.boards = []
    monkeypatch.setattr(panel, "window_board_launch", lambda spec: (
        world.boards.append(board_launch(spec)) or world.boards[-1]))
    _guard_provider_spawns(monkeypatch)
    outer = SimpleNamespace(staged_tree_sha256="d" * 64, monitoring_policy="bounded")
    monkeypatch.setattr(panel, "prepare_review_isolation_authorization", lambda *a, **k: outer)
    monkeypatch.setattr(panel, "close_review_isolation_authorization", lambda value: None)
    monkeypatch.setattr(panel, "set_review_instruction_digest", lambda value: object())
    monkeypatch.setattr(panel, "reset_review_instruction_digest", lambda token: None)
    monkeypatch.setattr(panel._sandbox_policy, "staging_root", lambda: tmp_path)
    monkeypatch.setattr(panel, "integrated_seat_subject",
                        lambda *a, **k: SimpleNamespace(subject_path=None))
    monkeypatch.setattr(agy_qualification, "requalify_once", lambda *a, **k: None)
    monkeypatch.setattr(panel._seat_jail, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(supplier, "arm_watch", lambda *a, **k: SimpleNamespace(
        prove_sentinel=lambda run: True,
        drain_and_close=lambda quiescent: SimpleNamespace(read_marker_opened=True)))
    monkeypatch.setattr(panel._seat_egress_proxy, "fence",
                        lambda *a, **k: SimpleNamespace(acknowledged=True))
    monkeypatch.setattr(panel._sandbox_egress, "wait_bridge_exit", lambda prefix: True)
    monkeypatch.setattr(panel, "_jail_boundary", lambda _: _fixture_boundary("claude"))

    def president(model, prompt):
        seat_profiles.window_provider_start(["claude", "-p", "president"])
        return deferring_president(model, prompt)
    monkeypatch.setattr(president_adapter, "build_president_invoke", lambda *a, **k: president)

    inner = {}

    def leg_spawn(leg, _artifact):
        if leg == "claude":
            with monkeypatch.context() as patch:
                return _claude_leg(patch, tmp_path, dispatch, outer, frames)
        if leg == "grok":
            _route, _notices, refusal = panel._seat_route_for_spawn(
                "grok", inner["authorization"], eligible=True)
            return panel._BrokeredSpawnResult("DEGRADED", "", panel._HarnessCode(refusal),
                                              seat_notices=(refusal,))
        ledger = seat_window_supply.active_ledger()
        evidence = _agreeing(ledger, seat_window_supply.seat_item(leg, "claude"))
        exception = (SimpleNamespace(kind=evidence["exception"], expiry=dt.datetime.fromisoformat(
            evidence["expiry"])) if evidence["exception"] else None)
        panel._window_note_route(SimpleNamespace(
            mode=evidence["mode"], exception=exception, code=None))
        seat_profiles.window_provider_start([leg, "-p", "review"])
        return "OK", "review\nAGREE"

    real_invoke = panel.invoke_board

    def invoke(board, artifact, **kwargs):
        if kwargs.get("review_authorization") is not outer:
            return real_invoke(board, artifact, **kwargs)
        # The launcher's call runs through the sanctioned protocol, which mints its own
        # authorization; the window's runtime is registered for that one too.
        run = panel._registered_window_board(outer)

        def inner_invoke(board_, artifact_, **inner_kwargs):
            inner["authorization"] = inner_kwargs["review_authorization"]
            with panel._WINDOW_BOARD_RUNS_LOCK:
                panel._WINDOW_BOARD_RUNS[id(inner["authorization"])] = run
            try:
                return real_invoke(board_, artifact_, **inner_kwargs)
            finally:
                with panel._WINDOW_BOARD_RUNS_LOCK:
                    panel._WINDOW_BOARD_RUNS.pop(id(inner["authorization"]), None)

        with monkeypatch.context() as patch:
            patch.setattr(panel, "invoke_board", inner_invoke)
            return invoke_sanctioned_board_control(
                board, artifact, spawn=leg_spawn, landing_tier="plan",
                president_invoke=kwargs["president_invoke"], max_concurrency=1)
    monkeypatch.setattr(panel, "invoke_board", invoke)

    outcome = _run_row(world, monkeypatch)
    (ledger,) = world.root.glob("window-ledger-claude-*.jsonl")
    return outcome, world, [json.loads(line) for line in ledger.read_text().splitlines()]


def _leg_record(world):
    (record,) = [value for value in (
        json.loads(path.read_text()) for path in world.root.glob("leg-*.json"))
        if value["vendor"] == "claude" and value["attempt_id"] != world.attempt]
    return record


def test_a_claude_window_verifies_from_its_real_board_leg(tmp_path, monkeypatch, claude_window):
    """From the first control launch to the kit's verifier, which reads the leg's own record."""
    outcome, world, ledger = _window(
        monkeypatch, tmp_path, claude_window, [INIT, *READ, said("read it"), GOOD])
    assert outcome["code"] == "window_review_required", outcome
    assert world.verify()["passed"] is True, world.verify()

    board = world.boards[-1]
    assert board.canonical and board.staged_read and board.window_leg == "claude"
    record = _leg_record(world)
    assert (record["exit_code"], record["outcome"]) == (0, "leg_execution_completed")
    assert (record["model_turn"], record["verdict"]) == (True, True)
    assert board.source_attempt == record["attempt_id"]

    items = [line["item"] for line in ledger if line["op"] == "dispatch"]
    assert items.count("subject") == 5  # four credentialed controls and the board leg
    assert items.count("claude_login_proof") == 1 and "claude_seat" not in items

    launch = json.loads((world.root / f"window-launch-{record['attempt_id']}.json").read_text())
    assert launch["launch"]["binding"]["image_sha256"] == hashlib.sha256(IMAGE).hexdigest()


@pytest.mark.parametrize("frames", [
    [INIT, GOOD], [INIT, *READ[:1], said("read it"), GOOD]], ids=["no-tool", "unanswered-tool"])
def test_a_claude_window_without_a_proven_read_does_not_pass(
        tmp_path, monkeypatch, claude_window, frames):
    """The same window; only what the CLI reported differs."""
    outcome, world, _ledger = _window(monkeypatch, tmp_path, claude_window, frames)
    board = world.boards[-1]
    assert board.canonical and not board.staged_read
    assert outcome["code"] == "window_reduction_unavailable"
    assert not list(world.root.glob("window-row-claude-*.json"))
