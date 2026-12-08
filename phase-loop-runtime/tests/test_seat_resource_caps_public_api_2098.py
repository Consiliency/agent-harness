"""Regressions for SEATS caps public APIs and cross-process coordination (Consiliency/agent-harness#2098)."""

from __future__ import annotations

from dataclasses import replace
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from phase_loop_runtime import provider_tree_proof as tree_proof
from phase_loop_runtime import seat_jail
from phase_loop_runtime import seat_resource_caps as caps
from test_seat_resource_caps import (
    _drain_caps_threads,
    _expected_from_properties,
    _install_fake_cap_host,
    _realized_parent_files,
)


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    state = tmp_path / "state"
    phase = state / "phase-loop"
    phase.mkdir(parents=True, mode=0o700)
    state.chmod(0o700)
    phase.chmod(0o700)
    managed = tmp_path / "managed-missing.json"
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       33554432 kB\n")
    staging = tmp_path / "staging"
    scratch = tmp_path / "scratch"
    staging.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(seat_jail, "state_home", lambda: state)
    monkeypatch.setattr(caps, "MANAGED_RECORD", managed)
    monkeypatch.setattr(caps, "_PROC_MEMINFO", meminfo)
    monkeypatch.setattr(caps, "_automatic_paths", lambda: (staging, scratch))
    monkeypatch.setattr(caps, "_dev_number", lambda _path: (8, 0))
    monkeypatch.setattr(caps, "_whole_device", lambda device, seen=frozenset(): device)
    caps._PARENTS.clear()
    try:
        yield phase, staging, scratch
    finally:
        # Child exit can precede the reaper's final stop. Keep this test's fake host installed.
        stragglers = _drain_caps_threads()
        caps._PARENTS.clear()
        assert not stragglers, [thread.name for thread in stragglers]


def _owner_dir_path() -> Path:
    with caps._owner_directory(create=True) as directory:
        return Path(f"/proc/self/fd/{directory}").resolve()


def _create_locked_hold_file(owner_dir: Path, name: str) -> int:
    fd = os.open(owner_dir / name, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    os.fchmod(fd, 0o600)
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    return fd


def _create_unlocked_hold_file(owner_dir: Path, name: str) -> None:
    fd = os.open(owner_dir / name, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    os.fchmod(fd, 0o600)
    os.close(fd)


# -- 1. Public exports, capped_parent_unit, and conftest stub ------------------


@pytest.mark.real_seat_caps
def test_public_api_exports_and_capped_parent_unit():
    expected_exports = {
        "CappedSpawnPhase",
        "CappedSpawnEvidence",
        "spawn_evidence_of",
        "ParentCollectionResult",
        "capped_parent_unit",
        "kill_and_collect_capped_parent",
        "capped_popen",
    }
    assert expected_exports <= set(caps.__all__)
    unit = caps.capped_parent_unit("lane:exec:alpha")
    assert unit == f"phase-loop-seat-{caps._unit_key('lane:exec:alpha')}.slice"
    assert caps._LEGACY_UNIT.fullmatch(unit)
    assert caps.spawn_evidence_of(RuntimeError("plain")) is None
    for bad in ("", None, 123):
        with pytest.raises(ValueError, match="live seat key"):
            caps.capped_parent_unit(bad)  # type: ignore[arg-type]


def test_conftest_autouse_stub_accepts_expected_caps_sha256():
    proc = caps.capped_popen(
        [sys.executable, "-c", "pass"],
        seat_key="stub-key",
        expected_caps_sha256="0" * 64,
    )
    assert proc.wait(timeout=5) == 0


# -- 2. expected_caps_sha256 & spawn-phase evidence & before_spawn contract ----


@pytest.mark.real_seat_caps
def test_expected_caps_sha256_match_mismatch_and_invalid_format(monkeypatch, tmp_path, isolated):
    _root, _proc, configured, _stopped = _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    expected = caps.caps_sha256(caps.load_caps())

    # Invalid digest format refuses BEFORE load_caps / systemctl / before_spawn.
    hook_called = []
    with pytest.raises(seat_jail.SeatSandboxRefused) as bad_fmt:
        caps.capped_popen(
            [sys.executable, "-c", "pass"],
            seat_key="lane:bad-fmt",
            expected_caps_sha256="not-a-sha",
            before_spawn=lambda: hook_called.append(True),
        )
    ev = caps.spawn_evidence_of(bad_fmt.value)
    assert ev is not None
    assert ev.phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
    assert ev.helper_started is False
    assert ev.seat_key == "lane:bad-fmt"
    assert ev.parent_unit == caps.capped_parent_unit("lane:bad-fmt")
    assert configured == [] and hook_called == []

    # Digest mismatch refuses BEFORE systemctl / before_spawn.
    wrong = ("0" if expected[0] != "0" else "1") + expected[1:]
    with pytest.raises(seat_jail.SeatSandboxRefused) as mismatch:
        caps.capped_popen(
            [sys.executable, "-c", "pass"],
            seat_key="lane:mismatch",
            expected_caps_sha256=wrong,
            before_spawn=lambda: hook_called.append(True),
        )
    ev2 = caps.spawn_evidence_of(mismatch.value)
    assert ev2 == caps.CappedSpawnEvidence(
        phase=caps.CappedSpawnPhase.BEFORE_HELPER_START,
        helper_started=False,
        seat_key="lane:mismatch",
        caps_sha256=expected,
        parent_unit=caps.capped_parent_unit("lane:mismatch"),
    )
    assert configured == [] and hook_called == []

    # Matching digest succeeds cleanly.
    proc = caps.capped_popen(
        [sys.executable, "-c", "pass"],
        seat_key="lane:match",
        expected_caps_sha256=expected,
    )
    assert proc.wait(timeout=5) == 0


@pytest.mark.real_seat_caps
def test_before_spawn_preserves_direct_refusal_and_translates_oserror(monkeypatch, tmp_path, isolated):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    expected_sha = caps.caps_sha256(caps.load_caps())

    # Empty seat_key carries BEFORE_HELPER_START with seat_key=None.
    with pytest.raises(seat_jail.SeatSandboxRefused) as empty_key:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key="")
    ev_empty = caps.spawn_evidence_of(empty_key.value)
    assert ev_empty == caps.CappedSpawnEvidence(
        phase=caps.CappedSpawnPhase.BEFORE_HELPER_START,
        helper_started=False,
        seat_key=None,
        caps_sha256=None,
        parent_unit=None,
    )

    # Direct SeatSandboxRefused preserves .code and .also + attaches BEFORE_HELPER_START.
    custom_code = "claude_seat_delivery_refused"
    also = ("claude_seat_token_missing",)

    def raise_direct():
        raise seat_jail.SeatSandboxRefused(custom_code, "direct refusal", also=also)

    with pytest.raises(seat_jail.SeatSandboxRefused) as direct:
        caps.capped_popen(
            [sys.executable, "-c", "pass"], seat_key="lane:direct", before_spawn=raise_direct,
        )
    assert direct.value.code == custom_code
    assert direct.value.also == also
    ev_direct = caps.spawn_evidence_of(direct.value)
    assert ev_direct == caps.CappedSpawnEvidence(
        phase=caps.CappedSpawnPhase.BEFORE_HELPER_START,
        helper_started=False,
        seat_key="lane:direct",
        caps_sha256=expected_sha,
        parent_unit=caps.capped_parent_unit("lane:direct"),
    )

    # OSError translates to CODE with original cause + BEFORE_HELPER_START evidence.
    cause = OSError(errno.EPERM, "hook blocked")

    def raise_oserror():
        raise cause

    with pytest.raises(seat_jail.SeatSandboxRefused) as translated:
        caps.capped_popen(
            [sys.executable, "-c", "pass"], seat_key="lane:oserror", before_spawn=raise_oserror,
        )
    assert translated.value.code == caps.CODE
    assert translated.value.__cause__ is cause
    ev_os = caps.spawn_evidence_of(translated.value)
    assert ev_os is not None
    assert ev_os.phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
    assert ev_os.helper_started is False


@pytest.mark.real_seat_caps
def test_after_helper_start_evidence_on_attestation_failure(monkeypatch, tmp_path, isolated):
    _install_fake_cap_host(
        monkeypatch, tmp_path, isolated,
        runner_body="#!/usr/bin/env python3\nraise SystemExit(7)\n",
    )
    expected_sha = caps.caps_sha256(caps.load_caps())
    with pytest.raises(seat_jail.SeatSandboxRefused) as attest_fail:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key="lane:attest-fail")
    ev = caps.spawn_evidence_of(attest_fail.value)
    assert ev == caps.CappedSpawnEvidence(
        phase=caps.CappedSpawnPhase.AFTER_HELPER_START,
        helper_started=True,
        seat_key="lane:attest-fail",
        caps_sha256=expected_sha,
        parent_unit=caps.capped_parent_unit("lane:attest-fail"),
    )


@pytest.mark.real_seat_caps
def test_after_helper_start_evidence_on_witness_failure(monkeypatch, tmp_path, isolated):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    monkeypatch.setattr(caps, "_witness_scope", lambda *_a, **_kw: caps._refuse("witness failed"))
    with pytest.raises(seat_jail.SeatSandboxRefused) as witness_fail:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key="lane:witness-fail")
    ev2 = caps.spawn_evidence_of(witness_fail.value)
    assert ev2 is not None
    assert ev2.phase == caps.CappedSpawnPhase.AFTER_HELPER_START
    assert ev2.helper_started is True


# -- 3. Cross-process join without mutating/stopping occupied slice -----------


@pytest.mark.real_seat_caps
def test_second_process_joins_live_generation_without_mutating_or_premature_stop(
    monkeypatch, tmp_path, isolated,
):
    launches = tmp_path / "launches"
    _root, _proc, configured, stopped = _install_fake_cap_host(
        monkeypatch, tmp_path, isolated, log=launches,
    )
    key = "lane:cross-proc"
    unit = caps.capped_parent_unit(key)

    # Process A acquires the slice (generation A) and launches -1.scope.
    p1 = caps.capped_popen([sys.executable, "-c", "import time; time.sleep(0.4)"], seat_key=key)
    parent_a = caps._PARENTS[unit]
    gen_a = parent_a.generation
    assert gen_a is not None
    assert configured == [unit]

    # Simulate Process B: empty process-local _PARENTS cache.
    saved_parents = dict(caps._PARENTS)
    caps._PARENTS.clear()
    try:
        # Different digest from Process B must refuse WITHOUT mutating or stopping Process A's slice.
        alt_caps = replace(caps.DEFAULT_CAPS, cpu_weight=77)
        orig_load = caps.load_caps
        monkeypatch.setattr(caps, "load_caps", lambda: alt_caps)
        with pytest.raises(seat_jail.SeatSandboxRefused) as diff_refused:
            caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
        assert caps.spawn_evidence_of(diff_refused.value).phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
        assert configured == [unit] and stopped == []

        # Unready realized parent from Process B must refuse WITHOUT stopping Process A's slice.
        monkeypatch.setattr(caps, "load_caps", orig_load)
        orig_ready = caps._realized_parent_ready
        monkeypatch.setattr(caps, "_realized_parent_ready", lambda *_a, **_kw: False)
        with pytest.raises(seat_jail.SeatSandboxRefused):
            caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
        assert stopped == []
        monkeypatch.setattr(caps, "_realized_parent_ready", orig_ready)

        # Matching digest from Process B joins generation A cleanly without set-property/start,
        # and allocates monotonic -2.scope!
        p2 = caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
        parent_b = caps._PARENTS[unit]
        assert parent_b.generation == gen_a
        assert configured == [unit]
        assert p2.wait(timeout=5) == 0
        # Wait for Process B's reaper to release parent_b; Process A still holds LOCK_SH so NO stop!
        deadline = time.monotonic() + 5
        while unit in caps._PARENTS and time.monotonic() < deadline:
            time.sleep(0.01)
        assert unit not in caps._PARENTS
        assert stopped == []
    finally:
        caps._PARENTS.update(saved_parents)

    assert p1.wait(timeout=5) == 0
    deadline = time.monotonic() + 5
    while not stopped and time.monotonic() < deadline:
        time.sleep(0.01)
    assert stopped == [unit]
    scopes = launches.read_text().splitlines()
    assert scopes == [f"{unit.removesuffix('.slice')}-1.scope", f"{unit.removesuffix('.slice')}-2.scope"]


# -- 4. Generation rollback (unit_start_attempted: nonzero stop & exception) --


@pytest.mark.real_seat_caps
@pytest.mark.parametrize("stop_mode", ["nonzero", "raises"])
def test_fresh_acquisition_rollback_checks_stop_returncode_and_preserves_primary_refusal(
    monkeypatch, tmp_path, isolated, caplog, stop_mode,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = f"lane:rollback-{stop_mode}"
    unit = caps.capped_parent_unit(key)
    stop_calls = []

    def systemctl(*args, **kwargs):
        if args[:2] == ("set-property", "--runtime"):
            _realized_parent_files(args[2], _expected_from_properties(args[3:]))
            return SimpleNamespace(returncode=0)
        if args[0] == "start":
            caps._refuse("start failed after attempt")
        if args[0] == "stop":
            stop_calls.append(args)
            if stop_mode == "nonzero":
                return SimpleNamespace(returncode=1)
            caps._refuse("rollback stop exploded")
        return SimpleNamespace(returncode=0, stdout=b"")

    monkeypatch.setattr(caps, "_systemctl", systemctl)
    with caplog.at_level("WARNING", logger=caps.__name__):
        with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
            caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)

    assert str(refused.value) == "start failed after attempt"
    ev = caps.spawn_evidence_of(refused.value)
    assert ev is not None and ev.phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
    assert len(stop_calls) == 1
    assert f"unready seat resource-cap parent collection failed for {unit}" in caplog.text
    # Hold lock was cleaned up and settle_required persisted.
    owner_dir = _owner_dir_path()
    assert not list(owner_dir.glob(f"{unit}.*.hold.lock"))
    state = json.loads((owner_dir / f"{unit}.state.json").read_text())
    assert state["generation"] is None and state["settle_required"] is True


@pytest.mark.real_seat_caps
def test_join_state_write_failure_closes_hold_fd_without_stopping_occupied_slice(
    monkeypatch, tmp_path, isolated,
):
    _root, _proc, _configured, stopped = _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:join-write-fail"
    unit = caps.capped_parent_unit(key)
    p1 = caps.capped_popen([sys.executable, "-c", "import time; time.sleep(0.3)"], seat_key=key)
    saved = dict(caps._PARENTS)
    caps._PARENTS.clear()
    orig_write = caps._write_unit_state
    monkeypatch.setattr(caps, "_write_unit_state", lambda *_a, **_kw: (_ for _ in ()).throw(
        OSError(errno.ENOSPC, "disk full")))
    try:
        with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
            caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
        assert caps.spawn_evidence_of(refused.value).phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
        assert unit not in caps._PARENTS
        assert stopped == []
    finally:
        monkeypatch.setattr(caps, "_write_unit_state", orig_write)
        caps._PARENTS.update(saved)
    assert p1.wait(timeout=5) == 0


# -- 5. Same-thread reentry guard ---------------------------------------------


@pytest.mark.real_seat_caps
def test_before_spawn_same_key_collect_reentry_refuses_without_hang_or_mutation(
    monkeypatch, tmp_path, isolated,
):
    _root, _proc, _configured, stopped = _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = f"lane:reentry:{uuid4().hex}"
    unit = caps.capped_parent_unit(key)
    inner_error = []

    def bad_hook():
        try:
            caps.kill_and_collect_capped_parent(key, timeout_s=1.0)
        except seat_jail.SeatSandboxRefused as exc:
            assert unit not in stopped
            inner_error.append(exc)
            raise

    with pytest.raises(seat_jail.SeatSandboxRefused) as outer:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key, before_spawn=bad_hook)

    assert len(inner_error) == 1
    assert "reentrant" in str(inner_error[0])
    assert outer.value is inner_error[0]
    ev = caps.spawn_evidence_of(outer.value)
    assert ev is not None and ev.phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
    # Outer release cleaned up the parent cleanly once the hook failed.
    assert unit not in caps._PARENTS
    assert stopped.count(unit) == 1


# -- 6. Post-gate handoff failure + multi-observation seekable TreeProof drain -


@pytest.mark.real_seat_caps
def test_post_gate_handoff_failure_drains_descendants_across_multiple_wait_observations(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:post-gate-drain"

    # Real seekable temporary cgroup.events file starting populated=1.
    events_path = tmp_path / "cgroup.events"
    events_path.write_text("populated 1\nfrozen 0\n", encoding="ascii")
    kill_path = tmp_path / "cgroup.kill"
    kill_path.write_text("", encoding="ascii")

    events_fd = os.open(events_path, os.O_RDONLY | os.O_CLOEXEC)
    kill_fd = os.open(kill_path, os.O_WRONLY | os.O_CLOEXEC)
    real_proof = tree_proof.TreeProof.cgroup(events_fd, kill_fd, unit="child.scope")

    wait_results: list[bool] = []
    orig_wait = real_proof.wait

    def instrumented_wait(deadline: float) -> bool:
        result = orig_wait(deadline)
        wait_results.append(result)
        # Keep populated=1 through the first real wait() observation; transition to
        # populated=0 only AFTER the first wait() returned False so cleanup MUST
        # perform a second real wait() observation before finishing.
        if len(wait_results) == 1:
            assert result is False
            events_path.write_text("populated 0\nfrozen 0\n", encoding="ascii")
        return result

    monkeypatch.setattr(real_proof, "wait", instrumented_wait)
    monkeypatch.setattr(caps, "_witness_scope", lambda *_a, **_kw: real_proof)

    # Fail handoff right after gate opens (reaper Thread.start raises RuntimeError)
    # while the leader exits immediately.
    orig_thread = caps.threading.Thread

    class _FailingReaperThread:
        def __init__(self, *args, **kwargs):
            self._name = kwargs.get("name", "")
            self._real = orig_thread(*args, **kwargs)

        def start(self):
            if self._name.startswith("seat-caps-"):
                raise RuntimeError("can't start reaper thread")
            return self._real.start()

    monkeypatch.setattr(caps.threading, "Thread", _FailingReaperThread)

    with caps._seat_memory_attempt() as attempt:
        with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
            caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)

    ev = caps.spawn_evidence_of(refused.value)
    assert ev is not None
    assert ev.phase == caps.CappedSpawnPhase.AFTER_HELPER_START
    assert ev.helper_started is True
    # Proof was killed (wrote b"1" to kill_path) and drained across >=2 real wait() observations!
    assert kill_path.read_text(encoding="ascii") == "1"
    assert wait_results == [False, True]
    assert real_proof.status == tree_proof.PROVEN
    assert attempt.expected_scopes == set()
    assert caps.capped_parent_unit(key) not in caps._PARENTS


@pytest.mark.real_seat_caps
def test_post_gate_handoff_failure_calls_proof_close_and_handles_contention(
    monkeypatch, tmp_path, isolated, caplog,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:post-gate-close"

    events_path = tmp_path / "cgroup.events"
    events_path.write_text("populated 1\nfrozen 0\n", encoding="ascii")
    kill_path = tmp_path / "cgroup.kill"
    kill_path.write_text("", encoding="ascii")

    events_fd = os.open(events_path, os.O_RDONLY | os.O_CLOEXEC)
    kill_fd = os.open(kill_path, os.O_WRONLY | os.O_CLOEXEC)
    real_proof = tree_proof.TreeProof.cgroup(events_fd, kill_fd, unit="child.scope")

    close_calls = []
    # Force drain timeout immediately so proof stays INCOMPLETE and close() is exercised distinctly,
    # returning False to simulate lock contention.
    monkeypatch.setattr(caps, "_POST_SPAWN_DRAIN_BUDGET_S", 0.0)
    monkeypatch.setattr(real_proof, "close", lambda deadline: (close_calls.append(deadline), False)[1])
    monkeypatch.setattr(caps, "_witness_scope", lambda *_a, **_kw: real_proof)

    with caps._seat_memory_attempt() as attempt:
        monkeypatch.setattr(attempt, "started", lambda *_a, **_kw: (_ for _ in ()).throw(
            RuntimeError("attempt started fault")))
        with caplog.at_level("WARNING", logger=caps.__name__):
            with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
                caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)

    # Clean up the real FDs since we stubbed close() above.
    tree_proof.TreeProof.close(real_proof, time.monotonic() + 1.0)
    assert len(close_calls) == 1
    assert "post-spawn witness close contended" in caplog.text
    ev = caps.spawn_evidence_of(refused.value)
    assert ev is not None and ev.phase == caps.CappedSpawnPhase.AFTER_HELPER_START


# -- 7. kill_and_collect_capped_parent, shared deadline, and settle fencing ---


@pytest.mark.real_seat_caps
@pytest.mark.parametrize("bad_timeout", [True, False, 0, -1, float("nan"), float("inf"), 86400.1, 10**400])
def test_kill_and_collect_rejects_invalid_timeout_before_locking(monkeypatch, bad_timeout):
    monkeypatch.setattr(caps, "_systemctl", lambda *_a, **_kw: pytest.fail("must not run systemctl"))
    with pytest.raises(ValueError, match="timeout_s"):
        caps.kill_and_collect_capped_parent("lane:bad-timeout", timeout_s=bad_timeout)


@pytest.mark.real_seat_caps
def test_kill_and_collect_absent_and_active_cgroup_kill_and_fallback(monkeypatch, tmp_path, isolated):
    root, _proc, _configured, stopped = _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    runtime_control = caps._runtime_dir() / "systemd/user.control"

    # Case 1: absent unit.
    key_absent = "lane:absent"
    unit_absent = caps.capped_parent_unit(key_absent)

    def systemctl_absent(*args, **kwargs):
        if args[:2] == ("show", "--property=UnitPath"):
            return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=not-found\nActiveState=inactive\nJob=\n")
        pytest.fail(f"unexpected systemctl call: {args}")

    monkeypatch.setattr(caps, "_systemctl", systemctl_absent)
    res_absent = caps.kill_and_collect_capped_parent(key_absent, timeout_s=5.0)
    assert res_absent == caps.ParentCollectionResult(
        seat_key=key_absent, unit=unit_absent, existed=False, killed=False, collected=True,
    )

    # Case 2: active slice with cgroup.kill + runtime drop-ins.
    key_active = "lane:active-cgkill"
    unit_active = caps.capped_parent_unit(key_active)
    cg_dir = caps._seat_slice_chain(unit_active)[-1]
    cg_dir.mkdir(parents=True)
    (cg_dir / "cgroup.events").write_text("populated 1\nfrozen 0\n")
    (cg_dir / "cgroup.kill").write_text("")
    dropins = runtime_control / f"{unit_active}.d"
    dropins.mkdir(parents=True)
    (dropins / "50-MemoryMax.conf").write_text("[Slice]\nMemoryMax=4294967296\n")
    state = {"active": True, "reverted": False}

    def systemctl_active(*args, **kwargs):
        if args[:2] == ("show", "--property=UnitPath"):
            return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
        if args[0] == "show":
            act = b"active" if state["active"] else b"inactive"
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nJob=\nActiveState=" + act + b"\n")
        if args[0] == "stop":
            state["active"] = False
            (cg_dir / "cgroup.events").write_text("populated 0\nfrozen 0\n")
            return SimpleNamespace(returncode=0)
        if args[:2] == ("--no-reload", "revert"):
            shutil.rmtree(dropins)
            state["reverted"] = True
            return SimpleNamespace(returncode=0)
        pytest.fail(f"unexpected systemctl call: {args}")

    monkeypatch.setattr(caps, "_systemctl", systemctl_active)
    res_active = caps.kill_and_collect_capped_parent(key_active, timeout_s=5.0)
    assert res_active == caps.ParentCollectionResult(
        seat_key=key_active, unit=unit_active, existed=True, killed=True, collected=True,
    )
    assert (cg_dir / "cgroup.kill").read_text() == "1"
    assert state["reverted"] is True

    # Case 3: active slice without cgroup.kill falls back to systemctl kill; nonzero refuses.
    key_fb = "lane:fallback-kill"
    unit_fb = caps.capped_parent_unit(key_fb)
    cg_fb = caps._seat_slice_chain(unit_fb)[-1]
    cg_fb.mkdir(parents=True)
    (cg_fb / "cgroup.events").write_text("populated 1\nfrozen 0\n")
    fb_calls = []

    def systemctl_fb_fail(*args, **kwargs):
        fb_calls.append(args)
        if args[:2] == ("show", "--property=UnitPath"):
            return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nJob=\nActiveState=active\n")
        if args[0] == "kill":
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(caps, "_systemctl", systemctl_fb_fail)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="could not be killed"):
        caps.kill_and_collect_capped_parent(key_fb, timeout_s=5.0)
    assert any(call[:3] == ("kill", "--signal=SIGKILL", unit_fb) for call in fb_calls)


@pytest.mark.real_seat_caps
def test_collection_timeout_fences_next_launch_until_pending_stop_job_settles(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    runtime_control = caps._runtime_dir() / "systemd/user.control"
    key = "lane:pending-stop"

    # Simulate collection timing out while stop job remains pending in systemd.
    def systemctl_timeout(*args, **kwargs):
        if args[:2] == ("show", "--property=UnitPath"):
            return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=deactivating\nJob=42\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(caps, "_systemctl", systemctl_timeout)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="pending systemd job|timed out"):
        caps.kill_and_collect_capped_parent(key, timeout_s=0.05)

    # State file now records settle_required=True; fresh launch must refuse while Job=42 persists
    # and never call set-property or start!
    launch_calls = []

    def systemctl_still_stopping(*args, **kwargs):
        launch_calls.append(args)
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=deactivating\nJob=42\n")
        pytest.fail(f"must not configure or start while stop job pending: {args}")

    monkeypatch.setattr(caps, "_systemctl", systemctl_still_stopping)
    monkeypatch.setattr(caps, "_ATTEST_TIMEOUT_S", 0.05)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="pending systemd job|timed out") as refused:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
    assert caps.spawn_evidence_of(refused.value).phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
    assert launch_calls and all(c[0] == "show" for c in launch_calls)


@pytest.mark.real_seat_caps
def test_settled_unit_rejects_late_completion_even_with_empty_job(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(caps.time, "monotonic", lambda: clock[0])

    def slow_show(*args, **kwargs):
        assert kwargs["timeout"] == pytest.approx(1.0)
        clock[0] = 102.0  # past deadline
        return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=inactive\nJob=\n")

    monkeypatch.setattr(caps, "_systemctl", slow_show)
    with pytest.raises(caps.CapsUnavailable, match="timed out"):
        caps._settled_unit("phase-loop-seat-" + "a" * 24 + ".slice", deadline=101.0)


@pytest.mark.real_seat_caps
def test_evicted_holder_release_closes_hold_fd_without_stopping_newer_generation(
    monkeypatch, tmp_path, isolated,
):
    _root, _proc, _configured, stopped = _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:evict-gen"
    unit = caps.capped_parent_unit(key)

    # Generation 1 acquired.
    p1 = caps.capped_popen([sys.executable, "-c", "import time; time.sleep(0.4)"], seat_key=key)
    parent_old = caps._PARENTS[unit]
    old_fd = parent_old.hold_fd
    assert old_fd is not None
    old_stat = os.fstat(old_fd)
    old_identity = (old_stat.st_dev, old_stat.st_ino)

    # Evict via kill_and_collect_capped_parent, then start Generation 2.
    (caps._seat_slice_chain(unit)[-1] / "cgroup.events").write_text("populated 0\nfrozen 0\n")
    orig_sc = caps._systemctl

    def sc_with_inactive(*args, **kwargs):
        if args[0] == "show" and args[-1] == unit:
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=inactive\nJob=\n")
        return orig_sc(*args, **kwargs)

    monkeypatch.setattr(caps, "_systemctl", sc_with_inactive)
    res = caps.kill_and_collect_capped_parent(key, timeout_s=5.0)
    assert res.collected is True
    monkeypatch.setattr(caps, "_systemctl", orig_sc)

    p2 = caps.capped_popen([sys.executable, "-c", "import time; time.sleep(0.5)"], seat_key=key)
    stopped.clear()
    parent_new = caps._PARENTS[unit]
    assert parent_new.generation != parent_old.generation

    # Wait for p1 (generation 1) to exit and release: must NOT stop generation 2!
    assert p1.wait(timeout=5) == 0
    deadline = time.monotonic() + 5
    while parent_old.hold_fd is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert parent_old.hold_fd is None
    assert stopped == []
    try:
        reused_stat = os.fstat(old_fd)
    except OSError as bad_fd:
        assert bad_fd.errno == errno.EBADF
    else:
        assert (reused_stat.st_dev, reused_stat.st_ino) != old_identity
    assert p2.wait(timeout=5) == 0


# -- 8. Cross-process persisted .reclaim.cursor, ENOSPC, malformed, FIFO ------


@pytest.mark.real_seat_caps
def test_reclaim_cursor_advances_across_fresh_processes_and_unlinks_when_empty(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    unit = caps.capped_parent_unit("lane:cursor-progress")
    owner_dir = _owner_dir_path()
    locked_fds = []
    try:
        # 4 locked hold files (0000..0003) followed lexicographically by 1 unlocked stale file (0004).
        for idx in range(4):
            gen = f"{idx:032x}"
            locked_fds.append(_create_locked_hold_file(owner_dir, f"{unit}.{gen}.hold.lock"))
        reclaimable = f"{unit}.{4:032x}.hold.lock"
        _create_unlocked_hold_file(owner_dir, reclaimable)

        # Process 1: inspects 4 locked files, persists cursor at 0003.
        with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
            caps._reclaim_stale_hold_locks(directory, unit, active_generation=None, limit=4)
        cursor_file = owner_dir / f"{unit}.reclaim.cursor"
        assert cursor_file.is_file()
        assert (owner_dir / reclaimable).exists()

        # Process 2 (fresh, no in-memory state): advances strictly past persisted cursor and reclaims 0004!
        caps._PARENTS.clear()
        with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
            caps._reclaim_stale_hold_locks(directory, unit, active_generation=None, limit=4)
        assert not (owner_dir / reclaimable).exists()

        # Unlock all remaining hold files -> sweep reclaims them and unlinks cursor file.
        for fd in locked_fds:
            os.close(fd)
        locked_fds.clear()
        with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
            caps._reclaim_stale_hold_locks(directory, unit, active_generation=None, limit=4)
        assert not list(owner_dir.glob(f"{unit}.*.hold.lock"))
        assert not cursor_file.exists()
    finally:
        for fd in locked_fds:
            os.close(fd)


@pytest.mark.real_seat_caps
def test_cursor_enospc_and_malformed_failures_are_contained_during_release(
    monkeypatch, tmp_path, isolated, caplog,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:cursor-enospc"
    unit = caps.capped_parent_unit(key)
    owner_dir = _owner_dir_path()

    # Keep one locked stale file so _write_reclaim_cursor attempts os.replace during _release_parent.
    stale_fd = _create_locked_hold_file(owner_dir, f"{unit}.{'a' * 32}.hold.lock")
    try:
        parent, _ = caps._acquire_parent(key, caps.DEFAULT_CAPS, (), (), child=False)
        hold_fd = parent.hold_fd
        assert hold_fd is not None

        # Inject ENOSPC specifically on cursor os.replace during _release_parent.
        orig_replace = os.replace

        def fail_cursor_replace(src, dst, *args, **kwargs):
            if dst == f"{unit}.reclaim.cursor":
                raise OSError(errno.ENOSPC, "No space left on device")
            return orig_replace(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "replace", fail_cursor_replace)
        with caplog.at_level("WARNING", logger=caps.__name__):
            caps._release_parent(parent)

        assert "reclaim cursor update failed" in caplog.text
        assert parent.hold_fd is None
        assert unit not in caps._PARENTS
        with pytest.raises(OSError) as bad_fd:
            os.fstat(hold_fd)
        assert bad_fd.value.errno == errno.EBADF

        # Restore normal I/O + test malformed cursor content falls back cleanly to cursor=None.
        monkeypatch.setattr(os, "replace", orig_replace)
        cursor_path = owner_dir / f"{unit}.reclaim.cursor"
        cursor_path.write_bytes(b"\xff\xfeinvalid-cursor\n")
        cursor_path.chmod(0o600)
        caplog.clear()
        with caplog.at_level("WARNING", logger=caps.__name__):
            with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
                caps._reclaim_stale_hold_locks(directory, unit, active_generation=None, limit=4)
        assert "reclaim cursor" in caplog.text
        assert cursor_path.read_text(encoding="ascii").strip() == f"{unit}.{'a' * 32}.hold.lock"
    finally:
        os.close(stale_fd)


@pytest.mark.real_seat_caps
def test_fifo_at_reclaim_cursor_does_not_block_and_releases_setup_lock(
    monkeypatch, tmp_path, isolated, caplog,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:cursor-fifo"
    unit = caps.capped_parent_unit(key)
    owner_dir = _owner_dir_path()

    stale_fd = _create_locked_hold_file(owner_dir, f"{unit}.{'b' * 32}.hold.lock")
    try:
        parent, _ = caps._acquire_parent(key, caps.DEFAULT_CAPS, (), (), child=False)
        cursor_path = owner_dir / f"{unit}.reclaim.cursor"
        if cursor_path.exists():
            cursor_path.unlink()
        os.mkfifo(cursor_path, 0o600)

        with caplog.at_level("WARNING", logger=caps.__name__):
            caps._release_parent(parent)

        assert "reclaim cursor is unsafe" in caplog.text
        assert parent.hold_fd is None
        assert unit not in caps._PARENTS

        # Verify .setup.lock was released cleanly by acquiring LOCK_EX | LOCK_NB immediately.
        lock_fd = os.open(owner_dir / f"{unit}.setup.lock", os.O_RDWR | os.O_CLOEXEC)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(lock_fd)
    finally:
        os.close(stale_fd)


# -- 9. Code-review v1 hardening regressions ----------------------------------


@pytest.mark.real_seat_caps
@pytest.mark.parametrize("residual_state", ["active_empty_job", "inactive_populated_cgroup"])
def test_incomplete_collection_fences_next_launch_even_with_empty_job(
    monkeypatch, tmp_path, isolated, residual_state,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    runtime_control = caps._runtime_dir() / "systemd/user.control"
    key = f"lane:incomplete-{residual_state}"
    unit = caps.capped_parent_unit(key)
    cg_dir = caps._seat_slice_chain(unit)[-1]
    cg_dir.mkdir(parents=True)
    (cg_dir / "cgroup.events").write_text("populated 1\nfrozen 0\n")

    # Drop-in ownership check failure must NOT discard an active generation.
    dropins = runtime_control / f"{unit}.d"
    dropins.mkdir(parents=True)
    (dropins / "99-Foreign.conf").write_text("[Slice]\n")
    owner_dir = _owner_dir_path()
    live_gen = "c" * 32
    live_fd = _create_locked_hold_file(owner_dir, f"{unit}.{live_gen}.hold.lock")
    try:
        with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
            caps._write_unit_state(
                directory, unit, generation=live_gen,
                digest=caps.caps_sha256(caps.load_caps()),
                next_child=2, settle_required=False, shared=False,
            )

        def sc_unitpath(*args, **kwargs):
            if args[:2] == ("show", "--property=UnitPath"):
                return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
            pytest.fail(f"unexpected systemctl call: {args}")

        monkeypatch.setattr(caps, "_systemctl", sc_unitpath)
        with pytest.raises(seat_jail.SeatSandboxRefused, match="outside its owned caps"):
            caps.kill_and_collect_capped_parent(key, timeout_s=5.0)
        # Healthy generation remains intact on disk!
        persisted = json.loads((owner_dir / f"{unit}.state.json").read_text())
        assert persisted["generation"] == live_gen and persisted["settle_required"] is False
    finally:
        os.close(live_fd)
    shutil.rmtree(dropins)

    # Now fail collection mid-kill so settle_required=True remains while Job= is empty.
    def sc_kill_fail(*args, **kwargs):
        if args[:2] == ("show", "--property=UnitPath"):
            return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=active\nJob=\n")
        if args[0] == "kill":
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(caps, "_systemctl", sc_kill_fail)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="could not be killed"):
        caps.kill_and_collect_capped_parent(key, timeout_s=5.0)

    # Next fresh launch sees empty Job= but still active or populated cgroup -> MUST refuse
    # without ever calling set-property or start!
    def sc_residual(*args, **kwargs):
        if args[0] == "show":
            if residual_state == "active_empty_job":
                return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=active\nJob=\n")
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=inactive\nJob=\n")
        pytest.fail(f"must not configure or start over residual slice: {args}")

    monkeypatch.setattr(caps, "_systemctl", sc_residual)
    expected_msg = "still active" if residual_state == "active_empty_job" else "still populated"
    with pytest.raises(seat_jail.SeatSandboxRefused, match=expected_msg) as refused:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
    assert caps.spawn_evidence_of(refused.value).phase == caps.CappedSpawnPhase.BEFORE_HELPER_START


@pytest.mark.real_seat_caps
def test_write_ahead_settle_required_persisted_before_start_and_stop(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:write-ahead"
    unit = caps.capped_parent_unit(key)
    owner_dir = _owner_dir_path()
    orig_sc = caps._systemctl
    observed_at_start: list[dict] = []
    observed_at_stop: list[dict] = []

    def spy_systemctl(*args, **kwargs):
        state_path = owner_dir / f"{unit}.state.json"
        if args[0] == "start":
            observed_at_start.append(json.loads(state_path.read_text()))
        elif args[0] == "stop":
            observed_at_stop.append(json.loads(state_path.read_text()))
        return orig_sc(*args, **kwargs)

    monkeypatch.setattr(caps, "_systemctl", spy_systemctl)
    proc = caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
    assert proc.wait(timeout=5) == 0
    deadline = time.monotonic() + 5
    while not observed_at_stop and time.monotonic() < deadline:
        time.sleep(0.01)

    assert len(observed_at_start) == 1
    assert observed_at_start[0]["settle_required"] is True
    assert observed_at_start[0]["generation"] is None
    assert len(observed_at_stop) == 1
    assert observed_at_stop[0]["settle_required"] is True
    assert observed_at_stop[0]["generation"] is None

    # Also verify a dead generation (crashed holder with settle_required=False) still verifies
    # quiescence and refuses if the slice is still active.
    dead_gen = "d" * 32
    _create_unlocked_hold_file(owner_dir, f"{unit}.{dead_gen}.hold.lock")
    with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
        caps._write_unit_state(
            directory, unit, generation=dead_gen,
            digest=caps.caps_sha256(caps.load_caps()),
            next_child=5, settle_required=False, shared=False,
        )

    def sc_dead_active(*args, **kwargs):
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=loaded\nActiveState=active\nJob=\n")
        pytest.fail(f"must not start over dead active generation: {args}")

    monkeypatch.setattr(caps, "_systemctl", sc_dead_active)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="still active"):
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)


@pytest.mark.real_seat_caps
def test_cross_key_nested_hook_refuses_without_deadlock(monkeypatch, tmp_path, isolated):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    seen = []

    def nested_other_key():
        try:
            caps.capped_popen([sys.executable, "-c", "pass"], seat_key="lane:seat-B")
        except seat_jail.SeatSandboxRefused as exc:
            seen.append(exc)
            raise

    with pytest.raises(seat_jail.SeatSandboxRefused) as outer:
        caps.capped_popen(
            [sys.executable, "-c", "pass"],
            seat_key="lane:seat-A",
            before_spawn=nested_other_key,
        )
    assert len(seen) == 1
    assert "across seat keys" in str(seen[0])
    assert outer.value is seen[0]
    assert caps.spawn_evidence_of(outer.value).phase == caps.CappedSpawnPhase.BEFORE_HELPER_START


@pytest.mark.real_seat_caps
def test_cross_process_join_invalidates_final_memory_attribution_after_foreign_child_exits(
    monkeypatch, tmp_path, isolated,
):
    from test_seat_resource_caps import _memory_readings

    root, _proc, _configured, _stopped = _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    orig_sc = caps._systemctl

    def prepare(*args, **kwargs):
        result = orig_sc(*args, **kwargs)
        if args[:2] == ("set-property", "--runtime"):
            parent_dir = caps._seat_slice_chain(args[2])[-1]
            cap_file = parent_dir / "memory.max"
            cap_file.write_text(cap_file.read_text() + "\n")
            (parent_dir / "cgroup.events").write_text("populated 0\nfrozen 0\n")
            _memory_readings(parent_dir)
        return result

    monkeypatch.setattr(caps, "_systemctl", prepare)
    key = "lane:cross-proc-mem"
    unit = caps.capped_parent_unit(key)

    with caps._seat_memory_attempt() as attempt:
        p1 = caps.capped_popen([sys.executable, "-c", "import time; time.sleep(0.35)"], seat_key=key)
        scope1 = root / caps._proc_cgroup_of(p1.pid).lstrip("/")

        # Simulate Process B joining generation A, running a short child, and exiting before
        # Process A takes its final sample (so Process B's child scope is already gone!).
        saved_parents = dict(caps._PARENTS)
        caps._PARENTS.clear()
        saved_attempt = caps._CURRENT_MEMORY_ATTEMPT.set(None)
        try:
            p2 = caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
            scope2 = root / caps._proc_cgroup_of(p2.pid).lstrip("/")
            assert p2.wait(timeout=5) == 0
            shutil.rmtree(scope2, ignore_errors=True)
            deadline = time.monotonic() + 5
            while unit in caps._PARENTS and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            caps._CURRENT_MEMORY_ATTEMPT.reset(saved_attempt)
            caps._PARENTS.update(saved_parents)

        assert p1.wait(timeout=5) == 0
        (scope1 / "cgroup.events").write_text("populated 0\nfrozen 0\n")
        snapshot, _notice = attempt.finish()

    assert snapshot is not None
    assert snapshot["state"] == "partial"
    assert snapshot["peak_source"] != "kernel"


@pytest.mark.real_seat_caps
def test_pipe_or_argv_setup_failure_leaks_zero_fds(monkeypatch, tmp_path, isolated):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    # Force argv conversion error (TypeError from os.fsdecode(123)) after all 4 pipes are opened.
    before_fds = set(os.listdir("/proc/self/fd"))
    with pytest.raises(TypeError):
        caps.capped_popen([123], seat_key="lane:fd-leak-argv")  # type: ignore[list-item]
    after_argv_fds = set(os.listdir("/proc/self/fd"))
    assert after_argv_fds == before_fds

    # Also force os.pipe() to fail on the 3rd pipe creation.
    orig_pipe = os.pipe
    calls = [0]

    def flaky_pipe():
        calls[0] += 1
        if calls[0] == 3:
            raise OSError(errno.EMFILE, "too many open files")
        return orig_pipe()

    monkeypatch.setattr(os, "pipe", flaky_pipe)
    with pytest.raises(seat_jail.SeatSandboxRefused) as pipe_fail:
        caps.capped_popen([sys.executable, "-c", "pass"], seat_key="lane:fd-leak-pipe")
    assert caps.spawn_evidence_of(pipe_fail.value).phase == caps.CappedSpawnPhase.BEFORE_HELPER_START
    after_pipe_fds = set(os.listdir("/proc/self/fd"))
    assert after_pipe_fds == before_fds


# -- 10. Code-review v2 hardening regressions ---------------------------------


@pytest.mark.real_seat_caps
def test_mutating_systemctl_inherits_setup_lock_guard_across_launcher_death(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:guard-inherit"
    unit = caps.capped_parent_unit(key)
    owner_dir = _owner_dir_path()
    orig_sc = caps._systemctl
    seen_guards: list[tuple[str, int | None]] = []

    def spy_sc(*args, **kwargs):
        if args[0] in {"set-property", "start", "stop", "kill", "--no-reload"}:
            seen_guards.append((args[0], kwargs.get("guard")))
            guard = kwargs.get("guard")
            assert isinstance(guard, int)
            assert os.path.samestat(os.fstat(guard), os.stat(owner_dir / f"{unit}.setup.lock"))
        return orig_sc(*args, **kwargs)

    monkeypatch.setattr(caps, "_systemctl", spy_sc)
    proc = caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
    assert proc.wait(timeout=5) == 0
    deadline = time.monotonic() + 5
    while not any(op == "stop" for op, _ in seen_guards) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [op for op, _ in seen_guards] == ["set-property", "start", "stop"]

    # Real cross-process simulation: launcher spawns fake systemctl with guard=setup_lock_fd
    # and is SIGKILLed while fake systemctl is still alive waiting to submit its request.
    ready_file = tmp_path / "systemctl-ready"
    release_file = tmp_path / "systemctl-release"
    child_pid_file = tmp_path / "systemctl-pid"
    fake_systemctl = tmp_path / "fake-systemctl"
    fake_systemctl.write_text(
        f"#!{sys.executable}\n"
        "import os, pathlib, time\n"
        f"pathlib.Path({str(child_pid_file)!r}).write_text(str(os.getpid()))\n"
        f"pathlib.Path({str(ready_file)!r}).write_text('ready')\n"
        f"while not pathlib.Path({str(release_file)!r}).exists():\n"
        "    time.sleep(0.02)\n"
    )
    fake_systemctl.chmod(0o755)
    runtime_dir = caps._runtime_dir()
    src_dir = Path(caps.__file__).resolve().parents[1]
    launcher_code = (
        "from pathlib import Path\n"
        "from phase_loop_runtime import seat_resource_caps as caps\n"
        f"caps._SYSTEMCTL = Path({str(fake_systemctl)!r})\n"
        f"caps._runtime_dir = lambda: Path({str(runtime_dir)!r})\n"
        f"with caps._nonscoped_setup_lock({unit!r}) as (_d, lock_fd):\n"
        f"    caps._systemctl('stop', {unit!r}, check=False, guard=lock_fd)\n"
    )
    launcher = subprocess.Popen(
        [sys.executable, "-c", launcher_code],
        env={**os.environ, "PYTHONPATH": str(src_dir)},
    )
    try:
        wait_deadline = time.monotonic() + 5
        while not ready_file.exists() and time.monotonic() < wait_deadline:
            time.sleep(0.02)
        assert ready_file.exists()

        # Kill the launcher with SIGKILL while fake-systemctl is still alive!
        launcher.send_signal(signal.SIGKILL)
        launcher.wait(timeout=5)

        # Even though the launcher is dead, surviving fake-systemctl STILL holds .setup.lock!
        probe_fd = os.open(owner_dir / f"{unit}.setup.lock", os.O_RDWR | os.O_CLOEXEC)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Release surviving fake-systemctl and verify lock frees promptly.
            release_file.write_text("go")
            free_deadline = time.monotonic() + 5
            acquired = False
            while time.monotonic() < free_deadline:
                try:
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    time.sleep(0.02)
            assert acquired is True
        finally:
            os.close(probe_fd)
    finally:
        release_file.write_text("go")
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait(timeout=5)
        if child_pid_file.exists():
            try:
                pid = int(child_pid_file.read_text().strip())
                # Wait briefly for the orphan fake-systemctl to exit cleanly.
                end = time.monotonic() + 3
                while time.monotonic() < end:
                    os.kill(pid, 0)
                    time.sleep(0.02)
            except (ProcessLookupError, ValueError, OSError):
                pass


@pytest.mark.real_seat_caps
def test_collection_never_returns_collected_after_deadline_and_sweep_respects_deadline(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    runtime_control = caps._runtime_dir() / "systemd/user.control"
    key = "lane:collect-late-finish"
    unit = caps.capped_parent_unit(key)

    # 1. Expired deadline skips os.listdir in _reclaim_stale_hold_locks completely.
    with caps._nonscoped_setup_lock(unit) as (directory, _lock_fd):
        with monkeypatch.context() as mp:
            mp.setattr(caps.os, "listdir", lambda *_a, **_kw: pytest.fail("must skip listdir"))
            caps._reclaim_stale_hold_locks(
                directory, unit, active_generation=None, deadline=time.monotonic() - 1.0,
            )

    # 2. If the clock passes deadline during final state write / sweep, collection MUST refuse
    #    with timeout rather than returning collected=True.
    clock = [100.0]
    monkeypatch.setattr(caps.time, "monotonic", lambda: clock[0])

    def sc_absent(*args, **kwargs):
        if args[:2] == ("show", "--property=UnitPath"):
            return SimpleNamespace(returncode=0, stdout=str(runtime_control).encode())
        if args[0] == "show":
            return SimpleNamespace(returncode=0, stdout=b"LoadState=not-found\nActiveState=inactive\nJob=\n")
        pytest.fail(f"unexpected systemctl call: {args}")

    monkeypatch.setattr(caps, "_systemctl", sc_absent)
    orig_write = caps._write_unit_state

    def slow_final_write(directory, u, **kwargs):
        orig_write(directory, u, **kwargs)
        if kwargs.get("settle_required") is False:
            clock[0] = 105.0  # past deadline=101.0

    monkeypatch.setattr(caps, "_write_unit_state", slow_final_write)
    with pytest.raises(seat_jail.SeatSandboxRefused, match="timed out"):
        caps.kill_and_collect_capped_parent(key, timeout_s=1.0)


# -- 11. Code-review v3 hardening regression ----------------------------------


@pytest.mark.real_seat_caps
def test_surviving_systemd_run_holds_setup_lock_across_launcher_death_until_helper_closes_it(
    monkeypatch, tmp_path, isolated,
):
    _install_fake_cap_host(monkeypatch, tmp_path, isolated)
    key = "lane:systemd-run-guard"
    unit = caps.capped_parent_unit(key)
    owner_dir = _owner_dir_path()

    # 1. Verify capped_popen passes --setup-fd pointing to .setup.lock for non-scoped launches.
    captured_argv: list[str] = []
    captured_pass_fds: list[tuple[int, ...]] = []
    orig_popen = caps.subprocess.Popen

    def spy_popen(argv, **kwargs):
        captured_argv.extend(argv)
        captured_pass_fds.append(tuple(kwargs.get("pass_fds", ())))
        idx = argv.index("--setup-fd")
        setup_fd = int(argv[idx + 1])
        assert setup_fd in kwargs["pass_fds"]
        assert os.path.samestat(os.fstat(setup_fd), os.stat(owner_dir / f"{unit}.setup.lock"))
        return orig_popen(argv, **kwargs)

    monkeypatch.setattr(caps.subprocess, "Popen", spy_popen)
    proc = caps.capped_popen([sys.executable, "-c", "pass"], seat_key=key)
    assert proc.wait(timeout=5) == 0
    assert "--setup-fd" in captured_argv
    monkeypatch.setattr(caps.subprocess, "Popen", orig_popen)

    # 2. Real cross-process simulation: launcher starts capped_popen -> fake systemd-run
    #    pauses BEFORE submitting the scope request; launcher is SIGKILLed while fake
    #    systemd-run is still alive; verify .setup.lock stays held until fake systemd-run exits.
    ready_file = tmp_path / "run-ready"
    release_file = tmp_path / "run-release"
    runner_pid_file = tmp_path / "run-pid"
    fake_runner = tmp_path / "delayed-systemd-run"
    fake_runner.write_text(
        f"#!{sys.executable}\n"
        "import os, pathlib, time\n"
        f"pathlib.Path({str(runner_pid_file)!r}).write_text(str(os.getpid()))\n"
        f"pathlib.Path({str(ready_file)!r}).write_text('ready')\n"
        f"while not pathlib.Path({str(release_file)!r}).exists():\n"
        "    time.sleep(0.02)\n"
    )
    fake_runner.chmod(0o755)

    runtime_dir = caps._runtime_dir()
    cgroup_root = caps._CGROUP_ROOT
    meminfo = caps._PROC_MEMINFO
    state_dir = seat_jail.state_home()
    staging, scratch = caps._automatic_paths()
    src_dir = Path(caps.__file__).resolve().parents[1]

    launcher_code = (
        "from pathlib import Path\n"
        "from types import SimpleNamespace\n"
        "import os, sys\n"
        "from phase_loop_runtime import seat_jail, seat_resource_caps as caps\n"
        f"caps._SYSTEMD_RUN = Path({str(fake_runner)!r})\n"
        f"caps._CGROUP_ROOT = Path({str(cgroup_root)!r})\n"
        f"caps._PROC_MEMINFO = Path({str(meminfo)!r})\n"
        f"caps._runtime_dir = lambda: Path({str(runtime_dir)!r})\n"
        f"seat_jail.state_home = lambda: Path({str(state_dir)!r})\n"
        f"caps._automatic_paths = lambda: (Path({str(staging)!r}), Path({str(scratch)!r}))\n"
        "caps._dev_number = lambda _p: (8, 0)\n"
        "caps._whole_device = lambda d, seen=frozenset(): d\n"
        "caps.readiness_code = lambda: None\n"
        "caps._realized_parent_ready = lambda *_a, **_kw: True\n"
        "def fake_sc(*args, **_kw):\n"
        "    if args[0] == 'show':\n"
        "        return SimpleNamespace(returncode=0, stdout=b'LoadState=loaded\\nActiveState=inactive\\nJob=\\n')\n"
        "    return SimpleNamespace(returncode=0, stdout=b'')\n"
        "caps._systemctl = fake_sc\n"
        f"caps.capped_popen([sys.executable, '-c', 'pass'], seat_key={key!r})\n"
    )
    # Wait for first proc's reaper to release so unit starts fresh cleanly.
    wait_rel = time.monotonic() + 5
    while unit in caps._PARENTS and time.monotonic() < wait_rel:
        time.sleep(0.01)

    launcher = subprocess.Popen(
        [sys.executable, "-c", launcher_code],
        env={**os.environ, "PYTHONPATH": str(src_dir)},
    )
    try:
        wait_deadline = time.monotonic() + 5
        while not ready_file.exists() and time.monotonic() < wait_deadline:
            time.sleep(0.02)
        assert ready_file.exists()

        # Kill the launcher with SIGKILL before fake systemd-run submits the scope.
        launcher.send_signal(signal.SIGKILL)
        launcher.wait(timeout=5)

        # Collection / another process CANNOT acquire .setup.lock while surviving systemd-run lives!
        probe_fd = os.open(owner_dir / f"{unit}.setup.lock", os.O_RDWR | os.O_CLOEXEC)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release_file.write_text("go")
            free_deadline = time.monotonic() + 5
            acquired = False
            while time.monotonic() < free_deadline:
                try:
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    time.sleep(0.02)
            assert acquired is True
        finally:
            os.close(probe_fd)
    finally:
        release_file.write_text("go")
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait(timeout=5)
        if runner_pid_file.exists():
            try:
                pid = int(runner_pid_file.read_text().strip())
                end = time.monotonic() + 3
                while time.monotonic() < end:
                    os.kill(pid, 0)
                    time.sleep(0.02)
            except (ProcessLookupError, ValueError, OSError):
                pass
