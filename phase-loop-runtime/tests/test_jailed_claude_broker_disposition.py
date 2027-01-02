"""Regression tests for jailed Claude broker disposition, cancellation, and containment.

Refs Consiliency/agent-harness#2473.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    governed_review,
    leg_detail_vocabulary,
    panel_invoker as pi,
    seat_credentials,
    seat_jail,
)
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_SEATS
from phase_loop_runtime.advisor_board.matrix import default_matrix
from phase_loop_runtime.advisor_board.schema import Board
from .harden_tdd_guard import invoke_sanctioned_board_control
from claude_seat_fakes import without_login


class _FakeJail:
    def __init__(self, tmp_path: Path) -> None:
        self.env = {"PATH": "/usr/bin:/bin", "HOME": "/seat/home"}
        self.profile_id = "claude-jailed-test"
        self.profile_digest = "a" * 64
        self.filter_digest = "b" * 64
        self.dependency_projection_digest = "c" * 64
        self.claude_code_version = "2.1.337"
        self.provider_path = "/usr/bin/claude"
        self.provider_argv0 = "/usr/bin/claude"
        self.qualification_key = "k" * 64
        self.bundle_fd = -1
        self._tmp = tmp_path

    def redacted_owner(self) -> list[str]:
        return ["bwrap", "--unshare-all"]


class _FakeSeat:
    def __init__(self, tmp_path: Path, *, token: bytes = b"sk-ant-oat01-TESTSECRETTOKENVALUE1234567890") -> None:
        self.seat_dir = tmp_path / "seat"
        (self.seat_dir / seat_jail.HOST_HOME_DIRNAME).mkdir(parents=True, exist_ok=True)
        (self.seat_dir / seat_jail.HOST_OUT_DIRNAME).mkdir(parents=True, exist_ok=True)
        self.holder_pid = os.getpid()
        self.token = token
        self.source = seat_credentials.SOURCE_LOGIN
        self.expires_at = time.time() + 3600.0
        self.jail = _FakeJail(tmp_path)
        self.probe_jail = _FakeJail(tmp_path)
        self.notices: list[str] = []


def _patch_jailed_seat_io(monkeypatch, *, transcript: bytes = b"", output: bytes = b"", output_unsafe: bool = False):
    cleaned: list[dict[str, object]] = []

    def fake_read(holder_pid, root, relpath, cap):
        if relpath == seat_jail.CLAUDE_OUTPUT_NAME:
            if output_unsafe:
                raise seat_jail.UnsafeSeatObject("symlink_output")
            return output
        return transcript

    def fake_cleanup(seat, *, snapshots=None, primary=None):
        cleaned.append({"seat": seat, "snapshots": snapshots, "primary": primary})
        if snapshots is not None and Path(snapshots).exists():
            import shutil

            shutil.rmtree(snapshots, ignore_errors=True)

    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(fake_read))
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", fake_cleanup)
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: ["/seat/bin/claude"])
    monkeypatch.setattr(pi, "_record_executable_dependency_evidence", lambda *a, **k: None)
    return cleaned


def _patch_jailed_claude_spawn_env(
    monkeypatch,
    tmp_path: Path,
    *,
    broker_cls=None,
    exec_fn=None,
    login_wait_fn=None,
    patch_auth: bool = True,
):
    """Stub host-environment plumbing around `_default_spawn('claude', ...)`."""
    monkeypatch.setattr(pi, "_gc_stale_panel_scratch", lambda: None)
    lease = SimpleNamespace(seat_id=7, release=lambda: None)
    route = SimpleNamespace(jailed=True, lease=lease)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (route, [], None))
    monkeypatch.setattr(pi, "_release_seat_route", lambda *a, **k: None)
    monkeypatch.setattr(pi._claude_seat_transport, "resolve_jailed_claude_transport", lambda env=None: ("tui", None))
    monkeypatch.setattr(pi, "_bind_route_qualification", lambda seat, route: seat)
    monkeypatch.setattr(pi._seat_uid, "holder_pid_from_prefix", lambda _p: os.getpid())
    monkeypatch.setattr(
        pi._seat_egress_proxy, "start_private_proxy",
        lambda **k: contextlib.nullcontext(SimpleNamespace(
            socket="fixture", proxy_url="http://127.0.0.1:3128", private_proxy_token=b"fixture")),
    )
    monkeypatch.setattr(pi._seat_egress_proxy, "egress_evidence", lambda _: {})
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network", lambda **k: contextlib.nullcontext(("fixture",)))
    monkeypatch.setattr(pi._sandbox_egress, "enforcement_report", lambda **k: {})
    monkeypatch.setattr(pi._sandbox_egress, "egress_required", lambda: False)
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)

    monkeypatch.setattr(
        pi._sandbox_policy,
        "select_sandbox_root",
        lambda **k: pi._sandbox_policy.SandboxRootChoice(host=None, path=k["fallback"], fell_back=False, reason=""),
    )
    if patch_auth:
        def staged(repo, review):
            tree = Path(review) / "pl-panel-stage-fixture"
            (tree / ".git").mkdir(parents=True, exist_ok=True)
            (tree / ".git/phase-loop-source-commit").write_text("c" * 40)
            return tree

        monkeypatch.setattr(pi._review_stage, "stage_review_tree", staged)
        monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
        monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
        monkeypatch.setattr(
            pi,
            "derive_review_leg_authorization",
            lambda *a, **k: SimpleNamespace(
                expires_monotonic_ns=time.monotonic_ns() + 10**12,
                staged_tree_sha256="a" * 64,
            ),
        )
        monkeypatch.setattr(
            pi,
            "_canonical_review_repo_authority",
            lambda _p: Path(_p) if _p is not None else tmp_path,
        )
    monkeypatch.setattr(pi, "harden_subscription_model", lambda leg, model, effort=None: model or "claude-opus-4-6")
    monkeypatch.setattr(pi, "_republish_jailed_claude_mode", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_ignored_override", lambda *a, **k: ())
    if login_wait_fn is None:
        monkeypatch.setattr(
            pi,
            "_await_claude_login",
            lambda *a, **k: seat_credentials.LoginWait(seat_credentials.LOGIN_READY, 0.0),
        )
    else:
        monkeypatch.setattr(pi, "_await_claude_login", login_wait_fn)
    monkeypatch.setattr(pi._seat_uid, "read_in_h", without_login(pi._seat_uid.read_in_h))
    fake_seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: fake_seat)
    monkeypatch.setattr(
        pi,
        "_jailed_claude_login_proof",
        lambda *a, **k: SimpleNamespace(as_evidence=lambda: {"claude_login_proven": True}),
    )
    if exec_fn is not None:
        monkeypatch.setattr(pi, "_exec_jailed_claude_leg", exec_fn)
    if broker_cls is not None:
        monkeypatch.setattr(pi, "ParentUnixBroker", broker_cls)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return fake_seat


def _pty_script_command(code: str) -> list[str]:
    return [sys.executable, "-u", "-c", code]


def _patch_real_pty_launch(monkeypatch, tmp_path: Path):
    """Launch the real Python script directly on the real PTY slave without bwrap."""
    def fake_launch_provider(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        return subprocess.Popen(
            list(command),
            cwd=tmp_path,
            env=dict(os.environ),
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            text=text,
            close_fds=close_fds,
            start_new_session=start_new_session,
        )

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)


def _load_retained_leg_record(state_root: Path, metadata: dict[str, object]) -> dict[str, object]:
    digest = metadata["record_digest"]
    for path in state_root.rglob("leg-*.json"):
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() == digest:
            return json.loads(raw.decode("utf-8"))
    raise AssertionError(f"retained leg_exec.v1 record with digest {digest} not found under {state_root}")


def test_vocabulary_includes_claude_deadline_and_excludes_from_notices():
    assert "claude leg deadline exceeded" in leg_detail_vocabulary.HARNESS_DETAIL_CODES
    assert "claude leg deadline exceeded" in leg_detail_vocabulary.RESERVED_DETAIL_VOCABULARY
    assert "claude leg deadline exceeded" not in seat_jail.NOTICE_CODES
    assert "claude leg deadline exceeded" in pi._HARNESS_DETAIL_CODES


def test_tui_startup_closed_latch_raises_cancelled_without_launching_tui(monkeypatch, tmp_path):
    latch = pi._ProviderQuiescenceLatch()
    latch.cancel()
    launched = []

    def fail_popen(*a, **k):
        launched.append(True)
        raise AssertionError("review TUI must not launch after latch cancel")

    monkeypatch.setattr(pi.subprocess, "Popen", fail_popen)
    obs = {
        "argv": ["claude", "auth", "status", "--json"],
        "returncode": 0,
        "exit_observed": True,
        "model_turn": None,
        "verdict": None,
        "vendor": "claude",
        "auth_state": "healthy",
        "auth_probed": True,
    }
    tok = pi._EXEC_OBSERVATION.set(obs)
    try:
        with pytest.raises(pi._ReviewOperationCancelled):
            pi._run_claude_tui_session(
                command=["/seat/bin/claude"],
                cwd=tmp_path,
                prompt="review",
                output_file=tmp_path / "out.txt",
                timeout_s=5,
                env=dict(os.environ),
                backstop_s=5,
                quiescence_latch=latch,
                seat_jail=_FakeJail(tmp_path),
            )
    finally:
        pi._EXEC_OBSERVATION.reset(tok)
    assert launched == [], "review TUI process must never launch on a closed latch"
    # Prior auth-probe actual exit is preserved by _note_exec_unlaunched.
    assert obs["returncode"] == 0


def test_tui_startup_quiescence_error_stays_fatal(monkeypatch, tmp_path):
    latch = pi._ProviderQuiescenceLatch()
    latch.trip(pi.ProviderProcessGroupQuiescenceError("prior group still alive"))
    with pytest.raises(pi.ProviderProcessGroupQuiescenceError, match="prior group still alive"):
        pi._run_claude_tui_session(
            command=["/seat/bin/claude"],
            cwd=tmp_path,
            prompt="review",
            output_file=tmp_path / "out.txt",
            timeout_s=5,
            env=dict(os.environ),
            backstop_s=5,
            quiescence_latch=latch,
            seat_jail=_FakeJail(tmp_path),
        )


def test_tui_startup_quiescence_error_survives_closing_the_terminal(monkeypatch, tmp_path):
    openpty, close, slave = os.openpty, os.close, []

    def pty():
        master, fd = openpty()
        slave.append(fd)
        return master, fd

    def close_then_fail(fd):
        close(fd)
        if slave and fd == slave[0]:
            slave.clear()
            raise OSError("terminal")

    def launch(*args, **kwargs):
        raise pi.ProviderProcessGroupQuiescenceError("check not proven gone")

    monkeypatch.setattr(os, "openpty", pty)
    monkeypatch.setattr(os, "close", close_then_fail)
    monkeypatch.setattr(pi, "launch_provider", launch)
    with pytest.raises(pi.ProviderProcessGroupQuiescenceError, match="check not proven gone"):
        pi._run_claude_tui_session(
            command=["/seat/bin/claude"], cwd=tmp_path, prompt="review", output_file=tmp_path / "out.txt",
            timeout_s=5, env=dict(os.environ), backstop_s=5, seat_jail=_FakeJail(tmp_path),
        )
    assert not slave


def test_early_post_proof_monitor_cancel_cleans_up_seat(monkeypatch, tmp_path):
    seat = _FakeSeat(tmp_path)
    cleaned = _patch_jailed_seat_io(monkeypatch)
    monitor = SimpleNamespace(cancel=threading.Event())
    monitor.cancel.set()
    sink: list[pi._LegFailure] = []
    obs = {"argv": [], "returncode": None, "model_turn": None, "verdict": None}
    tok = pi._EXEC_OBSERVATION.set(obs)
    try:
        status, text = pi._exec_jailed_claude_leg(
            seat, timeout_s=5, backstop_s=5, model=None, effort=None,
            prompt="p", broker_evidence={}, failure_detail_sink=sink,
            review_monitor=monitor,
        )
    finally:
        pi._EXEC_OBSERVATION.reset(tok)
    assert (status, text) == ("UNAVAILABLE", "")
    assert [f.template for f in sink] == ["review_operation_cancelled"]
    assert obs.get("refusal") == "review_operation_cancelled"
    assert len(cleaned) == 1 and cleaned[0]["seat"] is seat


@pytest.mark.parametrize("case", ["canonical_token", "canonical_unsafe", "pty_only_token", "clean_with_verdict"])
def test_normal_monitor_cancel_scans_canonical_file_and_raw_pty_before_teardown(monkeypatch, tmp_path, case):
    seat = _FakeSeat(tmp_path)
    transcript = b'{"type":"assistant","message":{"role":"assistant","content":"working"}}\n'
    output = b""
    output_unsafe = False
    if case == "canonical_token":
        output = b"review text " + seat.token + b"\nVERDICT: AGREE\n"
    elif case == "canonical_unsafe":
        output_unsafe = True
    elif case == "clean_with_verdict":
        output = b"review text\nVERDICT: AGREE\n"
    _patch_jailed_seat_io(monkeypatch, transcript=transcript, output=output, output_unsafe=output_unsafe)

    def fake_session(**kwargs):
        if case == "pty_only_token":
            assert kwargs["pty_secret_scanner"](b"raw pty " + seat.token)
            kwargs["pty_secret_found_sink"].append(True)
        return 1, "", pi._HarnessCode("review_operation_cancelled"), ""

    monkeypatch.setattr(pi, "_run_claude_tui_session", fake_session)
    sink: list[pi._LegFailure] = []
    evidence: dict[str, object] = {}
    obs = {"argv": [], "returncode": None, "model_turn": None, "verdict": None}
    tok = pi._EXEC_OBSERVATION.set(obs)
    try:
        status, text = pi._exec_jailed_claude_leg(
            seat, timeout_s=5, backstop_s=5, model=None, effort=None,
            prompt="p", broker_evidence=evidence, failure_detail_sink=sink,
        )
    finally:
        pi._EXEC_OBSERVATION.reset(tok)

    assert obs["model_turn"] is True
    if case in {"canonical_token", "pty_only_token"}:
        assert (status, text) == ("DEGRADED", "")
        assert [f.template for f in sink] == ["claude_seat_token_in_output"]
        assert "claude_transcript_sha256" not in evidence
    elif case == "canonical_unsafe":
        assert (status, text) == ("DEGRADED", "")
        assert [f.template for f in sink] == ["seat_sandbox_refused:output_unsafe"]
        assert "claude_transcript_sha256" not in evidence
    else:
        assert (status, text) == ("UNAVAILABLE", "")
        assert [f.template for f in sink] == ["review_operation_cancelled"]
        assert obs["verdict"] is True
        assert obs["refusal"] == "review_operation_cancelled"
        assert "claude_transcript_sha256" in evidence


@pytest.mark.parametrize("case", ["pty_only_token_after_file_finish", "canonical_token", "clean_unwind"])
def test_latch_unwind_scans_raw_pty_and_canonical_file_and_preserves_primary_cleanup(monkeypatch, tmp_path, case):
    seat = _FakeSeat(tmp_path)
    transcript = b'{"type":"assistant","message":{"role":"assistant","content":"turn"}}\n'
    output = (
        b"leaked " + seat.token + b"\nVERDICT: AGREE\n"
        if case == "canonical_token"
        else b"Review body.\nVERDICT: DISAGREE\n"
    )
    cleaned = _patch_jailed_seat_io(monkeypatch, transcript=transcript, output=output)

    def fake_session(**kwargs):
        # Simulate canonical-file _finish (empty tail) right before latch raises.
        kwargs["pending_result_sink"].append((0, "Review body.\nVERDICT: DISAGREE\n", pi._HarnessCode("claude_tui_file_output"), ""))
        if case == "pty_only_token_after_file_finish":
            assert kwargs["pty_secret_scanner"](b"banner " + seat.token)
            kwargs["pty_secret_found_sink"].append(True)
        raise pi._ReviewOperationCancelled("review_operation_cancelled")

    monkeypatch.setattr(pi, "_run_claude_tui_session", fake_session)
    sink: list[pi._LegFailure] = []
    evidence: dict[str, object] = {}
    obs = {"argv": ["claude"], "returncode": -15, "returncode_actual": True, "model_turn": None, "verdict": None}
    tok = pi._EXEC_OBSERVATION.set(obs)
    try:
        if case == "clean_unwind":
            with pytest.raises(pi._ReviewOperationCancelled) as exc_info:
                pi._exec_jailed_claude_leg(
                    seat, timeout_s=5, backstop_s=5, model=None, effort=None,
                    prompt="p", broker_evidence=evidence, failure_detail_sink=sink,
                )
            assert cleaned[0]["primary"] is exc_info.value
            assert obs["returncode"] == -15
            assert obs["model_turn"] is True
            assert obs["verdict"] is True
            assert "claude_transcript_sha256" in evidence
        else:
            status, text = pi._exec_jailed_claude_leg(
                seat, timeout_s=5, backstop_s=5, model=None, effort=None,
                prompt="p", broker_evidence=evidence, failure_detail_sink=sink,
            )
            assert (status, text) == ("DEGRADED", "")
            assert [f.template for f in sink] == ["claude_seat_token_in_output"]
            assert isinstance(cleaned[0]["primary"], pi._ReviewOperationCancelled)
            assert "claude_transcript_sha256" not in evidence
    finally:
        pi._EXEC_OBSERVATION.reset(tok)


def test_auth_probe_cancellation_still_surfaces_captured_token(monkeypatch, tmp_path):
    """Auth-probe cancellation scans captured output with zero ambient host credentials."""
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    caller_env = {"HOME": str(empty_home)}
    seat = _FakeSeat(tmp_path)
    cred = seat_credentials.SeatCredential(seat.token, seat.source, seat.expires_at)
    seat.login_snapshot = seat_credentials.ClaudeLoginSnapshot(
        credential=cred,
        subscription_proven=True,
        context_digest=seat_credentials.login_context_digest(caller_env),
    )
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    probe_called: list[bool] = []

    def fake_run_liveness(*args, stdout_guard=None, **kwargs):
        probe_called.append(True)
        stdout_guard(b"status output containing " + seat.token)
        raise pi._ReviewOperationCancelled("review_operation_cancelled")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_run_liveness)
    with pytest.raises(pi._claude_seat_transport.TransportRefused) as exc_info:
        pi._jailed_claude_login_proof(seat, caller_env=caller_env)
    assert probe_called == [True]
    assert exc_info.value.code == "claude_seat_token_in_output"


@pytest.mark.parametrize("exit_mode", ["sigterm_neg15", "bwrap_pos143"])
def test_real_pty_broker_deadline_interrupts_live_tui_maps_to_timeout(monkeypatch, tmp_path, exit_mode):
    """Broker deadline fires while real PTY child is still running -> TIMEOUT / claude leg deadline exceeded."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    started = tmp_path / "started"
    if exit_mode == "bwrap_pos143":
        # Emulate bubblewrap surfacing payload SIGTERM as positive exit code 143 (128+15).
        cmd = _pty_script_command(
            "import pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))\n"
            f"pathlib.Path({str(started)!r}).write_text('1')\n"
            "print('ready', flush=True)\n"
            "time.sleep(30)\n"
        )
    else:
        cmd = _pty_script_command(
            f"import pathlib, time; pathlib.Path({str(started)!r}).write_text('1'); print('ready', flush=True); time.sleep(30)"
        )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class RaceBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            result_box: dict[str, object] = {}

            def worker():
                try:
                    result_box["res"] = adapter.invoke()
                except BaseException as exc:
                    result_box["exc"] = exc

            t = threading.Thread(target=worker)
            t.start()
            deadline = time.monotonic() + 5.0
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert started.exists()
            self._shutdown_disposition = "deadline_exceeded"
            adapter.cancel()
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=RaceBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)

    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[0] == "TIMEOUT"
    assert spawned[1] == ""
    assert isinstance(spawned[2], pi._LegFailure)
    assert spawned[2].template == "claude leg deadline exceeded"
    assert "claude leg deadline exceeded" not in spawned.seat_notices
    meta = spawned.leg_exec_metadata
    assert meta is not None
    assert meta["recorded_refusal"] == "claude leg deadline exceeded"


@pytest.mark.parametrize(
    "ordering",
    [
        "broker_sigterm_during_eof_wait",
        "independent_sigterm_before_cancel",
        "independent_sigterm_after_eof_wait_before_cancel",
        "independent_rc1_eof_before_cancel",
    ],
)
def test_real_pty_eof_vs_broker_deadline_orderings(monkeypatch, tmp_path, ordering):
    """Real PTY wrapper regressions covering all 4 EOF vs broker-deadline orderings."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    eof_flag = tmp_path / "eof_closed"
    exited_flag = tmp_path / "self_sigterm"

    if ordering == "broker_sigterm_during_eof_wait":
        # Close stdio/PTY slave immediately (triggering PTY EOF) while wrapper stays alive.
        code = (
            "import os, pathlib, time\n"
            "for fd in (0, 1, 2):\n"
            "    try: os.close(fd)\n"
            "    except OSError: pass\n"
            f"pathlib.Path({str(eof_flag)!r}).write_text('1')\n"
            "time.sleep(30)\n"
        )
    elif ordering == "independent_sigterm_before_cancel":
        # Close PTY slave, then immediately terminate self with SIGTERM before cancel().
        code = (
            "import os, pathlib, signal\n"
            "for fd in (0, 1, 2):\n"
            "    try: os.close(fd)\n"
            "    except OSError: pass\n"
            f"pathlib.Path({str(eof_flag)!r}).write_text('1')\n"
            "os.kill(os.getpid(), signal.SIGTERM)\n"
        )
    elif ordering == "independent_sigterm_after_eof_wait_before_cancel":
        # Close PTY slave, wait until after wait_post_terminal expires (we patch timeout to 0.15s),
        # then self-SIGTERM before cancel() begins.
        code = (
            "import os, pathlib, signal, time\n"
            "for fd in (0, 1, 2):\n"
            "    try: os.close(fd)\n"
            "    except OSError: pass\n"
            f"pathlib.Path({str(eof_flag)!r}).write_text('1')\n"
            "time.sleep(0.35)\n"
            f"pathlib.Path({str(exited_flag)!r}).write_text('1')\n"
            "os.kill(os.getpid(), signal.SIGTERM)\n"
        )
    else:
        # Independent rc=1 exit after PTY EOF.
        code = (
            "import os, pathlib, sys\n"
            "for fd in (0, 1, 2):\n"
            "    try: os.close(fd)\n"
            "    except OSError: pass\n"
            f"pathlib.Path({str(eof_flag)!r}).write_text('1')\n"
            "sys.exit(1)\n"
        )

    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: _pty_script_command(code))

    orig_wait = pi._ProviderQuiescenceLatch.wait_post_terminal
    wait_entered = threading.Event()
    wait_finished = threading.Event()
    allow_snapshot = threading.Event()

    def wrapped_wait(self, proc, *, timeout_s=2.0):
        wait_entered.set()
        effective_timeout = 0.15 if ordering == "independent_sigterm_after_eof_wait_before_cancel" else timeout_s
        try:
            return orig_wait(self, proc, timeout_s=effective_timeout)
        finally:
            wait_finished.set()
            if ordering == "independent_sigterm_after_eof_wait_before_cancel":
                allow_snapshot.wait(timeout=5.0)

    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "wait_post_terminal", wrapped_wait)

    class EofRaceBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            done = threading.Event()
            box: dict[str, object] = {}

            def worker():
                try:
                    box["res"] = adapter.invoke()
                except BaseException as exc:
                    box["exc"] = exc
                finally:
                    done.set()

            t = threading.Thread(target=worker)
            t.start()
            if ordering == "broker_sigterm_during_eof_wait":
                assert wait_entered.wait(timeout=5.0)
                time.sleep(0.05)
                self._shutdown_disposition = "deadline_exceeded"
                adapter.cancel()
            elif ordering == "independent_sigterm_after_eof_wait_before_cancel":
                assert wait_finished.wait(timeout=5.0)
                deadline = time.monotonic() + 5.0
                while not exited_flag.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert exited_flag.exists()
                time.sleep(0.1)  # ensure child actually died from SIGTERM before cancel()
                self._shutdown_disposition = "deadline_exceeded"
                adapter.cancel()
                allow_snapshot.set()
            else:
                assert done.wait(timeout=5.0)
                self._shutdown_disposition = "deadline_exceeded"
                adapter.cancel()
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=EofRaceBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)

    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[0] == "DEGRADED"
    assert spawned[1] == ""
    assert isinstance(spawned[2], pi._LegFailure)
    record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)

    if ordering == "broker_sigterm_during_eof_wait":
        assert spawned[2].template == "claude_tui_pty_eof_no_output"
        assert record["exit_code"] == (-signal.SIGKILL if os.name != "nt" else -signal.SIGTERM)
    elif ordering in {"independent_sigterm_before_cancel", "independent_sigterm_after_eof_wait_before_cancel"}:
        assert spawned[2].template == "signal 15"
        assert record["exit_code"] == -signal.SIGTERM
    else:
        assert spawned[2].template == "claude_tui_pty_eof_no_output"
        assert record["exit_code"] == 1


def _wait_zombie(pid: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if ") Z " in Path(f"/proc/{pid}/stat").read_text():
                return
        except OSError:
            return
        time.sleep(0.01)


def test_real_pty_mid_reap_serialization_preserves_independent_sigterm(tmp_path):
    """Pausing BEFORE Popen._handle_exitstatus publishes returncode (while _waitpid_lock is held)
    proves cancel() blocks on _condition instead of seeing poll() == None."""
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen(
            [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"],
            start_new_session=True,
        ),
        attributed=True,
    )
    won, _ = latch.record_terminal_before_cancel(proc)
    assert won is True
    _wait_zombie(proc.pid)

    orig_handle = proc._handle_exitstatus
    in_reap = threading.Event()
    release_reap = threading.Event()

    def paused_handle_exitstatus(sts, *args, **kwargs):
        # At this exact point, Popen._waitpid_lock is held and proc.returncode is STILL None.
        assert proc.returncode is None
        in_reap.set()
        release_reap.wait(timeout=5.0)
        return orig_handle(sts, *args, **kwargs)

    proc._handle_exitstatus = paused_handle_exitstatus  # type: ignore[method-assign]
    cancel_done = threading.Event()
    wait_res: list[int | None] = []

    def waiter():
        wait_res.append(latch.wait_post_terminal(proc, timeout_s=2.0))

    def canceller():
        assert in_reap.wait(timeout=5.0)
        latch.cancel()
        cancel_done.set()

    wt = threading.Thread(target=waiter)
    ct = threading.Thread(target=canceller)
    wt.start()
    ct.start()
    assert in_reap.wait(timeout=5.0)
    # Unsynchronized poll() WOULD see None right now because _waitpid_lock is held;
    # cancel() must block on _condition until returncode=-15 is published.
    assert proc.returncode is None
    time.sleep(0.05)
    assert not cancel_done.is_set()
    release_reap.set()
    wt.join(timeout=5.0)
    ct.join(timeout=5.0)
    assert wait_res == [-signal.SIGTERM]
    final_rc, signaled = latch.snapshot_post_terminal_exit(proc)
    assert final_rc == -signal.SIGTERM
    assert signaled is False
    assert latch.interrupted_process(proc) is False
    latch.release(proc)


def test_real_pty_normal_poll_mid_reap_preserves_independent_sigterm_over_deadline(monkeypatch, tmp_path):
    """Normal TUI poll (non-EOF) pausing mid-reap before publishing -15 must serialize with cancel()
    and preserve DEGRADED / signal 15 instead of misclassifying as broker deadline TIMEOUT."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    in_reap = threading.Event()
    release_reap = threading.Event()
    child_holder: list[subprocess.Popen[bytes]] = []

    def hooked_launch(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        p = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
            close_fds=close_fds, start_new_session=start_new_session,
        )
        child_holder.append(p)
        orig_handle = p._handle_exitstatus

        def paused_handle(sts, *a, **kw):
            if not in_reap.is_set():
                assert p.returncode is None
                in_reap.set()
                release_reap.wait(timeout=5.0)
            return orig_handle(sts, *a, **kw)

        p._handle_exitstatus = paused_handle  # type: ignore[method-assign]
        return p

    monkeypatch.setattr(pi, "launch_provider", hooked_launch)
    monkeypatch.setattr(pi, "_require_launch_proof", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    # Fork a tiny child that keeps the PTY slave open briefly so the leader's independent
    # SIGTERM exit is observed by the normal TUI poll (not PTY EOF).
    cmd = _pty_script_command(
        "import os, signal, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    time.sleep(0.6)\n"
        "    os._exit(0)\n"
        "print('ready', flush=True)\n"
        "time.sleep(0.08)\n"
        "os.kill(os.getpid(), signal.SIGTERM)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class NormalPollRaceBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            t = threading.Thread(target=adapter.invoke)
            t.start()
            assert in_reap.wait(timeout=5.0), "normal TUI poll did not enter mid-reap"
            cancel_done = threading.Event()

            def fire_deadline():
                self._shutdown_disposition = "deadline_exceeded"
                adapter.cancel()
                cancel_done.set()

            ct = threading.Thread(target=fire_deadline)
            ct.start()
            time.sleep(0.05)
            # cancel() must be blocked behind the mid-reap poll on _condition.
            assert not cancel_done.is_set()
            release_reap.set()
            ct.join(timeout=5.0)
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=NormalPollRaceBroker)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[0] == "DEGRADED"
    assert spawned[1] == ""
    assert spawned[2].template == "signal 15"
    record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
    assert record["exit_code"] == -signal.SIGTERM


def test_real_pty_independent_sigterm_in_cancel_gap_before_terminator_preserves_signal_15(monkeypatch, tmp_path):
    """Even if a post-EOF wrapper independently exits via SIGTERM AFTER cancel()'s poll and
    anchor check and immediately BEFORE signal delivery (os.killpg), the kernel locks the
    exit status at -15 (!= -9), so snapshot_post_terminal_exit returns (-15, False) and EOF
    classification preserves DEGRADED / signal 15 (not claude_tui_pty_eof_no_output)."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    eof_sent = tmp_path / "eof_sent"
    self_kill_trigger = tmp_path / "self_kill"
    injected_gap = [False]
    orig_killpg = pi.os.killpg

    def gap_killpg(pgid, sig):
        if sig == signal.SIGKILL and not injected_gap[0]:
            injected_gap[0] = True
            # Wrapper is alive past pre_rc poll and os.getpgid anchor check; force its
            # independent SIGTERM exit right before SIGKILL delivery.
            self_kill_trigger.write_text("1")
            _wait_zombie(pgid)
        return orig_killpg(pgid, sig)

    monkeypatch.setattr(pi.os, "killpg", gap_killpg)
    cmd = _pty_script_command(
        "import os, pathlib, signal, time\n"
        "for fd in (0, 1, 2):\n"
        "    os.close(fd)\n"
        f"pathlib.Path({str(eof_sent)!r}).write_text('1')\n"
        f"while not pathlib.Path({str(self_kill_trigger)!r}).exists():\n"
        "    time.sleep(0.01)\n"
        "os.kill(os.getpid(), signal.SIGTERM)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class GapCancelBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            t = threading.Thread(target=adapter.invoke)
            t.start()
            deadline = time.monotonic() + 5.0
            while not eof_sent.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert eof_sent.exists()
            time.sleep(0.15)  # let EOF branch record terminal_before_cancel and enter wait_post_terminal
            self._shutdown_disposition = "deadline_exceeded"
            adapter.cancel()
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=GapCancelBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert injected_gap == [True]
    assert spawned[0] == "DEGRADED"
    assert spawned[1] == ""
    assert spawned[2].template == "signal 15"
    record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
    assert record["exit_code"] == -signal.SIGTERM


def test_tui_teardown_mid_reap_serialized_with_cancel_never_marks_interrupted(tmp_path):
    """TUI finally teardown claims _terminating_proc_ids through terminate_process(); pausing
    teardown inside _handle_exitstatus before returncode assignment blocks cancel() so an
    already-exited child is never marked interrupted."""
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen(
            [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"],
            start_new_session=True,
        ),
        attributed=True,
    )
    _wait_zombie(proc.pid)
    orig_handle = proc._handle_exitstatus
    in_teardown_reap = threading.Event()
    release_teardown = threading.Event()

    def paused_handle(sts, *args, **kwargs):
        if not in_teardown_reap.is_set():
            assert proc.returncode is None
            in_teardown_reap.set()
            release_teardown.wait(timeout=5.0)
        return orig_handle(sts, *args, **kwargs)

    proc._handle_exitstatus = paused_handle  # type: ignore[method-assign]
    cancel_done = threading.Event()

    t_teardown = threading.Thread(target=lambda: latch.terminate_process(proc))
    t_cancel = threading.Thread(target=lambda: (in_teardown_reap.wait(timeout=5.0), latch.cancel(), cancel_done.set()))
    t_teardown.start()
    t_cancel.start()
    assert in_teardown_reap.wait(timeout=5.0)
    time.sleep(0.05)
    assert not cancel_done.is_set()
    release_teardown.set()
    t_teardown.join(timeout=5.0)
    t_cancel.join(timeout=5.0)
    assert not t_teardown.is_alive() and not t_cancel.is_alive()
    assert proc.returncode == -signal.SIGTERM
    assert latch.interrupted_process(proc) is False
    latch.release(proc)


def test_fatal_cancel_does_not_strand_sibling_waiters(monkeypatch, tmp_path):
    """If the first registered process raises ProviderProcessGroupQuiescenceError during
    cancel(), sibling processes must not remain stranded in _terminating_proc_ids."""
    latch = pi._ProviderQuiescenceLatch()
    proc1 = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    proc2 = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    real_terminate = pi._terminate_process_group
    real_wait_group = pi._wait_for_process_group_exit
    failed_once = [False]

    def fail_first_wait(proc, *, pgid, timeout):
        if proc is proc1 and not failed_once[0]:
            failed_once[0] = True
            return False
        return real_wait_group(proc, pgid=pgid, timeout=timeout)

    monkeypatch.setattr(pi, "_wait_for_process_group_exit", fail_first_wait)
    try:
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError, match="did not terminate"):
            latch.cancel()
        assert latch._terminating_proc_ids == set()
        # Sibling waiters must return immediately instead of deadlocking on a stale terminating ID.
        done = threading.Event()

        def query_sibling():
            latch.poll_process(proc2)
            latch.snapshot_post_terminal_exit(proc2)
            latch.interrupted_process(proc2)
            done.set()

        qt = threading.Thread(target=query_sibling)
        qt.start()
        assert done.wait(timeout=2.0), "sibling waiters were stranded after fatal cancel()"
        qt.join(timeout=2.0)
    finally:
        orig_killpg = pi.os.killpg
        _cleanup_unreaped_group(proc1, orig_killpg)
        _cleanup_unreaped_group(proc2, orig_killpg)


def test_cancel_skips_sibling_released_during_earlier_termination(monkeypatch, tmp_path):
    """If a sibling process finishes and is deregistered via release() while cancel() is
    terminating an earlier process, cancel() must never signal or invoke the terminator on
    the released process group."""
    latch = pi._ProviderQuiescenceLatch()
    proc1 = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    proc2 = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(0)"], start_new_session=True),
        attributed=True,
    )
    proc2.wait(timeout=5.0)
    real_terminate = pi._terminate_process_group
    orig_killpg = pi.os.killpg
    signaled_pgids: list[int] = []
    terminated_pids: list[int] = []

    def spy_killpg(pgid, sig):
        if sig != 0:
            signaled_pgids.append(pgid)
            if pgid == proc1.pid:
                latch.release(proc2)
        return orig_killpg(pgid, sig)

    def spy_terminate(proc, *args, **kwargs):
        terminated_pids.append(proc.pid)
        return real_terminate(proc, *args, **kwargs)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi, "_terminate_process_group", spy_terminate)
    try:
        latch.cancel()
        assert proc1.pid in signaled_pgids
        assert proc2.pid not in signaled_pgids, "cancel() signaled a released process group"
        assert proc2.pid not in terminated_pids, "cancel() invoked terminator on a released process group"
    finally:
        _cleanup_unreaped_group(proc1, orig_killpg)
        _cleanup_unreaped_group(proc2, orig_killpg)


@pytest.mark.parametrize("phase", ["post_eof", "pre_eof"])
def test_independent_sigkill_before_second_poll_not_attributed_to_broker(monkeypatch, tmp_path, phase):
    """If a child independently dies via SIGKILL (-9) after cancel()'s pre_rc poll and before
    the pre-signal poll inside cancel(), os.killpg is never called and neither
    signaled_post_terminal nor interrupted_live is set."""
    latch = pi._ProviderQuiescenceLatch()
    kill_trigger = tmp_path / f"kill_now_{phase}"
    proc = latch.launch(
        lambda: subprocess.Popen(
            [
                sys.executable, "-c",
                f"import os, pathlib, signal, time\n"
                f"while not pathlib.Path({str(kill_trigger)!r}).exists():\n"
                f"    time.sleep(0.01)\n"
                f"os.kill(os.getpid(), signal.SIGKILL)\n",
            ],
            start_new_session=True,
        ),
        attributed=True,
    )
    if phase == "post_eof":
        won, pre_rc = latch.record_terminal_before_cancel(proc)
        assert won is True and pre_rc is None

    orig_getpgid = pi.os.getpgid
    orig_killpg = pi.os.killpg
    killed_independently = [False]
    broker_killpg_called = [False]

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            broker_killpg_called[0] = True
        return orig_killpg(pgid, sig)

    def hook_getpgid(pid):
        pgid = orig_getpgid(pid)
        if pid == proc.pid and not killed_independently[0]:
            killed_independently[0] = True
            kill_trigger.write_text("1")
            _wait_zombie(proc.pid)
        return pgid

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi.os, "getpgid", hook_getpgid)
    latch.cancel()
    assert killed_independently == [True]
    assert broker_killpg_called == [False]
    final_rc, signaled = latch.snapshot_post_terminal_exit(proc)
    assert final_rc == -signal.SIGKILL
    assert signaled is False
    assert latch.interrupted_process(proc) is False
    latch.release(proc)


def test_cancel_never_signals_pgid_after_leader_reap(monkeypatch, tmp_path):
    """cancel() must signal the process group atomically BEFORE reaping the leader and never
    send any subsequent signal to the numeric PGID after the leader has been reaped (even if
    the kernel immediately recycles the PGID)."""
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    orig_killpg = pi.os.killpg
    signals_after_reap: list[tuple[int, int]] = []
    signals_before_reap: list[tuple[int, int]] = []

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            if proc.returncode is not None:
                signals_after_reap.append((pgid, sig))
            else:
                signals_before_reap.append((pgid, sig))
        return orig_killpg(pgid, sig)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    latch.cancel()
    assert signals_before_reap == [(proc.pid, signal.SIGKILL)]
    assert signals_after_reap == []
    assert proc.returncode == -signal.SIGKILL
    assert latch.interrupted_process(proc) is True
    latch.release(proc)


def _set_fixture_cgroup_events(path: Path, populated: int) -> None:
    """Update a regular-file cgroup.events fixture in place without O_TRUNC so
    concurrent pread() calls never observe a transient empty/malformed file."""
    data = f"populated {populated}\n".encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        os.pwrite(fd, data, 0)
    finally:
        os.close(fd)


def _cleanup_unreaped_group(proc: subprocess.Popen[bytes], orig_killpg) -> None:
    """Signal proc's process group ONLY while proc is still unreaped (kernel-pinned)."""
    if proc.returncode is None and proc.poll() is None:
        try:
            orig_killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.returncode is None:
        proc.wait(timeout=5.0)


@pytest.mark.parametrize("with_proof", [False, True])
def test_cancel_timeout_after_leader_reap_never_resignals_numeric_pgid(monkeypatch, tmp_path, with_proof):
    """If _wait_for_process_group_exit times out after reaping the leader (e.g. simulated
    PGID reuse), neither proof-backed cgroup cleanup nor trip() may signal the reaped
    numeric PGID again."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    proof = None
    proof_killed: list[bool] = []
    if with_proof:
        events = tmp_path / "cgroup.events"
        _set_fixture_cgroup_events(events, 1)
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r5")
        orig_proof_kill = proof.kill

        def fake_proof_kill(deadline):
            proof_killed.append(True)
            return orig_proof_kill(deadline)

        proof.kill = fake_proof_kill  # type: ignore[method-assign]
        tp.attach(proc, proof)

    orig_killpg = pi.os.killpg
    signals_after_reap: list[tuple[int, int]] = []
    all_signals: list[tuple[int, int]] = []

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            all_signals.append((pgid, sig))
            if proc.returncode is not None:
                signals_after_reap.append((pgid, sig))
        return orig_killpg(pgid, sig)

    # Simulate _wait_for_process_group_exit reaping the leader and then timing out
    # (as if the numeric PGID were immediately reused by an unrelated group).
    def reap_then_timeout(p, *, pgid, timeout):
        p.wait(timeout=5.0)
        assert p.returncode is not None
        return False

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi, "_wait_for_process_group_exit", reap_then_timeout)
    monkeypatch.setattr(pi, "_PROCESS_GROUP_KILL_GRACE_S", 0.05)
    try:
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch.cancel()
        assert latch.is_set() is True
        # Subsequent TUI finalizer terminate_process() and a later trip() must ALSO never
        # re-signal the reaped numeric PGID (only cgroup/proof kill if proofed).
        if with_proof:
            with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
                latch.terminate_process(proc)
        else:
            latch.terminate_process(proc)
        latch.trip(pi.ProviderProcessGroupQuiescenceError("later trip"))
        assert signals_after_reap == [], f"re-signaled numeric PGID after leader reap: {signals_after_reap}"
        if with_proof:
            assert all_signals == [], f"cgroup-proofed cancel signaled numeric PGID: {all_signals}"
            assert len(proof_killed) >= 2
    finally:
        if proof is not None:
            proof.close()
        _cleanup_unreaped_group(proc, orig_killpg)


def test_trip_concurrent_with_cancel_claims_teardown_and_never_resignals_reaped_pgid(monkeypatch, tmp_path):
    """trip() must route through terminate_process() so a concurrent trip() waits for
    cancel()'s per-process teardown claim, observes _cancel_reaped_proc_ids, and never
    signals the numeric PGID after cancel() has reaped the leader."""
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    in_wait = threading.Event()
    release_wait = threading.Event()
    orig_killpg = pi.os.killpg
    signals_after_reap: list[tuple[int, int]] = []

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0 and proc.returncode is not None:
            signals_after_reap.append((pgid, sig))
        return orig_killpg(pgid, sig)

    def paused_wait(p, *, pgid, timeout):
        p.wait(timeout=5.0)
        assert p.returncode is not None
        in_wait.set()
        release_wait.wait(timeout=5.0)
        return True

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi, "_wait_for_process_group_exit", paused_wait)
    t_cancel = threading.Thread(target=latch.cancel)
    trip_done = threading.Event()
    t_trip = threading.Thread(
        target=lambda: (
            in_wait.wait(timeout=5.0),
            latch.trip(pi.ProviderProcessGroupQuiescenceError("concurrent trip")),
            trip_done.set(),
        )
    )
    t_cancel.start()
    t_trip.start()
    assert in_wait.wait(timeout=5.0)
    time.sleep(0.05)
    # trip() must be blocked behind cancel()'s per-process teardown claim.
    assert not trip_done.is_set()
    release_wait.set()
    t_cancel.join(timeout=5.0)
    t_trip.join(timeout=5.0)
    assert not t_cancel.is_alive() and not t_trip.is_alive()
    assert signals_after_reap == []


@pytest.mark.parametrize(
    "fallback_outcome",
    ["succeeds", "fails_and_trips", "independent_sigterm_right_before_fallback_kill"],
)
def test_cancel_killpg_permission_error_falls_through_to_group_cleanup_and_trips(
    monkeypatch, tmp_path, fallback_outcome,
):
    """An OSError (e.g. PermissionError) from os.killpg in cancel() falls back directly to
    leader SIGKILL (-9) while unreaped: successful fallback attributes the live interruption
    without ever sending SIGTERM or re-signaling after reap; failed fallback trips the latch;
    and an independent SIGTERM right before fallback os.kill() delivers SIGKILL preserves
    -15 with zero broker attribution."""
    latch = pi._ProviderQuiescenceLatch()
    self_sigterm = tmp_path / f"self_term_{fallback_outcome}"
    if fallback_outcome == "independent_sigterm_right_before_fallback_kill":
        proc = latch.launch(
            lambda: subprocess.Popen(
                [
                    sys.executable, "-c",
                    f"import os, pathlib, signal, time\n"
                    f"while not pathlib.Path({str(self_sigterm)!r}).exists():\n"
                    f"    time.sleep(0.01)\n"
                    f"os.kill(os.getpid(), signal.SIGTERM)\n",
                ],
                start_new_session=True,
            ),
            attributed=True,
        )
    else:
        proc = latch.launch(
            lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
            attributed=True,
        )
    orig_killpg = pi.os.killpg
    orig_kill = pi.os.kill
    real_terminate = pi._terminate_process_group
    injected_perm = [False]
    fallback_kill_called = [False]
    sigterm_sent: list[int] = []

    def perm_err_killpg(pgid, sig):
        if pgid == proc.pid and sig == signal.SIGTERM:
            sigterm_sent.append(pgid)
        if pgid == proc.pid and sig == signal.SIGKILL and not injected_perm[0]:
            injected_perm[0] = True
            raise PermissionError("injected EPERM")
        return orig_killpg(pgid, sig)

    def hooked_kill(pid, sig):
        if pid == proc.pid and sig == signal.SIGKILL:
            fallback_kill_called[0] = True
            if fallback_outcome == "fails_and_trips":
                raise PermissionError("injected EPERM on leader kill")
            if fallback_outcome == "independent_sigterm_right_before_fallback_kill":
                # Leader is alive past the fallback's proc.poll() is None; force independent
                # SIGTERM right before fallback SIGKILL enters the kernel.
                self_sigterm.write_text("1")
                _wait_zombie(pid)
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi.os, "killpg", perm_err_killpg)
    monkeypatch.setattr(pi.os, "kill", hooked_kill)
    monkeypatch.setattr(pi, "_PROCESS_GROUP_KILL_GRACE_S", 0.05)
    try:
        if fallback_outcome == "succeeds":
            latch.cancel()
            assert injected_perm == [True]
            assert fallback_kill_called == [True]
            assert sigterm_sent == []
            assert proc.poll() == -signal.SIGKILL
            assert latch.interrupted_process(proc) is True
            assert id(proc) in latch._cancel_reaped_proc_ids
            assert latch._terminating_proc_ids == set()
        elif fallback_outcome == "independent_sigterm_right_before_fallback_kill":
            latch.cancel()
            assert injected_perm == [True]
            assert fallback_kill_called == [True]
            assert sigterm_sent == []
            assert proc.poll() == -signal.SIGTERM
            assert latch.interrupted_process(proc) is False
            assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGTERM, False)
            assert id(proc) in latch._cancel_reaped_proc_ids
            assert latch._terminating_proc_ids == set()
        else:
            with pytest.raises(pi.ProviderProcessGroupQuiescenceError, match="SIGKILL failed"):
                latch.cancel()
            assert injected_perm == [True]
            assert fallback_kill_called == [True]
            assert latch.is_set() is True
            assert latch._terminating_proc_ids == set()
    finally:
        monkeypatch.setattr(pi.os, "killpg", orig_killpg)
        monkeypatch.setattr(pi.os, "kill", orig_kill)
        _cleanup_unreaped_group(proc, orig_killpg)


def test_cancel_proof_cleanup_reaping_leader_then_raising_records_reap_before_trip(monkeypatch, tmp_path):
    """R8-1: If _wait_for_process_group_exit times out while the leader is still unreaped
    (proc.returncode is None), and _terminate_reaped_proofed_tree subsequently reaps the leader
    and raises ProviderProcessGroupQuiescenceError, cancel() must record the reap in
    _cancel_reaped_proc_ids BEFORE releasing its claim so trip() and later terminate_process()
    never re-signal the recycled numeric PGID."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    # Use a BWRAP_INIT proof whose init_fd stays open (not ready) so cancel() runs
    # _wait_for_process_group_exit -> _terminate_reaped_proofed_tree and proof quiescence fails.
    r_fd, w_fd = os.pipe()
    proof = tp.TreeProof.bwrap_init(r_fd)
    proof_kills: list[bool] = []

    def reap_during_proof_kill(deadline):
        proof_kills.append(True)
        # Reap the leader INSIDE proof cleanup (after _wait_for_process_group_exit timed out
        # with proc.returncode still None), then let proof quiescence still fail.
        proc.wait(timeout=5.0)
        assert proc.returncode is not None

    proof.kill = reap_during_proof_kill  # type: ignore[method-assign]
    tp.attach(proc, proof)

    orig_killpg = pi.os.killpg
    signals_after_reap: list[tuple[int, int]] = []

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0 and proc.returncode is not None:
            signals_after_reap.append((pgid, sig))
        return orig_killpg(pgid, sig)

    # _wait_for_process_group_exit times out WITHOUT reaping the leader.
    def timeout_without_reap(p, *, pgid, timeout):
        assert p.returncode is None
        return False

    reap_recorded_before_trip: list[bool] = []
    orig_trip = latch.trip

    def spy_trip(error):
        reap_recorded_before_trip.append(id(proc) in latch._cancel_reaped_proc_ids)
        return orig_trip(error)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi, "_wait_for_process_group_exit", timeout_without_reap)
    monkeypatch.setattr(pi, "_PROCESS_GROUP_KILL_GRACE_S", 0.05)
    monkeypatch.setattr(latch, "trip", spy_trip)
    try:
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch.cancel()
        assert reap_recorded_before_trip == [True], "reap was not recorded before trip() ran"
        assert id(proc) in latch._cancel_reaped_proc_ids
        assert len(proof_kills) >= 2
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch.terminate_process(proc)
        assert signals_after_reap == [], f"re-signaled numeric PGID after proof reap: {signals_after_reap}"
    finally:
        proof.close()
        os.close(w_fd)
        _cleanup_unreaped_group(proc, orig_killpg)


@pytest.mark.parametrize("proof_kind", ["bwrap_init", "cgroup"])
def test_cancel_proof_cleanup_timeout_without_reap_still_blocks_numeric_pgid_in_trip(
    monkeypatch, tmp_path, proof_kind,
):
    """R9-2: If both waits expire while proc.returncode is STILL None, cancel() must still
    record the proof-only guard in _cancel_reaped_proc_ids BEFORE releasing its claim so that
    if the leader exits right before trip() runs, trip() and subsequent terminate_process()
    stay in proof-only cleanup and never enter legacy numeric-PGID teardown."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    w_fd: int | None = None
    if proof_kind == "bwrap_init":
        r_fd, w_fd = os.pipe()
        proof = tp.TreeProof.bwrap_init(r_fd)
    else:
        events = tmp_path / "cgroup.events"
        _set_fixture_cgroup_events(events, 1)
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r9-2")

    proof_kills: list[bool] = []
    proof.kill = lambda deadline: proof_kills.append(True)  # type: ignore[method-assign]
    tp.attach(proc, proof)

    orig_killpg = pi.os.killpg
    signals_in_trip: list[tuple[int, int]] = []
    entered_trip = [False]

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            if entered_trip[0]:
                signals_in_trip.append((pgid, sig))
            if proof_kind == "bwrap_init" and not entered_trip[0]:
                # Keep leader alive across cancel()'s initial SIGKILL so both waits expire
                # with proc.returncode still None.
                return None
        return orig_killpg(pgid, sig)

    def timeout_without_reap(p, *, pgid, timeout):
        assert p.returncode is None
        return False

    guard_before_trip: list[bool] = []
    orig_trip = latch.trip

    def spy_trip(error):
        entered_trip[0] = True
        # Leader is STILL unreaped when cancel() releases its claim, then dies right before
        # trip() runs (matching the exact R9-2 deferred-exit race).
        assert proc.returncode is None
        guard_before_trip.append(id(proc) in latch._cancel_reaped_proc_ids)
        orig_killpg(proc.pid, signal.SIGKILL)
        _wait_zombie(proc.pid)
        return orig_trip(error)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi, "_wait_for_process_group_exit", timeout_without_reap)
    monkeypatch.setattr(pi, "_PROCESS_GROUP_KILL_GRACE_S", 0.05)
    monkeypatch.setattr(latch, "trip", spy_trip)
    try:
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch.cancel()
        assert guard_before_trip == [True], "proof-only guard was not recorded before trip()"
        assert id(proc) in latch._cancel_reaped_proc_ids
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch.terminate_process(proc)
        assert signals_in_trip == [], f"trip/terminate sent numeric PGID signals: {signals_in_trip}"
        assert len(proof_kills) >= 2
    finally:
        proof.close()
        if w_fd is not None:
            os.close(w_fd)
        _cleanup_unreaped_group(proc, orig_killpg)


@pytest.mark.parametrize("entry_path", ["terminate_process", "trip"])
def test_capped_cgroup_ordinary_teardown_and_trip_never_signal_numeric_pgid_before_cancel(
    monkeypatch, tmp_path, entry_path,
):
    """R10-1: Attributed CGROUP-proofed launches must select proof-only teardown from
    registration onward, even when ordinary PTY teardown (terminate_process) or a fatal
    sibling sweep (trip) runs before cancel() has ever been called."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    leader_pidfd = os.pidfd_open(proc.pid)
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    proof_kills: list[bool] = []

    def simulated_cgroup_kill(timeout):
        proof_kills.append(True)
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _set_fixture_cgroup_events(events, 0)

    proof = tp.TreeProof.cgroup(
        events_fd, None, unit=f"test-r10-1-{entry_path}", kill_fallback=simulated_cgroup_kill,
    )
    tp.attach(proc, proof)

    orig_killpg = pi.os.killpg
    orig_kill = pi.os.kill
    numeric_signals: list[tuple[str, int, int]] = []

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            numeric_signals.append(("killpg", pgid, sig))
        return orig_killpg(pgid, sig)

    def spy_kill(pid, sig):
        if pid == proc.pid and sig != 0:
            numeric_signals.append(("kill", pid, sig))
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi.os, "kill", spy_kill)
    try:
        if entry_path == "terminate_process":
            latch.terminate_process(proc)
        else:
            latch.trip(pi.ProviderProcessGroupQuiescenceError("sibling failed before cancel"))
        assert proof_kills == [True]
        assert numeric_signals == [], f"pre-cancel {entry_path} sent numeric signals: {numeric_signals}"
        if entry_path == "terminate_process":
            latch.release(proc)
    finally:
        proof.close()
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(leader_pidfd)
        if proc.returncode is None:
            proc.wait(timeout=5.0)


@pytest.mark.parametrize(
    "scenario",
    [
        "live_cancel",
        "independent_sigkill_mid_reap",
        "independent_sigkill_mid_reap_with_populated_descendant",
    ],
)
def test_capped_cgroup_background_reaper_cancel_never_signals_numeric_pgid_or_misattributes_sigkill(
    monkeypatch, tmp_path, scenario,
):
    """R9-1 / R10-2 / R10-4: Production capped launches attach a CGROUP TreeProof and start a
    background daemon thread calling proc.wait() outside _ProviderQuiescenceLatch.
    cancel() must use the cgroup proof handle exclusively:
    - live_cancel: sends ZERO numeric os.killpg/os.kill signals, kills via proof.kill(),
      waits for the background reaper to publish -9, and sets interrupted_process(proc) == True.
    - independent_sigkill_mid_reap: cgroup.events == populated 0 while background reaper is
      paused mid-_handle_exitstatus -> ZERO numeric signals, ZERO proof.kill(), not attributed.
    - independent_sigkill_mid_reap_with_populated_descendant: a live descendant keeps
      cgroup.events == populated 1 while the leader already died via SIGKILL (removed from
      cgroup.procs) and the background reaper is paused mid-_handle_exitstatus -> cancel()
      kills the lingering descendant via proof.kill(), sends ZERO numeric signals, waits for
      the reaper to publish -9, and never misattributes the leader's -9 to the broker."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    events = tmp_path / "cgroup.events"
    procs_file = tmp_path / "cgroup.procs"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)

    orig_killpg = pi.os.killpg
    orig_kill = pi.os.kill
    numeric_signals: list[tuple[str, int, int]] = []
    proof_kills: list[bool] = []
    descendant: subprocess.Popen[bytes] | None = None
    descendant_pidfd: int | None = None

    if scenario == "live_cancel":
        proc = latch.launch(
            lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
            attributed=True,
        )
        procs_file.write_text(f"{proc.pid}\n", encoding="utf-8")
    else:
        proc = latch.launch(
            lambda: subprocess.Popen(
                [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"],
                start_new_session=True,
            ),
            attributed=True,
        )
        if scenario == "independent_sigkill_mid_reap_with_populated_descendant":
            descendant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
            descendant_pidfd = os.pidfd_open(descendant.pid)
            procs_file.write_text(f"{proc.pid}\n{descendant.pid}\n", encoding="utf-8")
        else:
            procs_file.write_text(f"{proc.pid}\n", encoding="utf-8")

    # Open identity-pinned pidfd BEFORE the background reaper starts (while proc is unreaped).
    leader_pidfd = os.pidfd_open(proc.pid)
    kill_r, kill_w = os.pipe()

    def _watch_cgroup_kill() -> None:
        try:
            data = os.read(kill_r, 16)
        except OSError:
            data = b""
        finally:
            try:
                os.close(kill_r)
            except OSError:
                pass
        if data:
            proof_kills.append(True)
            # Simulates kernel cgroup.kill using identity-pinned pidfds (never numeric PGID).
            try:
                signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if descendant_pidfd is not None:
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            procs_file.write_text("", encoding="utf-8")
            _set_fixture_cgroup_events(events, 0)

    kill_watcher = threading.Thread(target=_watch_cgroup_kill, daemon=True)
    kill_watcher.start()

    proof = tp.TreeProof.cgroup(
        events_fd, kill_w, unit=f"test-r9-1-{scenario}",
    )
    tp.attach(proc, proof)

    in_reap_hook = threading.Event()
    release_reap_hook = threading.Event()
    if scenario != "live_cancel":
        _wait_zombie(proc.pid)
        # In Linux cgroup v2, cgroup_exit() removes proc.pid from cgroup.procs in do_exit()
        # before waitpid wakes the background reaper; cgroup.events becomes populated 0 only
        # when no descendant remains.
        if scenario == "independent_sigkill_mid_reap_with_populated_descendant":
            assert descendant is not None
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            _set_fixture_cgroup_events(events, 1)
        else:
            procs_file.write_text("", encoding="utf-8")
            _set_fixture_cgroup_events(events, 0)
        orig_handle = proc._handle_exitstatus

        def paused_handle(sts, *args, **kwargs):
            assert proc.returncode is None
            in_reap_hook.set()
            release_reap_hook.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        proc._handle_exitstatus = paused_handle  # type: ignore[method-assign]

    # Mirror seat_resource_caps.py:2622 background reaper calling proc.wait() outside the latch.
    reaper = threading.Thread(target=proc.wait, daemon=True)
    reaper.start()
    if scenario != "live_cancel":
        assert in_reap_hook.wait(timeout=5.0)
        assert proc.returncode is None
        # Release the reaper shortly after cancel() begins observing the cgroup.
        threading.Timer(0.05, release_reap_hook.set).start()
    else:
        time.sleep(0.05)  # let background reaper enter blocking waitpid holding _waitpid_lock

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            numeric_signals.append(("killpg", pgid, sig))
        return orig_killpg(pgid, sig)

    def spy_kill(pid, sig):
        if pid == proc.pid and sig != 0:
            numeric_signals.append(("kill", pid, sig))
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi.os, "kill", spy_kill)
    try:
        latch.cancel()
        reaper.join(timeout=5.0)
        assert not reaper.is_alive()
        assert numeric_signals == [], f"cgroup-proofed cancel used numeric signal: {numeric_signals}"
        assert proc.returncode == -signal.SIGKILL
        if scenario == "live_cancel":
            assert proof_kills == [True]
            assert latch.interrupted_process(proc) is True
        elif scenario == "independent_sigkill_mid_reap":
            assert proof_kills == []
            assert latch.interrupted_process(proc) is False
            assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGKILL, False)
        else:
            assert proof_kills == [True]
            assert latch.interrupted_process(proc) is False
            assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGKILL, False)
        latch.release(proc)
    finally:
        release_reap_hook.set()
        proof.close()
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(leader_pidfd)
        if descendant_pidfd is not None:
            try:
                signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(descendant_pidfd)
        if descendant is not None:
            descendant.wait(timeout=5.0)
        reaper.join(timeout=5.0)


def test_deadline_unwind_preserves_pending_timeout_status_with_nonempty_partial_output(monkeypatch, tmp_path):
    """R10-3: If a Claude child independently exits 124 with nonempty partial output (which
    classifies as TIMEOUT / 'timeout'), and the broker deadline lands during finalization
    causing _exec_jailed_claude_leg to unwind via _ReviewOperationCancelled, _parent_infer()
    must preserve the pending status ('TIMEOUT') rather than overwriting it with 'DEGRADED'."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(
        monkeypatch,
        output=b"partial non-verdict output before provider exit 124\n",
    )
    _patch_real_pty_launch(monkeypatch, tmp_path)
    in_release = threading.Event()
    release_done = threading.Event()
    orig_release = pi._ProviderQuiescenceLatch.release

    def paused_release(self, proc):
        orig_release(self, proc)
        in_release.set()
        release_done.wait(timeout=5.0)

    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "release", paused_release)
    cmd = _pty_script_command(
        "import sys, time\n"
        "time.sleep(0.05)\n"
        "sys.exit(124)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class FinalizationDeadlineBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            t = threading.Thread(target=adapter.invoke)
            t.start()
            assert in_release.wait(timeout=5.0), "did not reach TUI finalizer release()"
            # Broker deadline lands after TUI recorded pending exit 124 and released proc,
            # before raise_if_set() -> forces _ReviewOperationCancelled unwind in _exec_jailed_claude_leg.
            self._shutdown_disposition = "deadline_exceeded"
            adapter.cancel()
            release_done.set()
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            release_done.set()

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=FinalizationDeadlineBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[0] == "TIMEOUT"
    assert spawned[1] == ""
    assert spawned[2].template == "timeout"
    record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
    assert record["exit_code"] == 124


@pytest.mark.parametrize("exit_path", ["normal_poll", "pty_eof"])
def test_independent_provider_exit_124_not_relabeled_as_broker_deadline(monkeypatch, tmp_path, exit_path):
    """R9-3: A Claude child that independently exits with rc=124 yields provider-side detail
    'timeout'. If the broker deadline subsequently expires during cleanup/delivery with
    interrupted_live=False, _is_claude_broker_deadline_detail() must NOT relabel it as
    'claude leg deadline exceeded'."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    if exit_path == "normal_poll":
        cmd = _pty_script_command(
            "import os, sys, time\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    time.sleep(0.5)\n"
            "    os._exit(0)\n"
            "print('ready', flush=True)\n"
            "time.sleep(0.05)\n"
            "sys.exit(124)\n"
        )
    else:
        cmd = _pty_script_command(
            "import sys, time\n"
            "time.sleep(0.05)\n"
            "sys.exit(124)\n"
        )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class PostExit124DeadlineBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            adapter.invoke()
            # Provider already exited 124 cleanly; broker deadline now expires during response handoff.
            self._shutdown_disposition = "deadline_exceeded"
            adapter.cancel()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=PostExit124DeadlineBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[1] == ""
    assert spawned[2].template == "timeout"
    assert spawned[2].template != "claude leg deadline exceeded"
    meta = spawned.leg_exec_metadata or {}
    assert meta.get("recorded_refusal") != "claude leg deadline exceeded"
    record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
    assert record["exit_code"] == 124


def test_unattributed_liveness_process_uses_standard_group_terminator_not_raw_os_kill(monkeypatch, tmp_path):
    """R8-2: Unattributed processes (default attributed=False, matching frozen
    _run_leg_with_liveness callers such as _jailed_claude_auth_probe) must retain the
    standard _terminate_process_group(..., force_group=True) path in cancel() rather than
    entering the attributed raw os.killpg/os.kill path."""
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    )
    assert id(proc) not in latch._attributed_proc_ids
    real_terminate = pi._terminate_process_group
    terminated: list[tuple[int, bool]] = []
    raw_kills: list[tuple[int, int]] = []
    orig_kill = pi.os.kill

    def spy_terminate(p, *, force_group=False):
        terminated.append((p.pid, force_group))
        return real_terminate(p, force_group=force_group)

    def spy_kill(pid, sig):
        if pid == proc.pid and sig != 0:
            raw_kills.append((pid, sig))
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi, "_terminate_process_group", spy_terminate)
    monkeypatch.setattr(pi.os, "kill", spy_kill)
    orig_killpg = pi.os.killpg
    try:
        latch.cancel()
        assert terminated == [(proc.pid, True)]
        assert raw_kills == []
        assert latch.interrupted_process(proc) is False
    finally:
        _cleanup_unreaped_group(proc, orig_killpg)


def test_unattributed_cgroup_proofed_probe_uses_cgroup_only_cancel_without_attribution(monkeypatch, tmp_path):
    """R11-1: Unattributed CGROUP-proofed processes (e.g. capped _jailed_claude_auth_probe
    registered via frozen _run_leg_with_liveness with attributed=False) must cancel and tear
    down strictly via the cgroup proof handle without sending numeric PGID signals and while
    preserving unattributed disposition behavior (interrupted_process == False)."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    )
    assert id(proc) not in latch._attributed_proc_ids
    leader_pidfd = os.pidfd_open(proc.pid)
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    proof_kills: list[bool] = []

    def simulated_cgroup_kill(timeout):
        proof_kills.append(True)
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _set_fixture_cgroup_events(events, 0)

    proof = tp.TreeProof.cgroup(
        events_fd, None, unit="test-r11-1", kill_fallback=simulated_cgroup_kill,
    )
    tp.attach(proc, proof)

    orig_killpg = pi.os.killpg
    orig_kill = pi.os.kill
    numeric_signals: list[tuple[str, int, int]] = []

    def spy_killpg(pgid, sig):
        if pgid == proc.pid and sig != 0:
            numeric_signals.append(("killpg", pgid, sig))
        return orig_killpg(pgid, sig)

    def spy_kill(pid, sig):
        if pid == proc.pid and sig != 0:
            numeric_signals.append(("kill", pid, sig))
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi.os, "kill", spy_kill)
    try:
        latch.cancel()
        assert proof_kills == [True]
        assert numeric_signals == [], f"unattributed cgroup probe sent numeric signals: {numeric_signals}"
        assert proc.returncode == -signal.SIGKILL
        assert latch.interrupted_process(proc) is False
        latch.release(proc)
    finally:
        proof.close()
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(leader_pidfd)
        if proc.returncode is None:
            proc.wait(timeout=5.0)


@pytest.mark.parametrize(
    "failure_mode",
    [
        "fallback_permission_error",
        "silent_nonzero_systemd_fallback",
        "lock_busy",
        "missing_cgroup_procs",
    ],
)
def test_cgroup_cancel_requires_delivery_evidence_before_attributing_sigkill(
    monkeypatch, tmp_path, failure_mode,
):
    """R11-2 / R12-2 / PRRT_kwDOTFEWvM6_9Lqz: Cgroup cancellation must require positive
    verifiable delivery evidence (kernel kill_fd >= 0, clean kill_errors/state_lock_busy,
    positive cgroup.procs membership) before attributing a -9 exit to the broker:
    - fallback_permission_error: TreeProof.kill() records fallback:PermissionError -> False.
    - silent_nonzero_systemd_fallback: kill_fd < 0 fallback (run_bounded discarding nonzero
      systemctl exit status without raising) -> False even when kill_errors is empty.
    - lock_busy: TreeProof.kill() cannot acquire proof._lock (state_lock_busy increments) -> False.
    - missing_cgroup_procs: cgroup.procs is unavailable (_cgroup_contains_pid returns None) -> False."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    leader_pidfd = os.pidfd_open(proc.pid)
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    if failure_mode != "missing_cgroup_procs":
        (tmp_path / "cgroup.procs").write_text(f"{proc.pid}\n", encoding="utf-8")

    kill_r: int | None = None
    if failure_mode in {"fallback_permission_error", "silent_nonzero_systemd_fallback"}:
        def kill_cb(timeout):
            # Independent SIGKILL kills the child during a fallback delivery attempt.
            try:
                signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _set_fixture_cgroup_events(events, 0)
            if failure_mode == "fallback_permission_error":
                raise PermissionError("injected EPERM in kill_fallback")

        proof = tp.TreeProof.cgroup(
            events_fd, None, unit=f"test-r11-2-{failure_mode}", kill_fallback=kill_cb,
        )
    else:
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                _set_fixture_cgroup_events(events, 0)

        threading.Thread(target=_watch_kill, daemon=True).start()
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit=f"test-r11-2-{failure_mode}")
    tp.attach(proc, proof)

    if failure_mode == "lock_busy":
        def busy_kill(deadline):
            # Simulate TreeProof.kill() failing _acquire(deadline): state_lock_busy increments
            # without delivering a signal, then an independent SIGKILL empties the tree.
            proof.state_lock_busy += 1
            try:
                signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _set_fixture_cgroup_events(events, 0)
            return None

        proof.kill = busy_kill  # type: ignore[method-assign]

    reaper = threading.Thread(target=proc.wait, daemon=True)
    reaper.start()
    time.sleep(0.03)
    try:
        latch.cancel()
        reaper.join(timeout=5.0)
        assert not reaper.is_alive()
        assert proc.returncode == -signal.SIGKILL
        if failure_mode == "fallback_permission_error":
            assert proof.kill_errors == ["fallback:PermissionError"]
        elif failure_mode == "silent_nonzero_systemd_fallback":
            assert proof.kill_errors == []
        assert latch.interrupted_process(proc) is False
        assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGKILL, False)
        latch.release(proc)
    finally:
        proof.close()
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(leader_pidfd)
        reaper.join(timeout=5.0)


@pytest.mark.parametrize("path", ["cancel", "terminate_process"])
def test_capped_cgroup_teardown_and_cancel_wait_past_250ms_for_reaper_publication(
    monkeypatch, tmp_path, path,
):
    """R11-3: Both _cancel_cgroup_proofed_tree() and _terminate_reaped_proofed_tree() must wait
    up to the remaining teardown deadline (past 250 ms) for an external caps background waiter
    to finish publishing proc.returncode rather than returning with proc.returncode is None."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    leader_pidfd = os.pidfd_open(proc.pid)
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    (tmp_path / "cgroup.procs").write_text(f"{proc.pid}\n", encoding="utf-8")
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)

    in_reap = threading.Event()
    release_reap = threading.Event()
    orig_handle = proc._handle_exitstatus

    def delayed_handle(sts, *args, **kwargs):
        in_reap.set()
        release_reap.wait(timeout=5.0)
        return orig_handle(sts, *args, **kwargs)

    proc._handle_exitstatus = delayed_handle  # type: ignore[method-assign]

    kill_r, kill_w = os.pipe()

    def _watch_kill() -> None:
        try:
            data = os.read(kill_r, 16)
        except OSError:
            data = b""
        finally:
            try:
                os.close(kill_r)
            except OSError:
                pass
        if data:
            try:
                signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _set_fixture_cgroup_events(events, 0)
            # Release the background waiter AFTER 350 ms (strictly past the old 250 ms cap).
            threading.Timer(0.35, release_reap.set).start()

    threading.Thread(target=_watch_kill, daemon=True).start()
    proof = tp.TreeProof.cgroup(events_fd, kill_w, unit=f"test-r11-3-{path}")
    tp.attach(proc, proof)

    reaper = threading.Thread(target=proc.wait, daemon=True)
    reaper.start()
    time.sleep(0.03)
    try:
        if path == "cancel":
            latch.cancel()
            assert proc.returncode == -signal.SIGKILL
            assert latch.interrupted_process(proc) is True
        else:
            latch.terminate_process(proc)
            assert proc.returncode == -signal.SIGKILL
        assert in_reap.is_set()
        reaper.join(timeout=5.0)
        latch.release(proc)
    finally:
        release_reap.set()
        proof.close()
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(leader_pidfd)
        reaper.join(timeout=5.0)


def test_jailed_claude_auth_probe_with_latch_and_cgroup_never_signals_recycled_pgid(
    monkeypatch, tmp_path,
):
    """R12-1 & R12-4: Running _jailed_claude_auth_probe() end-to-end with a quiescence_latch,
    a CGROUP-proofed subprocess, and a background caps waiter must cancel and tear down
    strictly via the cgroup proof (never invoking _terminate_process_group or signaling a
    recycled numeric PGID), and must complete release() cleanly even when _process_group_exists()
    reports the numeric PGID has been reused."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    latch = pi._ProviderQuiescenceLatch()
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    started = threading.Event()
    proc_holder: list[subprocess.Popen[bytes]] = []
    pidfd_holder: list[int] = []
    reaper_holder: list[threading.Thread] = []
    proof_holder: list[tp.TreeProof] = []
    orig_killpg = pi.os.killpg
    orig_kill = pi.os.kill
    numeric_signals: list[tuple[str, int, int]] = []
    legacy_terminator_called: list[bool] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        pfd = os.pidfd_open(p.pid)
        proc_holder.append(p)
        pidfd_holder.append(pfd)
        kill_r, kill_w = os.pipe()

        def _watch() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(pfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                _set_fixture_cgroup_events(events, 0)

        threading.Thread(target=_watch, daemon=True).start()
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r12-1-auth-probe")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        started.set()
        return p

    def spy_killpg(pgid, sig):
        if proc_holder and pgid == proc_holder[0].pid and sig != 0:
            numeric_signals.append(("killpg", pgid, sig))
        return orig_killpg(pgid, sig)

    def spy_kill(pid, sig):
        if proc_holder and pid == proc_holder[0].pid and sig != 0:
            numeric_signals.append(("kill", pid, sig))
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi, "_terminate_process_group", lambda *a, **k: legacy_terminator_called.append(True))
    # Simulate immediate numeric PGID reuse by an unrelated group after leader reap.
    monkeypatch.setattr(pi, "_process_group_exists", lambda pgid: True)
    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi.os, "kill", spy_kill)

    def cancel_once_running():
        assert started.wait(timeout=5.0)
        time.sleep(0.05)
        latch.cancel()

    ct = threading.Thread(target=cancel_once_running)
    ct.start()
    try:
        with pytest.raises(pi._ReviewOperationCancelled):
            pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=5.0, quiescence_latch=latch)
        ct.join(timeout=5.0)
        assert not ct.is_alive()
        assert legacy_terminator_called == [], "auth probe finalizer invoked legacy _terminate_process_group"
        assert numeric_signals == [], f"auth probe sent numeric PGID signals: {numeric_signals}"
        assert latch.is_quiescent() is True
    finally:
        ct.join(timeout=5.0)
        for pr in proof_holder:
            pr.close()
        for pfd in pidfd_holder:
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_cgroup_cancel_checks_cgroup_procs_after_final_poll_not_before(monkeypatch, tmp_path):
    """R12-3: Even if the leader is still in cgroup.procs when cancel() starts, then
    independently dies via SIGKILL and is removed from cgroup.procs right before the final
    proc.poll() while the background waiter still holds _waitpid_lock (so proc.poll() returns
    None) and a descendant keeps cgroup.events populated, _cancel_cgroup_proofed_tree() must
    check cgroup.procs AFTER proc.poll() and never attribute the leader's -9 to the broker."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    descendant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    leader_pidfd = os.pidfd_open(proc.pid)
    descendant_pidfd = os.pidfd_open(descendant.pid)
    events = tmp_path / "cgroup.events"
    procs_file = tmp_path / "cgroup.procs"
    _set_fixture_cgroup_events(events, 1)
    procs_file.write_text(f"{proc.pid}\n{descendant.pid}\n", encoding="utf-8")
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)

    kill_r, kill_w = os.pipe()

    def _watch_kill() -> None:
        try:
            data = os.read(kill_r, 16)
        except OSError:
            data = b""
        finally:
            try:
                os.close(kill_r)
            except OSError:
                pass
        if data:
            try:
                signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            procs_file.write_text("", encoding="utf-8")
            _set_fixture_cgroup_events(events, 0)

    threading.Thread(target=_watch_kill, daemon=True).start()
    proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r12-3")
    tp.attach(proc, proof)

    in_reap = threading.Event()
    release_reap = threading.Event()
    orig_handle = proc._handle_exitstatus

    def paused_handle(sts, *args, **kwargs):
        in_reap.set()
        release_reap.wait(timeout=5.0)
        return orig_handle(sts, *args, **kwargs)

    proc._handle_exitstatus = paused_handle  # type: ignore[method-assign]
    reaper = threading.Thread(target=proc.wait, daemon=True)
    reaper.start()
    time.sleep(0.03)

    # Inject independent leader SIGKILL + cgroup.procs removal right BEFORE the final proc.poll()
    # inside _cancel_cgroup_proofed_tree (after pre_rc poll in cancel() saw None).
    poll_calls = [0]
    orig_poll = proc.poll

    def hooked_poll():
        poll_calls[0] += 1
        if poll_calls[0] == 2:
            # Independent SIGKILL arrives right before the final pre-kill poll!
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            assert in_reap.wait(timeout=5.0)
            # Linux cgroup_exit() removes proc.pid from cgroup.procs while descendant remains.
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            threading.Timer(0.05, release_reap.set).start()
        return orig_poll()

    proc.poll = hooked_poll  # type: ignore[method-assign]
    try:
        latch.cancel()
        reaper.join(timeout=5.0)
        assert not reaper.is_alive()
        assert proc.returncode == -signal.SIGKILL
        assert latch.interrupted_process(proc) is False
        assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGKILL, False)
        latch.release(proc)
    finally:
        release_reap.set()
        proof.close()
        for pfd in (leader_pidfd, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        reaper.join(timeout=5.0)


def test_cgroup_teardown_and_release_succeed_when_numeric_pgid_is_reused(monkeypatch, tmp_path):
    """R12-4: Once a CGROUP proof observes populated 0 / ENODEV, cancel(), terminate_process(),
    trip(), and release() must succeed cleanly without raising ProviderProcessGroupQuiescenceError
    even when _process_group_exists(proc.pid) returns True due to immediate PGID reuse."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    leader_pidfd = os.pidfd_open(proc.pid)
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    (tmp_path / "cgroup.procs").write_text(f"{proc.pid}\n", encoding="utf-8")
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)

    kill_r, kill_w = os.pipe()

    def _watch_kill() -> None:
        try:
            data = os.read(kill_r, 16)
        except OSError:
            data = b""
        finally:
            try:
                os.close(kill_r)
            except OSError:
                pass
        if data:
            try:
                signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _set_fixture_cgroup_events(events, 0)

    threading.Thread(target=_watch_kill, daemon=True).start()
    proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r12-4")
    tp.attach(proc, proof)
    reaper = threading.Thread(target=proc.wait, daemon=True)
    reaper.start()
    time.sleep(0.03)

    # Simulate an unrelated live group immediately reusing proc.pid as its PGID.
    monkeypatch.setattr(pi, "_process_group_exists", lambda pgid: True)
    try:
        latch.cancel()
        latch.terminate_process(proc)
        latch.release(proc)
        assert latch.is_quiescent() is True
        assert proc.returncode == -signal.SIGKILL
        assert latch.interrupted_process(proc) is False  # released -> cleared
    finally:
        proof.close()
        try:
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(leader_pidfd)
        reaper.join(timeout=5.0)


def test_cgroup_cancel_pidfd_prevents_same_cgroup_pid_reuse_misattribution(monkeypatch, tmp_path):
    """R13-3 & R14-2 (production order): Inside factory() — matching seat_resource_caps.capped_popen()
    — the CGROUP proof is attached and the background reaper is started BEFORE latch.launch()
    captures and verifies the leader pidfd (checking ppid == os.getpid() and cgroup.procs):
    - genuine direct child: pidfd is verified, and when the original leader later dies via SIGKILL,
      the reaper pauses mid-_handle_exitstatus, and a surviving descendant keeps cgroup.procs
      matching proc.pid, cancel() detects the original struct pid exited and never credits the broker."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    descendant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    descendant_pidfd = os.pidfd_open(descendant.pid)
    events = tmp_path / "cgroup.events"
    procs_file = tmp_path / "cgroup.procs"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)

    in_reap = threading.Event()
    release_reap = threading.Event()
    leader_pidfd_holder: list[int] = []
    reaper_holder: list[threading.Thread] = []
    proof_holder: list[tp.TreeProof] = []

    def capped_factory() -> subprocess.Popen[bytes]:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        leader_pidfd_holder.append(os.pidfd_open(p.pid))
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)

        threading.Thread(target=_watch_kill, daemon=True).start()
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r13-3")
        proof_holder.append(proof)
        tp.attach(p, proof)
        orig_handle = p._handle_exitstatus

        def paused_handle(sts, *args, **kwargs):
            in_reap.set()
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = paused_handle  # type: ignore[method-assign]
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    proc = latch.launch(capped_factory, attributed=True)
    assert id(proc) in latch._leader_pidfds
    time.sleep(0.03)

    # Original leader dies independently via SIGKILL; background reaper pauses before
    # publishing returncode (so proc.poll() returns None), AND cgroup.procs STILL contains
    # proc.pid (simulating a surviving descendant forking a replacement with the same PID).
    signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
    assert in_reap.wait(timeout=5.0)
    assert proc.returncode is None
    assert str(proc.pid) in procs_file.read_text(encoding="utf-8").splitlines()
    threading.Timer(0.05, release_reap.set).start()
    try:
        latch.cancel()
        reaper_holder[0].join(timeout=5.0)
        assert not reaper_holder[0].is_alive()
        assert proc.returncode == -signal.SIGKILL
        assert latch.interrupted_process(proc) is False
        assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGKILL, False)
        latch.release(proc)
        assert id(proc) not in latch._leader_pidfds
    finally:
        release_reap.set()
        for pr in proof_holder:
            pr.close()
        for pfd in (*leader_pidfd_holder, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_launch_rejects_same_cgroup_descendant_replacement_pidfd_with_wrong_ppid(tmp_path):
    """R14-2: If a same-cgroup descendant replacement acquired proc.pid before launch()
    opened pidfd (so its ppid != os.getpid()), _verify_leader_pidfd() rejects and closes
    the pidfd so cancel() withholds broker attribution."""
    from phase_loop_runtime import provider_tree_proof as tp

    # Spawn a child that forks a grandchild (whose ppid is child.pid != os.getpid())
    # and publishes the grandchild's PID atomically.
    grandchild_pid_file = tmp_path / "grandchild.pid"
    parent_proc = subprocess.Popen(
        [
            sys.executable, "-c",
            "import os, pathlib, time\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    time.sleep(30)\n"
            "    os._exit(0)\n"
            f"pid_file = pathlib.Path({str(grandchild_pid_file)!r})\n"
            "pending = pid_file.with_suffix('.tmp')\n"
            "pending.write_text(str(pid), encoding='ascii')\n"
            "pending.replace(pid_file)\n"
            "time.sleep(30)\n",
        ],
        start_new_session=True,
    )
    grandchild_pidfd: int | None = None
    proof: tp.TreeProof | None = None
    try:
        deadline = time.monotonic() + 5.0
        while not grandchild_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="ascii").strip())
        grandchild_pidfd = os.pidfd_open(grandchild_pid)

        events = tmp_path / "cgroup.events"
        procs_file = tmp_path / "cgroup.procs"
        _set_fixture_cgroup_events(events, 1)
        procs_file.write_text(f"{grandchild_pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r14-2-replacement")

        # Even though grandchild_pid is live AND listed in cgroup.procs, its ppid is
        # parent_proc.pid != os.getpid(), so _verify_leader_pidfd MUST return False.
        assert pi._ProviderQuiescenceLatch._verify_leader_pidfd(
            grandchild_pidfd, grandchild_pid, proof,
        ) is False
    finally:
        if proof is not None:
            proof.close()
        if grandchild_pidfd is not None:
            try:
                signal.pidfd_send_signal(grandchild_pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(grandchild_pidfd)
        parent_proc.kill()
        parent_proc.wait(timeout=5.0)


def test_failed_quiescence_closes_leader_pidfd_on_abandon_and_gc(monkeypatch, tmp_path):
    """R14-3: If quiescence fails and the broker abandons or GCs the latch, retained leader
    pidfds must be closed (no FD leak) while preserving the fatal error and retained roots."""
    import errno
    import gc
    from phase_loop_runtime import provider_tree_proof as tp

    # Part A: explicit close_pidfds() (called in _default_spawn finally) closes FD while
    # preserving latch.is_set() and fatal primary error.
    latch_a = pi._ProviderQuiescenceLatch()
    proc_a = latch_a.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    events_a = tmp_path / "events_a"
    _set_fixture_cgroup_events(events_a, 1)
    proof_a = tp.TreeProof.cgroup(os.open(events_a, os.O_RDONLY | os.O_CLOEXEC), None, unit="test-r14-3a")
    tp.attach(proc_a, proof_a)
    monkeypatch.setattr(pi, "_PROCESS_GROUP_KILL_GRACE_S", 0.05)
    try:
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch_a.cancel()
        assert latch_a.is_set() is True
        fd_a = latch_a._leader_pidfds[id(proc_a)]
        os.fstat(fd_a)  # still open before abandon
        latch_a.close_pidfds()
        with pytest.raises(OSError) as exc_a:
            os.fstat(fd_a)
        assert exc_a.value.errno == errno.EBADF
        assert latch_a.is_set() is True
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch_a.raise_if_set()
    finally:
        proof_a.close()
        _cleanup_unreaped_group(proc_a, pi.os.killpg)

    # Part B: GC finalizer closes FD even if close_pidfds() is never called directly.
    latch_b = pi._ProviderQuiescenceLatch()
    proc_b = latch_b.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    events_b = tmp_path / "events_b"
    _set_fixture_cgroup_events(events_b, 1)
    proof_b = tp.TreeProof.cgroup(os.open(events_b, os.O_RDONLY | os.O_CLOEXEC), None, unit="test-r14-3b")
    tp.attach(proc_b, proof_b)
    try:
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            latch_b.cancel()
        fd_b = latch_b._leader_pidfds[id(proc_b)]
        os.fstat(fd_b)
        del latch_b
        gc.collect()
        with pytest.raises(OSError) as exc_b:
            os.fstat(fd_b)
        assert exc_b.value.errno == errno.EBADF
    finally:
        proof_b.close()
        _cleanup_unreaped_group(proc_b, pi.os.killpg)


@pytest.mark.parametrize("transport", ["tui", "print", "sdk"])
def test_a_bounded_board_cancel_reaches_the_cli_transports(monkeypatch, tmp_path, transport):
    """The broker gets the board's cancel event for ``tui`` and ``print``; ``sdk``, which is not
    admitted, keeps its ending. What ``print`` had proven before a cancel stays its outcome
    (``test_seats_claude_print_causes.py``)."""
    seen_cancel_events: list[object] = []

    class InspectPrintBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            seen_cancel_events.append(cancel_event)
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=InspectPrintBroker)
    monkeypatch.setattr(
        pi._claude_seat_transport,
        "resolve_jailed_claude_transport",
        lambda env=None: (transport, None),
    )
    monkeypatch.setattr(pi, "_claude_sdk_preflight", lambda *a, **k: None)
    monkeypatch.setattr(
        pi._claude_seat_transport,
        "launch_jailed",
        lambda transport, seat, **kw: ("DEGRADED", ""),
    )
    board_cancel = threading.Event()
    tok = pi._BOARD_CANCEL.set(board_cancel)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
        assert seen_cancel_events == [None if transport == "sdk" else board_cancel]
        assert spawned[0] == "DEGRADED"
    finally:
        pi._BOARD_CANCEL.reset(tok)


def test_verify_leader_pidfd_handles_non_ascii_comm_and_launch_closes_pidfd_on_error(monkeypatch, tmp_path):
    """R15-1: /proc/<pid>/stat parsing must operate on raw bytes (never raising
    UnicodeDecodeError on non-ASCII process names), and any exception raised during
    launch() verification before ownership transfers must close the newly opened pidfd."""
    import errno

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    pidfd = os.pidfd_open(proc.pid)
    orig_read_bytes = Path.read_bytes
    try:
        def fake_read_bytes(self_path):
            if str(self_path) == f"/proc/{proc.pid}/stat":
                return f"{proc.pid} (claud\xff\xfe) S {os.getpid()} 1 1 0 -1\n".encode("latin1")
            return orig_read_bytes(self_path)

        monkeypatch.setattr(Path, "read_bytes", fake_read_bytes)
        assert pi._ProviderQuiescenceLatch._verify_leader_pidfd(pidfd, proc.pid, None) is True
    finally:
        monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)
        os.close(pidfd)
        proc.kill()
        proc.wait(timeout=5.0)

    # Now verify launch() closes pidfd if _verify_leader_pidfd raises before ownership transfer.
    latch = pi._ProviderQuiescenceLatch()
    opened_fds: list[int] = []
    orig_pidfd_open = pi.os.pidfd_open

    def spy_pidfd_open(pid, flags=0):
        fd = orig_pidfd_open(pid, flags)
        opened_fds.append(fd)
        return fd

    proc2_holder: list[subprocess.Popen[bytes]] = []

    def boom_verify(*args, **kwargs):
        raise RuntimeError("injected verification failure")

    monkeypatch.setattr(pi.os, "pidfd_open", spy_pidfd_open)
    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "_verify_leader_pidfd", staticmethod(boom_verify))
    try:
        with pytest.raises(RuntimeError, match="injected verification failure"):
            latch.launch(
                lambda: (
                    proc2_holder.append(
                        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
                    )
                    or proc2_holder[-1]
                ),
                attributed=True,
            )
        assert len(opened_fds) == 1
        with pytest.raises(OSError) as exc_info:
            os.fstat(opened_fds[0])
        assert exc_info.value.errno == errno.EBADF
        assert latch._leader_pidfds == {}
    finally:
        for p in proc2_holder:
            _cleanup_unreaped_group(p, pi.os.killpg)


def test_cgroup_cancel_rechecks_pidfd_after_cgroup_procs_lookup(monkeypatch, tmp_path):
    """R15-2: If the leader independently dies via SIGKILL DURING _cgroup_contains_pid()
    while cgroup.procs returns True (simulating a same-cgroup PID replacement mid-lookup),
    the post-membership _pidfd_alive() recheck immediately before proof.kill() must catch
    the death and withhold broker attribution."""
    from phase_loop_runtime import provider_tree_proof as tp

    latch = pi._ProviderQuiescenceLatch()
    descendant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    descendant_pidfd = os.pidfd_open(descendant.pid)
    events = tmp_path / "cgroup.events"
    procs_file = tmp_path / "cgroup.procs"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)

    in_reap = threading.Event()
    release_reap = threading.Event()
    leader_pidfd_holder: list[int] = []
    reaper_holder: list[threading.Thread] = []
    proof_holder: list[tp.TreeProof] = []

    def capped_factory() -> subprocess.Popen[bytes]:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        leader_pidfd_holder.append(os.pidfd_open(p.pid))
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)

        threading.Thread(target=_watch_kill, daemon=True).start()
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r15-2")
        proof_holder.append(proof)
        tp.attach(p, proof)
        orig_handle = p._handle_exitstatus

        def paused_handle(sts, *args, **kwargs):
            in_reap.set()
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = paused_handle  # type: ignore[method-assign]
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    proc = latch.launch(capped_factory, attributed=True)
    assert id(proc) in latch._leader_pidfds
    time.sleep(0.03)

    orig_contains = pi._ProviderQuiescenceLatch._cgroup_contains_pid
    injected_mid_lookup = [False]

    def kill_during_contains(proof_arg, pid_arg, deadline_arg):
        res = orig_contains(proof_arg, pid_arg, deadline_arg)
        if pid_arg == proc.pid and not injected_mid_lookup[0]:
            injected_mid_lookup[0] = True
            # Leader dies via independent SIGKILL DURING cgroup.procs lookup while cgroup.procs
            # still returns True (matching replacement PID) and reaper pauses mid-handle.
            signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
            assert in_reap.wait(timeout=5.0)
            threading.Timer(0.05, release_reap.set).start()
        return res

    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch, "_cgroup_contains_pid", staticmethod(kill_during_contains),
    )
    try:
        latch.cancel()
        reaper_holder[0].join(timeout=5.0)
        assert injected_mid_lookup == [True]
        assert proc.returncode == -signal.SIGKILL
        assert latch.interrupted_process(proc) is False
        assert latch.snapshot_post_terminal_exit(proc) == (-signal.SIGKILL, False)
        latch.release(proc)
    finally:
        release_reap.set()
        for pr in proof_holder:
            pr.close()
        for pfd in (*leader_pidfd_holder, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_real_pty_cancellation_drains_queued_token_before_closing_master_fd(monkeypatch, tmp_path):
    """R15-3 (PTY): If a real PTY child writes the seat token into the kernel PTY buffer
    and review_monitor.cancel fires BEFORE the TUI loop's next select/read on master_fd,
    the bounded final drain in finally: must read and scan those queued bytes so containment
    surfaces DEGRADED / claude_seat_token_in_output instead of ordinary cancellation."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    wrote_marker = tmp_path / "pty_wrote_token"
    token_str = seat.token.decode("ascii")
    cmd = _pty_script_command(
        "import pathlib, sys, time\n"
        f"sys.stdout.write('leaked=' + {token_str!r} + '\\n')\n"
        "sys.stdout.flush()\n"
        f"pathlib.Path({str(wrote_marker)!r}).write_text('1')\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class PreReadCancelMonitor:
        def __init__(self) -> None:
            self.cancel = threading.Event()
            self.write_failed = False
            self.record: dict[str, object] = {}

        def observe(self, *args, **kwargs):
            # On the very first while-loop iteration inside _run_claude_tui_session
            # (called with 1 positional silence arg, BEFORE select/read on master_fd!),
            # wait until the child has queued the secret token in the kernel PTY buffer,
            # then fire cancel so the loop immediately returns without ever reading master_fd.
            if args and not self.cancel.is_set():
                deadline = time.monotonic() + 5.0
                while not wrote_marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert wrote_marker.exists()
                self.cancel.set()

    class CancelMonitorBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            self._shutdown_disposition = "operation_cancelled"
            self.evidence["broker_failure_disposition"] = "operation_cancelled"
            raise ValueError("credentialless broker client failed: cancelled")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=CancelMonitorBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    monitor = PreReadCancelMonitor()
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
        review_monitor=monitor,
    )
    assert spawned[0] == "DEGRADED"
    assert spawned[1] == ""
    assert spawned[2].template == "claude_seat_token_in_output"


def test_latched_auth_probe_cancellation_drains_queued_stdout_token(monkeypatch, tmp_path):
    """R15-3 (auth probe): If a real latched auth-probe child writes the seat token into its
    stdout pipe and latch.cancel() fires BEFORE the probe loop reads proc.stdout, the bounded
    final drain in _run_jailed_auth_probe_with_latch must read and scan those queued bytes so
    _jailed_claude_login_proof raises TransportRefused('claude_seat_token_in_output')."""
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    caller_env = {"HOME": str(empty_home)}
    seat = _FakeSeat(tmp_path)
    cred = seat_credentials.SeatCredential(seat.token, seat.source, seat.expires_at)
    seat.login_snapshot = seat_credentials.ClaudeLoginSnapshot(
        credential=cred,
        subscription_proven=True,
        context_digest=seat_credentials.login_context_digest(caller_env),
    )
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    wrote_marker = tmp_path / "probe_wrote_token"
    token_str = seat.token.decode("ascii")
    latch = pi._ProviderQuiescenceLatch()
    orig_launch = latch.launch

    def fake_launch_provider(argv, **kwargs):
        return subprocess.Popen(
            [
                sys.executable, "-c",
                "import pathlib, sys, time\n"
                f"sys.stdout.write('auth_leak=' + {token_str!r} + '\\n')\n"
                "sys.stdout.flush()\n"
                f"pathlib.Path({str(wrote_marker)!r}).write_text('1')\n"
                "time.sleep(30)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    def launch_then_cancel_before_read(factory, *, attributed=False):
        p = orig_launch(factory, attributed=attributed)
        # Wait until child has queued the token in proc.stdout, then cancel the latch
        # BEFORE _run_jailed_auth_probe_with_latch enters its select/read loop!
        deadline = time.monotonic() + 5.0
        while not wrote_marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert wrote_marker.exists()
        latch.cancel()
        return p

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(latch, "launch", launch_then_cancel_before_read)
    with pytest.raises(pi._claude_seat_transport.TransportRefused) as exc_info:
        pi._jailed_claude_login_proof(seat, caller_env=caller_env, quiescence_latch=latch)
    assert exc_info.value.code == "claude_seat_token_in_output"


def test_latched_auth_probe_drain_detects_queued_token_past_64kib_cap(monkeypatch, tmp_path):
    """R16-1: If the auth probe already captured 64 KiB (PROBE_OUTPUT_CAP_BYTES) and
    cancellation leaves >4 KiB of padding followed by the seat token queued in proc.stdout,
    the bounded final drain must keep scanning past the 64 KiB JSON cap and still raise
    TransportRefused('claude_seat_token_in_output')."""
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    caller_env = {"HOME": str(empty_home)}
    seat = _FakeSeat(tmp_path)
    cred = seat_credentials.SeatCredential(seat.token, seat.source, seat.expires_at)
    seat.login_snapshot = seat_credentials.ClaudeLoginSnapshot(
        credential=cred,
        subscription_proven=True,
        context_digest=seat_credentials.login_context_digest(caller_env),
    )
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    # Keep pipe payload within Linux default 64 KiB pipe buffer? Wait: child writes first 60 KiB,
    # probe loop reads it, then child writes 8 KiB padding (crossing 64 KiB cap) + token while
    # latch.cancel() fires right before the final drain.
    phase2_go = tmp_path / "phase2_go"
    phase2_done = tmp_path / "phase2_done"
    token_str = seat.token.decode("ascii")
    cap = seat_credentials.PROBE_OUTPUT_CAP_BYTES
    latch = pi._ProviderQuiescenceLatch()

    def fake_launch_provider(argv, **kwargs):
        return subprocess.Popen(
            [
                sys.executable, "-c",
                "import pathlib, sys, time\n"
                f"sys.stdout.buffer.write(b'A' * {cap})\n"
                "sys.stdout.buffer.flush()\n"
                f"while not pathlib.Path({str(phase2_go)!r}).exists():\n"
                "    time.sleep(0.01)\n"
                # Cross the 64 KiB cap with >4 KiB padding, then write the secret token.
                f"sys.stdout.buffer.write(b'B' * 6000 + {token_str!r}.encode('ascii') + b'\\n')\n"
                "sys.stdout.buffer.flush()\n"
                f"pathlib.Path({str(phase2_done)!r}).write_text('1')\n"
                "time.sleep(30)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    orig_run = pi._run_jailed_auth_probe_with_latch

    def hooked_run(cmd, *, stdout_guard, **kwargs):
        seen_bytes = [0]

        def wrapped_guard(chunk: bytes) -> bool:
            res = stdout_guard(chunk)
            seen_bytes[0] += len(chunk)
            if seen_bytes[0] >= cap and not phase2_go.exists():
                phase2_go.write_text("1")
                deadline = time.monotonic() + 5.0
                while not phase2_done.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert phase2_done.exists()
                # Cancel right after phase2 queued 6000 B padding + token in proc.stdout.
                latch.cancel()
            return res

        return orig_run(cmd, stdout_guard=wrapped_guard, **kwargs)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi, "_run_jailed_auth_probe_with_latch", hooked_run)
    with pytest.raises(pi._claude_seat_transport.TransportRefused) as exc_info:
        pi._jailed_claude_login_proof(seat, caller_env=caller_env, quiescence_latch=latch)
    assert exc_info.value.code == "claude_seat_token_in_output"


def test_monitor_cancel_containment_survives_jail_cleanup_error(monkeypatch, tmp_path):
    """R16-2: When review_monitor.cancel makes _run_claude_tui_session return before the
    broker closes the latch (latch_cancelled_exc is None) and _read_seat_final() detects a
    token leak, a failure inside real _cleanup_jailed_seat() must NOT mask the containment refusal."""
    seat = _FakeSeat(tmp_path)
    seat.review_dir = tmp_path / "review"
    seat.review_dir.mkdir(parents=True, exist_ok=True)
    real_cleanup = pi._cleanup_jailed_seat
    _patch_jailed_seat_io(monkeypatch, output=b"leaked=" + seat.token)
    # Restore real _cleanup_jailed_seat and inject a teardown failure in close_jail_fds.
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", real_cleanup)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    cleanup_raised_injected: list[bool] = []

    def boom_close_jail_fds(_jail):
        cleanup_raised_injected.append(True)
        raise OSError("injected jail teardown failure")

    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", boom_close_jail_fds)
    monkeypatch.setattr(
        pi,
        "_run_claude_tui_session",
        lambda **k: (1, "", "review_operation_cancelled", ""),
    )
    sink: list[pi._LegFailure] = []
    status, text = pi._exec_jailed_claude_leg(
        seat, timeout_s=5, backstop_s=5, model=None, effort=None,
        prompt="p", broker_evidence={}, failure_detail_sink=sink,
    )
    assert cleanup_raised_injected, "real _cleanup_jailed_seat did not invoke close_jail_fds"
    assert (status, text) == ("DEGRADED", "")
    assert [f.template for f in sink] == ["claude_seat_token_in_output"]


def test_latched_auth_probe_idle_descendant_holding_pipe_preserves_exit_zero(monkeypatch, tmp_path):
    """R16-3: If the auth-probe leader writes valid JSON and exits 0 while an idle
    descendant keeps stdout open, _run_jailed_auth_probe_with_latch must observe the leader
    exit, reclaim the idle descendant after _LEG_POST_EXIT_GRACE_S via cgroup-safe teardown
    (never signaling a numeric PGID), and preserve returncode == 0."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi, "_LEG_POST_EXIT_GRACE_S", 0.05)

    latch = pi._ProviderQuiescenceLatch()
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    descendant_pid_file = tmp_path / "desc.pid"
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    desc_pidfd_holder: list[int] = []
    orig_killpg = pi.os.killpg
    orig_kill = pi.os.kill
    numeric_signals: list[tuple[str, int, int]] = []
    proc_holder: list[subprocess.Popen[bytes]] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                "import os, pathlib, sys, time\n"
                "pid = os.fork()\n"
                "if pid == 0:\n"
                "    time.sleep(5)\n"
                "    os._exit(0)\n"
                f"pathlib.Path({str(descendant_pid_file)!r}).write_text(str(pid))\n"
                "sys.stdout.write('{\"loggedIn\": true}\\n')\n"
                "sys.stdout.flush()\n"
                "sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        proc_holder.append(p)
        kill_r, kill_w = os.pipe()

        def _watch() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                if descendant_pid_file.exists():
                    dpid = int(descendant_pid_file.read_text(encoding="ascii").strip())
                    try:
                        dpfd = os.pidfd_open(dpid)
                        desc_pidfd_holder.append(dpfd)
                        signal.pidfd_send_signal(dpfd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                _set_fixture_cgroup_events(events, 0)

        threading.Thread(target=_watch, daemon=True).start()
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r16-3-idle-pipe")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    def spy_killpg(pgid, sig):
        if proc_holder and pgid == proc_holder[0].pid and sig != 0:
            numeric_signals.append(("killpg", pgid, sig))
        return orig_killpg(pgid, sig)

    def spy_kill(pid, sig):
        if proc_holder and pid == proc_holder[0].pid and sig != 0:
            numeric_signals.append(("kill", pid, sig))
        return orig_kill(pid, sig)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi.os, "killpg", spy_killpg)
    monkeypatch.setattr(pi.os, "kill", spy_kill)
    started = time.monotonic()
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=10.0, quiescence_latch=latch)
        elapsed = time.monotonic() - started
        assert res.returncode == 0
        assert b'"loggedIn": true' in res.stdout
        assert elapsed < 3.0, f"waited for full deadline instead of post-exit grace: {elapsed:.2f}s"
        assert numeric_signals == [], f"reclaimed idle pipe holder via numeric PGID: {numeric_signals}"
        assert latch.is_quiescent() is True
    finally:
        for pr in proof_holder:
            pr.close()
        for dpfd in desc_pidfd_holder:
            try:
                signal.pidfd_send_signal(dpfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(dpfd)
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_latched_auth_probe_drain_detects_hex_encoded_token_split_across_reads(monkeypatch, tmp_path):
    """R17-1: The auth-probe drain sliding window must size its overlap from the longest
    encoding recognized by seat_jail.secret_encodings(token) (e.g. 2*len(token) hex), so an
    encoded token split across two 4096-byte drain reads past the 64 KiB cap is still caught."""
    import binascii

    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    caller_env = {"HOME": str(empty_home)}
    seat = _FakeSeat(tmp_path)
    cred = seat_credentials.SeatCredential(seat.token, seat.source, seat.expires_at)
    seat.login_snapshot = seat_credentials.ClaudeLoginSnapshot(
        credential=cred,
        subscription_proven=True,
        context_digest=seat_credentials.login_context_digest(caller_env),
    )
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    hex_token = binascii.hexlify(seat.token).decode("ascii")
    assert len(hex_token) > 64, "test requires encoded form longer than old 64-byte overlap"
    cap = seat_credentials.PROBE_OUTPUT_CAP_BYTES
    # Place the hex token so 70 bytes sit at the end of the first 4096-byte drain read
    # (> old 64-byte overlap!) and the remaining bytes sit at the start of the second read.
    prefix_pad = 4096 - 70
    phase2_go = tmp_path / "phase2_go"
    phase2_done = tmp_path / "phase2_done"
    latch = pi._ProviderQuiescenceLatch()

    def fake_launch_provider(argv, **kwargs):
        return subprocess.Popen(
            [
                sys.executable, "-c",
                "import pathlib, sys, time\n"
                f"sys.stdout.buffer.write(b'A' * {cap})\n"
                "sys.stdout.buffer.flush()\n"
                f"while not pathlib.Path({str(phase2_go)!r}).exists():\n"
                "    time.sleep(0.01)\n"
                f"sys.stdout.buffer.write(b'B' * {prefix_pad} + {hex_token!r}.encode('ascii') + b'\\n')\n"
                "sys.stdout.buffer.flush()\n"
                f"pathlib.Path({str(phase2_done)!r}).write_text('1')\n"
                "time.sleep(30)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    orig_run = pi._run_jailed_auth_probe_with_latch

    def hooked_run(cmd, *, stdout_guard, **kwargs):
        seen_bytes = [0]

        def wrapped_guard(chunk: bytes) -> bool:
            res = stdout_guard(chunk)
            seen_bytes[0] += len(chunk)
            if seen_bytes[0] >= cap and not phase2_go.exists():
                phase2_go.write_text("1")
                deadline = time.monotonic() + 5.0
                while not phase2_done.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert phase2_done.exists()
                latch.cancel()
            return res

        return orig_run(cmd, stdout_guard=wrapped_guard, **kwargs)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi, "_run_jailed_auth_probe_with_latch", hooked_run)
    with pytest.raises(pi._claude_seat_transport.TransportRefused) as exc_info:
        pi._jailed_claude_login_proof(seat, caller_env=caller_env, quiescence_latch=latch)
    assert exc_info.value.code == "claude_seat_token_in_output"


def test_latched_auth_probe_idle_descendant_preserves_exit_zero_when_deadline_precedes_grace(
    monkeypatch, tmp_path,
):
    """R17-2: If the auth-probe leader exits 0 with less than _LEG_POST_EXIT_GRACE_S (15s)
    left before the probe deadline while an idle descendant holds stdout open, hitting the
    probe deadline must reclaim the descendant and preserve leader_rc == 0 (not return 124)."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    # Keep the real 15s post-exit grace while giving a short 0.3s probe deadline.
    assert pi._LEG_POST_EXIT_GRACE_S >= 10.0

    latch = pi._ProviderQuiescenceLatch()
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    descendant_pid_file = tmp_path / "desc.pid"
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    desc_pidfd_holder: list[int] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                "import os, pathlib, sys, time\n"
                "pid = os.fork()\n"
                "if pid == 0:\n"
                "    time.sleep(5)\n"
                "    os._exit(0)\n"
                f"pathlib.Path({str(descendant_pid_file)!r}).write_text(str(pid))\n"
                "sys.stdout.write('{\"loggedIn\": true}\\n')\n"
                "sys.stdout.flush()\n"
                "sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        kill_r, kill_w = os.pipe()

        def _watch() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                if descendant_pid_file.exists():
                    dpid = int(descendant_pid_file.read_text(encoding="ascii").strip())
                    try:
                        dpfd = os.pidfd_open(dpid)
                        desc_pidfd_holder.append(dpfd)
                        signal.pidfd_send_signal(dpfd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                _set_fixture_cgroup_events(events, 0)

        threading.Thread(target=_watch, daemon=True).start()
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r17-2-deadline-before-grace")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.3, quiescence_latch=latch)
        assert res.returncode == 0
        assert b'"loggedIn": true' in res.stdout
        assert latch.is_quiescent() is True
    finally:
        for pr in proof_holder:
            pr.close()
        for dpfd in desc_pidfd_holder:
            try:
                signal.pidfd_send_signal(dpfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(dpfd)
        for r in reaper_holder:
            r.join(timeout=5.0)


@pytest.mark.parametrize(
    "broker_path",
    [
        "cancelled_disposition",
        "normal_degraded_response",
        "operation_cancelled",
        "deadline_exceeded",
    ],
)
def test_broker_close_oserror_does_not_mask_containment_disposition(monkeypatch, tmp_path, broker_path):
    """R17-3, R18-1, R20-3: If broker.close() raises OSError (e.g. socket unlink failure) after
    a containment refusal, cancellation, or deadline disposition has already been selected,
    _default_spawn must preserve that selected outcome and record cleanup_failed=True."""
    def fake_exec(seat, *, failure_detail_sink=None, **kwargs):
        if broker_path in {"cancelled_disposition", "normal_degraded_response"}:
            return pi._jailed_failure("claude_seat_token_in_output", failure_detail_sink)
        return "DEGRADED", ""

    class FailingCloseBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            if broker_path == "normal_degraded_response":
                return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence
            if broker_path == "deadline_exceeded":
                self._shutdown_disposition = "deadline_exceeded"
                self.evidence["broker_failure_disposition"] = "deadline_exceeded"
                raise ValueError("credentialless broker client failed: deadline")
            self._shutdown_disposition = "operation_cancelled"
            self.evidence["broker_failure_disposition"] = "operation_cancelled"
            raise ValueError("credentialless broker client failed: cancelled")

        def close(self):
            raise OSError("injected broker socket unlink failure")

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=FailingCloseBroker, exec_fn=fake_exec)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert spawned[1] == ""
    assert spawned.harden_isolation_evidence.get("cleanup_failed") is True
    if broker_path in {"cancelled_disposition", "normal_degraded_response"}:
        assert spawned[0] == "DEGRADED"
        assert spawned[2].template == "claude_seat_token_in_output"
    elif broker_path == "operation_cancelled":
        assert spawned[0] == "UNAVAILABLE"
        assert spawned[2].template == "review_operation_cancelled"
    else:
        assert spawned[0] == "TIMEOUT"
        assert spawned[2].template == "claude leg deadline exceeded"


def test_broker_close_oserror_after_early_setup_error_preserves_original_error(monkeypatch, tmp_path):
    """R18-2: If staged-bundle setup fails before broker_disposition_result is assigned and
    broker.close() also raises OSError, finally: must NOT raise UnboundLocalError and must
    preserve the original setup error."""
    close_evidence: list[dict[str, object]] = []

    class FailingCloseEarlyBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            close_evidence.append(self.evidence)
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            raise AssertionError("should have failed during staged bundle setup")

        def close(self):
            raise OSError("injected broker close failure after setup error")

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=FailingCloseEarlyBroker)
    # Remove review-bundle.md before _default_spawn reads it at the start of try:.
    orig_read_bytes = Path.read_bytes

    def fail_bundle_read(self_path):
        if self_path.name == "review-bundle.md":
            raise FileNotFoundError("simulated missing staged bundle")
        return orig_read_bytes(self_path)

    monkeypatch.setattr(Path, "read_bytes", fail_bundle_read)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    # _default_spawn catches non-fatal setup exceptions into DEGRADED without UnboundLocalError
    # and must retain the original FileNotFoundError and message rather than the close OSError.
    assert spawned[0] == "DEGRADED"
    assert isinstance(spawned[2], pi._LegFailure)
    assert "FileNotFoundError" in spawned[2].raw
    assert "simulated missing staged bundle" in spawned[2].raw
    assert "UnboundLocalError" not in spawned[2].raw
    assert "injected broker close failure" not in spawned[2].raw
    assert close_evidence and close_evidence[0].get("cleanup_failed") is True


def test_capped_auth_probe_preserves_exit_zero_when_reaper_publishes_after_deadline(
    monkeypatch, tmp_path,
):
    """R18-3 & R19-2: If the capped auth-probe leader exits 0 and seat_resource_caps's
    background waiter holds _waitpid_lock all the way past the probe deadline into teardown
    entry (so poll_process returns None at deadline and sets timed_out=True), teardown waits
    for the waiter to publish returncode 0, and _run_jailed_auth_probe_with_latch returns 0."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    latch = pi._ProviderQuiescenceLatch()
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    in_reap = threading.Event()
    release_reap = threading.Event()
    reaper_tid: list[int] = []
    reaper_won_handle: list[bool] = []
    teardown_saw_unpublished_rc: list[bool] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                "import sys\n"
                "sys.stdout.write('{\"loggedIn\": true}\\n')\n"
                "sys.stdout.flush()\n"
                "sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            reaper_won_handle.append(bool(reaper_tid and threading.get_ident() == reaper_tid[0]))
            in_reap.set()
            _set_fixture_cgroup_events(events, 0)
            # Hold _waitpid_lock until teardown entry explicitly releases it.
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r18-3-delayed-exit0")
        proof_holder.append(proof)
        tp.attach(p, proof)

        def _reap() -> None:
            reaper_tid.append(threading.get_ident())
            p.wait()

        reaper = threading.Thread(target=_reap, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        # Ensure the background reaper has actually claimed _waitpid_lock and reaped exit 0
        # BEFORE the probe loop starts polling so the probe thread cannot win the reap.
        assert in_reap.wait(timeout=5.0)
        return p

    orig_terminate = latch.terminate_process

    def release_at_teardown(proc, *, force_group=False):
        # Synchronized proof: deadline loop exited with proc.returncode STILL None!
        assert in_reap.is_set()
        teardown_saw_unpublished_rc.append(proc.returncode is None)
        release_reap.set()
        return orig_terminate(proc, force_group=force_group)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(latch, "terminate_process", release_at_teardown)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert reaper_won_handle == [True], "background reaper did not own _handle_exitstatus"
        assert teardown_saw_unpublished_rc == [True], "reaper did not hold returncode past deadline"
        assert res.returncode == 0
        assert b'"loggedIn": true' in res.stdout
        assert latch.is_quiescent() is True
    finally:
        release_reap.set()
        for pr in proof_holder:
            pr.close()
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_capped_auth_probe_rejects_post_deadline_exit_zero_during_teardown(
    monkeypatch, tmp_path,
):
    """R30-1: If the capped auth-probe leader is still alive at the deadline cutoff and then
    writes valid auth JSON and exits 0 while teardown starts the systemctl fallback, the
    probe must still return rc=124 (timed out) rather than accepting a post-deadline login."""
    from phase_loop_runtime import provider_tree_proof as tp
    from phase_loop_runtime import seat_resource_caps as src_caps

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    latch = pi._ProviderQuiescenceLatch()
    cg_dir = tmp_path / "cg-r30-probe"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    runtime_dir = tmp_path / "xdg-r30-probe"
    runtime_dir.mkdir(mode=0o700)
    go_file = tmp_path / "r30-probe-go"
    done_file = tmp_path / "r30-probe-done"
    fake_systemctl = tmp_path / "fake-r30-systemctl.sh"
    fake_systemctl.write_text(
        "#!/bin/sh\n"
        f'touch "{go_file}"\n'
        f'i=0; while [ ! -f "{done_file}" ] && [ "$i" -lt 200 ]; do sleep 0.01; i=$((i+1)); done\n'
        f'printf "populated 0\\n" > "{events}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_systemctl.chmod(0o700)
    monkeypatch.setattr(src_caps, "_SYSTEMCTL", fake_systemctl)
    monkeypatch.setattr(src_caps, "_runtime_dir", lambda: runtime_dir)

    proof_holder: list[tp.TreeProof] = []
    proc_holder: list[subprocess.Popen[bytes]] = []
    leader_alive_at_teardown: list[bool] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                f"import pathlib, sys, time\n"
                f"go = pathlib.Path({str(go_file)!r})\n"
                f"done = pathlib.Path({str(done_file)!r})\n"
                f"while not go.exists():\n"
                f"    time.sleep(0.01)\n"
                f"sys.stdout.write('{{\"loggedIn\": true}}\\n')\n"
                f"sys.stdout.flush()\n"
                f"done.write_text('ok', encoding='utf-8')\n"
                f"sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        proc_holder.append(p)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        unit = "test-r30-1-post-deadline-exit0.scope"
        proof = tp.TreeProof.cgroup(
            events_fd, None, unit=unit,
            kill_fallback=src_caps._systemctl_kill_fallback(unit),
        )
        proof_holder.append(proof)
        tp.attach(p, proof)
        return p

    orig_terminate = latch.terminate_process

    def spy_terminate(proc, *, force_group=False):
        leader_alive_at_teardown.append(proc.poll() is None)
        return orig_terminate(proc, force_group=force_group)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(latch, "terminate_process", spy_terminate)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert leader_alive_at_teardown == [True], "probe must still be alive at deadline cutoff"
        assert proc_holder[0].returncode == 0, "probe should have exited 0 during teardown"
        assert res.returncode == 124, (
            f"post-deadline exit 0 during teardown must not override timeout: got rc={res.returncode}"
        )
        assert latch.is_quiescent() is True
    finally:
        go_file.write_text("cleanup", encoding="utf-8")
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for p in proc_holder:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5.0)


def test_capped_auth_probe_preserves_exit_zero_with_populated_descendant_and_late_reaper(
    monkeypatch, tmp_path,
):
    """R31-1: An unattributed capped auth probe must capture a verified launch-time
    leader_pidfd so that when the leader exits 0 before the deadline while a surviving
    descendant keeps cgroup.events == populated 1 and the background reaper holds
    _waitpid_lock into teardown, the cutoff check detects the leader's pre-deadline exit
    and preserves rc=0 while teardown cleans up the descendant."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    latch = pi._ProviderQuiescenceLatch()
    cg_dir = tmp_path / "cg-r31-1-probe"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    go_file = tmp_path / "r31-1-go"

    descendant = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    descendant_pidfd = os.pidfd_open(descendant.pid, 0)
    in_reap = threading.Event()
    release_reap = threading.Event()
    descendant_killed = threading.Event()
    teardown_saw_unpublished_rc: list[bool] = []
    leader_pidfd_captured: list[bool] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    watcher_holder: list[threading.Thread] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                f"import pathlib, sys, time\n"
                f"go = pathlib.Path({str(go_file)!r})\n"
                f"while not go.exists():\n"
                f"    time.sleep(0.01)\n"
                f"sys.stdout.write('{{\"loggedIn\": true}}\\n')\n"
                f"sys.stdout.flush()\n"
                f"sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            in_reap.set()
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                descendant.wait(timeout=5.0)
                descendant_killed.set()
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)
                release_reap.set()

        watcher = threading.Thread(target=_watch_kill, daemon=True)
        watcher.start()
        watcher_holder.append(watcher)
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r31-1-probe-desc.scope")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    orig_launch = latch.launch

    def spy_launch(factory, *, attributed=False):
        p = orig_launch(factory, attributed=attributed)
        leader_pidfd_captured.append(id(p) in latch._leader_pidfds)
        # Allow the leader to write JSON and exit 0 BEFORE the deadline while the reaper
        # holds _waitpid_lock and the surviving descendant keeps cgroup.events populated.
        go_file.write_text("go", encoding="utf-8")
        assert in_reap.wait(timeout=5.0)
        return p

    orig_terminate = latch.terminate_process

    def spy_terminate(proc, *, force_group=False):
        teardown_saw_unpublished_rc.append(proc.returncode is None)
        return orig_terminate(proc, force_group=force_group)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(latch, "launch", spy_launch)
    monkeypatch.setattr(latch, "terminate_process", spy_terminate)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert leader_pidfd_captured == [True], "unattributed CGROUP auth probe missed pidfd"
        assert teardown_saw_unpublished_rc == [True], "reaper did not hold returncode past deadline"
        assert descendant_killed.is_set()
        assert descendant.returncode == -signal.SIGKILL
        assert res.returncode == 0
        assert b'"loggedIn": true' in res.stdout
        assert latch.is_quiescent() is True
    finally:
        go_file.write_text("cleanup", encoding="utf-8")
        release_reap.set()
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        try:
            signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(descendant_pidfd)
        descendant.wait(timeout=5.0)
        for w in watcher_holder:
            w.join(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


@pytest.mark.parametrize("lock_kind", ["proof_lock", "latch_condition"])
def test_capped_auth_probe_cutoff_check_is_nonblocking_under_proof_lock_contention(
    monkeypatch, tmp_path, lock_kind,
):
    """R31-2, R32-1, R33-2: With proof._lock or latch._condition contended BEFORE the
    deadline elapses (controlled monotonic clock), the auth probe must make ZERO calls to
    poll_process() or leader_exited_before_reap() once time >= deadline, exit the wait loop
    without blocking on the contended lock, and return rc=124 even if the probe exits 0
    during teardown. Direct non-blocking behavior of leader_exited_before_reap() under
    contention is also verified."""
    from phase_loop_runtime import provider_tree_proof as tp

    real_monotonic = time.monotonic
    clock_offset = [0.0]

    def controlled_monotonic() -> float:
        return real_monotonic() + clock_offset[0]

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(
        pi.os,
        "pidfd_open",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError(pi.errno.ENOSYS, "pidfd unavailable")),
    )
    monkeypatch.setattr(pi.time, "monotonic", controlled_monotonic)

    latch = pi._ProviderQuiescenceLatch()
    cg_dir = tmp_path / f"cg-r33-2-{lock_kind}"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    go_file = tmp_path / f"r33-2-go-{lock_kind}"
    done_file = tmp_path / f"r33-2-done-{lock_kind}"
    proof_holder: list[tp.TreeProof] = []
    proc_holder: list[subprocess.Popen[bytes]] = []
    probe_deadline: list[float] = []
    polls_at_or_after_deadline: list[str] = []
    direct_cutoff_check: list[tuple[bool, float]] = []
    lock_held = threading.Event()
    release_lock = threading.Event()
    holder_thread: list[threading.Thread] = []
    jumped_past_deadline = [False]

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                f"import pathlib, sys, time\n"
                f"go = pathlib.Path({str(go_file)!r})\n"
                f"done = pathlib.Path({str(done_file)!r})\n"
                f"while not go.exists():\n"
                f"    time.sleep(0.01)\n"
                f"sys.stdout.write('{{\"loggedIn\": true}}\\n')\n"
                f"sys.stdout.flush()\n"
                f"done.write_text('ok', encoding='utf-8')\n"
                f"sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        proc_holder.append(p)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, None, unit=f"test-r33-2-{lock_kind}.scope")
        proof_holder.append(proof)
        tp.attach(p, proof)
        probe_deadline.append(controlled_monotonic() + 0.15)
        return p

    orig_poll = latch.poll_process

    def spy_poll(proc):
        if probe_deadline and controlled_monotonic() >= probe_deadline[0]:
            polls_at_or_after_deadline.append("poll_process")
        return orig_poll(proc)

    orig_cutoff = latch.snapshot_exit_before_deadline

    def spy_cutoff(proc, deadline):
        if probe_deadline and controlled_monotonic() >= probe_deadline[0]:
            polls_at_or_after_deadline.append("snapshot_exit_before_deadline")
        return orig_cutoff(proc, deadline)

    orig_select = pi.select.select

    def spanning_select(rlist, wlist, xlist, timeout=None):
        if (
            proc_holder
            and not jumped_past_deadline[0]
            and timeout is not None
            and timeout > 0
        ):
            jumped_past_deadline[0] = True
            # Establish lock contention BEFORE advancing the controlled clock past deadline.
            target_lock = proof_holder[0]._lock if lock_kind == "proof_lock" else latch._condition

            def _hold_lock():
                with target_lock:
                    lock_held.set()
                    release_lock.wait(timeout=5.0)

            t = threading.Thread(target=_hold_lock, daemon=True)
            t.start()
            holder_thread.append(t)
            assert lock_held.wait(timeout=5.0)
            # Directly verify snapshot_exit_before_deadline() is non-blocking under this lock.
            t0 = real_monotonic()
            direct_rc, direct_exited = orig_cutoff(proc_holder[0], probe_deadline[0])
            direct_cutoff_check.append((direct_rc is not None or direct_exited, real_monotonic() - t0))
            # Advance controlled clock past the probe deadline while the lock remains held.
            clock_offset[0] += 1.0
            return ([], [], [])
        return orig_select(rlist, wlist, xlist, timeout)

    orig_terminate = latch.terminate_process

    def spy_terminate(proc, *, force_group=False):
        # Reaching teardown while lock_held is still set proves the deadline exit path did
        # NOT block on the pre-contended lock.
        assert lock_held.is_set() and not release_lock.is_set()
        release_lock.set()
        for t in holder_thread:
            t.join(timeout=5.0)
        # Let the probe finish with exit 0 during teardown.
        go_file.write_text("post-deadline", encoding="utf-8")
        proc.wait(timeout=5.0)
        _set_fixture_cgroup_events(events, 0)
        return orig_terminate(proc, force_group=force_group)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi.select, "select", spanning_select)
    monkeypatch.setattr(latch, "poll_process", spy_poll)
    monkeypatch.setattr(latch, "snapshot_exit_before_deadline", spy_cutoff)
    monkeypatch.setattr(latch, "terminate_process", spy_terminate)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert jumped_past_deadline == [True]
        assert direct_cutoff_check and direct_cutoff_check[0][0] is False
        assert direct_cutoff_check[0][1] < 0.04, (
            f"snapshot_exit_before_deadline blocked for {direct_cutoff_check[0][1]:.3f}s under {lock_kind}"
        )
        assert polls_at_or_after_deadline == [], (
            f"post-deadline observation ran: {polls_at_or_after_deadline!r}"
        )
        assert proc_holder[0].returncode == 0
        assert res.returncode == 124
        assert latch.is_quiescent() is True
    finally:
        release_lock.set()
        go_file.write_text("cleanup", encoding="utf-8")
        for t in holder_thread:
            t.join(timeout=5.0)
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for p in proc_holder:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5.0)


def test_capped_auth_probe_rejects_exit_observed_after_wait_spans_deadline(
    monkeypatch, tmp_path,
):
    """R33-1: If the probe is alive before the deadline and writes auth JSON + exits 0
    while select() spans the deadline (returning after deadline has elapsed), the probe
    must NOT observe that exit as pre-deadline and must return rc=124."""
    from phase_loop_runtime import provider_tree_proof as tp

    real_monotonic = time.monotonic
    clock_offset = [0.0]

    def controlled_monotonic() -> float:
        return real_monotonic() + clock_offset[0]

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi.time, "monotonic", controlled_monotonic)

    latch = pi._ProviderQuiescenceLatch()
    cg_dir = tmp_path / "cg-r33-1-span"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    go_file = tmp_path / "r33-1-go"
    proof_holder: list[tp.TreeProof] = []
    proc_holder: list[subprocess.Popen[bytes]] = []
    probe_deadline: list[float] = []
    polls_at_or_after_deadline: list[str] = []
    spanned = [False]

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                f"import pathlib, sys, time\n"
                f"go = pathlib.Path({str(go_file)!r})\n"
                f"while not go.exists():\n"
                f"    time.sleep(0.01)\n"
                f"sys.stdout.write('{{\"loggedIn\": true}}\\n')\n"
                f"sys.stdout.flush()\n"
                f"sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        proc_holder.append(p)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r33-1-span.scope")
        proof_holder.append(proof)
        tp.attach(p, proof)
        probe_deadline.append(controlled_monotonic() + 0.15)
        return p

    orig_poll = latch.poll_process

    def spy_poll(proc):
        if probe_deadline and controlled_monotonic() >= probe_deadline[0]:
            polls_at_or_after_deadline.append("poll_process")
        return orig_poll(proc)

    orig_cutoff = latch.snapshot_exit_before_deadline

    def spy_cutoff(proc, deadline):
        if probe_deadline and controlled_monotonic() >= probe_deadline[0]:
            polls_at_or_after_deadline.append("snapshot_exit_before_deadline")
        return orig_cutoff(proc, deadline)

    orig_select = pi.select.select

    def spanning_select(rlist, wlist, xlist, timeout=None):
        if proc_holder and not spanned[0] and timeout is not None and timeout > 0:
            spanned[0] = True
            assert proc_holder[0].poll() is None, "probe must still be alive before deadline"
            # Wait spans the deadline, and the probe exits 0 + empties cgroup before select returns!
            clock_offset[0] += 1.0
            go_file.write_text("late-exit", encoding="utf-8")
            proc_holder[0].wait(timeout=5.0)
            _set_fixture_cgroup_events(events, 0)
            return ([], [], [])
        return orig_select(rlist, wlist, xlist, timeout)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi.select, "select", spanning_select)
    monkeypatch.setattr(latch, "poll_process", spy_poll)
    monkeypatch.setattr(latch, "snapshot_exit_before_deadline", spy_cutoff)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert spanned == [True]
        assert polls_at_or_after_deadline == []
        assert proc_holder[0].returncode == 0
        assert res.returncode == 124
        assert latch.is_quiescent() is True
    finally:
        go_file.write_text("cleanup", encoding="utf-8")
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for p in proc_holder:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5.0)


def test_capped_auth_probe_rejects_exit_crossing_deadline_during_observation(
    monkeypatch, tmp_path,
):
    """R34-1: If select() returns BEFORE the deadline while the probe is alive, and the
    clock crosses the deadline DURING the observation itself (while proc.poll() runs and
    the probe writes auth JSON + exits 0), snapshot_exit_before_deadline() must recheck
    time.monotonic() < deadline after sampling and discard the post-deadline exit 0 so the
    probe returns rc=124."""
    from phase_loop_runtime import provider_tree_proof as tp

    real_monotonic = time.monotonic
    clock_offset = [0.0]

    def controlled_monotonic() -> float:
        return real_monotonic() + clock_offset[0]

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    monkeypatch.setattr(pi.time, "monotonic", controlled_monotonic)

    latch = pi._ProviderQuiescenceLatch()
    cg_dir = tmp_path / "cg-r34-1-obs"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    go_file = tmp_path / "r34-1-go"
    proof_holder: list[tp.TreeProof] = []
    proc_holder: list[subprocess.Popen[bytes]] = []
    select_returned_before_deadline = [False]
    crossed_during_poll = [False]

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                f"import pathlib, sys, time\n"
                f"go = pathlib.Path({str(go_file)!r})\n"
                f"while not go.exists():\n"
                f"    time.sleep(0.01)\n"
                f"sys.stdout.write('{{\"loggedIn\": true}}\\n')\n"
                f"sys.stdout.flush()\n"
                f"sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        proc_holder.append(p)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r34-1-obs.scope")
        proof_holder.append(proof)
        tp.attach(p, proof)

        orig_p_poll = p.poll

        def crossing_poll():
            if select_returned_before_deadline[0] and not crossed_during_poll[0]:
                crossed_during_poll[0] = True
                # Clock crosses the deadline DURING the observation, and the probe exits 0!
                clock_offset[0] += 1.0
                go_file.write_text("cross-during-poll", encoding="utf-8")
                p.wait(timeout=5.0)
                _set_fixture_cgroup_events(events, 0)
            return orig_p_poll()

        p.poll = crossing_poll  # type: ignore[method-assign]
        return p

    orig_select = pi.select.select

    def early_select(rlist, wlist, xlist, timeout=None):
        if proc_holder and not select_returned_before_deadline[0] and timeout is not None and timeout > 0:
            # Return BEFORE deadline so the loop proceeds into snapshot_exit_before_deadline().
            select_returned_before_deadline[0] = True
            return ([], [], [])
        return orig_select(rlist, wlist, xlist, timeout)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(pi.select, "select", early_select)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert select_returned_before_deadline == [True]
        assert crossed_during_poll == [True]
        assert proc_holder[0].returncode == 0
        assert res.returncode == 124
        assert latch.is_quiescent() is True
    finally:
        go_file.write_text("cleanup", encoding="utf-8")
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for p in proc_holder:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5.0)


def test_capped_auth_probe_preserves_exit_zero_when_leader_exits_during_launch_handoff_with_descendant(
    monkeypatch, tmp_path,
):
    """R32-2: If a capped auth-probe leader exits 0 DURING launch handoff (before
    launch_provider() returns to latch.launch(), so pidfd verification rejects it) while a
    surviving descendant keeps cgroup.events == populated 1 and the background reaper holds
    _waitpid_lock past the deadline into teardown, latch.launch() must record the launch-
    handoff exit so the cutoff check still preserves rc=0 while teardown kills the descendant."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi, "_jail_boundary", lambda jail: jail.qualification_key)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    latch = pi._ProviderQuiescenceLatch()
    cg_dir = tmp_path / "cg-r32-2-handoff"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"

    descendant = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    descendant_pidfd = os.pidfd_open(descendant.pid, 0)
    in_reap = threading.Event()
    release_reap = threading.Event()
    descendant_killed = threading.Event()
    launch_state: list[tuple[bool, bool]] = []
    teardown_saw_unpublished_rc: list[bool] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    watcher_holder: list[threading.Thread] = []

    def fake_launch_provider(argv, **kwargs):
        p = subprocess.Popen(
            [
                sys.executable, "-c",
                "import sys\n"
                "sys.stdout.write('{\"loggedIn\": true}\\n')\n"
                "sys.stdout.flush()\n"
                "sys.exit(0)\n",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            in_reap.set()
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                descendant.wait(timeout=5.0)
                descendant_killed.set()
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)
                release_reap.set()

        watcher = threading.Thread(target=_watch_kill, daemon=True)
        watcher.start()
        watcher_holder.append(watcher)
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r32-2-handoff.scope")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        # Leader exits and reaper enters _handle_exitstatus BEFORE returning to latch.launch()!
        assert in_reap.wait(timeout=5.0)
        return p

    orig_launch = latch.launch

    def spy_launch(factory, *, attributed=False):
        p = orig_launch(factory, attributed=attributed)
        launch_state.append((id(p) in latch._leader_pidfds, id(p) in latch._exited_during_launch_proc_ids))
        return p

    orig_terminate = latch.terminate_process

    def spy_terminate(proc, *, force_group=False):
        teardown_saw_unpublished_rc.append(proc.returncode is None)
        return orig_terminate(proc, force_group=force_group)

    monkeypatch.setattr(pi, "launch_provider", fake_launch_provider)
    monkeypatch.setattr(latch, "launch", spy_launch)
    monkeypatch.setattr(latch, "terminate_process", spy_terminate)
    try:
        res = pi._jailed_claude_auth_probe(seat, seat.token, timeout_s=0.15, quiescence_latch=latch)
        assert launch_state == [(False, True)], (
            f"expected no pidfd + launch-handoff exit recorded, got {launch_state!r}"
        )
        assert teardown_saw_unpublished_rc == [True]
        assert descendant_killed.is_set()
        assert descendant.returncode == -signal.SIGKILL
        assert res.returncode == 0
        assert b'"loggedIn": true' in res.stdout
        assert latch.is_quiescent() is True
    finally:
        release_reap.set()
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        try:
            signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(descendant_pidfd)
        descendant.wait(timeout=5.0)
        for w in watcher_holder:
            w.join(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_pty_eof_teardown_reaper_publication_preserves_independent_sigterm(monkeypatch, tmp_path):
    """R19-1: On PTY EOF, if seat_resource_caps's background waiter holds _waitpid_lock past
    wait_post_terminal() and the EOF snapshot (so EOF snapshot sees final_rc=None and initially
    picks eof_rc=1), and teardown then waits for the waiter to publish -15 (independent SIGTERM),
    _run_claude_tui_session must update pending_result_sink with -15 so _default_spawn reports
    DEGRADED / signal 15 matching leg_exec.v1 instead of DEGRADED / claude_tui_pty_eof_no_output."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    in_reap = threading.Event()
    release_reap = threading.Event()
    teardown_saw_none: list[bool] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []

    def capped_pty_launch(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        p = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
            close_fds=close_fds, start_new_session=start_new_session,
        )
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            in_reap.set()
            _set_fixture_cgroup_events(events, 0)
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        proof = tp.TreeProof.cgroup(events_fd, None, unit="test-r19-1-eof-sigterm")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    monkeypatch.setattr(pi, "launch_provider", capped_pty_launch)
    monkeypatch.setattr(pi, "_require_launch_proof", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)

    orig_wait_post = pi._ProviderQuiescenceLatch.wait_post_terminal

    def short_wait_post(self, proc, *, timeout_s=2.0):
        # Ensure background reaper already owns the -15 reap and holds _waitpid_lock across wait.
        assert in_reap.wait(timeout=5.0)
        return orig_wait_post(self, proc, timeout_s=0.05)

    orig_terminate = pi._ProviderQuiescenceLatch.terminate_process

    def release_at_teardown(self, proc, *, force_group=False):
        teardown_saw_none.append(proc.returncode is None)
        release_reap.set()
        return orig_terminate(self, proc, force_group=force_group)

    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "wait_post_terminal", short_wait_post)
    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "terminate_process", release_at_teardown)

    cmd = _pty_script_command(
        "import os, signal, time\n"
        "time.sleep(0.05)\n"
        "os.kill(os.getpid(), signal.SIGTERM)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class NormalBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=NormalBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
        assert teardown_saw_none == [True], "EOF snapshot did not leave returncode unpublished until teardown"
        assert spawned[0] == "DEGRADED"
        assert spawned[1] == ""
        assert spawned[2].template == "signal 15"
        record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
        assert record["exit_code"] == -signal.SIGTERM
    finally:
        release_reap.set()
        for pr in proof_holder:
            pr.close()
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_pty_eof_teardown_uses_leader_pidfd_for_independent_sigkill_with_populated_descendant(
    monkeypatch, tmp_path,
):
    """R20-1, R20-2, R21-1, R21-3: On PTY EOF, if a capped leader independently dies via
    SIGKILL (-9) while a surviving descendant keeps cgroup.events == populated 1 and the
    background caps waiter holds _waitpid_lock until AFTER proof.kill() runs (synchronized
    with events, no timer), terminate_process() observes the dead launch-time leader_pidfd
    strictly under the teardown/cleanup locks, cleans up the descendant, learns -9, and
    updates pending_result_sink so _default_spawn reports DEGRADED / signal 9."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    events = tmp_path / "cgroup.events"
    procs_file = tmp_path / "cgroup.procs"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    descendant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    descendant_pidfd = os.pidfd_open(descendant.pid)
    in_reap = threading.Event()
    release_reap = threading.Event()
    teardown_returned_pre_exited: list[bool] = []
    rc_none_at_proof_kill: list[bool] = []
    pidfd_dead_observed: list[bool] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    proc_holder: list[subprocess.Popen[bytes]] = []

    def capped_pty_launch(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        p = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
            close_fds=close_fds, start_new_session=start_new_session,
        )
        proc_holder.append(p)
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                # Synchronized proof: returncode is STILL None AFTER both terminate_process()
                # and _terminate_reaped_proofed_tree()'s pre-kill leader checks!
                rc_none_at_proof_kill.append(p.returncode is None)
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)
                # Release background reaper ONLY after proof.kill() has been dispatched.
                release_reap.set()

        threading.Thread(target=_watch_kill, daemon=True).start()
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            in_reap.set()
            # Descendant stays alive keeping cgroup.events == populated 1 while leader is dead!
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r20-2-eof-sigkill")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    monkeypatch.setattr(pi, "launch_provider", capped_pty_launch)
    monkeypatch.setattr(pi, "_require_launch_proof", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)

    orig_wait_post = pi._ProviderQuiescenceLatch.wait_post_terminal

    def short_wait_post(self, proc, *, timeout_s=2.0):
        assert in_reap.wait(timeout=5.0)
        return orig_wait_post(self, proc, timeout_s=0.05)

    orig_pidfd_alive = pi._ProviderQuiescenceLatch._pidfd_alive

    def spy_pidfd_alive(pidfd):
        alive = orig_pidfd_alive(pidfd)
        if not alive and in_reap.is_set():
            pidfd_dead_observed.append(True)
        return alive

    orig_terminate = pi._ProviderQuiescenceLatch.terminate_process

    def spy_terminate(self, proc, *, force_group=False):
        assert proc.returncode is None
        res = orig_terminate(self, proc, force_group=force_group)
        teardown_returned_pre_exited.append(res)
        return res

    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "wait_post_terminal", short_wait_post)
    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "_pidfd_alive", staticmethod(spy_pidfd_alive))
    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "terminate_process", spy_terminate)

    cmd = _pty_script_command(
        "import os, signal, time\n"
        "time.sleep(0.08)\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class NormalBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=NormalBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
        assert rc_none_at_proof_kill == [True], "reaper released before proof.kill()"
        assert pidfd_dead_observed, "leader_pidfd dead check was not exercised"
        assert teardown_returned_pre_exited == [True]
        assert spawned[0] == "DEGRADED"
        assert spawned[1] == ""
        assert spawned[2].template == "signal 9"
        record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
        assert record["exit_code"] == -signal.SIGKILL
    finally:
        release_reap.set()
        for pr in proof_holder:
            pr.close()
        try:
            signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(descendant_pidfd)
        descendant.wait(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


def test_terminate_process_rechecks_pidfd_under_cleanup_lock_and_serializes_with_cancel(
    monkeypatch, tmp_path,
):
    """R21-1 & R21-3:
    1) If a capped leader is still alive at terminate_process()'s initial sample, then
       independently dies via SIGKILL before proof.kill() under proof.cleanup_lock while
       a descendant keeps cgroup.events populated and the reaper holds _waitpid_lock,
       _terminate_reaped_proofed_tree()'s pre-kill _pidfd_alive() recheck returns True.
    2) A competing cancel() holding _terminating_proc_ids blocks terminate_process() before
       any proc.poll() or proof.observe() runs."""
    from phase_loop_runtime import provider_tree_proof as tp

    # Part 1: Leader dies AFTER terminate_process()'s initial sample, BEFORE proof.kill().
    latch = pi._ProviderQuiescenceLatch()
    descendant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    descendant_pidfd = os.pidfd_open(descendant.pid)
    events = tmp_path / "cgroup.events"
    procs_file = tmp_path / "cgroup.procs"
    _set_fixture_cgroup_events(events, 1)
    events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
    in_reap = threading.Event()
    release_reap = threading.Event()
    leader_pidfd_holder: list[int] = []
    reaper_holder: list[threading.Thread] = []
    proof_holder: list[tp.TreeProof] = []

    def capped_factory() -> subprocess.Popen[bytes]:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        leader_pidfd_holder.append(os.pidfd_open(p.pid))
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        kill_r, kill_w = os.pipe()

        def _watch_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                try:
                    signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)
                release_reap.set()

        threading.Thread(target=_watch_kill, daemon=True).start()
        orig_handle = p._handle_exitstatus

        def paused_handle(sts, *args, **kwargs):
            in_reap.set()
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = paused_handle  # type: ignore[method-assign]
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r21-1-recheck")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    proc = latch.launch(capped_factory, attributed=True)
    orig_observe = proof_holder[0].observe
    killed_after_initial_sample = [False]

    def kill_between_initial_sample_and_proof_kill(deadline=None):
        res = orig_observe(deadline)
        if not killed_after_initial_sample[0]:
            killed_after_initial_sample[0] = True
            # Leader was ALIVE at terminate_process()'s initial sample, now dies independently
            # BEFORE proof.kill() while descendant keeps populated 1 and reaper holds _waitpid_lock.
            signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
            assert in_reap.wait(timeout=5.0)
            assert proc.returncode is None
        return res

    proof_holder[0].observe = kill_between_initial_sample_and_proof_kill  # type: ignore[method-assign]
    try:
        pre_exited = latch.terminate_process(proc)
        assert killed_after_initial_sample == [True]
        assert pre_exited is True, "pre-kill cleanup_lock recheck missed independent SIGKILL"
        assert proc.returncode == -signal.SIGKILL
        latch.release(proc)
    finally:
        release_reap.set()
        for pr in proof_holder:
            pr.close()
        for pfd in (*leader_pidfd_holder, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)

    # Part 2: Competing cancel() holding _terminating_proc_ids serializes terminate_process()
    # so teardown blocks on the claim wait and takes zero proc.poll() samples ahead of cancel().
    latch2 = pi._ProviderQuiescenceLatch()
    proc2 = latch2.launch(
        lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True),
        attributed=True,
    )
    in_cancel_killpg = threading.Event()
    release_cancel_killpg = threading.Event()
    teardown_blocked_on_claim = threading.Event()
    teardown_finished = threading.Event()
    teardown_results: list[bool] = []
    teardown_polls_during_cancel: list[int | None] = []
    teardown_tid_holder: list[int] = []
    orig_killpg = pi.os.killpg
    orig_cond_wait = latch2._condition.wait
    orig_poll = proc2.poll

    def paused_killpg(pgid, sig):
        if pgid == proc2.pid and sig == signal.SIGKILL:
            in_cancel_killpg.set()
            release_cancel_killpg.wait(timeout=5.0)
        return orig_killpg(pgid, sig)

    def spy_cond_wait(timeout=None):
        if teardown_tid_holder and threading.get_ident() == teardown_tid_holder[0]:
            teardown_blocked_on_claim.set()
        return orig_cond_wait(timeout=timeout)

    def spy_poll():
        res = orig_poll()
        if (
            teardown_tid_holder
            and threading.get_ident() == teardown_tid_holder[0]
            and in_cancel_killpg.is_set()
            and not release_cancel_killpg.is_set()
        ):
            teardown_polls_during_cancel.append(res)
        return res

    def run_teardown():
        teardown_tid_holder.append(threading.get_ident())
        assert in_cancel_killpg.wait(timeout=5.0)
        teardown_results.append(latch2.terminate_process(proc2))
        teardown_finished.set()

    monkeypatch.setattr(pi.os, "killpg", paused_killpg)
    monkeypatch.setattr(latch2._condition, "wait", spy_cond_wait)
    monkeypatch.setattr(proc2, "poll", spy_poll)
    ct = threading.Thread(target=latch2.cancel)
    tt = threading.Thread(target=run_teardown)
    ct.start()
    tt.start()
    try:
        assert in_cancel_killpg.wait(timeout=5.0)
        assert teardown_blocked_on_claim.wait(timeout=5.0), (
            "terminate_process() never contended on cancel()'s _terminating_proc_ids claim"
        )
        assert not teardown_finished.is_set(), "terminate_process() bypassed competing cancel() claim"
        assert teardown_polls_during_cancel == [], (
            "terminate_process() sampled proc.poll() while competing cancel() held the claim"
        )
        release_cancel_killpg.set()
        ct.join(timeout=5.0)
        tt.join(timeout=5.0)
        assert not ct.is_alive() and not tt.is_alive()
        assert proc2.returncode == -signal.SIGKILL
        assert latch2.interrupted_process(proc2) is True
        assert teardown_results == [True]
        latch2.release(proc2)
    finally:
        release_cancel_killpg.set()
        monkeypatch.setattr(pi.os, "killpg", orig_killpg)
        latch2.close_pidfds()
        _cleanup_unreaped_group(proc2, orig_killpg)


def test_pty_eof_failed_cgroup_kill_preserves_independent_sigkill(monkeypatch, tmp_path):
    """R22-1: If the leader is still alive at the final pre-kill check, proof.kill() fails
    to deliver (recording kill_errors on a broken cgroup.kill fd), and an external SIGKILL
    then kills the leader before the cgroup empties, teardown must return True so the PTY
    EOF path preserves DEGRADED / signal 9 matching leg_exec.v1."""
    from phase_loop_runtime import provider_tree_proof as tp

    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    cg_dir = tmp_path / "cg-failed-kill"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    proof_holder: list[tp.TreeProof] = []
    leader_pidfd_holder: list[int] = []
    teardown_returned: list[bool] = []
    kill_errors_observed: list[list[str]] = []

    def capped_pty_launch(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        p = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
            close_fds=close_fds, start_new_session=start_new_session,
        )
        leader_pidfd = os.pidfd_open(p.pid, 0)
        leader_pidfd_holder.append(leader_pidfd)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        # Broken pipe write end: TreeProof.kill()'s os.write(private, b"1") fails with EPIPE
        # and appends to proof.kill_errors without delivering any signal.
        kill_r, kill_w = os.pipe()
        os.close(kill_r)
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit="test-r22-1-failed-cgroup-kill")
        orig_kill = proof.kill

        def wrapped_kill(deadline):
            assert p.poll() is None, "leader must still be alive when proof.kill() runs"
            orig_kill(deadline)
            kill_errors_observed.append(list(proof.kill_errors))
            assert proof.kill_errors, "expected proof.kill() to record failed delivery"
            assert p.poll() is None, "failed proof.kill() must not have killed the leader"
            # Deliver an independent external SIGKILL after failed cgroup kill.
            signal.pidfd_send_signal(leader_pidfd, signal.SIGKILL)
            p.wait(timeout=5.0)
            procs_file.write_text("", encoding="utf-8")
            _set_fixture_cgroup_events(events, 0)

        proof.kill = wrapped_kill  # type: ignore[method-assign]
        proof_holder.append(proof)
        tp.attach(p, proof)
        return p

    monkeypatch.setattr(pi, "launch_provider", capped_pty_launch)
    monkeypatch.setattr(pi, "_require_launch_proof", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    orig_wait_post = pi._ProviderQuiescenceLatch.wait_post_terminal
    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch,
        "wait_post_terminal",
        lambda self, proc, *, timeout_s=2.0: orig_wait_post(self, proc, timeout_s=0.05),
    )
    orig_terminate = pi._ProviderQuiescenceLatch.terminate_process

    def spy_terminate(self, proc, *, force_group=False):
        res = orig_terminate(self, proc, force_group=force_group)
        teardown_returned.append(res)
        return res

    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "terminate_process", spy_terminate)

    # Close PTY slave fds immediately (causing PTY EOF) while staying alive until killed.
    cmd = _pty_script_command(
        "import os, time\n"
        "for fd in (0, 1, 2):\n"
        "    try:\n"
        "        os.close(fd)\n"
        "    except OSError:\n"
        "        pass\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class NormalBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=NormalBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
        assert kill_errors_observed and kill_errors_observed[0], "proof.kill() failure not recorded"
        assert teardown_returned == [True], "failed proof.kill() must not suppress external SIGKILL"
        assert spawned[0] == "DEGRADED"
        assert spawned[1] == ""
        assert spawned[2].template == "signal 9"
        record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
        assert record["exit_code"] == -signal.SIGKILL
    finally:
        for pr in proof_holder:
            pr.close()
        for pfd in leader_pidfd_holder:
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)


@pytest.mark.parametrize("systemctl_outcome", ["nonzero_exit", "zero_exit"])
def test_pty_eof_systemctl_fallback_exit_status_controls_sigkill_attribution(
    monkeypatch, tmp_path, systemctl_outcome,
):
    """R23-1: When a CGROUP proof uses the frozen seat_resource_caps._systemctl_kill_fallback
    (kill_fd=None), a nonzero systemctl exit must record fallback:rc=... and return True from
    teardown so a subsequent independent external SIGKILL is preserved as DEGRADED / signal 9,
    while a zero-exit systemctl kill of a live leader keeps claude_tui_pty_eof_no_output."""
    from phase_loop_runtime import provider_tree_proof as tp
    from phase_loop_runtime import seat_resource_caps as src_caps

    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    cg_dir = tmp_path / f"cg-systemctl-{systemctl_outcome}"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    runtime_dir = tmp_path / f"xdg-runtime-{systemctl_outcome}"
    runtime_dir.mkdir(mode=0o700)
    fake_systemctl = tmp_path / f"fake-systemctl-{systemctl_outcome}.sh"
    pid_file = tmp_path / f"leader-{systemctl_outcome}.pid"
    if systemctl_outcome == "nonzero_exit":
        fake_systemctl.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    else:
        fake_systemctl.write_text(
            "#!/bin/sh\n"
            f'pid=$(cat "{pid_file}")\n'
            'kill -9 "$pid"\n'
            f'printf "populated 0\\n" > "{events}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
    fake_systemctl.chmod(0o700)
    monkeypatch.setattr(src_caps, "_SYSTEMCTL", fake_systemctl)
    monkeypatch.setattr(src_caps, "_runtime_dir", lambda: runtime_dir)

    proof_holder: list[tp.TreeProof] = []
    proc_holder: list[subprocess.Popen[bytes]] = []
    leader_pidfd_holder: list[int] = []
    teardown_returned: list[bool] = []
    external_kill_fired: list[bool] = []

    def capped_pty_launch(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        p = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
            close_fds=close_fds, start_new_session=start_new_session,
        )
        proc_holder.append(p)
        pid_file.write_text(str(p.pid), encoding="utf-8")
        leader_pidfd = os.pidfd_open(p.pid, 0)
        leader_pidfd_holder.append(leader_pidfd)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        unit = f"test-r23-1-{systemctl_outcome}.scope"
        proof = tp.TreeProof.cgroup(
            events_fd, None, unit=unit,
            kill_fallback=src_caps._systemctl_kill_fallback(unit),
        )
        proof_holder.append(proof)
        tp.attach(p, proof)
        return p

    monkeypatch.setattr(pi, "launch_provider", capped_pty_launch)
    monkeypatch.setattr(pi, "_require_launch_proof", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    orig_wait_post = pi._ProviderQuiescenceLatch.wait_post_terminal
    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch,
        "wait_post_terminal",
        lambda self, proc, *, timeout_s=2.0: orig_wait_post(self, proc, timeout_s=0.05),
    )

    orig_await_cg = pi._ProviderQuiescenceLatch._await_cgroup_quiescent

    def spy_await_cg(proc, proof, *, deadline):
        if systemctl_outcome == "nonzero_exit" and not external_kill_fired:
            external_kill_fired.append(True)
            assert proof.kill_errors == ["fallback:rc=1"], (
                f"expected failed systemctl exit recorded, got {proof.kill_errors!r}"
            )
            assert proc.poll() is None, "failed systemctl must not have killed the leader"
            signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
            proc.wait(timeout=5.0)
            procs_file.write_text("", encoding="utf-8")
            _set_fixture_cgroup_events(events, 0)
        return orig_await_cg(proc, proof, deadline=deadline)

    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch, "_await_cgroup_quiescent", staticmethod(spy_await_cg),
    )
    orig_terminate = pi._ProviderQuiescenceLatch.terminate_process

    def spy_terminate(self, proc, *, force_group=False):
        res = orig_terminate(self, proc, force_group=force_group)
        teardown_returned.append(res)
        return res

    monkeypatch.setattr(pi._ProviderQuiescenceLatch, "terminate_process", spy_terminate)

    cmd = _pty_script_command(
        "import os, time\n"
        "for fd in (0, 1, 2):\n"
        "    try:\n"
        "        os.close(fd)\n"
        "    except OSError:\n"
        "        pass\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class NormalBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=NormalBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
        assert spawned[0] == "DEGRADED"
        assert spawned[1] == ""
        record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
        assert record["exit_code"] == -signal.SIGKILL
        if systemctl_outcome == "nonzero_exit":
            assert external_kill_fired == [True]
            assert proof_holder[0].kill_errors == ["fallback:rc=1"]
            assert teardown_returned == [True]
            assert spawned[2].template == "signal 9"
        else:
            assert proof_holder[0].kill_errors == []
            assert teardown_returned == [False]
            assert spawned[2].template == "claude_tui_pty_eof_no_output"
    finally:
        for pr in proof_holder:
            pr.close()
        for pfd in leader_pidfd_holder:
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        for p in proc_holder:
            try:
                p.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                pass


@pytest.mark.parametrize("systemctl_outcome", ["zero_exit", "nonzero_exit"])
def test_broker_deadline_cancel_systemctl_fallback_controls_disposition(
    monkeypatch, tmp_path, systemctl_outcome,
):
    """R24-1: On broker deadline cancellation with a CGROUP proof using the frozen
    seat_resource_caps._systemctl_kill_fallback (kill_fd=None):
    - zero_exit: verified systemctl kill of a live leader attributes broker interruption
      and reports TIMEOUT / claude leg deadline exceeded (not DEGRADED / signal 9).
    - nonzero_exit: rejected systemctl kill followed by an independent external SIGKILL
      records fallback:rc=1, does NOT attribute broker interruption, and preserves
      DEGRADED / signal 9."""
    from phase_loop_runtime import provider_tree_proof as tp
    from phase_loop_runtime import seat_resource_caps as src_caps

    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    cg_dir = tmp_path / f"cg-cancel-systemctl-{systemctl_outcome}"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"
    runtime_dir = tmp_path / f"xdg-runtime-cancel-{systemctl_outcome}"
    runtime_dir.mkdir(mode=0o700)
    fake_systemctl = tmp_path / f"fake-cancel-systemctl-{systemctl_outcome}.sh"
    pid_file = tmp_path / f"cancel-leader-{systemctl_outcome}.pid"
    if systemctl_outcome == "zero_exit":
        fake_systemctl.write_text(
            "#!/bin/sh\n"
            f'pid=$(cat "{pid_file}")\n'
            'kill -9 "$pid"\n'
            f'printf "populated 0\\n" > "{events}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
    else:
        fake_systemctl.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_systemctl.chmod(0o700)
    monkeypatch.setattr(src_caps, "_SYSTEMCTL", fake_systemctl)
    monkeypatch.setattr(src_caps, "_runtime_dir", lambda: runtime_dir)

    proof_holder: list[tp.TreeProof] = []
    proc_holder: list[subprocess.Popen[bytes]] = []
    leader_pidfd_holder: list[int] = []
    launched = threading.Event()
    external_kill_fired: list[bool] = []

    def capped_pty_launch(
        command, *, stdin=None, stdout=None, stderr=None, text=False,
        close_fds=True, start_new_session=True, **kwargs,
    ):
        p = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
            close_fds=close_fds, start_new_session=start_new_session,
        )
        proc_holder.append(p)
        pid_file.write_text(str(p.pid), encoding="utf-8")
        leader_pidfd = os.pidfd_open(p.pid, 0)
        leader_pidfd_holder.append(leader_pidfd)
        procs_file.write_text(f"{p.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        unit = f"test-r24-1-{systemctl_outcome}.scope"
        proof = tp.TreeProof.cgroup(
            events_fd, None, unit=unit,
            kill_fallback=src_caps._systemctl_kill_fallback(unit),
        )
        proof_holder.append(proof)
        tp.attach(p, proof)
        launched.set()
        return p

    monkeypatch.setattr(pi, "launch_provider", capped_pty_launch)
    monkeypatch.setattr(pi, "_require_launch_proof", lambda *a, **k: None)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)

    orig_await_cg = pi._ProviderQuiescenceLatch._await_cgroup_quiescent

    def spy_await_cg(proc, proof, *, deadline):
        if systemctl_outcome == "nonzero_exit" and not external_kill_fired:
            external_kill_fired.append(True)
            assert proof.kill_errors == ["fallback:rc=1"], (
                f"expected failed systemctl exit recorded, got {proof.kill_errors!r}"
            )
            assert proc.poll() is None, "failed systemctl must not have killed the leader"
            signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
            proc.wait(timeout=5.0)
            procs_file.write_text("", encoding="utf-8")
            _set_fixture_cgroup_events(events, 0)
        return orig_await_cg(proc, proof, deadline=deadline)

    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch, "_await_cgroup_quiescent", staticmethod(spy_await_cg),
    )

    # Stay alive holding PTY open until cancelled/killed.
    cmd = _pty_script_command("import time; time.sleep(30)\n")
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class DeadlineCancellingBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            def _cancel_after_launch():
                assert launched.wait(timeout=5.0)
                self._shutdown_disposition = "deadline_exceeded"
                adapter.cancel()

            canceller = threading.Thread(target=_cancel_after_launch, daemon=True)
            canceller.start()
            try:
                adapter.invoke()
            except BaseException:
                pass
            finally:
                canceller.join(timeout=5.0)
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=DeadlineCancellingBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    try:
        spawned = pi._default_spawn(
            "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
            review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
            canonical_repo_authority=tmp_path,
        )
        record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
        assert record["exit_code"] == -signal.SIGKILL
        if systemctl_outcome == "zero_exit":
            assert proof_holder[0].kill_errors == []
            assert spawned[0] == "TIMEOUT"
            assert spawned[2].template == "claude leg deadline exceeded"
        else:
            assert external_kill_fired == [True]
            assert proof_holder[0].kill_errors == ["fallback:rc=1"]
            assert spawned[0] == "DEGRADED"
            assert spawned[2].template == "signal 9"
    finally:
        for pr in proof_holder:
            pr.close()
        for pfd in leader_pidfd_holder:
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        for p in proc_holder:
            try:
                p.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                pass


def test_run_bounded_systemctl_kill_recomputes_remaining_after_popen(monkeypatch, tmp_path):
    """R24-2: _run_bounded_systemctl_kill must recompute remaining timeout AFTER Popen
    returns so a slow helper launch cannot extend helper.wait() past the teardown deadline."""
    from phase_loop_runtime import provider_tree_proof as tp

    events = tmp_path / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    proof = tp.TreeProof.cgroup(os.open(events, os.O_RDONLY | os.O_CLOEXEC), None, unit="r24-2")
    clock = [100.0]
    wait_timeouts: list[float] = []

    class FakeHelper:
        pid = 999999

        def poll(self):
            return 0

        def wait(self, timeout=None):
            wait_timeouts.append(timeout)
            return 0

    def slow_popen(*args, **kwargs):
        # Simulate Popen taking 4.5s of a 5.0s teardown budget.
        clock[0] += 4.5
        return FakeHelper()

    monkeypatch.setattr(pi.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(pi.subprocess, "Popen", slow_popen)
    try:
        delivered = pi._ProviderQuiescenceLatch._run_bounded_systemctl_kill(
            ["/bin/true"], 105.0, env={}, proof=proof,
        )
        assert delivered is True
        assert wait_timeouts == [pytest.approx(0.5)]
    finally:
        proof.close()


@pytest.mark.parametrize("kill_channel", ["native_cgroup_kill", "systemctl_fallback"])
@pytest.mark.parametrize("mode", ["cancel", "teardown"])
def test_cgroup_kill_rechecks_pidfd_after_proof_lock_wait(
    monkeypatch, tmp_path, mode, kill_channel,
):
    """R25-1, R26-2, R26-3: If the leader is independently SIGKILLed strictly during the
    kill-path proof._acquire() wait (after proof.observe() and pre-lock liveness checks
    have already passed with the leader alive) while a surviving descendant keeps the
    scope populated and a background reaper holds _waitpid_lock, rechecking leader_pidfd
    after proof._acquire() prevents broker misattribution on cancel() and preserves
    exited_before_teardown=True on terminate_process() for BOTH native cgroup.kill and
    the frozen systemctl fallback, while still cleaning up the surviving descendant."""
    from phase_loop_runtime import provider_tree_proof as tp
    from phase_loop_runtime import seat_resource_caps as src_caps

    tag = f"{mode}-{kill_channel}"
    cg_dir = tmp_path / f"cg-r26-{tag}"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"

    descendant = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    descendant_pidfd = os.pidfd_open(descendant.pid, 0)
    in_reap = threading.Event()
    release_reap = threading.Event()
    descendant_killed_by_channel = threading.Event()
    leader_pidfd_holder: list[int] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    watcher_holder: list[threading.Thread] = []
    killed_during_prepare_acquire: list[bool] = []
    in_prepare_cgroup_kill = [False]

    if kill_channel == "systemctl_fallback":
        runtime_dir = tmp_path / f"xdg-r26-{tag}"
        runtime_dir.mkdir(mode=0o700)
        desc_pid_file = tmp_path / f"desc-r26-{tag}.pid"
        desc_pid_file.write_text(str(descendant.pid), encoding="utf-8")
        fake_systemctl = tmp_path / f"fake-r26-systemctl-{tag}.sh"
        fake_systemctl.write_text(
            "#!/bin/sh\n"
            f'dpid=$(cat "{desc_pid_file}")\n'
            'kill -9 "$dpid" 2>/dev/null || true\n'
            f'printf "populated 0\\n" > "{events}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        fake_systemctl.chmod(0o700)
        monkeypatch.setattr(src_caps, "_SYSTEMCTL", fake_systemctl)
        monkeypatch.setattr(src_caps, "_runtime_dir", lambda: runtime_dir)

    def launch_capped():
        p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        lpfd = os.pidfd_open(p.pid, 0)
        leader_pidfd_holder.append(lpfd)
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            in_reap.set()
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        unit = f"test-r26-{tag}.scope"
        if kill_channel == "native_cgroup_kill":
            kill_r, kill_w = os.pipe()

            def _watch_native_kill() -> None:
                try:
                    data = os.read(kill_r, 16)
                except OSError:
                    data = b""
                finally:
                    try:
                        os.close(kill_r)
                    except OSError:
                        pass
                if data:
                    try:
                        signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    descendant.wait(timeout=5.0)
                    descendant_killed_by_channel.set()
                    procs_file.write_text("", encoding="utf-8")
                    _set_fixture_cgroup_events(events, 0)
                    release_reap.set()

            watcher = threading.Thread(target=_watch_native_kill, daemon=True)
            watcher.start()
            watcher_holder.append(watcher)
            proof = tp.TreeProof.cgroup(events_fd, kill_w, unit=unit)
        else:
            proof = tp.TreeProof.cgroup(
                events_fd, None, unit=unit,
                kill_fallback=src_caps._systemctl_kill_fallback(unit),
            )
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(launch_capped, attributed=True)
    proof = proof_holder[0]

    orig_prepare = pi._ProviderQuiescenceLatch._prepare_cgroup_kill

    def spy_prepare(pr, deadline):
        in_prepare_cgroup_kill[0] = True
        try:
            return orig_prepare(pr, deadline)
        finally:
            in_prepare_cgroup_kill[0] = False

    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch, "_prepare_cgroup_kill", staticmethod(spy_prepare),
    )

    orig_acquire = proof._acquire

    def spy_acquire(deadline):
        if in_prepare_cgroup_kill[0] and not killed_during_prepare_acquire:
            # Leader MUST still be alive here (proving pre-lock liveness checks already
            # passed on a live leader before the lock-wait SIGKILL arrives).
            assert proc.poll() is None
            assert pi._ProviderQuiescenceLatch._pidfd_alive(leader_pidfd_holder[0]) is True
            killed_during_prepare_acquire.append(True)
            signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
            assert in_reap.wait(timeout=5.0)
            assert proc.returncode is None
        return orig_acquire(deadline)

    proof._acquire = spy_acquire  # type: ignore[method-assign]

    if kill_channel == "systemctl_fallback":
        orig_run_ctl = pi._ProviderQuiescenceLatch._run_bounded_systemctl_kill

        def spy_run_ctl(argv, deadline, *, env, proof):
            res = orig_run_ctl(argv, deadline, env=env, proof=proof)
            descendant.wait(timeout=5.0)
            descendant_killed_by_channel.set()
            release_reap.set()
            return res

        monkeypatch.setattr(
            pi._ProviderQuiescenceLatch, "_run_bounded_systemctl_kill", staticmethod(spy_run_ctl),
        )

    try:
        if mode == "cancel":
            latch.cancel()
            assert killed_during_prepare_acquire == [True]
            assert descendant_killed_by_channel.is_set()
            assert descendant.returncode == -signal.SIGKILL
            assert proof.kill_errors == []
            assert proc.returncode == -signal.SIGKILL
            assert latch.interrupted_process(proc) is False
        else:
            pre_exited = latch.terminate_process(proc)
            assert killed_during_prepare_acquire == [True]
            assert descendant_killed_by_channel.is_set()
            assert descendant.returncode == -signal.SIGKILL
            assert proof.kill_errors == []
            assert proc.returncode == -signal.SIGKILL
            assert pre_exited is True
        latch.release(proc)
    finally:
        release_reap.set()
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for pfd in (*leader_pidfd_holder, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        for w in watcher_holder:
            w.join(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


@pytest.mark.parametrize("kill_channel", ["native_cgroup_kill", "systemctl_fallback"])
def test_cgroup_teardown_missing_pidfd_preserves_independent_sigkill_during_lock_wait(
    monkeypatch, tmp_path, kill_channel,
):
    """R27-1: When launch-time pidfd_open() fails so latch._leader_pidfds has no entry for
    a CGROUP-proofed process, an independent external SIGKILL arriving during the kill-path
    proof._acquire() wait while a background reaper holds _waitpid_lock and a surviving
    descendant keeps the scope populated must still yield exited_before_teardown=True
    (preserving DEGRADED / signal 9 on PTY EOF) while still cleaning up the descendant."""
    from phase_loop_runtime import provider_tree_proof as tp
    from phase_loop_runtime import seat_resource_caps as src_caps

    real_pidfd_open = os.pidfd_open
    tag = f"missing-pidfd-{kill_channel}"
    cg_dir = tmp_path / f"cg-r27-{tag}"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"

    descendant = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    descendant_pidfd = real_pidfd_open(descendant.pid, 0)
    in_reap = threading.Event()
    release_reap = threading.Event()
    descendant_killed_by_channel = threading.Event()
    leader_pidfd_holder: list[int] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    watcher_holder: list[threading.Thread] = []
    killed_during_prepare_acquire: list[bool] = []
    in_prepare_cgroup_kill = [False]

    if kill_channel == "systemctl_fallback":
        runtime_dir = tmp_path / f"xdg-r27-{tag}"
        runtime_dir.mkdir(mode=0o700)
        desc_pid_file = tmp_path / f"desc-r27-{tag}.pid"
        desc_pid_file.write_text(str(descendant.pid), encoding="utf-8")
        fake_systemctl = tmp_path / f"fake-r27-systemctl-{tag}.sh"
        fake_systemctl.write_text(
            "#!/bin/sh\n"
            f'dpid=$(cat "{desc_pid_file}")\n'
            'kill -9 "$dpid" 2>/dev/null || true\n'
            f'printf "populated 0\\n" > "{events}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        fake_systemctl.chmod(0o700)
        monkeypatch.setattr(src_caps, "_SYSTEMCTL", fake_systemctl)
        monkeypatch.setattr(src_caps, "_runtime_dir", lambda: runtime_dir)

    def launch_capped():
        p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        lpfd = real_pidfd_open(p.pid, 0)
        leader_pidfd_holder.append(lpfd)
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        orig_handle = p._handle_exitstatus

        def delayed_handle(sts, *args, **kwargs):
            in_reap.set()
            procs_file.write_text(f"{descendant.pid}\n", encoding="utf-8")
            release_reap.wait(timeout=5.0)
            return orig_handle(sts, *args, **kwargs)

        p._handle_exitstatus = delayed_handle  # type: ignore[method-assign]
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        unit = f"test-r27-{tag}.scope"
        if kill_channel == "native_cgroup_kill":
            kill_r, kill_w = os.pipe()

            def _watch_native_kill() -> None:
                try:
                    data = os.read(kill_r, 16)
                except OSError:
                    data = b""
                finally:
                    try:
                        os.close(kill_r)
                    except OSError:
                        pass
                if data:
                    try:
                        signal.pidfd_send_signal(descendant_pidfd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    descendant.wait(timeout=5.0)
                    descendant_killed_by_channel.set()
                    procs_file.write_text("", encoding="utf-8")
                    _set_fixture_cgroup_events(events, 0)
                    release_reap.set()

            watcher = threading.Thread(target=_watch_native_kill, daemon=True)
            watcher.start()
            watcher_holder.append(watcher)
            proof = tp.TreeProof.cgroup(events_fd, kill_w, unit=unit)
        else:
            proof = tp.TreeProof.cgroup(
                events_fd, None, unit=unit,
                kill_fallback=src_caps._systemctl_kill_fallback(unit),
            )
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    # Simulate unavailable launch-time pidfd capture.
    monkeypatch.setattr(
        pi.os,
        "pidfd_open",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError(pi.errno.ENOSYS, "pidfd unavailable")),
    )
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(launch_capped, attributed=True)
    assert id(proc) not in latch._leader_pidfds
    proof = proof_holder[0]

    orig_prepare = pi._ProviderQuiescenceLatch._prepare_cgroup_kill

    def spy_prepare(pr, deadline):
        in_prepare_cgroup_kill[0] = True
        try:
            return orig_prepare(pr, deadline)
        finally:
            in_prepare_cgroup_kill[0] = False

    monkeypatch.setattr(
        pi._ProviderQuiescenceLatch, "_prepare_cgroup_kill", staticmethod(spy_prepare),
    )

    orig_acquire = proof._acquire

    def spy_acquire(deadline):
        if in_prepare_cgroup_kill[0] and not killed_during_prepare_acquire:
            assert proc.poll() is None
            killed_during_prepare_acquire.append(True)
            signal.pidfd_send_signal(leader_pidfd_holder[0], signal.SIGKILL)
            assert in_reap.wait(timeout=5.0)
            assert proc.returncode is None
        return orig_acquire(deadline)

    proof._acquire = spy_acquire  # type: ignore[method-assign]

    if kill_channel == "systemctl_fallback":
        orig_run_ctl = pi._ProviderQuiescenceLatch._run_bounded_systemctl_kill

        def spy_run_ctl(argv, deadline, *, env, proof):
            res = orig_run_ctl(argv, deadline, env=env, proof=proof)
            descendant.wait(timeout=5.0)
            descendant_killed_by_channel.set()
            release_reap.set()
            return res

        monkeypatch.setattr(
            pi._ProviderQuiescenceLatch, "_run_bounded_systemctl_kill", staticmethod(spy_run_ctl),
        )

    try:
        pre_exited = latch.terminate_process(proc)
        assert killed_during_prepare_acquire == [True]
        assert descendant_killed_by_channel.is_set()
        assert descendant.returncode == -signal.SIGKILL
        assert proof.kill_errors == []
        assert proc.returncode == -signal.SIGKILL
        assert pre_exited is True
        latch.release(proc)
    finally:
        release_reap.set()
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for pfd in (*leader_pidfd_holder, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        for w in watcher_holder:
            w.join(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


@pytest.mark.parametrize("scenario", ["cancel_prepare", "teardown_prepare", "cancel_witness"])
def test_cgroup_kill_retries_transient_proof_lock_contention(monkeypatch, tmp_path, scenario):
    """R28-1 & R29-1: Transient proof._lock contention (one busy 50ms slice returning False)
    during _prepare_cgroup_kill() (cancel/teardown) or _cgroup_contains_pid()'s _dup_witness()
    (cancel) must retry up to deadline so cancellation preserves broker attribution and
    teardown/cancel still clean up surviving descendants."""
    from phase_loop_runtime import provider_tree_proof as tp

    cg_dir = tmp_path / f"cg-r29-{scenario}"
    cg_dir.mkdir()
    events = cg_dir / "cgroup.events"
    _set_fixture_cgroup_events(events, 1)
    procs_file = cg_dir / "cgroup.procs"

    descendant = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    descendant_pidfd = os.pidfd_open(descendant.pid, 0)
    descendant_killed = threading.Event()
    leader_pidfd_holder: list[int] = []
    proof_holder: list[tp.TreeProof] = []
    reaper_holder: list[threading.Thread] = []
    watcher_holder: list[threading.Thread] = []
    in_target_phase = [False]
    target_acquire_attempts: list[int] = []

    def launch_capped():
        p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        lpfd = os.pidfd_open(p.pid, 0)
        leader_pidfd_holder.append(lpfd)
        procs_file.write_text(f"{p.pid}\n{descendant.pid}\n", encoding="utf-8")
        events_fd = os.open(events, os.O_RDONLY | os.O_CLOEXEC)
        kill_r, kill_w = os.pipe()

        def _watch_native_kill() -> None:
            try:
                data = os.read(kill_r, 16)
            except OSError:
                data = b""
            finally:
                try:
                    os.close(kill_r)
                except OSError:
                    pass
            if data:
                for pfd in (lpfd, descendant_pidfd):
                    try:
                        signal.pidfd_send_signal(pfd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                descendant.wait(timeout=5.0)
                descendant_killed.set()
                procs_file.write_text("", encoding="utf-8")
                _set_fixture_cgroup_events(events, 0)

        watcher = threading.Thread(target=_watch_native_kill, daemon=True)
        watcher.start()
        watcher_holder.append(watcher)
        proof = tp.TreeProof.cgroup(events_fd, kill_w, unit=f"test-r29-{scenario}.scope")
        proof_holder.append(proof)
        tp.attach(p, proof)
        reaper = threading.Thread(target=p.wait, daemon=True)
        reaper.start()
        reaper_holder.append(reaper)
        return p

    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(launch_capped, attributed=True)
    proof = proof_holder[0]

    if scenario == "cancel_witness":
        orig_contains = pi._ProviderQuiescenceLatch._cgroup_contains_pid

        def spy_contains(pr, pid, deadline):
            in_target_phase[0] = True
            try:
                return orig_contains(pr, pid, deadline)
            finally:
                in_target_phase[0] = False

        monkeypatch.setattr(
            pi._ProviderQuiescenceLatch, "_cgroup_contains_pid", staticmethod(spy_contains),
        )
    else:
        orig_prepare = pi._ProviderQuiescenceLatch._prepare_cgroup_kill

        def spy_prepare(pr, deadline):
            in_target_phase[0] = True
            try:
                return orig_prepare(pr, deadline)
            finally:
                in_target_phase[0] = False

        monkeypatch.setattr(
            pi._ProviderQuiescenceLatch, "_prepare_cgroup_kill", staticmethod(spy_prepare),
        )

    orig_acquire = proof._acquire

    def spy_acquire(deadline):
        if in_target_phase[0]:
            attempt = len(target_acquire_attempts) + 1
            target_acquire_attempts.append(attempt)
            if attempt == 1:
                proof.state_lock_busy += 1
                return False
        return orig_acquire(deadline)

    proof._acquire = spy_acquire  # type: ignore[method-assign]

    try:
        if scenario in ("cancel_prepare", "cancel_witness"):
            latch.cancel()
            assert target_acquire_attempts == [1, 2]
            assert descendant_killed.is_set()
            assert descendant.returncode == -signal.SIGKILL
            assert proof.kill_errors == []
            assert proc.returncode == -signal.SIGKILL
            assert latch.interrupted_process(proc) is True
        else:
            pre_exited = latch.terminate_process(proc)
            assert target_acquire_attempts == [1, 2]
            assert descendant_killed.is_set()
            assert descendant.returncode == -signal.SIGKILL
            assert proof.kill_errors == []
            assert proc.returncode == -signal.SIGKILL
            assert pre_exited is False
        latch.release(proc)
    finally:
        latch.close_pidfds()
        for pr in proof_holder:
            pr.close()
        for pfd in (*leader_pidfd_holder, descendant_pidfd):
            try:
                signal.pidfd_send_signal(pfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(pfd)
        descendant.wait(timeout=5.0)
        for w in watcher_holder:
            w.join(timeout=5.0)
        for r in reaper_holder:
            r.join(timeout=5.0)


@pytest.mark.parametrize("cancel_stage", ["early_post_proof", "normal_tui_cancel"])
def test_monitor_cancel_survives_jail_cleanup_error_early_and_normal_tui(
    monkeypatch, tmp_path, cancel_stage,
):
    """R21-2: A jail teardown OSError inside real _cleanup_jailed_seat() must NOT replace a
    monitor cancellation on either the early post-proof cancel path or the normal TUI
    review_operation_cancelled return path."""
    seat = _FakeSeat(tmp_path)
    seat.review_dir = tmp_path / "review"
    seat.review_dir.mkdir(parents=True, exist_ok=True)
    real_cleanup = pi._cleanup_jailed_seat
    _patch_jailed_seat_io(monkeypatch)
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", real_cleanup)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])
    cleanup_called: list[bool] = []

    def boom_close_jail_fds(_jail):
        cleanup_called.append(True)
        raise OSError("injected jail teardown failure during monitor cancel")

    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", boom_close_jail_fds)

    class MonitorDouble:
        def __init__(self, cancelled: bool) -> None:
            self.cancel = threading.Event()
            if cancelled:
                self.cancel.set()

    if cancel_stage == "early_post_proof":
        monitor = MonitorDouble(cancelled=True)
    else:
        monitor = MonitorDouble(cancelled=False)
        monkeypatch.setattr(
            pi,
            "_run_claude_tui_session",
            lambda **k: (1, "", "review_operation_cancelled", ""),
        )
    sink: list[pi._LegFailure] = []
    status, text = pi._exec_jailed_claude_leg(
        seat, timeout_s=5, backstop_s=5, model=None, effort=None,
        prompt="p", broker_evidence={}, failure_detail_sink=sink,
        review_monitor=monitor,
    )
    assert cleanup_called, "real _cleanup_jailed_seat did not run"
    assert (status, text) == ("UNAVAILABLE", "")
    assert [f.template for f in sink] == ["review_operation_cancelled"]


def test_pre_eof_independent_sigterm_before_signal_delivery_preserves_signal_15(monkeypatch, tmp_path):
    """If a live pre-EOF TUI child independently exits via SIGTERM (-15) after cancel()
    enters and immediately before os.killpg delivers SIGKILL, the kernel locks exit at -15
    (!= -9), so interrupted_process(proc) is False and broker deadline preserves DEGRADED / signal 15."""
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    started = tmp_path / "started"
    self_sigterm = tmp_path / "self_sigterm"
    injected = [False]
    orig_killpg = pi.os.killpg

    def gap_killpg(pgid, sig):
        if sig == signal.SIGKILL and not injected[0]:
            injected[0] = True
            # Force independent SIGTERM right before SIGKILL enters the kernel.
            self_sigterm.write_text("1")
            _wait_zombie(pgid)
        return orig_killpg(pgid, sig)

    monkeypatch.setattr(pi.os, "killpg", gap_killpg)
    cmd = _pty_script_command(
        "import os, pathlib, signal, time\n"
        f"pathlib.Path({str(started)!r}).write_text('1')\n"
        "print('ready', flush=True)\n"
        f"while not pathlib.Path({str(self_sigterm)!r}).exists():\n"
        "    time.sleep(0.01)\n"
        "os.kill(os.getpid(), signal.SIGTERM)\n"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)

    class PreEofGapBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            t = threading.Thread(target=adapter.invoke)
            t.start()
            deadline = time.monotonic() + 5.0
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started.exists()
            self._shutdown_disposition = "deadline_exceeded"
            adapter.cancel()
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=PreEofGapBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert injected == [True]
    assert spawned[0] == "DEGRADED"
    assert spawned[1] == ""
    assert spawned[2].template == "signal 15"
    record = _load_retained_leg_record(tmp_path / "state", spawned.leg_exec_metadata)
    assert record["exit_code"] == -signal.SIGTERM


@pytest.mark.parametrize("kind", ["token_in_output", "unsafe_output"])
def test_late_cancel_after_normal_tui_return_preserves_canonical_output_containment(monkeypatch, tmp_path, kind):
    """A token or unsafe canonical object written during process shutdown (after the TUI loop's
    last read) must still be caught by _read_seat_final() before teardown even when the broker
    cancels right after the TUI returns normally."""
    seat = _FakeSeat(tmp_path)
    shutdown_written = [False]
    _patch_jailed_seat_io(monkeypatch)
    orig_read = pi._seat_uid.read_in_h

    def phased_read(holder_pid, root, relpath, cap):
        if relpath == seat_jail.CLAUDE_OUTPUT_NAME and shutdown_written[0]:
            if kind == "unsafe_output":
                raise seat_jail.UnsafeSeatObject("symlink_output")
            return b"late shutdown output " + seat.token
        return orig_read(holder_pid, root, relpath, cap)

    monkeypatch.setattr(pi._seat_uid, "read_in_h", phased_read)
    real_terminate = pi._terminate_process_group

    def write_during_shutdown(proc, *args, **kwargs):
        res = real_terminate(proc, *args, **kwargs)
        # Canonical output becomes tokenized/unsafe only during TUI finally teardown,
        # strictly after the TUI loop's last _current_output() check.
        shutdown_written[0] = True
        return res

    monkeypatch.setattr(pi, "_terminate_process_group", write_during_shutdown)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    monkeypatch.setattr(
        pi,
        "_broker_claude_tui_command",
        lambda **k: _pty_script_command("import sys; sys.exit(1)"),
    )

    class LateCancelBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            adapter.invoke()
            self._cancel_event.set()
            self._shutdown_disposition = "operation_cancelled"
            self.evidence["broker_failure_disposition"] = "operation_cancelled"
            raise ValueError("credentialless broker client failed: cancelled")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=LateCancelBroker)
    monkeypatch.setattr(pi, "_prepare_jailed_claude", lambda *a, **k: seat)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    assert shutdown_written == [True]
    expected = "claude_seat_token_in_output" if kind == "token_in_output" else "seat_sandbox_refused:output_unsafe"
    assert spawned[0] == "DEGRADED"
    assert spawned[1] == ""
    assert spawned[2].template == expected


@pytest.mark.parametrize("case", ["rate_limited", "tui_stalled", "containment_token", "unrelated_value_error", "local_rc124_long_bound"])
def test_broker_disposition_preserves_typed_failures_and_containment_and_long_timeout(monkeypatch, tmp_path, case):
    def fake_exec(seat, *, failure_detail_sink=None, **kwargs):
        if case == "rate_limited":
            failure_detail_sink.append(pi._LegFailure(template="claude_seat_rate_limited"))
            return "DEGRADED", ""
        if case == "tui_stalled":
            failure_detail_sink.append(pi._LegFailure(template="claude_tui_stalled"))
            return "DEGRADED", ""
        if case == "containment_token":
            return pi._jailed_failure("claude_seat_token_in_output", failure_detail_sink)
        if case == "local_rc124_long_bound":
            # Run real _exec_jailed_claude_leg classification for >6-digit backstop_s=10_000_000.
            failure_detail_sink.append(pi._LegFailure(pi._HarnessCode("timeout")))
            return "TIMEOUT", ""
        return "DEGRADED", ""

    class CaseBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            if case == "local_rc124_long_bound":
                return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence
            if case == "unrelated_value_error":
                raise ValueError("credentialless broker client failed: broken pipe")
            self._shutdown_disposition = "deadline_exceeded"
            self.evidence["broker_failure_disposition"] = "deadline_exceeded"
            raise ValueError("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, broker_cls=CaseBroker, exec_fn=fake_exec)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    if case == "rate_limited":
        assert spawned[0] == "DEGRADED" and spawned[1] == ""
        assert spawned[2].template == "claude_seat_rate_limited"
    elif case == "tui_stalled":
        assert spawned[0] == "DEGRADED" and spawned[1] == ""
        assert spawned[2].template == "claude_tui_stalled"
    elif case == "containment_token":
        assert spawned[0] == "DEGRADED" and spawned[1] == ""
        assert spawned[2].template == "claude_seat_token_in_output"
    elif case == "local_rc124_long_bound":
        assert spawned[0] == "TIMEOUT" and spawned[1] == ""
        assert spawned[2].template == "timeout"
    else:
        assert spawned[0] == "DEGRADED" and spawned[1] == ""
        assert not (
            isinstance(spawned[2], pi._LegFailure)
            and spawned[2].template in {"claude leg deadline exceeded", "review_operation_cancelled"}
        )


def _spawn_ended_by_the_broker(monkeypatch, tmp_path, transport, detail, disposition,
                               error=ValueError):
    """``_default_spawn`` with a leg that has already ended on ``detail`` (``None`` for no
    detail) when the broker ends its own wait with ``disposition`` (``None`` for a normal end)."""
    def run_jailed(seat, *, failure_detail_sink=None, **kwargs):
        if detail is not None:
            failure_detail_sink.append(pi._LegFailure(template=detail))
        return "DEGRADED", ""

    class EndingBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            status, text = adapter.invoke()
            if disposition is None:
                return {"schema": "parent_unix_broker.v1", "status": status, "text": text}, self.evidence
            adapter.cancel()
            self._shutdown_disposition = disposition
            if disposition != "unnamed":
                self.evidence["broker_failure_disposition"] = disposition
            raise error("credentialless broker client failed: deadline")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(
        monkeypatch, tmp_path, broker_cls=EndingBroker, exec_fn=run_jailed)
    ct = pi._claude_seat_transport
    monkeypatch.setattr(ct, "resolve_jailed_claude_transport", lambda env=None: (transport, None))
    monkeypatch.setattr(ct, "transport_module", lambda name: SimpleNamespace(run_jailed=run_jailed))
    monkeypatch.setattr(pi, "_claude_sdk_preflight", lambda *a, **k: None)
    spawned = pi._default_spawn(
        "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
        review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
        canonical_repo_authority=tmp_path,
    )
    return spawned[0], spawned[1], getattr(spawned[2], "template", spawned[2])


#: How a brokered leg ends when the broker's own failure is all that is known.
_BROKER_FAILED = ("DEGRADED", "", "unknown failure; CLI output not retained")
_BROKER_ENDS = [None, "deadline_exceeded", "operation_cancelled"]


@pytest.mark.parametrize("disposition", _BROKER_ENDS)
@pytest.mark.parametrize("transport", ["tui", "print", "sdk"])
@pytest.mark.parametrize("code", sorted(pi._CLAUDE_CONTAINMENT_CODES))
def test_the_leg_keeps_its_own_result_when_the_broker_ends_first(
        monkeypatch, tmp_path, transport, disposition, code):
    assert _spawn_ended_by_the_broker(
        monkeypatch, tmp_path, transport, code, disposition) == ("DEGRADED", "", code)


@pytest.mark.parametrize("disposition", ["deadline_exceeded", "operation_cancelled"])
@pytest.mark.parametrize("detail", [None, "claude_seat_rate_limited"])
def test_an_ordinary_sdk_leg_still_ends_as_the_broker_does(
        monkeypatch, tmp_path, detail, disposition):
    assert _spawn_ended_by_the_broker(
        monkeypatch, tmp_path, "sdk", detail, disposition) == _BROKER_FAILED


@pytest.mark.parametrize("detail, disposition, expected", [
    (None, "deadline_exceeded", ("TIMEOUT", "", "claude leg deadline exceeded")),
    ("claude_seat_rate_limited", "deadline_exceeded", ("DEGRADED", "", "claude_seat_rate_limited")),
    (None, "operation_cancelled", ("UNAVAILABLE", "", "review_operation_cancelled")),
    ("claude_seat_rate_limited", "operation_cancelled",
     ("UNAVAILABLE", "", "review_operation_cancelled")),
])
@pytest.mark.parametrize("transport", ["tui", "print"])
def test_the_brokers_deadline_or_cancel_ends_print_as_it_ends_the_tui(
        monkeypatch, tmp_path, transport, detail, disposition, expected):
    assert _spawn_ended_by_the_broker(
        monkeypatch, tmp_path, transport, detail, disposition) == expected


@pytest.mark.parametrize("transport", ["tui", "print", "sdk"])
@pytest.mark.parametrize("disposition, error", [
    ("unnamed", ValueError), ("deadline_exceeded", type("OtherFailure", (ValueError,), {}))])
def test_another_broker_failure_is_not_replaced_by_the_legs_result(
        monkeypatch, tmp_path, transport, disposition, error):
    """Only the broker's own deadline or cancellation ends a leg that has a result."""
    assert _spawn_ended_by_the_broker(
        monkeypatch, tmp_path, transport, min(pi._CLAUDE_CONTAINMENT_CODES), disposition,
        error) == _BROKER_FAILED


def test_local_rc124_long_bound_in_exec_jailed_claude_leg(monkeypatch, tmp_path):
    seat = _FakeSeat(tmp_path)
    _patch_jailed_seat_io(monkeypatch)
    monkeypatch.setattr(
        pi,
        "_run_claude_tui_session",
        lambda **k: (124, "", pi._HarnessCode("timeout after 10000000s"), ""),
    )
    sink: list[pi._LegFailure] = []
    status, text = pi._exec_jailed_claude_leg(
        seat, timeout_s=10_000_000, backstop_s=10_000_000, model=None, effort=None,
        prompt="p", broker_evidence={}, failure_detail_sink=sink,
    )
    assert (status, text) == ("TIMEOUT", "")
    assert [f.template for f in sink] == ["timeout"]


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def _prepare_board_review_auth(board: Board, artifact: str, repo: Path):
    token = pi.set_review_instruction_digest(pi._resolve_brief("review", None))
    try:
        return pi.prepare_review_isolation_authorization(
            board,
            artifact,
            mode="review",
            canonical_repo_authority=repo,
            stage_review_tree=True,
        )
    finally:
        pi.reset_review_instruction_digest(token)


def test_bounded_board_login_wait_cancel_and_no_native_fill(monkeypatch, tmp_path):
    """Bounded-board login-wait cancel preserves UNAVAILABLE/review_operation_cancelled across provider seam with no native fill."""
    repo = _init_git_repo(tmp_path / "repo")

    def cancel_login(*a, **k):
        raise seat_credentials.LoginWaitCancelled("review_operation_cancelled")

    # Direct _default_spawn still raises _ReviewOperationCancelled.
    with monkeypatch.context() as mp_direct:
        _patch_jailed_claude_spawn_env(mp_direct, tmp_path, login_wait_fn=cancel_login, patch_auth=True)
        with pytest.raises(pi._ReviewOperationCancelled):
            pi._default_spawn(
                "claude", "ARTIFACT", mode="review", model="claude-opus-4-6",
                review_authorization=SimpleNamespace(staged_tree_sha256="a" * 64),
                canonical_repo_authority=repo,
            )

    # Through the real provider seam + bounded invoke_board with native-fill-eligible model.
    _patch_jailed_claude_spawn_env(monkeypatch, tmp_path, login_wait_fn=cancel_login, patch_auth=False)
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_claude_tui_policy_model", lambda _m: False)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "supported"))
    claude = next(s for s in DEFAULT_SEATS if s.harness == "claude")
    board = Board(name="claude-only", purpose="premerge-review", seats=(claude,))
    auth = _prepare_board_review_auth(board, "ARTIFACT", repo)
    panel = pi.invoke_board(
        board,
        "ARTIFACT",
        matrix=default_matrix(env={}, probe=lambda *a: True),
        base_env={},
        repo_dir=repo,
        mode="review",
        review_authorization=auth,
        canonical_repo_authority=repo,
    )
    leg = panel.legs[0]
    assert leg.status == "UNAVAILABLE"
    assert leg.text == ""
    assert leg.detail == "review_operation_cancelled"
    assert leg.needs_native_agent is None
    meta = getattr(leg, "_leg_exec_metadata", None)
    assert meta is not None and meta.get("recorded_refusal") == "review_operation_cancelled"
    record = _load_retained_leg_record(tmp_path / "state", meta)
    assert record["refusal"] == "review_operation_cancelled"
    # Governed review treats empty-text UNAVAILABLE and TIMEOUT as degraded warning, never BLOCK.
    findings_u = governed_review._findings_from_panel(panel)
    assert all(f.severity != "block" for f in findings_u)
    findings_t = governed_review._findings_from_panel(pi.PanelResult((
        pi.PanelLegResult(leg="claude", status="TIMEOUT", text="", detail="claude leg deadline exceeded", seat_key=leg.seat_key),
    )))
    assert all(f.severity != "block" for f in findings_t)


def test_bounded_board_cancel_after_launch_wakes_broker_and_returns_unavailable(monkeypatch, tmp_path):
    """Setting _BOARD_CANCEL after launch wakes the REAL ParentUnixBroker + REAL TUI PTY child
    through bounded invoke_board and returns UNAVAILABLE / review_operation_cancelled."""
    cancel_ev = threading.Event()
    started = tmp_path / "pty_started"
    _patch_jailed_seat_io(monkeypatch)
    _patch_real_pty_launch(monkeypatch, tmp_path)
    cmd = _pty_script_command(
        f"import pathlib, time; pathlib.Path({str(started)!r}).write_text('1'); print('ready', flush=True); time.sleep(30)"
    )
    monkeypatch.setattr(pi, "_broker_claude_tui_command", lambda **k: cmd)
    # Use the REAL ParentUnixBroker and REAL _exec_jailed_claude_leg (broker_cls=None, exec_fn=None).
    _patch_jailed_claude_spawn_env(
        monkeypatch, tmp_path, broker_cls=None, exec_fn=None, patch_auth=False,
    )
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_claude_tui_policy_model", lambda _m: False)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "supported"))

    def trigger_cancel():
        deadline = time.monotonic() + 10.0
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists(), "real PTY child never started through ParentUnixBroker"
        cancel_ev.set()

    trigger = threading.Thread(target=trigger_cancel)
    trigger.start()
    repo = _init_git_repo(tmp_path / "repo")
    claude = next(s for s in DEFAULT_SEATS if s.harness == "claude")
    board = Board(name="claude-only", purpose="premerge-review", seats=(claude,))
    auth = _prepare_board_review_auth(board, "ARTIFACT", repo)
    panel = pi.invoke_board(
        board,
        "ARTIFACT",
        matrix=default_matrix(env={}, probe=lambda *a: True),
        base_env={},
        cancel_event=cancel_ev,
        repo_dir=repo,
        mode="review",
        review_authorization=auth,
        canonical_repo_authority=repo,
    )
    trigger.join(timeout=5.0)
    assert started.exists()
    leg = panel.legs[0]
    assert leg.status == "UNAVAILABLE"
    assert leg.text == ""
    assert leg.detail == "review_operation_cancelled"
    assert leg.needs_native_agent is None
    meta = getattr(leg, "_leg_exec_metadata", None)
    assert meta is not None and meta.get("recorded_refusal") == "review_operation_cancelled"
    record = _load_retained_leg_record(tmp_path / "state", meta)
    assert record["refusal"] == "review_operation_cancelled"
    assert leg.harden_isolation_evidence is not None
    assert leg.harden_isolation_evidence.get("broker_failure_disposition") == "operation_cancelled"


@pytest.mark.parametrize("write_failed,containment", [(False, True), (True, True), (True, False)])
def test_heartbeat_wrapper_preserves_claude_containment_and_write_failed_priority(
    monkeypatch, tmp_path, write_failed, containment,
):
    cancel_ev = threading.Event()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "supported"))

    def fake_provider(leg, artifact, *, review_monitor=None, **kwargs):
        cancel_ev.set()
        if write_failed and review_monitor is not None:
            review_monitor.write_failed = True
        if containment:
            return pi._BrokeredSpawnResult(
                "DEGRADED", "", pi._LegFailure(template="claude_seat_token_in_output"),
                seat_notices=("claude_seat_token_in_output",),
            )
        return pi._BrokeredSpawnResult("DEGRADED", "", pi._LegFailure(template="claude_tui_stalled"))

    monkeypatch.setattr(pi, "_default_spawn_via_provider", fake_provider)
    claude = next(s for s in DEFAULT_SEATS if s.harness == "claude")
    board = Board(name="claude-only", purpose="premerge-review", seats=(claude,))
    panel = invoke_sanctioned_board_control(
        board,
        "ARTIFACT",
        matrix=default_matrix(env={}, probe=lambda *a: True),
        base_env={},
        cancel_event=cancel_ev,
        repo_dir=tmp_path,
        stream_dir=tmp_path / "monitor",
        monitoring_policy="heartbeat_only",
    )
    leg = panel.legs[0]
    if write_failed:
        assert leg.detail == "review_monitoring_write_failed"
    else:
        assert leg.status == "DEGRADED"
        assert leg.detail == "claude_seat_token_in_output"
