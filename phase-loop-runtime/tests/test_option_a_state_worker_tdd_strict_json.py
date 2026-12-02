"""Strict JSON regression tests for worker_pool, tdd_receipts, and state_ops."""

from __future__ import annotations

from pathlib import Path

import pytest

from phase_loop_runtime import state_ops, tdd_receipts, worker_pool


def test_worker_pool_read_worker_summary_strict_json(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    roadmap = repo / "specs" / "phase-plans-v1.md"
    roadmap.parent.mkdir(parents=True)
    roadmap.write_text("# roadmap\n", encoding="utf-8")
    summary_path = worker_pool.worker_summary_path(repo, roadmap, "A")
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    for bad_bytes in (
        b'{"phase": "A", "phase": "B"}',
        b'{"phase": "A", "score": NaN}',
        b'{"phase": "A", "score": 1e500}',
        b'{"a":' * 200 + b"1" + b"}" * 200,
        b"\xff\xfe",
    ):
        summary_path.write_bytes(bad_bytes)
        result = worker_pool.read_worker_summary(repo, roadmap, "A", stale_after_seconds=0)
        assert result["status"] == "torn"


def test_tdd_receipts_load_receipt_strict_json(tmp_path: Path) -> None:
    receipt = tmp_path / "receipt.json"
    for bad_bytes in (
        b'{"schema": "bad", "schema": "content_tdd_receipt.v1"}',
        b'{"schema": "content_tdd_receipt.v1", "n": NaN}',
        b'{"schema": "content_tdd_receipt.v1", "n": 1e500}',
        b'{"a":' * 200 + b"1" + b"}" * 200,
        b'["not-an-object"]',
        b"\xff\xfe",
    ):
        receipt.write_bytes(bad_bytes)
        with pytest.raises(tdd_receipts.ContentTddReceiptError) as excinfo:
            tdd_receipts._load_receipt(receipt)
        assert excinfo.value.code == "invalid_receipt"


def test_state_ops_strict_json_and_bool_pid_guard(tmp_path: Path) -> None:
    lock_file = tmp_path / "active-loop.json"
    for bad_bytes in (
        b'{"pid": 1, "pid": 99999999}',
        b'{"pid": NaN}',
        b'{"pid": 1e500}',
        b'{"a":' * 200 + b"1" + b"}" * 200,
        b"\xff\xfe",
        b'{"pid": false}',
        b'{"pid": true}',
    ):
        lock_file.write_bytes(bad_bytes)
        assert state_ops._active_loop_file_is_live(lock_file, unlink_stale=True) is True
        assert lock_file.exists()

    bad_launch = tmp_path / "launch.json"
    bad_hook = tmp_path / "hooks.json"
    for bad_bytes in (
        b'{"k": 1, "k": 2}',
        b'{"n": NaN}',
        b'{"a":' * 200 + b"1" + b"}" * 200,
        b"\xff\xfe",
    ):
        bad_launch.write_bytes(bad_bytes)
        events = [{"metadata": {"artifacts": {"metadata": str(bad_launch)}}}]
        assert state_ops._latest_launch_metadata(tmp_path, events, unlink_stale=False) is None

        bad_hook.write_bytes(bad_bytes)
        ledger = state_ops._latest_task_ledger({"task_ledger_artifacts": {"hook_manifest_path": str(bad_hook)}})
        assert ledger["hook_summary"] is None
