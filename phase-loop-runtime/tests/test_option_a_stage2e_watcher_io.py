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
    corrupt.chmod(0o600)
    with pytest.raises(sqw.WorkerBoundaryError) as corrupt_err:
        srw.SharedReleaseWatcher(state_path=corrupt)
    assert corrupt_err.value.code == "watcher_state_corrupt"


def test_watcher_load_state_rejects_duplicate_keys_overflowing_float_bad_shape_and_writable_mode(
    tmp_path: Path,
) -> None:
    for name, content in (
        ("dup.json", '{"schema":"seat_release_watcher_state.v1","vendors":{},"vendors":{},"consumed_event_ids":[]}'),
        ("inf.json", '{"schema":"seat_release_watcher_state.v1","vendors":{"grok":{"next_allowed_poll_at":1e400}},"consumed_event_ids":[]}'),
        ("nan.json", '{"schema":"seat_release_watcher_state.v1","vendors":{"grok":{"next_allowed_poll_at":NaN}},"consumed_event_ids":[]}'),
        ("bad_vendors.json", '{"schema":"seat_release_watcher_state.v1","vendors":[],"consumed_event_ids":[]}'),
        ("bad_events.json", '{"schema":"seat_release_watcher_state.v1","vendors":{},"consumed_event_ids":{}}'),
    ):
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        p.chmod(0o600)
        with pytest.raises(sqw.WorkerBoundaryError) as exc:
            srw.SharedReleaseWatcher(state_path=p)
        assert exc.value.code == "watcher_state_corrupt", name

    writable = tmp_path / "writable.json"
    writable.write_text('{"schema":"seat_release_watcher_state.v1","vendors":{},"consumed_event_ids":[]}', encoding="utf-8")
    writable.chmod(0o664)
    with pytest.raises(sqw.WorkerBoundaryError) as w_err:
        srw.SharedReleaseWatcher(state_path=writable)
    assert w_err.value.code == "watcher_state_corrupt"


def test_watcher_caps_retry_after_and_rejects_bad_clock_or_host(tmp_path: Path) -> None:
    with pytest.raises(sqw.WorkerBoundaryError) as bad_host:
        srw.SharedReleaseWatcher(state_path=tmp_path / "s.json", host_identity="dev0\n")
    assert bad_host.value.code == "host_identity_invalid"

    watcher = srw.SharedReleaseWatcher(
        state_path=tmp_path / "retry.json",
        poll_interval_s=90,
        now_fn=lambda: 10_000,
    )
    resp = watcher.poll_vendor(
        "grok",
        fetch_fn=lambda _v, _e: srw.ConditionalFetchResult(status_code=429, retry_after_s=999_999_999),
        enqueue_fn=lambda _s: {"status": "queued"},
    )
    assert resp["status"] == "rate_limited_backoff"
    assert resp["retry_at"] == 10_000 + srw.MAX_BACKOFF_S

    bad_clock = srw.SharedReleaseWatcher(
        state_path=tmp_path / "clock.json",
        now_fn=lambda: float("nan"),  # type: ignore[arg-type,return-value]
    )
    with pytest.raises(sqw.WorkerBoundaryError) as clk_err:
        bad_clock.poll_vendor(
            "grok",
            fetch_fn=lambda _v, _e: srw.ConditionalFetchResult(status_code=304),
            enqueue_fn=lambda _s: {"status": "queued"},
        )
    assert clk_err.value.code == "watcher_clock_invalid"


def test_channel_and_selector_strict_bool_unicode_newline_and_path_traversal() -> None:
    # Truthy string "false" must NOT bypass signature verification.
    meta = {
        "dist-tags": {"latest": "1.0.99"},
        "versions": {"1.0.99": {"optionalDependencies": {"@xai-official/grok-linux-x64": "1.0.99"}}},
    }
    obs = srw.resolve_grok_meta_observation(meta, platform_signature_verified="false")  # type: ignore[arg-type]
    assert obs.primary_signature_verified is False
    res = srw.resolve_channel_observation(
        srw.ChannelObservation(
            vendor="grok",
            primary_version="1.0.99",
            primary_signature_verified="true",  # type: ignore[arg-type]
            secondary_version="1.0.99",
        )
    )
    assert res.accepted is False and res.reason == "grok_signature_invalid"

    # Unicode digits refused by normalize_canonical_version.
    with pytest.raises(sqw.WorkerBoundaryError) as uni_err:
        srw.normalize_canonical_version("١.٢.٣")
    assert uni_err.value.code == "release_version_invalid"

    base_ev = {
        "schema": srw.DOTFILES_SELECTOR_EVENT_SCHEMA,
        "event_id": "evt-1",
        "host_identity": "dev0",
        "vendor": "grok",
        "release_version": "1.0.99",
        "binary_sha256": "a" * 64,
        "selector_path": "/etc/consiliency/tooling/current",
        "observed_at": 1_800_000_000,
    }
    for patch in (
        {"event_id": "evt-1\n"},
        {"host_identity": "dev0\n"},
        {"binary_sha256": ("a" * 64) + "\n"},
        {"release_version": 123},
        {"selector_path": "/etc/consiliency/../../etc/shadow"},
        {"selector_path": "/etc/consiliency\n/x"},
    ):
        with pytest.raises(sqw.WorkerBoundaryError):
            srw.parse_dotfiles_selector_event({**base_ev, **patch})

