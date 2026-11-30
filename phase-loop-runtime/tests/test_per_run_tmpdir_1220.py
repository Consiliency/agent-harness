"""Tests for per-run workspace-backed temporary scratch directories (Consiliency/agent-harness#1220)."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from phase_loop_runtime import (
    cli,
    launcher,
    models,
    observability,
    panel_invoker,
    reconcile,
    run_scratch,
    runner,
    sandbox_policy,
    verification_evidence,
    worker_pool,
)
from phase_loop_test_utils import write_phase_plan
from phase_loop_runtime.events import append_event, read_events
from phase_loop_runtime.launcher import LaunchResult, LaunchSpec
from phase_loop_runtime.models import InjectionMetadata, LoopEvent, PromptBundle, utc_now


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial"], check=True)


_IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_HAS_INODE_CHMOD = run_scratch._supports_inode_chmod_recovery()


@pytest.mark.skipif(not run_scratch._supports_fd_anchored_ops(), reason="requires POSIX dir_fd + O_NOFOLLOW")
class TestRunScratchAllocationAndSecurity:
    def test_observed_allocation_and_cleanup_reclaims_bytes(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        run_dir = repo / ".phase-loop" / "runs" / "20261130T000000Z-01-p1-execute"
        run_dir.mkdir(parents=True)

        handle = run_scratch.allocate_observed_run_tmp(repo, run_dir)
        assert handle.tmp_dir == run_dir / "tmp"
        assert handle.tmp_dir.is_dir()
        assert (handle.tmp_dir.stat().st_mode & 0o777) == 0o700
        assert len(handle.scratch_token) == 32
        sentinel = handle.tmp_dir / run_scratch.RUN_SCRATCH_SENTINEL_NAME
        assert sentinel.is_file()
        assert (sentinel.stat().st_mode & 0o777) == 0o600

        payload_a = handle.tmp_dir / "sub" / "a.bin"
        payload_a.parent.mkdir()
        payload_a.write_bytes(b"x" * 1234)
        # Nested read-only directory and read-only file.
        ro_dir = handle.tmp_dir / "readonly_dir"
        ro_dir.mkdir()
        ro_file = ro_dir / "locked.txt"
        ro_file.write_bytes(b"y" * 567)
        ro_file.chmod(0o400)
        ro_dir.chmod(0o500)

        # Symlink pointing outside must NEVER be followed.
        outside = tmp_path / "outside-secret.txt"
        outside.write_text("do-not-delete", encoding="utf-8")
        (handle.tmp_dir / "escape-link").symlink_to(outside)
        (handle.tmp_dir / "broken-link").symlink_to(tmp_path / "nonexistent-target")

        result = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert result["retained"] is False
        assert result["reclaimed_bytes"] == 1234 + 567
        assert not handle.tmp_dir.exists()
        assert outside.read_text(encoding="utf-8") == "do-not-delete"

    def test_ephemeral_allocation_uses_phase_loop_tmp_without_runs_dir(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()

        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "20261130T000000Z-p1-execute")
        assert handle.tmp_dir.parent == repo / ".phase-loop" / "tmp"
        assert (handle.tmp_dir.parent.stat().st_mode & 0o777) == 0o700
        assert (handle.tmp_dir.stat().st_mode & 0o777) == 0o700
        assert not (repo / ".phase-loop" / "runs").exists()

        (handle.tmp_dir / "temp.dat").write_bytes(b"z" * 42)
        result = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert result == {"retained": False, "reclaimed_bytes": 42}
        assert not handle.tmp_dir.exists()

    def test_hard_link_reclaimed_bytes_and_no_chmod_on_regular_files(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "hardlink-test")

        # External hard link: outside file stays 0o400 & intact, 0 bytes reclaimed.
        outside = tmp_path / "outside-ro.bin"
        outside.write_bytes(b"A" * 500)
        outside.chmod(0o400)
        os.link(outside, handle.tmp_dir / "ext-link.bin")

        # Internal multi-link file: both links live inside scratch, counted ONCE.
        internal_1 = handle.tmp_dir / "int1.bin"
        internal_1.write_bytes(b"B" * 300)
        internal_1.chmod(0o400)
        os.link(internal_1, handle.tmp_dir / "int2.bin")

        try:
            result = run_scratch.cleanup_run_tmp(handle, succeeded=True)
            assert result["retained"] is False
            assert result["reclaimed_bytes"] == 300
            assert outside.exists()
            assert (outside.stat().st_mode & 0o777) == 0o400
            assert outside.read_bytes() == b"A" * 500
        finally:
            if outside.exists():
                outside.chmod(0o600)

    def test_preserves_0755_and_refuses_group_or_world_writable_ancestors(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        pl = repo / ".phase-loop"
        pl.mkdir(mode=0o755)
        pl.chmod(0o755)

        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "owned-755-ok")
        assert (pl.stat().st_mode & 0o777) == 0o755
        assert run_scratch.cleanup_run_tmp(handle, succeeded=True)["retained"] is False

        # Group-writable .phase-loop must be refused on allocation.
        pl.chmod(0o775)
        try:
            with pytest.raises(run_scratch.RunScratchAllocationError):
                run_scratch.allocate_ephemeral_run_tmp(repo, "group-writable-bad")
        finally:
            pl.chmod(0o755)

    def test_repairs_0500_phase_loop_dir_via_fchmod(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        pl = repo / ".phase-loop"
        pl.mkdir()
        pl.chmod(0o500)
        try:
            handle = run_scratch.allocate_ephemeral_run_tmp(repo, "repair-0500")
            assert (pl.stat().st_mode & 0o700) == 0o700
            assert (pl.stat().st_mode & 0o022) == 0
            assert handle.tmp_dir.is_dir()
            assert run_scratch.cleanup_run_tmp(handle, succeeded=True)["retained"] is False
        finally:
            pl.chmod(0o755)

    @pytest.mark.skipif(_IS_ROOT or not _HAS_INODE_CHMOD, reason="requires non-root and Linux O_PATH + /proc/self/fd")
    def test_recovers_0000_entries_and_peer_repair_eacces_retry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        pl = repo / ".phase-loop"
        pl.mkdir()
        lock_file = pl / run_scratch.RUN_SCRATCH_LOCK_NAME
        lock_file.write_bytes(b"")
        lock_ino_before = lock_file.stat().st_ino

        # Simulate Worker B repairing lock_file 0o000 -> 0o600 AFTER Worker A gets EACCES
        # and BEFORE Worker A calls os.stat in recovery.
        lock_file.chmod(0o000)
        hook_calls: list[str] = []

        def _peer_repairs(parent_fd: int, name: str) -> None:
            hook_calls.append(name)
            if name == run_scratch.RUN_SCRATCH_LOCK_NAME:
                lock_file.chmod(0o600)

        monkeypatch.setattr(run_scratch, "_TEST_HOOK_AFTER_EACCES_BEFORE_STAT", _peer_repairs)
        try:
            handle = run_scratch.allocate_ephemeral_run_tmp(repo, "peer-repair-lock")
            assert run_scratch.RUN_SCRATCH_LOCK_NAME in hook_calls
            assert lock_file.stat().st_ino == lock_ino_before
            assert (lock_file.stat().st_mode & 0o777) == 0o600
            assert run_scratch.cleanup_run_tmp(handle, succeeded=True)["retained"] is False
        finally:
            lock_file.chmod(0o600)

        # Also test direct 0o000 directory self-recovery without peer help.
        monkeypatch.setattr(run_scratch, "_TEST_HOOK_AFTER_EACCES_BEFORE_STAT", None)
        pl.chmod(0o000)
        try:
            handle2 = run_scratch.allocate_ephemeral_run_tmp(repo, "self-repair-0000")
            assert (pl.stat().st_mode & 0o700) == 0o700
            assert run_scratch.cleanup_run_tmp(handle2, succeeded=True)["retained"] is False
        finally:
            pl.chmod(0o755)

    def test_refuses_hardlinked_or_symlinked_namespace_lock(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        pl = repo / ".phase-loop"
        pl.mkdir(mode=0o700)
        lock_file = pl / run_scratch.RUN_SCRATCH_LOCK_NAME
        external = tmp_path / "external-lock-target"
        external.write_bytes(b"")
        os.link(external, lock_file)
        lock_file.chmod(0o600)

        with pytest.raises(run_scratch.RunScratchAllocationError, match="invalid scratch namespace lock"):
            run_scratch.allocate_ephemeral_run_tmp(repo, "hardlinked-lock")

        lock_file.unlink()
        lock_file.symlink_to(external)
        with pytest.raises(run_scratch.RunScratchAllocationError):
            run_scratch.allocate_ephemeral_run_tmp(repo, "symlinked-lock")

    def test_real_lock_contention_serializes_workers_on_same_inode(self, tmp_path: Path) -> None:
        import fcntl

        repo = tmp_path / "repo"
        repo.mkdir()
        first = run_scratch.allocate_ephemeral_run_tmp(repo, "lock-seed")
        lock_path = repo / ".phase-loop" / run_scratch.RUN_SCRATCH_LOCK_NAME
        seed_ino = lock_path.stat().st_ino
        assert run_scratch.cleanup_run_tmp(first, succeeded=True)["retained"] is False

        # Hold LOCK_EX externally and prove a second worker blocks until released.
        holder_fd = os.open(str(lock_path), os.O_RDWR)
        fcntl.flock(holder_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired_at: list[float] = []
        second_handle: list[run_scratch.RunScratchHandle] = []

        def _worker() -> None:
            h = run_scratch.allocate_ephemeral_run_tmp(repo, "lock-contender")
            acquired_at.append(time.monotonic())
            second_handle.append(h)

        thread = threading.Thread(target=_worker)
        thread.start()
        time.sleep(0.15)
        assert not acquired_at, "worker must block while LOCK_EX is held"
        release_t = time.monotonic()
        fcntl.flock(holder_fd, fcntl.LOCK_UN)
        os.close(holder_fd)
        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert acquired_at and acquired_at[0] >= release_t - 0.01
        assert lock_path.stat().st_ino == seed_ino
        assert run_scratch.cleanup_run_tmp(second_handle[0], succeeded=True)["retained"] is False

    def test_fifo_sentinel_and_oversized_sentinel_refused_without_hanging(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "fifo-sentinel")
        sentinel = handle.tmp_dir / run_scratch.RUN_SCRATCH_SENTINEL_NAME
        sentinel.unlink()
        os.mkfifo(sentinel, 0o600)

        res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert res["retained"] is True
        assert res["cleanup_refused_reason"] == "invalid_scratch_sentinel"
        sentinel.unlink()

        # Oversized sentinel (> 65536 bytes).
        sentinel.write_bytes(b" " * (run_scratch.RUN_SCRATCH_SENTINEL_MAX_BYTES + 10))
        res2 = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert res2["retained"] is True
        assert res2["cleanup_refused_reason"] == "invalid_scratch_sentinel"

    def test_pre_rmdir_leaf_replacement_leaves_replacement_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "replace-before-rmdir")
        (handle.tmp_dir / "work.txt").write_text("ephemeral", encoding="utf-8")

        def _swap_leaf(parent_fd: int, leaf_name: str) -> None:
            os.rename(leaf_name, leaf_name + ".old", src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            os.mkdir(leaf_name, 0o700, dir_fd=parent_fd)
            marker_fd = os.open(
                f"{leaf_name}/survivor.txt",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=parent_fd,
            )
            os.write(marker_fd, b"keep-me")
            os.close(marker_fd)

        monkeypatch.setattr(run_scratch, "_TEST_HOOK_BEFORE_PRE_RMDIR_STAT", _swap_leaf)
        res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert res["retained"] is True
        assert res["cleanup_refused_reason"] == "leaf_replaced_before_rmdir"
        assert (handle.tmp_dir / "survivor.txt").read_bytes() == b"keep-me"

    def test_non_fd_platform_retains_safely_with_honest_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.setattr(run_scratch, "_supports_fd_anchored_ops", lambda: False)
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "win-fallback")
        assert handle.fd_anchored is False
        assert handle.tmp_dir.is_dir()
        res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert res["retained"] is True
        assert res["cleanup_refused_reason"] == "fd_anchored_cleanup_unavailable_on_platform"
        assert handle.tmp_dir.is_dir()

    @pytest.mark.skipif(_IS_ROOT or not _HAS_INODE_CHMOD, reason="requires non-root and Linux O_PATH + /proc/self/fd")
    def test_inode_pinned_chmod_immune_to_symlink_swap_during_drain(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "symlink-swap-chmod")
        sub = handle.tmp_dir / "locked_sub"
        sub.mkdir(mode=0o700)
        (sub / "inner.txt").write_text("inner", encoding="utf-8")
        sub.chmod(0o000)

        outside = tmp_path / "outside-victim.txt"
        outside.write_text("do-not-chmod", encoding="utf-8")
        outside.chmod(0o400)

        swapped: list[str] = []

        def _swap_to_symlink(parent_fd: int, name: str) -> None:
            if name == "locked_sub" and not swapped:
                swapped.append(name)
                os.rename("locked_sub", "moved_sub", src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                os.symlink(str(outside), "locked_sub", dir_fd=parent_fd)

        monkeypatch.setattr(run_scratch, "_TEST_HOOK_BEFORE_INODE_CHMOD", _swap_to_symlink)
        try:
            res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
            assert swapped == ["locked_sub"]
            # Outside file's mode MUST remain 0o400 (never chmodded through the swapped symlink!).
            assert (outside.stat().st_mode & 0o777) == 0o400
            assert outside.read_text(encoding="utf-8") == "do-not-chmod"
            # Subsequent O_NOFOLLOW open rejects the symlink -> cleanup retains safely.
            assert res["retained"] is True
        finally:
            outside.chmod(0o600)
            moved = handle.tmp_dir / "moved_sub"
            if moved.exists():
                moved.chmod(0o700)

    @pytest.mark.skipif(_IS_ROOT, reason="root bypasses 0o000 DAC permissions")
    def test_drain_refuses_replacement_directory_swap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "dir-swap-drain")
        sub = handle.tmp_dir / "locked_sub"
        sub.mkdir(mode=0o700)
        sub.chmod(0o000)

        replacement_dir = tmp_path / "replacement-owned-dir"
        replacement_dir.mkdir(mode=0o700)
        (replacement_dir / "keep.txt").write_text("must-survive", encoding="utf-8")

        swapped: list[str] = []

        def _swap_with_dir(parent_fd: int, name: str) -> None:
            if name == "locked_sub" and not swapped:
                swapped.append(name)
                os.rename("locked_sub", "orig_moved", src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                os.rename(str(replacement_dir), str(handle.tmp_dir / "locked_sub"))
                (handle.tmp_dir / "locked_sub").chmod(0o500)

        monkeypatch.setattr(run_scratch, "_TEST_HOOK_AFTER_EACCES_BEFORE_STAT", _swap_with_dir)
        try:
            res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
            assert swapped == ["locked_sub"]
            assert res["retained"] is True
            assert res["cleanup_refused_reason"] == "scratch_subdir_replaced_during_repair"
            # Replacement directory MUST keep its original 0o500 mode and intact contents!
            assert ((handle.tmp_dir / "locked_sub").stat().st_mode & 0o777) == 0o500
            assert (handle.tmp_dir / "locked_sub" / "keep.txt").read_text(encoding="utf-8") == "must-survive"
        finally:
            if (handle.tmp_dir / "locked_sub").exists():
                (handle.tmp_dir / "locked_sub").chmod(0o700)
            if (handle.tmp_dir / "orig_moved").exists():
                (handle.tmp_dir / "orig_moved").chmod(0o700)

    @pytest.mark.skipif(_IS_ROOT, reason="root bypasses 0o000 DAC permissions")
    def test_permission_repair_refuses_when_inode_handle_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "no-opath-refuse")
        sub = handle.tmp_dir / "locked_sub"
        sub.mkdir(mode=0o700)
        sub.chmod(0o000)

        monkeypatch.setattr(run_scratch, "_supports_inode_chmod_recovery", lambda: False)
        try:
            res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
            assert res["retained"] is True
            assert res["cleanup_refused_reason"] == "permission_repair_unavailable"
            assert (sub.stat().st_mode & 0o777) == 0o000
        finally:
            sub.chmod(0o700)

    @pytest.mark.skipif(_IS_ROOT or not _HAS_INODE_CHMOD, reason="requires non-root and Linux O_PATH + /proc/self/fd")
    def test_recovers_0000_leaf_via_inode_handle(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle2 = run_scratch.allocate_ephemeral_run_tmp(repo, "leaf-0000-recover")
        (handle2.tmp_dir / "f.bin").write_bytes(b"12345")
        handle2.tmp_dir.chmod(0o000)
        try:
            res2 = run_scratch.cleanup_run_tmp(handle2, succeeded=True)
            assert res2 == {"retained": False, "reclaimed_bytes": 5}
            assert not handle2.tmp_dir.exists()
        finally:
            if handle2.tmp_dir.exists():
                handle2.tmp_dir.chmod(0o700)

    def test_drain_many_subdirectories_does_not_leak_file_descriptors(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "fd-leak-check")
        for idx in range(30):
            d = handle.tmp_dir / f"dir_{idx}" / "nested"
            d.mkdir(parents=True)
            (d / "file.txt").write_bytes(b"x")

        if os.path.isdir("/proc/self/fd"):
            before_fds = len(os.listdir("/proc/self/fd"))
        else:
            before_fds = None
        res = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert res == {"retained": False, "reclaimed_bytes": 30}
        if before_fds is not None:
            after_fds = len(os.listdir("/proc/self/fd"))
            assert after_fds == before_fds

    def test_standalone_verification_under_umask_0002_and_refuses_hostile_0775(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo-umask"
        _init_git_repo(repo)
        run_dir = repo / ".phase-loop" / "runs" / "standalone-verify"
        seen_file = tmp_path / "standalone_env.json"
        script = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(seen_file)!r}).write_text("
            "json.dumps({'TMPDIR': os.environ.get('TMPDIR')}))"
        )
        old_umask = os.umask(0o002)
        try:
            verification_evidence.run_verification(
                repo,
                run_dir,
                [[sys.executable, "-c", script]],
                None,
                None,
                30.0,
            )
        finally:
            os.umask(old_umask)
        seen = json.loads(seen_file.read_text(encoding="utf-8"))
        assert seen["TMPDIR"] == str(run_dir / "tmp")
        assert ((repo / ".phase-loop").stat().st_mode & 0o022) == 0
        assert not (run_dir / "tmp").exists()

        # Pre-existing group-writable 0o775 .phase-loop MUST raise rather than silently falling back.
        repo2 = tmp_path / "repo-hostile"
        _init_git_repo(repo2)
        pl2 = repo2 / ".phase-loop"
        pl2.mkdir()
        pl2.chmod(0o775)
        try:
            with pytest.raises(run_scratch.RunScratchAllocationError):
                verification_evidence.run_verification(
                    repo2,
                    pl2 / "runs" / "should-refuse",
                    [[sys.executable, "-c", "pass"]],
                    None,
                    None,
                    30.0,
                )
        finally:
            pl2.chmod(0o755)

        # In-repo symlink under .phase-loop/runs pointing elsewhere inside repo MUST raise rather than skip scratch.
        repo3 = tmp_path / "repo-symlink-escape"
        _init_git_repo(repo3)
        escaped = repo3 / "escaped-run-dir"
        escaped.mkdir(mode=0o755)
        pl3_runs = repo3 / ".phase-loop" / "runs"
        pl3_runs.mkdir(parents=True, mode=0o755)
        (repo3 / ".phase-loop").chmod(0o755)
        pl3_runs.chmod(0o755)
        sym_run = pl3_runs / "sym-run"
        sym_run.symlink_to(escaped)
        with pytest.raises(run_scratch.RunScratchAllocationError):
            verification_evidence.run_verification(
                repo3,
                sym_run,
                [[sys.executable, "-c", "pass"]],
                None,
                None,
                30.0,
            )

        # Also when BOTH repo and run_dir are passed as relative paths!
        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            with pytest.raises(run_scratch.RunScratchAllocationError):
                verification_evidence.run_verification(
                    Path("repo-symlink-escape"),
                    Path(".phase-loop/runs/sym-run"),
                    [[sys.executable, "-c", "pass"]],
                    None,
                    None,
                    30.0,
                )
        finally:
            os.chdir(old_cwd)


class TestEnvPropagationAndContracts:
    def test_terminal_summary_fields_frozen_and_additive_cleanup_fields(self) -> None:
        # Frozen model field tuple must NOT be mutated.
        assert "run_tmp_reclaimed_bytes" not in models.TERMINAL_SUMMARY_FIELDS
        assert "run_tmp_retained" not in models.TERMINAL_SUMMARY_FIELDS

        summary_clean = observability.build_terminal_summary(
            terminal_status="complete",
            terminal_blocker=None,
            verification_status="passed",
            next_action="done",
            run_tmp_cleanup={"retained": False, "reclaimed_bytes": 2048},
        )
        assert summary_clean["run_tmp_reclaimed_bytes"] == 2048
        assert "run_tmp_retained" not in summary_clean

        summary_ret = observability.build_terminal_summary(
            terminal_status="blocked",
            terminal_blocker={"blocker_summary": "fail"},
            verification_status="blocked",
            next_action="fix",
            run_tmp_cleanup={"retained": True, "retained_path": "/x/tmp", "cleanup_refused_reason": "test"},
        )
        assert summary_ret["run_tmp_retained"] is True
        assert summary_ret["run_tmp_retained_path"] == "/x/tmp"
        assert summary_ret["run_tmp_cleanup_refused_reason"] == "test"

    def test_run_verification_signature_unchanged_and_exports_tmpdir(self, tmp_path: Path) -> None:
        params = list(inspect.signature(verification_evidence.run_verification).parameters)
        assert "run_tmp_dir" not in params

        repo = tmp_path / "repo"
        _init_git_repo(repo)
        run_dir = repo / ".phase-loop" / "runs" / "verify-run"
        run_dir.mkdir(parents=True)
        handle = run_scratch.allocate_observed_run_tmp(repo, run_dir)

        out_env_file = tmp_path / "seen_env.json"
        explicit_env_file = tmp_path / "explicit_env.json"
        script = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(out_env_file)!r}).write_text("
            "json.dumps({k: os.environ.get(k) for k in ('TMPDIR','TEMP','TMP')}))"
        )
        explicit_script = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(explicit_env_file)!r}).write_text("
            "json.dumps({'TMPDIR': os.environ.get('TMPDIR')}))"
        )
        explicit_dir = tmp_path / "explicit-tmp"
        explicit_dir.mkdir()
        with run_scratch.run_tmp_context(handle.tmp_dir):
            verification_evidence.run_verification(
                repo,
                run_dir,
                [
                    [sys.executable, "-c", script],
                    ["env", f"TMPDIR={explicit_dir}", sys.executable, "-c", explicit_script],
                ],
                None,
                None,
                30.0,
            )

        seen = json.loads(out_env_file.read_text(encoding="utf-8"))
        assert seen["TMPDIR"] == str(handle.tmp_dir)
        assert seen["TEMP"] == str(handle.tmp_dir)
        assert seen["TMP"] == str(handle.tmp_dir)

        seen_explicit = json.loads(explicit_env_file.read_text(encoding="utf-8"))
        assert seen_explicit["TMPDIR"] == str(explicit_dir)

        # Active handle belongs to caller; run_verification must NOT have deleted it.
        assert handle.tmp_dir.is_dir()
        assert run_scratch.cleanup_run_tmp(handle, succeeded=True)["retained"] is False

    def test_panel_invoker_child_scratch_kwargs_preserves_decided_env(self, tmp_path: Path) -> None:
        run_tmp = tmp_path / "run-tmp"
        run_tmp.mkdir()
        with run_scratch.run_tmp_context(run_tmp):
            kwargs: dict[str, object] = {"env": None}
            panel_invoker._child_scratch_kwargs(
                kwargs, sandbox_policy.CHILD_SCRATCH_RELOCATE
            )
        env = kwargs["env"]
        assert isinstance(env, sandbox_policy.DecidedEnv)
        assert env["TMPDIR"] == str(run_tmp)
        assert env["TEMP"] == str(run_tmp)
        assert env["TMP"] == str(run_tmp)
        assert env["CLAUDE_CODE_TMPDIR"] == str(run_tmp)

    def test_legible_final_test_environment_inherits_active_run_tmp(self, tmp_path: Path) -> None:
        run_tmp = tmp_path / "legible-tmp"
        run_tmp.mkdir()
        with run_scratch.run_tmp_context(run_tmp):
            env = runner._legible_final_test_environment()
        assert env["TMPDIR"] == str(run_tmp)
        assert env["TEMP"] == str(run_tmp)
        assert env["TMP"] == str(run_tmp)

    def test_worker_pool_binds_job_run_tmp_dir_in_worker_thread(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        roadmap = repo / "ROADMAP.md"
        roadmap.write_text("# Roadmap\n", encoding="utf-8")
        job_tmp = tmp_path / "worker-tmp"
        job_tmp.mkdir()
        observed: list[Path | None] = []

        def _fake_launch(spec, **kwargs):
            observed.append(run_scratch.active_run_tmp_dir())
            return LaunchResult(command=["echo"], returncode=0, output="ok")

        monkeypatch.setattr(worker_pool, "launch_with_spec", _fake_launch)
        spec = LaunchSpec(
            executor="command",
            command=["echo", "ok"],
            prompt_bundle=PromptBundle(workflow_command="execute", body="hi", injection_mode="inline"),
            injection_metadata=InjectionMetadata(harness_target="command", injection_mode="inline"),
            delivery_mode="inline",
            dispatch_decision=None,
            available=True,
            wrapped_cwd=str(repo),
        )
        job = worker_pool.PhaseWorkerJob(phase="P1", spec=spec, run_tmp_dir=job_tmp)
        results = worker_pool.run_phase_worker_pool(repo, roadmap, [job])
        assert len(results) == 1
        assert observed == [job_tmp]

    def test_cli_keep_run_tmp_flag_and_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        parser = cli.build_parser()
        args_top = parser.parse_args(["--keep-run-tmp", "run"])
        assert args_top.keep_run_tmp is True
        args_sub = parser.parse_args(["run", "--keep-run-tmp"])
        assert args_sub.keep_run_tmp is True
        args_res = parser.parse_args(["resume", "--keep-run-tmp"])
        assert args_res.keep_run_tmp is True
        args_default = parser.parse_args(["run"])
        assert args_default.keep_run_tmp is False

        monkeypatch.setenv(run_scratch.KEEP_RUN_TMP_ENV, "1")
        assert run_scratch.keep_run_tmp_from_env() is True
        monkeypatch.delenv(run_scratch.KEEP_RUN_TMP_ENV, raising=False)
        assert run_scratch.keep_run_tmp_from_env() is False


class TestReconcilePendingRunScratch:
    def test_phase_exact_lookup_survives_failed_retry_and_clears_on_matching_token(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        roadmap = repo / "ROADMAP.md"
        roadmap.write_text("# Roadmap\n\n## Phase P1: Alpha\n\n## Phase P2: Beta\n", encoding="utf-8")

        run_dir = repo / ".phase-loop" / "runs" / "run-p1"
        run_dir.mkdir(parents=True)
        handle = run_scratch.allocate_observed_run_tmp(repo, run_dir, keep_run_tmp=False)
        meta = handle.to_metadata()

        # Phase P1 emits awaiting_phase_closeout with run_scratch.
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase="P1",
                action="run",
                status="awaiting_phase_closeout",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"run_scratch": meta},
            ),
        )
        # Strict phase isolation: P2 must NOT inherit P1's scratch!
        assert reconcile.pending_run_scratch_for_phase(repo, "P2") is None
        assert reconcile.pending_run_scratch_for_phase(repo, "P1") == meta

        # Failed closeout retry emits ordinary blocked event: pending scratch MUST survive!
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase="P1",
                action="run",
                status="blocked",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"closeout_error": "transient"},
            ),
        )
        assert reconcile.pending_run_scratch_for_phase(repo, "P1") == meta

        # Mismatched token does NOT clear pending scratch.
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase="P1",
                action="run_scratch_resolved",
                status="complete",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"scratch_token": "0" * 32},
            ),
        )
        assert reconcile.pending_run_scratch_for_phase(repo, "P1") == meta

        # Matching token clears pending scratch, AND reconcile() ignores the diagnostic event.
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase="P1",
                action="run_scratch_resolved",
                status="complete",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"scratch_token": handle.scratch_token},
            ),
        )
        assert reconcile.pending_run_scratch_for_phase(repo, "P1") is None
        assert "run_scratch_resolved" in reconcile.DIAGNOSTIC_EVENT_ACTIONS

        # Clean up directory created in test.
        assert run_scratch.cleanup_run_tmp(handle, succeeded=True)["retained"] is False


class TestLauncherSubprocessTmpdir:
    def test_launch_with_spec_exports_all_run_tmp_env_vars(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        handle = run_scratch.allocate_ephemeral_run_tmp(repo, "launcher-env")
        capture_file = tmp_path / "child_env.json"
        code = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(capture_file)!r}).write_text("
            "json.dumps({k: os.environ.get(k) for k in ('TMPDIR','TEMP','TMP','CLAUDE_CODE_TMPDIR')})); "
            "p = pathlib.Path(os.environ['TMPDIR']) / 'child-scratch.bin'; "
            "p.write_bytes(b'hello-scratch')"
        )
        spec = LaunchSpec(
            executor="command",
            command=[sys.executable, "-c", code],
            prompt_bundle=PromptBundle(workflow_command="execute", body="run", injection_mode="inline"),
            injection_metadata=InjectionMetadata(harness_target="command", injection_mode="inline"),
            delivery_mode="inline",
            dispatch_decision=None,
            available=True,
            wrapped_cwd=str(repo),
        )
        with run_scratch.run_tmp_context(handle.tmp_dir):
            res = launcher.launch_with_spec(spec, dry_run=False)
        assert res.returncode == 0
        captured = json.loads(capture_file.read_text(encoding="utf-8"))
        for key in ("TMPDIR", "TEMP", "TMP", "CLAUDE_CODE_TMPDIR"):
            assert captured[key] == str(handle.tmp_dir)
        assert (handle.tmp_dir / "child-scratch.bin").read_bytes() == b"hello-scratch"

        cleanup = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert cleanup == {"retained": False, "reclaimed_bytes": len(b"hello-scratch")}
        assert not handle.tmp_dir.exists()


class TestRunnerEndToEndScratchLifecycle:
    def _make_roadmap_repo(self, tmp_path: Path) -> tuple[Path, Path]:
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        specs = repo / "specs"
        specs.mkdir()
        roadmap = specs / "phase-plans-v1.md"
        roadmap.write_text(
            "# Roadmap\n\n"
            "### Phase 1 - Scratch Lifecycle (P1)\n\n"
            "- Status: planned\n",
            encoding="utf-8",
        )
        plans = repo / "plans"
        plans.mkdir()
        write_phase_plan(repo, "P1", roadmap, owned_files=("src/p1.txt",))
        subprocess.run(
            ["git", "-C", str(repo), "add", "specs/phase-plans-v1.md", "plans/phase-plan-v1-P1.md"],
            check=True,
        )
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add roadmap and plan"], check=True)
        return repo, roadmap

    def test_serial_run_loop_success_cleans_and_failure_retains_and_keep_flag_retains(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo, roadmap = self._make_roadmap_repo(tmp_path)
        seen_tmp_dirs: list[Path] = []

        def _make_fake_launch_complete(target_repo: Path):
            def _fake_launch_complete(spec, **kwargs):
                active = run_scratch.active_run_tmp_dir()
                assert active is not None and active.is_dir()
                seen_tmp_dirs.append(active)
                (active / "artifact.tmp").write_bytes(b"1234567890")
                src = target_repo / "src"
                src.mkdir(exist_ok=True)
                (src / "p1.txt").write_text("done\n", encoding="utf-8")
                return LaunchResult(
                    command=list(spec.command),
                    returncode=0,
                    output=(
                        "AUTOMATION_STATUS: complete\n"
                        "AUTOMATION_VERIFICATION_STATUS: passed\n"
                    ),
                )
            return _fake_launch_complete

        monkeypatch.setattr(runner, "launch_with_spec", _make_fake_launch_complete(repo))
        monkeypatch.setattr(runner, "run_auth_preflight", lambda spec: mock.Mock(ok=True, metadata={}))
        monkeypatch.setattr(
            runner,
            "_run_execute_verification",
            lambda **kw: {"ok": True, "status": "passed", "commands": []},
        )

        # 1. Default clean completion -> tmp removed & reclaimed bytes persisted (even under umask 0002).
        old_umask = os.umask(0o002)
        try:
            snap1, _res = runner.run_loop(
                repo=repo,
                roadmap=roadmap,
                phase="P1",
                executor="command",
                command_adapter_name="test-cmd",
                command_template="echo {context_file}",
                closeout_mode="commit",
                observe=True,
            )
        finally:
            os.umask(old_umask)
        assert snap1.phases["P1"] == "complete"
        assert len(seen_tmp_dirs) == 1
        tmp_dir_1 = seen_tmp_dirs[0]
        assert not tmp_dir_1.exists()
        term_path = tmp_dir_1.parent / "terminal-summary.json"
        term = json.loads(term_path.read_text(encoding="utf-8"))
        assert term["run_tmp_reclaimed_bytes"] == 10

        # 2. --keep-run-tmp retains on clean completion.
        repo2, roadmap2 = self._make_roadmap_repo(tmp_path / "case2")
        seen_tmp_dirs.clear()
        monkeypatch.setattr(runner, "launch_with_spec", _make_fake_launch_complete(repo2))
        snap2, _res2 = runner.run_loop(
            repo=repo2,
            roadmap=roadmap2,
            phase="P1",
            executor="command",
            command_adapter_name="test-cmd",
            command_template="echo {context_file}",
            closeout_mode="commit",
            observe=True,
            keep_run_tmp=True,
        )
        assert snap2.phases["P1"] == "complete"
        assert len(seen_tmp_dirs) == 1
        assert seen_tmp_dirs[0].is_dir()
        term2 = json.loads((seen_tmp_dirs[0].parent / "terminal-summary.json").read_text(encoding="utf-8"))
        assert term2["run_tmp_retained"] is True
        assert term2["run_tmp_retained_path"] == str(seen_tmp_dirs[0])

        # 3. --no-observe allocates .phase-loop/tmp/<run_id> without .phase-loop/runs/ and cleans on success.
        repo3, roadmap3 = self._make_roadmap_repo(tmp_path / "case3")
        seen_tmp_dirs.clear()
        monkeypatch.setattr(runner, "launch_with_spec", _make_fake_launch_complete(repo3))
        snap3, _res3 = runner.run_loop(
            repo=repo3,
            roadmap=roadmap3,
            phase="P1",
            executor="command",
            command_adapter_name="test-cmd",
            command_template="echo {context_file}",
            closeout_mode="commit",
            observe=False,
        )
        assert snap3.phases["P1"] == "complete"
        assert len(seen_tmp_dirs) == 1
        assert seen_tmp_dirs[0].parent == repo3 / ".phase-loop" / "tmp"
        assert not seen_tmp_dirs[0].exists()
        assert not (repo3 / ".phase-loop" / "runs").exists()

        # 4. Launch failure retains run tmp for diagnostics.
        repo4, roadmap4 = self._make_roadmap_repo(tmp_path / "case4")
        seen_tmp_dirs.clear()

        def _fake_launch_fail(spec, **kwargs):
            active = run_scratch.active_run_tmp_dir()
            assert active is not None and active.is_dir()
            seen_tmp_dirs.append(active)
            (active / "crash.log").write_text("boom", encoding="utf-8")
            return LaunchResult(command=list(spec.command), returncode=1, output="boom")

        monkeypatch.setattr(runner, "launch_with_spec", _fake_launch_fail)
        _snap4, _res4 = runner.run_loop(
            repo=repo4,
            roadmap=roadmap4,
            phase="P1",
            executor="command",
            command_adapter_name="test-cmd",
            command_template="echo {context_file}",
            closeout_mode="manual",
            observe=True,
        )
        assert len(seen_tmp_dirs) == 1
        assert (seen_tmp_dirs[0] / "crash.log").read_text(encoding="utf-8") == "boom"
        term4 = json.loads((seen_tmp_dirs[0].parent / "terminal-summary.json").read_text(encoding="utf-8"))
        assert term4["run_tmp_retained"] is True

    def test_deferred_closeout_resolves_persisted_scratch_and_honors_keep_run_tmp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo, roadmap = self._make_roadmap_repo(tmp_path)
        seen_tmp_dirs: list[Path] = []

        def _fake_launch_dirty(spec, **kwargs):
            active = run_scratch.active_run_tmp_dir()
            assert active is not None and active.is_dir()
            seen_tmp_dirs.append(active)
            (active / "deferred.bin").write_bytes(b"D" * 77)
            src = repo / "src"
            src.mkdir(exist_ok=True)
            (src / "p1.txt").write_text("implemented\n", encoding="utf-8")
            return LaunchResult(
                command=list(spec.command),
                returncode=0,
                output=(
                    "AUTOMATION_STATUS: complete\n"
                    "AUTOMATION_VERIFICATION_STATUS: passed\n"
                ),
            )

        monkeypatch.setattr(runner, "launch_with_spec", _fake_launch_dirty)
        monkeypatch.setattr(runner, "run_auth_preflight", lambda spec: mock.Mock(ok=True, metadata={}))
        monkeypatch.setattr(
            runner,
            "_run_execute_verification",
            lambda **kw: {"ok": True, "status": "passed", "commands": []},
        )

        # Manual closeout leaves phase in awaiting_phase_closeout and retains tmp_dir.
        snap_manual, _ = runner.run_loop(
            repo=repo,
            roadmap=roadmap,
            phase="P1",
            executor="command",
            command_adapter_name="test-cmd",
            command_template="echo {context_file}",
            closeout_mode="manual",
            observe=True,
        )
        assert snap_manual.phases["P1"] == "awaiting_phase_closeout"
        assert len(seen_tmp_dirs) == 1
        deferred_tmp = seen_tmp_dirs[0]
        assert deferred_tmp.is_dir()
        assert reconcile.pending_run_scratch_for_phase(repo, "P1") is not None

        # Now resume with phase=None and closeout_mode="commit" -> resolves via alias and cleans up!
        snap_closed, _ = runner.run_loop(
            repo=repo,
            roadmap=roadmap,
            phase=None,
            executor="command",
            command_adapter_name="test-cmd",
            command_template="echo {context_file}",
            closeout_mode="commit",
            observe=True,
        )
        assert snap_closed.phases["P1"] == "complete"
        assert not deferred_tmp.exists()
        assert reconcile.pending_run_scratch_for_phase(repo, "P1") is None
        events = read_events(repo)
        resolved_events = [e for e in events if e.get("action") == "run_scratch_resolved"]
        assert len(resolved_events) == 1
        assert resolved_events[0]["metadata"]["run_tmp_cleanup"]["reclaimed_bytes"] == 77

    def test_pending_run_scratch_scoped_to_roadmap_when_aliases_collide(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        roadmap_a = repo / "ROADMAP-A.md"
        roadmap_b = repo / "ROADMAP-B.md"
        roadmap_a.write_text("# Roadmap A\n\n## Phase P1: Alpha\n", encoding="utf-8")
        roadmap_b.write_text("# Roadmap B\n\n## Phase P1: Beta\n", encoding="utf-8")

        run_a = repo / ".phase-loop" / "runs" / "run-a-p1"
        run_b = repo / ".phase-loop" / "runs" / "run-b-p1"
        run_a.mkdir(parents=True)
        run_b.mkdir(parents=True)
        handle_a = run_scratch.allocate_observed_run_tmp(repo, run_a, keep_run_tmp=False)
        handle_b = run_scratch.allocate_observed_run_tmp(repo, run_b, keep_run_tmp=False)
        meta_a = handle_a.to_metadata()
        meta_b = handle_b.to_metadata()

        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap_a),
                phase="P1",
                action="run",
                status="awaiting_phase_closeout",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"run_scratch": meta_a},
            ),
        )
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap_b),
                phase="P1",
                action="run",
                status="awaiting_phase_closeout",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"run_scratch": meta_b},
            ),
        )

        # Each roadmap resolves strictly its own pending scratch despite identical phase alias.
        assert reconcile.pending_run_scratch_for_phase(repo, "P1", roadmap=roadmap_a) == meta_a
        assert reconcile.pending_run_scratch_for_phase(repo, "P1", roadmap=roadmap_b) == meta_b
        # Relocated-root event still matches via roadmap_paths_match.
        relocated_repo = tmp_path / "relocated-repo"
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(relocated_repo),
                roadmap=str(relocated_repo / "ROADMAP-A.md"),
                phase="P1",
                action="run",
                status="awaiting_phase_closeout",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"run_scratch": meta_a},
            ),
        )
        assert reconcile.pending_run_scratch_for_phase(repo, "P1", roadmap=roadmap_a) == meta_a
        assert reconcile.pending_run_scratch_for_phase(repo, "P1", roadmap=roadmap_b) == meta_b

        # Resolving roadmap B's scratch must NOT clear roadmap A's pending scratch.
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap_b),
                phase="P1",
                action="run_scratch_resolved",
                status="complete",
                model="test",
                reasoning_effort="low",
                source="test",
                metadata={"scratch_token": handle_b.scratch_token},
            ),
        )
        assert reconcile.pending_run_scratch_for_phase(repo, "P1", roadmap=roadmap_b) is None
        assert reconcile.pending_run_scratch_for_phase(repo, "P1", roadmap=roadmap_a) == meta_a

    def test_concurrent_lane_waves_honors_keep_run_tmp_without_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace
        from phase_loop_runtime import lane_wave_executor as lanes
        from phase_loop_runtime.models import PhasePlanIR, PhasePlanLane

        monkeypatch.delenv(run_scratch.KEEP_RUN_TMP_ENV, raising=False)
        monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))

        for keep_flag in (True, False):
            repo = tmp_path / f"repo-keep-{keep_flag}"
            _init_git_repo(repo)
            plan = repo / "plan.md"
            plan.write_text("# Plan\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "plan.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add plan"], check=True)

            entries = (
                PhasePlanLane("SL-1", "lane1", "lane1", owned_files=("a.txt",), parallel_safe=True),
                PhasePlanLane("SL-2", "lane2", "lane2", owned_files=("b.txt",), parallel_safe=True),
            )
            ir = PhasePlanIR(str(plan), {"phase": "P1"}, lanes=entries)
            monkeypatch.setattr(lanes, "parse_phase_plan_ir", lambda _p, _ir=ir: _ir)

            def _artifacts(r, phase_key, action, idx, spec):
                root = r / ".phase-loop" / "runs" / phase_key
                root.mkdir(parents=True, exist_ok=True)
                return {"root": root, "log": root / "out", "heartbeat": root / "heartbeat"}

            monkeypatch.setattr(lanes, "run_artifacts", _artifacts)
            seen_lane_tmps: list[Path] = []

            def _fake_launch(spec, **kwargs):
                active = run_scratch.active_run_tmp_dir()
                assert active is not None and active.is_dir()
                seen_lane_tmps.append(active)
                (active / "lane.bin").write_bytes(b"L" * 16)
                out_file = "a.txt" if spec.lane == "SL-1" else "b.txt"
                (spec.repo / out_file).write_text("ok\n", encoding="utf-8")
                return LaunchResult(command=["echo"], returncode=0, executor="command")

            monkeypatch.setattr("phase_loop_runtime.worker_pool.launch_with_spec", _fake_launch)

            result = lanes.execute_lane_waves(
                repo=repo,
                roadmap=plan,
                plan=plan,
                phase="P1",
                executor="command",
                max_workers=2,
                prepare=lambda h, a: SimpleNamespace(available=True, repo=h.worktree_path, lane=a.lane_id),
                trusted_closeout=lambda r, s: {"closeout_trusted": not r.failed},
                event=lambda *_args: None,
                pool=worker_pool.run_phase_worker_pool,
                keep_run_tmp=keep_flag,
            )
            assert result.status == "complete", result
            assert len(seen_lane_tmps) == 2
            for tmp_dir in seen_lane_tmps:
                if keep_flag:
                    assert tmp_dir.is_dir(), f"expected {tmp_dir} retained under keep_run_tmp=True"
                else:
                    assert not tmp_dir.exists(), f"expected {tmp_dir} removed under keep_run_tmp=False"
            for lane_id in ("SL-1", "SL-2"):
                cleanup = result.metadata["lanes"][lane_id]["run_tmp_cleanup"]
                if keep_flag:
                    assert cleanup.get("retained") is True
                    assert cleanup.get("retained_path")
                else:
                    assert not cleanup.get("retained")
                    assert cleanup.get("reclaimed_bytes") == 16

    def test_delegated_child_honors_keep_run_tmp_without_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from phase_loop_runtime.models import DelegationRequest

        monkeypatch.delenv(run_scratch.KEEP_RUN_TMP_ENV, raising=False)
        monkeypatch.setattr(runner, "run_auth_preflight", lambda spec: mock.Mock(ok=True, metadata={}))
        monkeypatch.setattr(runner._launcher_module, "refuse_unwired_executor_spec", lambda *a, **k: None)

        for keep_flag in (True, False):
            repo = tmp_path / f"deleg-repo-{keep_flag}"
            _init_git_repo(repo)
            roadmap = repo / "ROADMAP.md"
            roadmap.write_text("# Roadmap\n\n## Phase P1: Alpha\n", encoding="utf-8")
            (repo / "plans").mkdir(parents=True, exist_ok=True)
            plan = write_phase_plan(repo, "P1", roadmap=roadmap)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add roadmap"], check=True)

            seen_child_tmps: list[Path] = []

            def _fake_launch(spec, **kwargs):
                active = run_scratch.active_run_tmp_dir()
                assert active is not None and active.is_dir()
                seen_child_tmps.append(active)
                (active / "child.bin").write_bytes(b"C" * 24)
                return LaunchResult(
                    command=list(spec.command),
                    returncode=0,
                    output=(
                        "status: complete\n"
                        "verification_status: passed\n"
                        "human_required: false\n"
                        "required_human_inputs: []\n"
                        "blocker_class: none\n"
                        "blocker_summary: none\n"
                        "next_skill: none\n"
                        "next_command: none\n"
                    ),
                )

            monkeypatch.setattr(runner, "launch_with_spec", _fake_launch)
            monkeypatch.setattr(
                runner,
                "build_launch_spec",
                lambda req: LaunchSpec(
                    executor=req.executor,
                    command=["echo", "ok"],
                    prompt_bundle=req.prompt_bundle,
                    injection_metadata=InjectionMetadata(harness_target=req.executor, injection_mode="inline"),
                    delivery_mode="inline",
                    dispatch_decision=req.dispatch_decision,
                    available=True,
                    wrapped_cwd=str(repo),
                ),
            )
            monkeypatch.setattr(
                runner,
                "validate_delegation_request",
                lambda *a, **k: mock.Mock(
                    allowed=True,
                    status="allowed",
                    selected_executor="codex",
                    reason="allowed",
                    to_json=lambda: {"allowed": True, "status": "allowed", "selected_executor": "codex"},
                ),
            )
            req = DelegationRequest(
                request_id=f"req-{keep_flag}",
                product_action="review",
                target_executor="codex",
                reason="verify retention",
                owned_files=("README.md",),
                expected_output="review",
            )
            outcome = runner.launch_delegated_child(
                repo=repo,
                roadmap=roadmap,
                parent_phase="P1",
                parent_action="execute",
                plan=plan,
                request=req,
                dry_run=False,
                keep_run_tmp=keep_flag,
            )
            assert len(seen_child_tmps) == 1
            child_tmp = seen_child_tmps[0]
            cleanup = outcome["launch_metadata"].get("run_tmp_cleanup", {})
            if keep_flag:
                assert child_tmp.is_dir(), f"expected {child_tmp} retained under keep_run_tmp=True"
                assert cleanup.get("retained") is True
            else:
                assert not child_tmp.exists(), f"expected {child_tmp} deleted under keep_run_tmp=False"
                assert not cleanup.get("retained")
                assert cleanup.get("reclaimed_bytes") == 24

    def test_cleanup_converts_symlinked_ancestor_error_into_refusal(self, tmp_path: Path) -> None:
        from phase_loop_runtime import runtime_paths

        if not run_scratch._supports_fd_anchored_ops():
            pytest.skip("requires POSIX FD-anchored ops")
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        run_dir = repo / ".phase-loop" / "runs" / "obs-run"
        runtime_paths.mkdir_non_group_writable(run_dir)
        handle = run_scratch.allocate_observed_run_tmp(repo, run_dir, keep_run_tmp=False)
        (handle.tmp_dir / "keep.txt").write_text("payload", encoding="utf-8")

        # Simulate a child renaming the observed run_dir and replacing it with a symlink.
        renamed = repo / ".phase-loop" / "runs" / "obs-run-moved"
        run_dir.rename(renamed)
        run_dir.symlink_to(renamed)

        result = run_scratch.cleanup_run_tmp(handle, succeeded=True)
        assert result.get("retained") is True
        reason = str(result.get("cleanup_refused_reason") or "")
        assert reason.startswith("ancestor_open_failed:"), result
        # Target directory was NOT touched or drained.
        assert (renamed / "tmp" / "keep.txt").read_text(encoding="utf-8") == "payload"

    def test_attestation_style_run_dir_under_umask_0002_allows_verification_scratch(
        self, tmp_path: Path
    ) -> None:
        from phase_loop_runtime import runtime_paths

        if os.name != "posix":
            pytest.skip("POSIX umask test")
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        old_umask = os.umask(0o002)
        try:
            run_dir = repo / ".phase-loop" / "runs" / "20261130T000000Z-legible-attest-1234abcd"
            runtime_paths.mkdir_non_group_writable(run_dir.parent)
            run_dir.mkdir(mode=0o755, parents=False, exist_ok=False)
            assert (run_dir.stat().st_mode & 0o022) == 0
            assert ((repo / ".phase-loop").stat().st_mode & 0o022) == 0
            seen_file = tmp_path / "attest_env.json"
            script = (
                "import json, os, pathlib; "
                f"pathlib.Path({str(seen_file)!r}).write_text("
                "json.dumps({'TMPDIR': os.environ.get('TMPDIR')}))"
            )
            verification_evidence.run_verification(
                repo,
                run_dir,
                [[sys.executable, "-c", script]],
                None,
                None,
                30.0,
            )
            seen = json.loads(seen_file.read_text(encoding="utf-8"))
            assert seen["TMPDIR"] == str(run_dir / "tmp")
            assert not (run_dir / "tmp").exists()
        finally:
            os.umask(old_umask)

    def test_standalone_verification_retries_after_retained_scratch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(run_scratch.KEEP_RUN_TMP_ENV, raising=False)
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        run_dir = repo / ".phase-loop" / "runs" / "retry-verify"

        # 1. First invocation fails and retains <run_dir>/tmp with its diagnostic marker.
        fail_script = (
            "import os, pathlib, sys; "
            "pathlib.Path(os.environ['TMPDIR'], 'failed_diag.txt').write_text('kept'); "
            "sys.exit(1)"
        )
        res1 = verification_evidence.run_verification(
            repo,
            run_dir,
            [[sys.executable, "-c", fail_script]],
            None,
            None,
            30.0,
        )
        assert res1.commands[0].exit_code == 1
        assert (run_dir / "tmp" / "failed_diag.txt").read_text(encoding="utf-8") == "kept"

        # 2. Retry against the same run_dir succeeds using a fresh sibling tmp-<hex> leaf,
        # leaving the retained <run_dir>/tmp intact and cleaning up the retry leaf.
        seen_file = tmp_path / "retry_env.json"
        ok_script = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(seen_file)!r}).write_text(json.dumps({{'TMPDIR': os.environ['TMPDIR']}}))"
        )
        res2 = verification_evidence.run_verification(
            repo,
            run_dir,
            [[sys.executable, "-c", ok_script]],
            None,
            None,
            30.0,
        )
        assert res2.commands[0].exit_code == 0
        retry_tmp = Path(json.loads(seen_file.read_text(encoding="utf-8"))["TMPDIR"])
        assert retry_tmp.parent == run_dir
        assert retry_tmp.name.startswith("tmp-")
        assert not retry_tmp.exists()
        assert (run_dir / "tmp" / "failed_diag.txt").read_text(encoding="utf-8") == "kept"

        # 3. Also succeeds when PHASE_LOOP_KEEP_RUN_TMP=1 retains each invocation's leaf.
        monkeypatch.setenv(run_scratch.KEEP_RUN_TMP_ENV, "1")
        res3 = verification_evidence.run_verification(
            repo,
            run_dir,
            [[sys.executable, "-c", ok_script]],
            None,
            None,
            30.0,
        )
        assert res3.commands[0].exit_code == 0
        kept_tmp = Path(json.loads(seen_file.read_text(encoding="utf-8"))["TMPDIR"])
        assert kept_tmp.is_dir()
        assert kept_tmp.name.startswith("tmp-")

    def test_delegated_child_retains_scratch_on_blocked_or_failed_verification_rc0(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from phase_loop_runtime.models import DelegationRequest

        monkeypatch.delenv(run_scratch.KEEP_RUN_TMP_ENV, raising=False)
        monkeypatch.setattr(runner, "run_auth_preflight", lambda spec: mock.Mock(ok=True, metadata={}))
        monkeypatch.setattr(runner._launcher_module, "refuse_unwired_executor_spec", lambda *a, **k: None)

        for label, output in (
            (
                "blocked",
                "status: blocked\n"
                "verification_status: blocked\n"
                "human_required: false\n"
                "required_human_inputs: []\n"
                "blocker_class: repeated_verification_failure\n"
                "blocker_summary: failed checks\n"
                "next_skill: none\n"
                "next_command: none\n",
            ),
            (
                "failed-verif",
                "status: complete\n"
                "verification_status: failed\n"
                "human_required: false\n"
                "required_human_inputs: []\n"
                "blocker_class: none\n"
                "blocker_summary: none\n"
                "next_skill: none\n"
                "next_command: none\n",
            ),
        ):
            repo = tmp_path / f"deleg-retain-{label}"
            _init_git_repo(repo)
            roadmap = repo / "ROADMAP.md"
            roadmap.write_text("# Roadmap\n\n## Phase P1: Alpha\n", encoding="utf-8")
            (repo / "plans").mkdir(parents=True, exist_ok=True)
            plan = write_phase_plan(repo, "P1", roadmap=roadmap)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add roadmap"], check=True)

            seen_tmps: list[Path] = []

            def _fake_launch(spec, _out=output, _seen=seen_tmps, **kwargs):
                active = run_scratch.active_run_tmp_dir()
                assert active is not None and active.is_dir()
                _seen.append(active)
                (active / "diag.txt").write_text("preserve-me", encoding="utf-8")
                return LaunchResult(command=list(spec.command), returncode=0, output=_out)

            monkeypatch.setattr(runner, "launch_with_spec", _fake_launch)
            monkeypatch.setattr(
                runner,
                "build_launch_spec",
                lambda req, _repo=repo: LaunchSpec(
                    executor=req.executor,
                    command=["echo", "ok"],
                    prompt_bundle=req.prompt_bundle,
                    injection_metadata=InjectionMetadata(harness_target=req.executor, injection_mode="inline"),
                    delivery_mode="inline",
                    dispatch_decision=req.dispatch_decision,
                    available=True,
                    wrapped_cwd=str(_repo),
                ),
            )
            monkeypatch.setattr(
                runner,
                "validate_delegation_request",
                lambda *a, **k: mock.Mock(
                    allowed=True,
                    status="allowed",
                    selected_executor="codex",
                    reason="allowed",
                    to_json=lambda: {"allowed": True, "status": "allowed", "selected_executor": "codex"},
                ),
            )
            req = DelegationRequest(
                request_id=f"req-{label}",
                product_action="review",
                target_executor="codex",
                reason="verify retention on blocked closeout",
                owned_files=("README.md",),
                expected_output="review",
            )
            outcome = runner.launch_delegated_child(
                repo=repo,
                roadmap=roadmap,
                parent_phase="P1",
                parent_action="execute",
                plan=plan,
                request=req,
                dry_run=False,
                keep_run_tmp=False,
            )
            assert len(seen_tmps) == 1
            child_tmp = seen_tmps[0]
            assert child_tmp.is_dir(), f"expected {label} delegated child scratch retained"
            assert (child_tmp / "diag.txt").read_text(encoding="utf-8") == "preserve-me"
            assert outcome["launch_metadata"]["run_tmp_cleanup"].get("retained") is True

    def test_refused_allocation_does_not_leak_intermediate_ancestor_fds(self, tmp_path: Path) -> None:
        from phase_loop_runtime import runtime_paths

        if not run_scratch._supports_fd_anchored_ops() or not os.path.isdir("/proc/self/fd"):
            pytest.skip("requires POSIX FD-anchored ops and /proc/self/fd")
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        runs_dir = repo / ".phase-loop" / "runs"
        runtime_paths.mkdir_non_group_writable(runs_dir)
        bad_run_dir = runs_dir / "group-writable-run"
        bad_run_dir.mkdir(mode=0o755)
        bad_run_dir.chmod(0o775)

        before_fds = len(os.listdir("/proc/self/fd"))
        for _ in range(10):
            with pytest.raises(run_scratch.RunScratchAllocationError):
                run_scratch.allocate_observed_run_tmp(repo, bad_run_dir)
        after_fds = len(os.listdir("/proc/self/fd"))
        assert after_fds == before_fds
