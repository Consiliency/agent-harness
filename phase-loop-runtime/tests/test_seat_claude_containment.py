"""SEATS CLAUDENET SL-2: a login that appears in the Claude seat (IF-0-CLAUDENET-3).

The reader runs here over the real in-seat helper, without its namespace. Then each transport
is entered through ``launch_jailed`` with a scripted CLI: a token in the output wins over a
login in the home, which wins over whatever the transport would have said itself.
"""

from __future__ import annotations

import contextlib
import contextvars
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    claude_seat_print, claude_seat_sdk as sdk, claude_seat_transport as ct, leg_detail_vocabulary,
    panel_invoker as pi, seat_claude_containment as containment, seat_jail, seat_route_contract,
    seat_uid)
from . import test_jailed_claude_broker_disposition as broker_fixtures
from . import test_seats_claude_print as print_fixtures

CODE = "claude_seat_token_refreshed_in_jail"
IN_OUTPUT = "claude_seat_token_in_output"
PLANTED = print_fixtures.TOKEN
CREDENTIAL = ".claude/.credentials.json"


# --------------------------------------------------------------------------------------
# The code.
# --------------------------------------------------------------------------------------

def test_the_code_is_a_security_code_that_nothing_folds_or_replaces():
    assert containment.REFRESHED_CODE == CODE
    assert seat_route_contract.OD10_CLASSES[CODE] == "security"
    assert CODE in pi._CLAUDE_CONTAINMENT_CODES
    assert CODE in leg_detail_vocabulary.HARNESS_DETAIL_CODES
    assert CODE in seat_jail.NOTICE_CODES
    assert "namespace" in seat_jail.NOTICES[CODE][2]
    assert CODE not in ct.CODES
    for name in ("DESCEND_CODES", "REMOTE_DESCEND_CODES", "CAPACITY_CODES"):
        assert CODE not in getattr(seat_route_contract, name)


def test_the_jail_digest_does_not_cover_the_check():
    """The profile must not import the module when it is loaded."""
    done = subprocess.run(
        [sys.executable, "-c", "import sys, phase_loop_runtime.seat_profiles\n"
         "print('phase_loop_runtime.seat_claude_containment' in sys.modules)"],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(Path(containment.__file__).parents[1])})
    assert done.stdout.strip() == "False", done.stderr


# --------------------------------------------------------------------------------------
# The reader.
# --------------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    """A seat home read by the real helper, started without the seat's namespace."""
    real = seat_uid.in_h_argv

    def argv(holder_pid, *args):
        command = list(real(holder_pid, *args))
        return command[command.index(next(
            item for item in command if os.path.basename(item).startswith("python"))):]

    monkeypatch.setattr(seat_uid, "in_h_argv", argv)
    (tmp_path / "home" / ".claude").mkdir(parents=True)
    return tmp_path / "home"


def test_a_home_without_a_login_is_clean(home):
    (home / ".claude" / ".claude.json").write_text("{}")
    assert containment.refreshed_in_jail(1, home) == ""
    (home / ".claude" / ".claude.json").unlink()
    (home / ".claude").rmdir()
    assert containment.refreshed_in_jail(1, home) == ""


@pytest.mark.parametrize("kind", [
    "file", "empty", "large", "directory", "link", "dangling", "linked_parent", "fifo"])
def test_an_entry_of_any_kind_is_a_login(home, tmp_path, kind):
    entry = home / CREDENTIAL
    if kind == "file":
        entry.write_text(json.dumps({"claudeAiOauth": {}}))
    elif kind == "empty":
        entry.touch()
    elif kind == "large":
        entry.write_bytes(b"x" * (containment._READ_CAP_BYTES + 1))
    elif kind == "directory":
        entry.mkdir()
    elif kind == "link":
        (tmp_path / "elsewhere").write_text("{}")
        entry.symlink_to(tmp_path / "elsewhere")
    elif kind == "dangling":
        entry.symlink_to(tmp_path / "nothing")
    elif kind == "fifo":
        os.mkfifo(entry)
    else:
        (tmp_path / "other").mkdir()
        entry.parent.rmdir()
        entry.parent.symlink_to(tmp_path / "other")
    # Only what was read is known to be a file; the reader refuses every other kind.
    state = "found" if kind in ("file", "empty") else "unchecked"
    assert containment.refreshed_in_jail(1, home) == state


@pytest.mark.parametrize("error", [
    seat_jail.UnsafeSeatObject(errno.EINVAL, "refused"), OSError(errno.ESRCH, "no holder"),
    subprocess.TimeoutExpired("read", 30), ValueError("unexpected")])
def test_a_check_that_cannot_run_is_no_clean_answer(monkeypatch, tmp_path, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(seat_uid, "read_in_h", fail)
    assert containment.refreshed_in_jail(1, tmp_path) == "unchecked"


def test_every_credential_path_is_read(monkeypatch, tmp_path):
    assert containment.CLAUDE_CREDENTIAL_FILES[0] == ".credentials.json"
    monkeypatch.setattr(containment, "CLAUDE_CREDENTIAL_FILES", (".credentials.json", "other"))
    seen = []

    def read(holder, root, path, cap):
        seen.append((holder, root, path))
        if path.endswith("other"):
            return b"{}"
        raise seat_uid.SeatObjectMissing(path)

    monkeypatch.setattr(seat_uid, "read_in_h", read)
    assert containment.refreshed_in_jail(7, tmp_path) == "found"
    assert seen == [(7, str(tmp_path), CREDENTIAL), (7, str(tmp_path), ".claude/other")]


# --------------------------------------------------------------------------------------
# The three transports.
# --------------------------------------------------------------------------------------

class World:
    """One prepared seat whose CLI and seat home are scripted."""

    def __init__(self, monkeypatch, tmp_path, transport):
        self.monkeypatch, self.tmp_path, self.transport = monkeypatch, tmp_path, transport
        self.login = False      # the CLI leaves a login file
        self.dead = False       # the seat's namespace is gone
        self.events, self.sink, self.evidence = [], [], {}
        jail = print_fixtures._jail()
        jail.pass_fds, jail.seat_ids = (), (1, 1)
        self.seat = SimpleNamespace(
            jail=jail, probe_jail=jail, token=PLANTED, notices=[], source="login", expires_at=None,
            holder_pid=77, seat_dir=tmp_path / "seat", review_dir=tmp_path / "review",
            sdk_prepared=object())
        self.home = str(tmp_path / "seat" / seat_jail.HOST_HOME_DIRNAME)
        monkeypatch.setattr(seat_uid, "read_in_h", self.read)
        monkeypatch.setattr(pi, "_cleanup_jailed_seat", self.cleanup)
        monkeypatch.setattr(pi, "_record_executable_dependency_evidence", lambda *a, **k: None)
        # `sdk` is registered but not admitted, so its module is handed over here.
        monkeypatch.setattr(ct, "transport_module",
                            {"print": claude_seat_print, "sdk": sdk}.get)

    def read(self, holder, root, path, cap, **_kwargs):
        if self.dead:
            raise seat_jail.UnsafeSeatObject(errno.EINVAL, "no holder")
        if path == CREDENTIAL:
            assert (holder, root) == (77, self.home)
            self.events.append("check")
            if self.login:
                return b"{}"
        raise seat_uid.SeatObjectMissing(path)

    def cleanup(self, seat, *, primary=None, snapshots=None):
        self.events.append("cleanup")
        self.primary = primary

    def launch(self, result="ok"):
        """``result``: ``ok``, ``token`` (in the output), ``failed``, ``timeout``,
        ``cancelled``, ``token_cancelled``, ``broken`` (an unexpected error) or
        ``token_broken``."""
        self._script(result)
        outcome = ct.launch_jailed(
            self.transport, self.seat, prove_login=lambda: None, timeout_s=60, backstop_s=60,
            model=None, effort=None, prompt="PROMPT", broker_evidence=self.evidence,
            failure_detail_sink=self.sink)
        return outcome[0], [item.template for item in self.sink]

    def _script(self, result):
        getattr(self, f"_script_{self.transport}")(result)

    def _raise(self, result):
        if result == "timeout":
            raise subprocess.TimeoutExpired("claude", 60)
        if result.endswith("cancelled"):
            raise pi._ReviewOperationCancelled("review_operation_cancelled")
        if result.endswith("broken"):
            raise RuntimeError("broken")

    def _script_print(self, result):
        def run(command, *, stdout_guard, **_kwargs):
            self.events.append("cli")
            session = command[command.index("--session-id") + 1]
            text = PLANTED.decode() if result.startswith("token") else print_fixtures.REVIEW
            stdout_guard(print_fixtures._lines(print_fixtures._init(session),
                                               print_fixtures._result(session, text)))
            self._raise(result)
            return pi._LegRun(1 if result == "failed" else 0, "", "")

        self.monkeypatch.setattr(pi, "_run_leg_with_liveness", run)

    def _script_sdk(self, result):
        verdict = {"ok": ("admitted", print_fixtures.REVIEW), "token": ("refused", IN_OUTPUT)}.get(
            result, ("refused", sdk.RESULT_UNPROVEN))
        violation = IN_OUTPUT if result.startswith("token_") else None
        bridge = SimpleNamespace(
            violation=violation, admission=SimpleNamespace(violation=None, evidence=dict),
            cli_eof=True, outcome=lambda returncode: verdict)

        def run(*_args, **_kwargs):
            self.events.append("cli")
            self._raise(result)
            return pi._LegRun(0, "", "")

        for name, value in {
                "still_current": lambda prepared: SimpleNamespace(install=object()),
                "SDKBridge": lambda **k: bridge, "worker_launch_spec": lambda install: object(),
                "frozen_options": lambda **k: {},
                "build_sdk_cli_argv": lambda *a, **k: ["/seat/bin/claude"]}.items():
            self.monkeypatch.setattr(sdk, name, value)
        self.monkeypatch.setattr(pi, sdk.PARENT_LEG_HELPER, run)

    def _script_tui(self, result):
        def run(**kwargs):
            self.events.append("cli")
            if result.startswith("token"):
                kwargs["pty_secret_found_sink"].append(True)
            if result != "timeout":
                self._raise(result)
            if result == "timeout":
                return 124, "", "timeout after 60s", ""
            return (1, "", "failed", "") if result == "failed" else (
                0, print_fixtures.REVIEW, "", "")

        self.monkeypatch.setattr(pi, "_run_claude_tui_session", run)


@pytest.fixture(params=ct.TRANSPORTS)
def world(request, monkeypatch, tmp_path):
    return World(monkeypatch, tmp_path, request.param)


def test_every_registered_transport_is_covered():
    assert set(ct.TRANSPORTS) == {"tui", "print", "sdk"}


def test_a_clean_run_is_the_transports_own_result(world, monkeypatch):
    assert world.launch() == ("OK", [])
    assert world.events == ["cli", "check", "cleanup"]
    assert not {"claude_seat_cleanup", "claude_seat_login"} & set(world.evidence)


@pytest.mark.parametrize("result", ["ok", "failed", "timeout", "cancelled"])
def test_a_login_in_the_home_ends_the_leg_however_the_cli_ended(world, monkeypatch, result):
    world.login = True
    assert world.launch(result) == ("DEGRADED", [CODE])
    assert world.events == ["cli", "check", "cleanup"]
    assert world.evidence["claude_seat_login"] == "found"
    if world.transport != "tui":
        assert world.evidence["claude_admission"] == {"outcome": "refused", "code": CODE}


@pytest.mark.parametrize("result", ["token", "token_cancelled"])
def test_a_token_in_the_output_wins(world, monkeypatch, result):
    world.login = True
    assert world.launch(result) == ("DEGRADED", [IN_OUTPUT])


@pytest.mark.parametrize("result", ["failed", "cancelled"])
def test_a_dead_namespace_gives_the_code_too(world, monkeypatch, result):
    world.dead = True
    assert world.launch(result) == ("DEGRADED", [CODE])
    assert world.evidence["claude_seat_login"] == "unchecked"


@pytest.mark.parametrize("lost", [0, 1], ids=["whole", "cut"])
def test_a_token_in_the_last_unfinished_line_wins_after_a_cancellation(
        monkeypatch, tmp_path, lost):
    """Written with JSON escapes, so the raw line does not show it."""
    world = World(monkeypatch, tmp_path, "print")
    world.login = True

    def run(command, *, stdout_guard, **_kwargs):
        session = command[command.index("--session-id") + 1]
        escaped = "".join(f"\\u{byte:04x}" for byte in PLANTED)
        line = json.dumps(print_fixtures._result(session, "MARK"))
        stdout_guard(print_fixtures._lines(print_fixtures._init(session))
                     + line.replace("MARK", escaped).encode()[:-lost or None])
        raise pi._ReviewOperationCancelled("review_operation_cancelled")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", run)
    world._script_print = lambda result: None
    assert world.launch("cancelled") == ("DEGRADED", [IN_OUTPUT])


@pytest.mark.parametrize("lost", [0, 2], ids=["whole", "cut"])
@pytest.mark.parametrize("ending", ["cancelled", "timeout"])
def test_a_token_in_the_sdks_last_unfinished_line_wins_too(monkeypatch, tmp_path, ending, lost):
    real_bridge = sdk.SDKBridge
    world = World(monkeypatch, tmp_path, "sdk")
    world.login = True
    world._script_sdk(ending)
    monkeypatch.setattr(sdk, "SDKBridge", real_bridge)
    escaped = "".join(f"\\u{byte:04x}" for byte in PLANTED)

    def run(*_args, bridge, **_kwargs):
        line = '{"type":"assistant","x":"' + escaped + '"}'
        bridge.cli_stdout(line.encode()[:-lost or None])
        world._raise(ending)

    monkeypatch.setattr(pi, sdk.PARENT_LEG_HELPER, run)
    world._script_sdk = lambda result: None
    assert world.launch(ending) == ("DEGRADED", [IN_OUTPUT])


def _teardown_that_fails(monkeypatch, real_cleanup):
    def close(jail):
        raise OSError(errno.EBADF, "close failed")

    monkeypatch.setattr(pi, "_cleanup_jailed_seat", real_cleanup)
    monkeypatch.setattr(seat_uid, "teardown_in_h", lambda *args, **kwargs: [])
    monkeypatch.setattr(seat_jail, "close_jail_fds", close)


REAL_CLEANUP = pi._cleanup_jailed_seat


@pytest.mark.parametrize("result, code", [
    ("ok", CODE), ("failed", CODE), ("timeout", CODE), ("cancelled", CODE), ("token", IN_OUTPUT)])
def test_a_failed_teardown_does_not_replace_the_code(world, monkeypatch, result, code):
    world.login = True
    _teardown_that_fails(monkeypatch, REAL_CLEANUP)
    assert world.launch(result) == ("DEGRADED", [code])
    # The error is only a note on an exception that nobody raises, so the evidence says it.
    assert world.evidence["claude_seat_cleanup"] == "failed"


def test_only_a_teardown_note_is_recorded():
    evidence, error = {}, OSError("x")
    for note, seen in (("another note", {}), ("jailed seat cleanup also failed: x",
                                              {"claude_seat_cleanup": "failed"})):
        error.add_note(note)
        containment.record_cleanup(evidence, error)
        assert evidence == seen
    containment.record_cleanup(None, error)


@pytest.mark.parametrize("transport", ["print", "sdk"])
def test_a_failed_teardown_after_a_leg_without_a_login_is_still_raised(
        monkeypatch, tmp_path, transport):
    world = World(monkeypatch, tmp_path, transport)
    _teardown_that_fails(monkeypatch, REAL_CLEANUP)
    with pytest.raises(OSError, match="close failed"):
        world.launch("ok")
    assert world.sink == [] and "claude_seat_cleanup" not in world.evidence
    # `sdk` has its result before the teardown, and the evidence keeps it.
    assert world.evidence.get("claude_admission") == (
        {"outcome": "admitted", "code": "none"} if transport == "sdk" else None)


def test_an_empty_sdk_review_is_recorded_beside_a_failed_teardown(monkeypatch, tmp_path):
    monkeypatch.setattr(print_fixtures, "REVIEW", " ")
    world = World(monkeypatch, tmp_path, "sdk")
    _teardown_that_fails(monkeypatch, REAL_CLEANUP)
    with pytest.raises(OSError, match="close failed"):
        world.launch("ok")
    assert [item.template for item in world.sink] == [sdk.RESULT_UNPROVEN]
    assert world.evidence["claude_admission"] == {
        "outcome": "refused", "code": sdk.RESULT_UNPROVEN}


@pytest.mark.parametrize("result, code", [("token", IN_OUTPUT), ("failed", sdk.RESULT_UNPROVEN)])
def test_a_refused_sdk_leg_is_recorded_beside_a_failed_teardown(
        monkeypatch, tmp_path, result, code):
    world = World(monkeypatch, tmp_path, "sdk")
    _teardown_that_fails(monkeypatch, REAL_CLEANUP)
    with pytest.raises(OSError, match="close failed"):
        world.launch(result)
    assert [item.template for item in world.sink] == [code]
    assert world.evidence["claude_admission"] == {"outcome": "refused", "code": code}


def _spawn(monkeypatch, tmp_path, transport, disposition, *, login):
    """``_default_spawn`` with a broker that ends the wait while the CLI still runs."""
    started = threading.Event()

    class Broker:
        def __init__(self, *args, **kwargs):
            self.evidence, self._cancel_event = {}, threading.Event()
            self._shutdown_disposition = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            result = []

            def serve():
                with contextlib.suppress(pi._ReviewOperationCancelled):
                    result.append(adapter.invoke())

            leg = threading.Thread(target=contextvars.copy_context().run, args=(serve,))
            leg.start()
            if disposition is not None:
                assert started.wait(10)
                self._shutdown_disposition = disposition
                adapter.cancel()
            leg.join(20)
            assert not leg.is_alive()
            if disposition is None:
                (status, text), = result
                return {"schema": "parent_unix_broker_v1", "status": status, "text": text}, {}
            self.evidence["broker_failure_disposition"] = disposition
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    broker_fixtures._patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=Broker)
    monkeypatch.setattr(ct, "resolve_jailed_claude_transport", lambda env=None: (transport, None))
    monkeypatch.setattr(pi, "_claude_sdk_preflight", lambda *args, **kwargs: object())
    world = World(monkeypatch, tmp_path, transport)
    world.login = login
    world._script("ok")
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *args, **kwargs: world.seat)
    # The scripted CLI stands in for the provider, not for the whole execution.
    monkeypatch.setattr(pi, "_has_injected_review_execution_seam", lambda **kwargs: False)
    name = {"tui": "_run_claude_tui_session", "print": "_run_leg_with_liveness",
            "sdk": sdk.PARENT_LEG_HELPER}[transport]
    scripted = getattr(pi, name)

    def run(*args, **kwargs):
        done = scripted(*args, **kwargs)
        started.set()
        for _ in range(500 if disposition is not None else 0):
            kwargs["quiescence_latch"].raise_if_set()
            time.sleep(0.02)
        return done

    monkeypatch.setattr(pi, name, run)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path)
    assert world.events == ["cli", "check", "cleanup"]
    return spawned[0], getattr(spawned[2], "template", spawned[2]) if len(spawned) > 2 else None


@pytest.mark.parametrize("disposition", [None, "deadline_exceeded", "operation_cancelled"])
@pytest.mark.parametrize("transport", ct.TRANSPORTS)
def test_the_code_survives_the_brokers_own_end(monkeypatch, tmp_path, transport, disposition):
    assert _spawn(monkeypatch, tmp_path, transport, disposition, login=True) == ("DEGRADED", CODE)


@pytest.mark.parametrize("transport, disposition, ending", [
    *((transport, disposition, ending) for transport in ("tui", "print")
      for disposition, ending in (
          ("deadline_exceeded", ("TIMEOUT", "claude leg deadline exceeded")),
          ("operation_cancelled", ("UNAVAILABLE", "review_operation_cancelled")))),
    *(("sdk", disposition, broker_fixtures._BROKER_FAILED[::2])
      for disposition in ("deadline_exceeded", "operation_cancelled"))])
def test_an_end_by_the_broker_without_a_login_is_as_before(
        monkeypatch, tmp_path, transport, disposition, ending):
    assert _spawn(monkeypatch, tmp_path, transport, disposition, login=False) == ending


def test_a_clean_cancellation_is_still_raised(world, monkeypatch):
    with pytest.raises(pi._ReviewOperationCancelled) as raised:
        world.launch("cancelled")
    assert world.events == ["cli", "check", "cleanup"]
    assert world.primary is raised.value


@pytest.fixture
def record():
    """The observations that the leg's record is made of."""
    observations = {"refusal": None}
    token = pi._EXEC_OBSERVATION.set(observations)
    yield observations
    pi._EXEC_OBSERVATION.reset(token)


@pytest.mark.parametrize("result, login, refusal", [
    ("broken", True, CODE), ("broken", False, None), ("token_broken", True, IN_OUTPUT)])
def test_an_unexpected_error_is_raised_after_the_teardown(world, record, result, login, refusal):
    """The error replaces the leg's result, so the evidence and the record name a found login."""
    world.login = login
    with pytest.raises(RuntimeError, match="broken"):
        world.launch(result)
    assert world.events == ["cli", "check", "cleanup"]
    assert world.evidence.get("claude_seat_login") == ("found" if login else None)
    assert record["refusal"] == refusal
    pi._note_exec_refusal(RuntimeError("broken"), "unknown")  # the leg's own, later ending
    assert record["refusal"] == (refusal or "RuntimeError")


def test_a_token_in_the_output_stays_the_records_reason(world, record):
    """A leg with a result names its own code; the found login does not get there first."""
    world.login = True
    assert world.launch("token") == ("DEGRADED", [IN_OUTPUT])
    assert record["refusal"] in (None, IN_OUTPUT)
    evidence, record["refusal"] = {}, None  # a token that only the leg's last reading finds
    containment.record_login(evidence, "found", None, token_seen=False)
    assert evidence == {"claude_seat_login": "found"} and record["refusal"] is None
    containment.record_login(evidence, "unchecked", None, token_seen=False)
    assert evidence == {"claude_seat_login": "unchecked"} and record["refusal"] is None


def test_the_teardown_runs_even_if_the_check_is_interrupted(world, monkeypatch):

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(containment, "check_after_launch", interrupted)
    with pytest.raises(KeyboardInterrupt):
        world.launch()
    assert world.events == ["cli", "cleanup"]


def test_an_sdk_time_limit_without_a_login_is_still_raised(monkeypatch, tmp_path):
    world = World(monkeypatch, tmp_path, "sdk")
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        world.launch("timeout")
    assert world.events == ["cli", "check", "cleanup"]
    assert world.primary is raised.value and world.sink == []


@pytest.mark.parametrize("transport", ["print", "sdk"])
def test_a_leg_that_started_nothing_is_not_checked(monkeypatch, tmp_path, transport):
    world = World(monkeypatch, tmp_path, transport)
    world.login = True
    cancel = threading.Event()
    cancel.set()
    assert {"print": claude_seat_print, "sdk": sdk}[transport].run_jailed(
        world.seat, timeout_s=1, backstop_s=1, model=None, effort=None, prompt="PROMPT",
        broker_evidence={}, failure_detail_sink=world.sink,
        review_monitor=SimpleNamespace(cancel=cancel)) == (
            "UNAVAILABLE", "review_operation_cancelled")
    assert world.events == ["cleanup"] and world.sink == []
