"""Unit and end-to-end regressions for Darwin process-group cleanup
(Consiliency/agent-harness#2392)."""

from __future__ import annotations

import ctypes
import dis
import errno
import os
import signal
import sys
import time

import pytest

from phase_loop_runtime import launcher


def _make_kinfo_records(entries: list[tuple[int, int]]) -> bytes:
    """Pack minimal 64-bit Darwin struct kinfo_proc records (stride 648, p_stat@36, p_pid@40)."""
    out = bytearray(len(entries) * launcher._DARWIN_KINFO_PROC_SIZE)
    for index, (pid, p_stat) in enumerate(entries):
        base = index * launcher._DARWIN_KINFO_PROC_SIZE
        ctypes.c_uint8.from_buffer(out, base + launcher._DARWIN_KINFO_P_STAT_OFFSET).value = p_stat
        ctypes.c_int32.from_buffer(out, base + launcher._DARWIN_KINFO_P_PID_OFFSET).value = pid
    return bytes(out)


def _patch_darwin_sysctl(monkeypatch, handler):
    """Patch ctypes.CDLL so _live_pgid_members_exist_darwin invokes *handler*."""

    class FakeLibC:
        def __init__(self, name, use_errno=False):
            assert name is None
            assert use_errno is True
            self.sysctl = handler

    monkeypatch.setattr(ctypes, "CDLL", FakeLibC)


def test_darwin_sysctl_enumeration_abi_and_filtering(monkeypatch):
    """Verify 64-bit Darwin sysctl(KERN_PROC_PGRP) ABI, SZOMB filtering, and leader exclusion."""
    seen_mibs: list[list[int]] = []
    records = _make_kinfo_records([(1001, launcher._DARWIN_SZOMB), (1002, 2)])

    def fake_sysctl(mib_ptr, mib_len, buf, len_ptr, newp, newlen):
        assert mib_len == 4
        assert newp is None and newlen == 0
        mib_vals = [int(mib_ptr[i]) for i in range(4)]
        seen_mibs.append(mib_vals)
        size_obj = len_ptr._obj
        if buf is None:
            size_obj.value = len(records)
            return 0
        assert size_obj.value >= len(records)
        ctypes.memmove(buf, records, len(records))
        size_obj.value = len(records)
        return 0

    _patch_darwin_sysctl(monkeypatch, fake_sysctl)
    monkeypatch.setattr(launcher.sys, "platform", "darwin")

    assert launcher._live_pgid_members_exist(4242, leader_pid=None) is True
    assert seen_mibs[0] == [
        launcher._DARWIN_CTL_KERN,
        launcher._DARWIN_KERN_PROC,
        launcher._DARWIN_KERN_PROC_PGRP,
        4242,
    ]
    # Excluding live non-leader 1002 leaves only zombie 1001 -> False.
    assert launcher._live_pgid_members_exist(4242, leader_pid=1002) is False
    # Excluding zombie leader 1001 leaves live 1002 -> True.
    assert launcher._live_pgid_members_exist(4242, leader_pid=1001) is True


def test_darwin_sysctl_enomem_retry_saturation_and_alignment(monkeypatch):
    """Retry ENOMEM cleanly, reject persistent saturation, and fail closed on misalignment."""
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    zombie_only = _make_kinfo_records([(2001, launcher._DARWIN_SZOMB)])

    # 1. Single ENOMEM then success -> False.
    fetches = 0

    def enomem_once(mib_ptr, mib_len, buf, len_ptr, newp, newlen):
        nonlocal fetches
        size_obj = len_ptr._obj
        if buf is None:
            size_obj.value = len(zombie_only)
            return 0
        fetches += 1
        if fetches == 1:
            ctypes.set_errno(errno.ENOMEM)
            return -1
        ctypes.memmove(buf, zombie_only, len(zombie_only))
        size_obj.value = len(zombie_only)
        return 0

    _patch_darwin_sysctl(monkeypatch, enomem_once)
    assert launcher._live_pgid_members_exist(2001, leader_pid=None) is False
    assert fetches == 2

    # 2. Persistent ENOMEM -> None (inconclusive).
    def always_enomem(mib_ptr, mib_len, buf, len_ptr, newp, newlen):
        size_obj = len_ptr._obj
        if buf is None:
            size_obj.value = launcher._DARWIN_KINFO_PROC_SIZE
            return 0
        ctypes.set_errno(errno.ENOMEM)
        return -1

    _patch_darwin_sysctl(monkeypatch, always_enomem)
    assert launcher._live_pgid_members_exist(2001, leader_pid=None) is None

    # 3. Persistent exact-buffer saturation (out_len == buf_len) -> None.
    def always_saturated(mib_ptr, mib_len, buf, len_ptr, newp, newlen):
        size_obj = len_ptr._obj
        if buf is None:
            size_obj.value = launcher._DARWIN_KINFO_PROC_SIZE
            return 0
        # Leave size_obj.value == buf_len to simulate full buffer.
        return 0

    _patch_darwin_sysctl(monkeypatch, always_saturated)
    assert launcher._live_pgid_members_exist(2001, leader_pid=None) is None

    # 4. Misaligned byte length -> None.
    def misaligned(mib_ptr, mib_len, buf, len_ptr, newp, newlen):
        size_obj = len_ptr._obj
        if buf is None:
            size_obj.value = 100
            return 0
        size_obj.value = 100
        return 0

    _patch_darwin_sysctl(monkeypatch, misaligned)
    assert launcher._live_pgid_members_exist(2001, leader_pid=None) is None


def test_darwin_sysctl_cdll_and_symbol_lookup_failures_return_none(monkeypatch):
    """Both OSError from CDLL(None) and AttributeError on libc.sysctl return None."""
    monkeypatch.setattr(launcher.sys, "platform", "darwin")

    def raise_oserror(name, use_errno=False):
        raise OSError("libSystem unavailable")

    monkeypatch.setattr(ctypes, "CDLL", raise_oserror)
    assert launcher._live_pgid_members_exist(9999, leader_pid=None) is None

    class MissingSymbolLibC:
        def __init__(self, name, use_errno=False):
            pass

    monkeypatch.setattr(ctypes, "CDLL", MissingSymbolLibC)
    assert launcher._live_pgid_members_exist(9999, leader_pid=None) is None


def _patch_posix_signals(monkeypatch, killpg_fn):
    """Patch POSIX signal APIs safely on both POSIX and native Windows."""
    sigkill = getattr(signal, "SIGKILL", 9)
    monkeypatch.setattr(launcher.os, "getpgrp", lambda: 1, raising=False)
    monkeypatch.setattr(launcher.os, "killpg", killpg_fn, raising=False)
    monkeypatch.setattr(launcher.signal, "SIGKILL", sigkill, raising=False)
    return sigkill


def test_darwin_zombie_only_eperm_stages_and_honest_signals_sent(monkeypatch):
    """Darwin zombie-only EPERM resolves cleanly across SIGTERM grace, initial SIGTERM, and SIGKILL."""
    monkeypatch.setattr(launcher.sys, "platform", "darwin")

    # Case A: SIGTERM succeeds, leader dies -> Darwin sysctl sees zombie-only (False)
    # without wasting SIGKILL.
    signals_seen: list[int] = []

    def killpg_term_ok(pgid, sig):
        signals_seen.append(sig)
        if sig == signal.SIGTERM:
            return None
        raise PermissionError(errno.EPERM, "zombie-only group")

    sigkill = _patch_posix_signals(monkeypatch, killpg_term_ok)
    monkeypatch.setattr(launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: False)
    ev = launcher._cleanup_descendant_process_group(
        500, 500, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: True, term_grace_s=0.1, kill_grace_s=0.1,
    )
    assert ev is not None
    assert ev["result"] == "terminated"
    assert ev["signals_sent"] == ["SIGTERM"]
    assert ev["process_alive_after_cleanup"] is False

    # Case B: Initial SIGTERM hits Darwin EPERM on zombie-only group -> already_exited
    # (include_leader=True) and None (include_leader=False), never appending SIGTERM.
    def killpg_always_eperm(pgid, sig):
        raise PermissionError(errno.EPERM, "zombie-only group")

    _patch_posix_signals(monkeypatch, killpg_always_eperm)
    ev_inc = launcher._cleanup_descendant_process_group(
        501, 501, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: True, term_grace_s=0.05, kill_grace_s=0.05,
    )
    assert ev_inc is not None
    assert ev_inc["result"] == "already_exited"
    assert ev_inc["signals_sent"] == []
    assert ev_inc["process_alive_after_cleanup"] is False

    ev_post = launcher._cleanup_descendant_process_group(
        501, 501, reason="post_exit_pipe_open", pipes_closed=lambda: True,
        include_leader=False, term_grace_s=0.05, kill_grace_s=0.05,
    )
    assert ev_post is None

    # Case C: SIGTERM succeeds, member lives until deadline, then dies right before SIGKILL ->
    # SIGKILL gets Darwin EPERM with confirmed empty group -> terminated, signals_sent=["SIGTERM"].
    live_state = {"alive": True}

    def killpg_kill_eperm(pgid, sig):
        if sig == signal.SIGTERM:
            return None
        if sig == sigkill:
            live_state["alive"] = False
            raise PermissionError(errno.EPERM, "zombie-only at SIGKILL")
        raise AssertionError(f"unexpected signal {sig}")

    _patch_posix_signals(monkeypatch, killpg_kill_eperm)
    monkeypatch.setattr(
        launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: live_state["alive"],
    )
    ev_kill = launcher._cleanup_descendant_process_group(
        502, 502, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: not live_state["alive"],
        term_grace_s=0.02, kill_grace_s=0.05,
    )
    assert ev_kill is not None
    assert ev_kill["result"] == "terminated"
    assert ev_kill["signals_sent"] == ["SIGTERM"]
    assert ev_kill["process_alive_after_cleanup"] is False


def test_sigterm_error_escalates_to_sigkill_when_kill_succeeds(monkeypatch):
    """When SIGTERM fails with EPERM but SIGKILL is permitted, cleanup escalates to SIGKILL
    and records only SIGKILL in signals_sent."""
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    alive = {"live": True}
    sigkill = getattr(signal, "SIGKILL", 9)

    def killpg_term_denied_kill_ok(pgid, sig):
        if sig == signal.SIGTERM:
            raise PermissionError(errno.EPERM, "SIGTERM denied")
        if sig == sigkill:
            alive["live"] = False
            return None
        raise AssertionError(f"unexpected signal {sig}")

    _patch_posix_signals(monkeypatch, killpg_term_denied_kill_ok)
    monkeypatch.setattr(
        launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: alive["live"],
    )
    ev = launcher._cleanup_descendant_process_group(
        550, 550, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: not alive["live"],
        term_grace_s=0.05, kill_grace_s=0.1,
    )
    assert ev is not None
    assert ev["result"] == "killed"
    assert ev["signals_sent"] == ["SIGKILL"]
    assert ev["process_alive_after_cleanup"] is False


def test_darwin_fail_closed_on_live_unsignalable_member_and_unavailable_scan(monkeypatch):
    """Darwin EPERM with a live un-signalable member or unavailable scan fails closed."""
    monkeypatch.setattr(launcher.sys, "platform", "darwin")

    # Case 1: Exited leader, closed writers, live un-signalable member -> EPERM on SIGTERM
    # and escalated SIGKILL -> cleanup_failed.
    _patch_posix_signals(
        monkeypatch,
        lambda pgid, sig: (_ for _ in ()).throw(PermissionError(errno.EPERM, "denied")),
    )
    monkeypatch.setattr(launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: True)
    ev_live = launcher._cleanup_descendant_process_group(
        600, 600, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: True, term_grace_s=0.02, kill_grace_s=0.02,
    )
    assert ev_live is not None
    assert ev_live["result"] == "cleanup_failed"
    assert ev_live["signals_sent"] == []
    assert ev_live["process_alive_after_cleanup"] is True

    # Case 2: Successful SIGTERM + SIGKILL + killpg(0) == 0 + closed writers + exited leader +
    # unavailable enumeration (None) -> keeps polling through deadline and reports cleanup_failed.
    seen: list[int] = []
    _patch_posix_signals(monkeypatch, lambda pgid, sig: seen.append(sig) or None)
    monkeypatch.setattr(launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: None)
    ev_unavail_zero = launcher._cleanup_descendant_process_group(
        601, 601, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: True, term_grace_s=0.02, kill_grace_s=0.02,
    )
    assert ev_unavail_zero is not None
    assert ev_unavail_zero["result"] == "cleanup_failed"
    assert ev_unavail_zero["signals_sent"] == ["SIGTERM", "SIGKILL"]
    assert ev_unavail_zero["process_alive_after_cleanup"] is True
    assert 0 in seen

    # Case 3: Unavailable enumeration + killpg(0) raising PermissionError -> does NOT raise,
    # stays conservatively live, and reaches cleanup_failed at SIGKILL deadline.
    def killpg_zero_eperm(pgid, sig):
        if sig == 0:
            raise PermissionError(errno.EPERM, "probe denied")
        return None

    _patch_posix_signals(monkeypatch, killpg_zero_eperm)
    ev_unavail_eperm = launcher._cleanup_descendant_process_group(
        602, 602, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: True, term_grace_s=0.02, kill_grace_s=0.02,
    )
    assert ev_unavail_eperm is not None
    assert ev_unavail_eperm["result"] == "cleanup_failed"
    assert ev_unavail_eperm["signals_sent"] == ["SIGTERM", "SIGKILL"]
    assert ev_unavail_eperm["process_alive_after_cleanup"] is True


def test_cleanup_state_machine_exception_table_and_interrupt_handoffs(monkeypatch):
    """Verify bytecode exception-table coverage of stage transitions & loop jumps plus
    runtime KeyboardInterrupt during Darwin EPERM probe and TERM->KILL handoff."""
    # 1. Bytecode exception-table check: all stage comparisons, stage stores, and backward
    # loop jumps in _cleanup_descendant_process_group sit inside a KeyboardInterrupt try range.
    code = launcher._cleanup_descendant_process_group.__code__
    # Parse CPython 3.11+ exception table via dis._parse_exception_table when available.
    if hasattr(dis, "_parse_exception_table"):
        entries = list(dis._parse_exception_table(code))
        protected = [(e.start, e.end) for e in entries]
        assert protected, "expected non-empty exception table"
        instructions = list(dis.get_instructions(code))
        stage_consts = {"term_send", "term_grace", "kill_send", "kill_grace"}
        stage_offsets = [
            (ins.offset, ins.argval) for ins in instructions
            if ins.opname == "LOAD_CONST" and ins.argval in stage_consts
        ]
        # Exclude the initial `stage = "term_send"` before the try block and the
        # `except KeyboardInterrupt:` handler's `term_grace`/`kill_send` constants after it.
        kill_grace_idx = next(
            i for i, (_, val) in enumerate(stage_offsets) if val == "kill_grace"
        )
        in_loop_stage_offsets = [off for off, _ in stage_offsets[1 : kill_grace_idx + 1]]
        assert len(in_loop_stage_offsets) == 7
        for off in in_loop_stage_offsets:
            assert any(start <= off < end for start, end in protected), (
                f"stage offset {off} outside try exception table {protected}"
            )
        # All JUMP_BACKWARD instructions up to the end of the inner loop (before the
        # outer `except KeyboardInterrupt:` handler's back-jumps) must be covered.
        handler_start = stage_offsets[kill_grace_idx + 1][0]
        lo = min(in_loop_stage_offsets)
        inner_back_jumps = [
            ins.offset for ins in instructions
            if "JUMP_BACKWARD" in ins.opname and lo <= ins.offset < handler_start
        ]
        assert len(inner_back_jumps) >= 2, f"expected >=2 inner loop backward jumps, got {inner_back_jumps}"
        for off in inner_back_jumps:
            assert any(start <= off < end for start, end in protected), (
                f"backward jump at {off} outside try exception table {protected}"
            )

    # 2. Runtime interrupt during Darwin EPERM probe on SIGTERM -> caught, retried cleanly.
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    sigkill = _patch_posix_signals(
        monkeypatch,
        lambda pgid, sig: (_ for _ in ()).throw(PermissionError(errno.EPERM, "zombie")),
    )
    probe_calls = 0

    def interrupt_probe(pgid, *, leader_pid):
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls == 1:
            raise KeyboardInterrupt
        return False

    monkeypatch.setattr(launcher, "_live_pgid_members_exist", interrupt_probe)
    ev = launcher._cleanup_descendant_process_group(
        700, 700, reason="timeout", pipes_closed=lambda: True,
        include_leader=True, leader_exited=lambda: True, term_grace_s=0.05, kill_grace_s=0.05,
    )
    assert ev is not None
    assert ev["interrupted"] is True
    assert ev["result"] == "already_exited"
    assert ev["signals_sent"] == []
    assert ev["process_alive_after_cleanup"] is False

    # 3. Runtime interrupt at TERM->KILL handoff: unleased escalates immediately; leased
    # preserves grace window and still completes cleanly.
    for preserve_grace in (False, True):
        sig_log: list[int] = []
        killed = {"done": False}

        def killpg_handoff(pgid, sig):
            sig_log.append(sig)
            if sig == sigkill:
                killed["done"] = True
            return None

        mono_calls = 0
        orig_monotonic = launcher.time.monotonic

        def interrupting_monotonic():
            nonlocal mono_calls
            mono_calls += 1
            if mono_calls == 2:
                raise KeyboardInterrupt
            return orig_monotonic()

        _patch_posix_signals(monkeypatch, killpg_handoff)
        monkeypatch.setattr(
            launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: not killed["done"],
        )
        monkeypatch.setattr(launcher.time, "monotonic", interrupting_monotonic)
        ev_h = launcher._cleanup_descendant_process_group(
            701, 701, reason="timeout", pipes_closed=lambda: True,
            include_leader=True, leader_exited=lambda: killed["done"],
            term_grace_s=0.03, kill_grace_s=0.1,
            preserve_grace_on_interrupt=preserve_grace,
        )
        monkeypatch.setattr(launcher.time, "monotonic", orig_monotonic)
        assert ev_h is not None
        assert ev_h["interrupted"] is True
        assert ev_h["result"] == "killed"
        assert ev_h["signals_sent"] == ["SIGTERM", "SIGKILL"]
        assert ev_h["process_alive_after_cleanup"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group launch regression")
def test_launch_bounded_return_and_unwind_when_signal_error_leaves_leader_live(tmp_path, monkeypatch):
    """When cleanup signaling fails and the leader stays live, both timeout and exception
    unwind return in bounded time without hanging in process.wait(), preserving evidence."""
    spawned_pgids: list[int] = []
    orig_killpg = os.killpg

    def deny_cleanup_killpg(pgid, sig):
        spawned_pgids.append(pgid)
        raise PermissionError(errno.EPERM, "simulated signal denial")

    monkeypatch.setattr(launcher.os, "killpg", deny_cleanup_killpg)
    # Use a short bounded wait override inside test? Keep real process.wait(timeout=2.0) —
    # total time is < 4s.
    try:
        started = time.monotonic()
        result = launcher.launch(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            log_path=tmp_path / "timeout.log",
            timeout_seconds=0.2,
        )
        elapsed = time.monotonic() - started
        assert elapsed < 6.0, f"launch() hung on live leader after signal error ({elapsed:.2f}s)"
        assert result.timed_out is True
        assert result.cleanup_evidence is not None
        assert result.cleanup_evidence["result"] == "cleanup_failed"
        assert result.cleanup_evidence["process_alive_after_cleanup"] is True
        assert result.cleanup_evidence.get("leader_unreaped_after_cleanup_failure") is True
    finally:
        monkeypatch.setattr(launcher.os, "killpg", orig_killpg)
        for pgid in set(spawned_pgids):
            try:
                orig_killpg(pgid, signal.SIGKILL)
            except OSError:
                pass
        spawned_pgids.clear()

    # Exception unwind combined with signal denial: preserves the original exception
    # and returns in bounded time without hanging in finally: process.wait().
    real_print = __builtins__["print"] if isinstance(__builtins__, dict) else __builtins__.print

    def broken_print(*args, **kwargs):
        if args and "boom-unwind" in str(args[0]):
            raise BrokenPipeError("sink write failure")
        return real_print(*args, **kwargs)

    monkeypatch.setattr(launcher.os, "killpg", deny_cleanup_killpg)
    monkeypatch.setattr("builtins.print", broken_print)
    try:
        started = time.monotonic()
        with pytest.raises(BrokenPipeError, match="sink write failure"):
            launcher.launch(
                [sys.executable, "-c", "import time; print('boom-unwind', flush=True); time.sleep(30)"],
                log_path=tmp_path / "unwind.log",
                stream_output=True,
                timeout_seconds=10.0,
            )
        elapsed = time.monotonic() - started
        assert elapsed < 6.0, f"exception unwind hung on live leader ({elapsed:.2f}s)"
    finally:
        monkeypatch.setattr("builtins.print", real_print)
        monkeypatch.setattr(launcher.os, "killpg", orig_killpg)
        for pgid in set(spawned_pgids):
            try:
                orig_killpg(pgid, signal.SIGKILL)
            except OSError:
                pass


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe POLLHUP separation test")
def test_writer_closure_pollhup_distinct_from_delayed_reader_eof(tmp_path, monkeypatch):
    """Writer closure (POLLHUP) is detected for cleanup liveness even when reader EOF lags,
    while drain_incomplete stays independently governed by reader completion."""
    r_fd, w_fd = os.pipe()
    try:
        os.write(w_fd, b"buffered-line\n")
        r_file = os.fdopen(r_fd, "r", encoding="utf-8")
        r_fd = -1
        try:
            assert launcher._pipe_writers_closed(r_file) is False
            os.close(w_fd)
            w_fd = -1
            # Writers closed even though buffered bytes have NOT been read yet -> POLLHUP True.
            assert launcher._pipe_writers_closed(r_file) is True
            # On the non-Linux/non-Darwin fallback path, writer closure suffices after SIGKILL.
            monkeypatch.setattr(launcher.sys, "platform", "freebsd14")
            monkeypatch.setattr(launcher.os, "getpgrp", lambda: 1)
            monkeypatch.setattr(launcher.os, "killpg", lambda pgid, sig: None)
            monkeypatch.setattr(launcher, "_live_pgid_members_exist", lambda pgid, *, leader_pid: None)
            ev = launcher._cleanup_descendant_process_group(
                800, 800, reason="timeout",
                pipes_closed=lambda: launcher._pipe_writers_closed(r_file),
                include_leader=True, leader_exited=lambda: True,
                term_grace_s=0.02, kill_grace_s=0.05,
            )
            assert ev is not None
            assert ev["result"] == "killed"
            assert ev["process_alive_after_cleanup"] is False
            # Buffered bytes are still intact for independent reader draining.
            assert r_file.read() == "buffered-line\n"
        finally:
            r_file.close()
    finally:
        if r_fd >= 0:
            os.close(r_fd)
        if w_fd >= 0:
            os.close(w_fd)


def test_darwin_signalable_pipe_closing_sigterm_ignoring_descendant_escalates_to_sigkill(monkeypatch):
    """On Darwin, a live same-group descendant that closes pipes and ignores SIGTERM
    is still reported live by sysctl and escalated to SIGKILL -> killed."""
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    descendant_alive = {"live": True}
    sigkill = getattr(signal, "SIGKILL", 9)

    def killpg_sigkill_kills(pgid, sig):
        if sig == sigkill:
            descendant_alive["live"] = False
        return None

    _patch_posix_signals(monkeypatch, killpg_sigkill_kills)
    monkeypatch.setattr(
        launcher,
        "_live_pgid_members_exist",
        lambda pgid, *, leader_pid: descendant_alive["live"],
    )
    ev = launcher._cleanup_descendant_process_group(
        900, 900, reason="timeout",
        pipes_closed=lambda: True,
        include_leader=True,
        leader_exited=lambda: True,
        term_grace_s=0.02,
        kill_grace_s=0.1,
    )
    assert ev is not None
    assert ev["result"] == "killed"
    assert ev["signals_sent"] == ["SIGTERM", "SIGKILL"]
    assert ev["process_alive_after_cleanup"] is False
