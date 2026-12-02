"""Fail-closed symlink, corrupt-byte, and strict-int tests for SharedReleaseWatcher."""

from __future__ import annotations

from pathlib import Path

import pytest

from phase_loop_runtime import seat_qualify_worker as sqw
from phase_loop_runtime import seat_release_watcher as srw


def test_shared_release_watcher_fails_closed_on_symlinks_corrupt_state_and_bool_interval(
    tmp_path: Path,
) -> None:
    # 1. Bool poll interval rejected strictly.
    with pytest.raises(sqw.WorkerBoundaryError) as bad_int:
        srw.SharedReleaseWatcher(state_path=tmp_path / "state.json", poll_interval_s=True)  # type: ignore[arg-type]
    assert bad_int.value.code == "poll_interval_invalid"

    # 2. Target symlink and dangling symlink both fail closed as watcher_state_corrupt.
    real_target = tmp_path / "real_target.json"
    real_target.write_text('{"schema": "seat_release_watcher_state.v1", "vendors": {}, "consumed_event_ids": []}', encoding="utf-8")
    live_link = tmp_path / "live_link.json"
    live_link.symlink_to(real_target)
    with pytest.raises(sqw.WorkerBoundaryError) as live_err:
        srw.SharedReleaseWatcher(state_path=live_link)
    assert live_err.value.code == "watcher_state_corrupt"

    dangling = tmp_path / "dangling_state.json"
    dangling.symlink_to(tmp_path / "missing_state.json")
    with pytest.raises(sqw.WorkerBoundaryError) as dangling_err:
        srw.SharedReleaseWatcher(state_path=dangling)
    assert dangling_err.value.code == "watcher_state_corrupt"

    # 3. Non-UTF8 / corrupt JSON bytes fail closed as watcher_state_corrupt.
    corrupt = tmp_path / "corrupt_state.json"
    corrupt.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(sqw.WorkerBoundaryError) as corrupt_err:
        srw.SharedReleaseWatcher(state_path=corrupt)
    assert corrupt_err.value.code == "watcher_state_corrupt"
