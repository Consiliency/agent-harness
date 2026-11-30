"""Falsifiers and regression tests for agent-harness#1347 (shared owned-review test fixture)."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import errno
import os
import signal
import subprocess
import time
from typing import Iterator
import warnings
from pathlib import Path

import pytest

from phase_loop_runtime import panel_invoker as panel
from phase_loop_runtime.review_stage import trusted_host_executable

import conftest as test_conftest
import test_review_seat_stall_1176 as stall_tests

pytestmark = pytest.mark.usefixtures("live_seat_attempt")


@dataclass(frozen=True)
class _PinnedNamespace:
    inode: int
    fd: int


def _holder_pid(prefix: tuple[str, ...]) -> str:
    return prefix[prefix.index("-t") + 1]


def _namespace_inode(prefix: tuple[str, ...]) -> int:
    token = panel._EGRESS_LAUNCH_PREFIX.set(prefix)
    try:
        return panel._filtered_holder_namespace()
    finally:
        panel._EGRESS_LAUNCH_PREFIX.reset(token)


@contextlib.contextmanager
def _pinned_namespace(prefix: tuple[str, ...]) -> Iterator[_PinnedNamespace]:
    """Keep the old netns open across replacement so Linux cannot recycle its inode."""
    fd = os.open(
        f"/proc/{_holder_pid(prefix)}/ns/net",
        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0),
    )
    try:
        pinned_ino = os.fstat(fd).st_ino
        assert pinned_ino == _namespace_inode(prefix)
        yield _PinnedNamespace(inode=pinned_ino, fd=fd)
    finally:
        os.close(fd)


def _admin_prefix(prefix: tuple[str, ...]) -> tuple[str, ...]:
    setpriv = trusted_host_executable("setpriv")
    return prefix[:prefix.index(setpriv)]


def _slirp_pids_for_holder(holder_pid: str) -> list[int]:
    pid_bytes = holder_pid.encode()
    found: list[int] = []
    for task in Path(f"/proc/{os.getpid()}/task").iterdir():
        try:
            children = (task / "children").read_text().split()
        except OSError:
            continue
        for child in children:
            try:
                stat_text = Path(f"/proc/{child}/stat").read_text(encoding="ascii", errors="replace")
                state = stat_text.rsplit(")", 1)[-1].split()[0]
                if state in ("Z", "X"):
                    continue
                argv = Path(f"/proc/{child}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            except (OSError, IndexError):
                continue
            if argv and Path(os.fsdecode(argv[0])).name == "slirp4netns" and pid_bytes in argv:
                pid = int(child)
                if pid not in found:
                    found.append(pid)
    return found


# --- Finding 1: shallow reuse check in _SharedReviewNetwork ------------------------------------

def test_shared_review_network_reuses_healthy_namespace():
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        first = shared.prefix()
        first_ns = _namespace_inode(first)
        started = time.monotonic()
        second = shared.prefix()
        reuse_elapsed = time.monotonic() - started
        assert second == first
        assert _namespace_inode(second) == first_ns
        assert reuse_elapsed < 1.5, reuse_elapsed
    finally:
        shared.close()


def test_shared_review_network_replaces_namespace_after_dead_slirp():
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        first = shared.prefix()
        holder_pid = _holder_pid(first)
        slirps = _slirp_pids_for_holder(holder_pid)
        assert len(slirps) == 1
        os.kill(slirps[0], signal.SIGKILL)
        deadline = time.monotonic() + 5.0
        while _slirp_pids_for_holder(holder_pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _slirp_pids_for_holder(holder_pid)
        # Holder is still alive, only slirp died: reuse check must notice and replace it.
        with _pinned_namespace(first) as pinned:
            second = shared.prefix()
            second_ns = _namespace_inode(second)
            assert second_ns != pinned.inode
        second_holder = _holder_pid(second)
        assert len(_slirp_pids_for_holder(second_holder)) == 1
    finally:
        shared.close()


def test_shared_review_network_replaces_namespace_after_tap0_down():
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        first = shared.prefix()
        holder_pid = _holder_pid(first)
        subprocess.run(
            [*_admin_prefix(first), trusted_host_executable("ip"), "link", "set", "dev", "tap0", "down"],
            check=True, capture_output=True, timeout=10,
        )
        # Holder and slirp are still alive; only tap0 is administratively down.
        assert len(_slirp_pids_for_holder(holder_pid)) == 1
        with _pinned_namespace(first) as pinned:
            second = shared.prefix()
            second_ns = _namespace_inode(second)
            assert second_ns != pinned.inode
        link_out = subprocess.run(
            [*_admin_prefix(second), trusted_host_executable("ip"), "-o", "link", "show", "dev", "tap0"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout
        flags = link_out.split("<", 1)[1].split(">", 1)[0].split(",")
        assert "UP" in flags, link_out
    finally:
        shared.close()


def test_dns_probe_rejects_etc_hosts_false_positive_when_dns_blocked(tmp_path):
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        prefix = shared.prefix()
        admin = _admin_prefix(prefix)
        fake_hosts = tmp_path / "hosts"
        fake_hosts.write_text("127.0.0.1 localhost\n203.0.113.10 github.com\n", encoding="utf-8")
        subprocess.run(
            [*admin, trusted_host_executable("mount"), "--bind", str(fake_hosts), "/etc/hosts"],
            check=True, capture_output=True, timeout=10,
        )
        subprocess.run(
            [*admin, trusted_host_executable("iptables"), "-I", "OUTPUT", "1",
             "-d", "10.0.2.3", "-p", "udp", "--dport", "53", "-j", "REJECT"],
            check=True, capture_output=True, timeout=10,
        )
        subprocess.run(
            [*admin, trusted_host_executable("iptables"), "-I", "OUTPUT", "1",
             "-d", "10.0.2.3", "-p", "tcp", "--dport", "53", "-j", "REJECT"],
            check=True, capture_output=True, timeout=10,
        )
        # NSS /etc/hosts still fools `getent hosts github.com`, proving why getent is insufficient.
        nss_lookup = subprocess.run(
            [*prefix, trusted_host_executable("getent"), "hosts", "github.com"],
            capture_output=True, text=True, timeout=5,
        )
        assert nss_lookup.returncode == 0 and "203.0.113.10" in nss_lookup.stdout, (
            nss_lookup.returncode, nss_lookup.stdout, nss_lookup.stderr
        )
        # Our DNS-specific probe queries the configured nameserver directly and rejects it.
        assert test_conftest._dns_resolves(prefix) is False
    finally:
        shared.close()


def test_shared_review_network_replaces_namespace_after_rule_drift():
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        first = shared.prefix()
        admin = _admin_prefix(first)
        # IPv4 drift: append an unexpected ACCEPT rule.
        subprocess.run(
            [*admin, trusted_host_executable("iptables"), "-A", "OUTPUT", "-d", "203.0.113.1", "-j", "ACCEPT"],
            check=True, capture_output=True, timeout=10,
        )
        with _pinned_namespace(first) as pinned:
            second = shared.prefix()
            second_ns = _namespace_inode(second)
            assert second_ns != pinned.inode
        v4_rules = subprocess.run(
            [*_admin_prefix(second), trusted_host_executable("iptables"), "-S", "OUTPUT"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout
        assert "203.0.113.1" not in v4_rules

        # IPv6 drift: weaken default OUTPUT policy from DROP to ACCEPT.
        subprocess.run(
            [*_admin_prefix(second), trusted_host_executable("ip6tables"), "-P", "OUTPUT", "ACCEPT"],
            check=True, capture_output=True, timeout=10,
        )
        with _pinned_namespace(second) as pinned:
            third = shared.prefix()
            third_ns = _namespace_inode(third)
            assert third_ns != pinned.inode
        v6_rules = subprocess.run(
            [*_admin_prefix(third), trusted_host_executable("ip6tables"), "-S", "OUTPUT"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout
        assert "-P OUTPUT DROP" in v6_rules
    finally:
        shared.close()


def test_shared_review_network_replaces_namespace_after_dns_drift(tmp_path):
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        first = shared.prefix()
        broken_resolv = tmp_path / "broken-resolv.conf"
        broken_resolv.write_text("nameserver 127.0.0.53\n", encoding="utf-8")
        subprocess.run(
            [*_admin_prefix(first), trusted_host_executable("mount"), "--bind",
             str(broken_resolv), "/etc/resolv.conf"],
            check=True, capture_output=True, timeout=10,
        )
        with _pinned_namespace(first) as pinned:
            second = shared.prefix()
            second_ns = _namespace_inode(second)
            assert second_ns != pinned.inode
        resolv_text = subprocess.run(
            [*_admin_prefix(second), trusted_host_executable("cat"), "/etc/resolv.conf"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout
        assert "nameserver 10.0.2.3" in resolv_text
    finally:
        shared.close()


def test_shared_review_network_replaces_namespace_when_dns_resolution_fails(monkeypatch):
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        first = shared.prefix()
        calls = {"n": 0}
        real_dns = test_conftest._dns_resolves

        def fail_once(prefix):
            calls["n"] += 1
            if calls["n"] == 1:
                return False
            return real_dns(prefix)

        monkeypatch.setattr(test_conftest, "_dns_resolves", fail_once)
        with _pinned_namespace(first) as pinned:
            second = shared.prefix()
            assert calls["n"] == 1
            assert _namespace_inode(second) != pinned.inode
    finally:
        shared.close()


def test_pinned_namespace_prevents_netns_inode_recycling_across_replacement():
    """Pinning the old nsfs FD prevents IDA inode recycling and closes cleanly on exit."""
    test_conftest._require_review_egress()
    shared = test_conftest._SharedReviewNetwork()
    try:
        current = shared.prefix()
        for _ in range(4):
            with _pinned_namespace(current) as pinned:
                shared.close()
                replacement = shared.prefix()
                assert _namespace_inode(replacement) != pinned.inode
            with pytest.raises(OSError) as exc:
                os.fstat(pinned.fd)
            assert exc.value.errno == errno.EBADF
            current = replacement
    finally:
        shared.close()


# --- Finding 2: SyntaxWarning from `1.5 is None` in _provider ----------------------------------

@pytest.mark.parametrize("lifetime_s", [None, 1.5, 0, 2])
def test_fake_provider_script_compiles_cleanly_under_warnings_as_errors(tmp_path, lifetime_s):
    cmd = stall_tests._provider(tmp_path / "t.jsonl", [], tmp_path / "release", lifetime_s=lifetime_s)
    assert cmd[:2] == ["/usr/bin/python3", "-c"]
    script = cmd[2]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        compile(script, "<provider>", "exec")
    done = subprocess.run(
        ["/usr/bin/python3", "-W", "error", "-c", f"compile({script!r}, '<provider>', 'exec')"],
        capture_output=True, text=True, timeout=10,
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == "", done.stderr


# --- Finding 3: unbrokered cell runs the provider under PYTHONWARNINGS=error -------------------

@pytest.mark.usefixtures("owned_review_network")
def test_unbrokered_cell_runs_provider_under_warnings_as_errors(tmp_path, monkeypatch):
    stall_tests._fast_tui(monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    stall_tests.write(project / "neighbour.jsonl", stall_tests.retries_exhausted())
    monkeypatch.setattr(panel, "_claude_project_dir_for_cwd", lambda cwd: project)
    provider_started: float | None = None
    real_launch = panel.launch_owned

    def record_start(*args, **kwargs):
        nonlocal provider_started
        proc = real_launch(*args, **kwargs)
        provider_started = time.monotonic()
        return proc

    monkeypatch.setattr(panel, "launch_owned", record_start)
    cmd = stall_tests._provider(tmp_path / "unused.jsonl", [], tmp_path / "release", lifetime_s=1.5)
    _rc, _text, log, tail = panel._run_claude_tui_session(
        command=[cmd[0], "-W", "error", *cmd[1:]],
        cwd=tmp_path, prompt="input", output_file=tmp_path / "absent", timeout_s=600,
        backstop_s=600, stall_threshold_s=600, env=os.environ,
    )
    assert provider_started is not None
    elapsed = time.monotonic() - provider_started
    assert log in ("claude_tui_pty_eof_no_output", "claude_tui_missing_canonical_output"), log
    assert 1.0 <= elapsed < 60, elapsed
    assert "* Thinking..." in tail, tail


# --- Finding 4: emergency guard can fire on an owned-seat leg without review_monitor -----------

@pytest.mark.usefixtures("owned_review_network")
def test_provider_timer_emergency_guard_ends_hung_owned_session_without_monitor(tmp_path, monkeypatch):
    stall_tests._fast_tui(monkeypatch)
    transcript = tmp_path / "session.jsonl"
    release = tmp_path / "release"
    guard = stall_tests._ProviderTimer(monkeypatch, 1.0)
    guard.start()
    started = time.monotonic()
    try:
        rc, text, log, _tail = panel._run_claude_tui_session(
            command=stall_tests._provider(transcript, [], release),
            cwd=tmp_path, prompt="input", output_file=tmp_path / "absent",
            timeout_s=600, backstop_s=600, stall_threshold_s=600,
            env=os.environ, review_monitor=None,
            allow_transcript_final=True, broker_transcript_path=transcript,
        )
    finally:
        guard.cancel()
    elapsed = time.monotonic() - started
    assert guard.fired is True
    assert rc != 0 and text == ""
    assert elapsed < 15, elapsed
    assert log in ("claude_tui_pty_eof_no_output", "claude_tui_missing_canonical_output"), log
