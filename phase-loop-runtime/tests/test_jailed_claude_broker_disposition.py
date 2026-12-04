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

    monkeypatch.setattr(pi._seat_uid, "read_in_h", fake_read)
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
    seat = _FakeSeat(tmp_path)
    monkeypatch.setattr(pi, "_build_claude_auth_jail", lambda s, d, t: s.jail)
    monkeypatch.setattr(pi._seat_jail, "close_jail_fds", lambda j: None)
    monkeypatch.setattr(pi._seat_uid, "teardown_in_h", lambda *a, **k: [])

    def fake_run_liveness(*args, stdout_guard=None, **kwargs):
        stdout_guard(b"status output containing " + seat.token)
        raise pi._ReviewOperationCancelled("review_operation_cancelled")

    monkeypatch.setattr(pi, "_run_leg_with_liveness", fake_run_liveness)
    with pytest.raises(pi._claude_seat_transport.TransportRefused) as exc_info:
        pi._jailed_claude_login_proof(seat, caller_env={})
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
        assert record["exit_code"] == -signal.SIGTERM
    elif ordering in {"independent_sigterm_before_cancel", "independent_sigterm_after_eof_wait_before_cancel"}:
        assert spawned[2].template == "signal 15"
        assert record["exit_code"] == -signal.SIGTERM
    else:
        assert spawned[2].template == "claude_tui_pty_eof_no_output"
        assert record["exit_code"] == 1


def test_real_pty_mid_reap_serialization_preserves_independent_sigterm(tmp_path):
    """Serializing poll() under _ProviderQuiescenceLatch._condition prevents cancel() from misclassifying an in-progress reap."""
    latch = pi._ProviderQuiescenceLatch()
    proc = latch.launch(
        lambda: subprocess.Popen(
            [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"],
            start_new_session=True,
        )
    )
    won, pre_rc = latch.record_terminal_before_cancel(proc)
    assert won is True
    # Wait until kernel has terminated the child so next poll() reaps -15.
    deadline = time.monotonic() + 5.0
    while proc.poll is None or time.monotonic() < deadline:
        # Check /proc/<pid>/stat zombie state without reaping via proc.poll().
        try:
            stat_txt = Path(f"/proc/{proc.pid}/stat").read_text()
            if ") Z " in stat_txt:
                break
        except OSError:
            break
        time.sleep(0.01)

    orig_poll = proc.poll
    in_reap = threading.Event()
    release_reap = threading.Event()

    def paused_poll():
        rc = orig_poll()
        if not in_reap.is_set():
            in_reap.set()
            release_reap.wait(timeout=5.0)
        return rc

    proc.poll = paused_poll  # type: ignore[method-assign]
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
    # While waiter holds _condition mid-reap, cancel() must block instead of seeing None.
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
    """Setting _BOARD_CANCEL after launch wakes broker_cancel_event for bounded jailed Claude."""
    cancel_ev = threading.Event()
    started = threading.Event()
    broker_saw_cancel = threading.Event()

    def fake_exec(seat, *, quiescence_latch=None, **kwargs):
        started.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if quiescence_latch is not None and getattr(quiescence_latch, "_cancelled", False):
                quiescence_latch.raise_if_set()
            time.sleep(0.01)
        raise AssertionError("exec was not cancelled by broker")

    class WaitCancelBroker:
        def __init__(self, *args, **kwargs):
            self.evidence: dict[str, object] = {}
            self._cancel_event = threading.Event()
            self._shutdown_disposition: str | None = None

        def run_credentialless_client(self, adapter, *, deadline_s=None, cancel_event=None):
            assert cancel_event is not None, "_BOARD_CANCEL must be forwarded to broker_cancel_event for bounded jailed Claude"
            t = threading.Thread(target=adapter.invoke)
            t.start()
            assert started.wait(timeout=5.0)
            assert cancel_event.wait(timeout=5.0)
            broker_saw_cancel.set()
            self._cancel_event.set()
            self._shutdown_disposition = "operation_cancelled"
            adapter.cancel()
            t.join(timeout=5.0)
            assert not t.is_alive()
            self.evidence["broker_failure_disposition"] = "operation_cancelled"
            raise ValueError("credentialless broker client failed: cancelled")

        def close(self):
            pass

    _patch_jailed_claude_spawn_env(
        monkeypatch, tmp_path, broker_cls=WaitCancelBroker, exec_fn=fake_exec, patch_auth=False,
    )
    monkeypatch.setattr(pi, "_under_claude_code", lambda env=None: False)
    monkeypatch.setattr(pi, "_claude_tui_policy_model", lambda _m: False)
    monkeypatch.setattr(pi, "_claude_code_support_status", lambda *a, **k: (True, "supported"))

    def trigger_cancel():
        assert started.wait(timeout=5.0)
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
    assert broker_saw_cancel.is_set()
    leg = panel.legs[0]
    assert leg.status == "UNAVAILABLE"
    assert leg.text == ""
    assert leg.detail == "review_operation_cancelled"
    assert leg.needs_native_agent is None
    meta = getattr(leg, "_leg_exec_metadata", None)
    assert meta is not None and meta.get("recorded_refusal") == "review_operation_cancelled"
    record = _load_retained_leg_record(tmp_path / "state", meta)
    assert record["refusal"] == "review_operation_cancelled"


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
