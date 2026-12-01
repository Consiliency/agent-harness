"""Unit and security tests for Owner Decision 4(c): 4-hour unqualified-version alarm."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from phase_loop_runtime import qualification_alarm as qa


class FakeIssueTransport:
    def __init__(self) -> None:
        self.opened: list[dict[str, str]] = []
        self.commented: list[dict[str, str]] = []
        self.closed: list[dict[str, str]] = []
        self._next = 9000

    def open_issue(self, *, repository: str, title: str, body: str, alarm_key: str) -> str:
        self._next += 1
        ref = f"{repository}#{self._next}"
        self.opened.append({"ref": ref, "title": title, "body": body, "alarm_key": alarm_key})
        return ref

    def comment_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
        self.commented.append({"repository": repository, "issue_ref": issue_ref, "body": body})

    def close_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
        self.closed.append({"repository": repository, "issue_ref": issue_ref, "body": body})


def _subject(version: str = "1.0.97", digest: str | None = "a" * 64) -> qa.AlarmSubject:
    return qa.AlarmSubject(
        host_identity="dev0",
        vendor="grok",
        release_version=version,
        binary_sha256=digest,
    )


def test_clock_persists_across_reobservations_and_fires_at_four_hours(tmp_path: Path) -> None:
    state_dir = tmp_path / "alarm-state"
    t0 = 1_796_100_000.0
    sub = _subject()

    first = qa.record_observation(
        state_dir,
        sub,
        source="release_watcher",
        cause="install_or_import_blocked",
        now=t0,
    )
    assert first["first_observed_at"] == t0

    # Re-observing from Dotfiles selector 2h later must NOT reset first_observed_at.
    second = qa.record_observation(
        state_dir,
        sub,
        source="dotfiles_selector_event",
        cause="install_or_import_blocked",
        now=t0 + 7200,
    )
    assert second["first_observed_at"] == t0
    assert second["sources"] == ["release_watcher", "dotfiles_selector_event"]

    transport = FakeIssueTransport()
    notices: list[qa.OwnerNotice] = []

    # 1 second before 4 hours -> zero issues, zero notices.
    before = qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S - 1,
        issue_transport=transport,
        notice_sink=notices.append,
    )
    assert before["overdue_keys"] == []
    assert transport.opened == []
    assert notices == []

    # Exactly at 4 hours -> 1 issue opened, 1 owner notice emitted.
    at_four = qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S,
        issue_transport=transport,
        notice_sink=notices.append,
    )
    assert at_four["overdue_keys"] == [sub.alarm_key()]
    assert len(transport.opened) == 1
    assert f"<!-- qualification-alarm:v1 key={sub.alarm_key()} -->" in transport.opened[0]["body"]
    assert len(notices) == 1
    assert notices[0].cause == "install_or_import_blocked"
    assert notices[0].issue_ref == "Consiliency/agent-harness#9001"

    # Re-evaluating at 5h and 6h with unchanged cause -> 0 duplicate issues, 0 duplicate notices.
    for delta in (5 * 3600, 6 * 3600):
        later = qa.evaluate_alarms(
            state_dir,
            now=t0 + delta,
            issue_transport=transport,
            notice_sink=notices.append,
        )
        assert later["overdue_keys"] == [sub.alarm_key()]
    assert len(transport.opened) == 1
    assert len(transport.commented) == 0
    assert len(notices) == 1


def test_cause_transition_updates_existing_issue_and_emits_one_new_notice(tmp_path: Path) -> None:
    state_dir = tmp_path / "alarm-state"
    t0 = 1_796_100_000.0
    sub = _subject()
    transport = FakeIssueTransport()
    notices: list[qa.OwnerNotice] = []

    qa.record_observation(
        state_dir, sub, source="release_watcher", cause="install_or_import_blocked", now=t0
    )
    qa.evaluate_alarms(
        state_dir, now=t0 + qa.ALARM_THRESHOLD_S, issue_transport=transport, notice_sink=notices.append
    )
    assert len(transport.opened) == 1
    assert len(notices) == 1

    # Cause transitions to standing_grant_disabled: update existing issue, emit 1 fresh notice.
    qa.record_observation(
        state_dir, sub, source="dotfiles_selector_event", cause="standing_grant_disabled", now=t0 + 15_000
    )
    qa.evaluate_alarms(
        state_dir, now=t0 + 15_000, issue_transport=transport, notice_sink=notices.append
    )
    assert len(transport.opened) == 1
    assert len(transport.commented) == 1
    assert "install_or_import_blocked" in transport.commented[0]["body"]
    assert "standing_grant_disabled" in transport.commented[0]["body"]
    assert len(notices) == 2
    assert notices[1].cause == "standing_grant_disabled"

    # Another tick with standing_grant_disabled emits nothing new.
    qa.evaluate_alarms(
        state_dir, now=t0 + 18_000, issue_transport=transport, notice_sink=notices.append
    )
    assert len(transport.commented) == 1
    assert len(notices) == 2


def test_resolve_closes_exact_and_superseded_open_issues(tmp_path: Path) -> None:
    state_dir = tmp_path / "alarm-state"
    t0 = 1_796_100_000.0
    old_sub = _subject(version="1.0.97", digest="a" * 64)
    new_sub = _subject(version="1.0.98", digest="b" * 64)
    transport = FakeIssueTransport()

    qa.record_observation(state_dir, old_sub, source="release_watcher", cause="daily_cap_deferred", now=t0)
    qa.evaluate_alarms(state_dir, now=t0 + qa.ALARM_THRESHOLD_S + 10, issue_transport=transport)
    assert len(transport.opened) == 1

    # Qualifying 1.0.98 supersedes and auto-closes 1.0.97's alarm issue.
    resolved = qa.resolve_alarms(
        state_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version=new_sub.release_version,
        qualified_binary_sha256=new_sub.binary_sha256 or "",
        now=t0 + 20_000,
        issue_transport=transport,
    )
    assert resolved == [old_sub.alarm_key()]
    assert len(transport.closed) == 1
    assert "superseded_by:1.0.98" in transport.closed[0]["body"]

    # After resolution, evaluate_alarms sees zero overdue alarms.
    after = qa.evaluate_alarms(state_dir, now=t0 + 25_000, issue_transport=transport)
    assert after["overdue_keys"] == []


def test_resolve_does_not_supersede_newer_release_or_same_version_different_digest(tmp_path: Path) -> None:
    """Qualifying an older release or a different digest of the same version never clears a newer/other alarm."""
    state_dir = tmp_path / "alarm-ordering"
    t0 = 1_796_100_000.0
    newer = _subject(version="2.0", digest="a" * 64)
    older = _subject(version="1.0", digest="b" * 64)
    transport = FakeIssueTransport()

    qa.record_observation(state_dir, newer, source="release_watcher", cause="standing_grant_disabled", now=t0)
    qa.record_observation(state_dir, older, source="release_watcher", cause="standing_grant_disabled", now=t0)
    qa.evaluate_alarms(state_dir, now=t0 + qa.ALARM_THRESHOLD_S + 10, issue_transport=transport)
    assert len(transport.opened) == 2

    # Qualifying 1.0 with a DIFFERENT digest resolves neither 2.0 nor 1.0(b*64).
    resolved = qa.resolve_alarms(
        state_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version="1.0",
        qualified_binary_sha256="c" * 64,
        now=t0 + 20_000,
        issue_transport=transport,
    )
    assert resolved == []
    assert transport.closed == []

    # Qualifying exact 1.0(b*64) resolves ONLY 1.0; 2.0 remains open and overdue!
    resolved_old = qa.resolve_alarms(
        state_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version="1.0",
        qualified_binary_sha256="b" * 64,
        now=t0 + 21_000,
        issue_transport=transport,
    )
    assert resolved_old == [older.alarm_key()]
    assert len(transport.closed) == 1
    still_open = qa.evaluate_alarms(state_dir, now=t0 + 22_000, issue_transport=transport)
    assert still_open["overdue_keys"] == [newer.alarm_key()]


def test_open_issue_persisted_before_notice_sink_failure_prevents_duplicate_issue(tmp_path: Path) -> None:
    """If notice_sink raises after open_issue succeeds, retrying never opens a duplicate issue."""
    state_dir = tmp_path / "alarm-checkpoint"
    t0 = 1_796_100_000.0
    sub = _subject(version="1.0.99", digest="d" * 64)
    transport = FakeIssueTransport()

    qa.record_observation(state_dir, sub, source="release_watcher", cause="sign_in_expired", now=t0)

    def failing_sink(_notice: qa.OwnerNotice) -> None:
        raise RuntimeError("transient notice outage")

    with pytest.raises(RuntimeError, match="transient notice outage"):
        qa.evaluate_alarms(
            state_dir,
            now=t0 + qa.ALARM_THRESHOLD_S,
            issue_transport=transport,
            notice_sink=failing_sink,
        )
    assert len(transport.opened) == 1

    # Retry with healthy sink: ZERO duplicate issue opened, notice delivered with original issue_ref.
    notices: list[qa.OwnerNotice] = []
    report = qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S + 60,
        issue_transport=transport,
        notice_sink=notices.append,
    )
    assert len(transport.opened) == 1
    assert report["opened_issues"] == []
    assert len(notices) == 1
    assert notices[0].issue_ref == "Consiliency/agent-harness#9001"


def test_offline_resolve_retains_pending_issue_closure_until_transport_supplied(tmp_path: Path) -> None:
    """Resolving without issue_transport marks pending_issue_closure so a later transport closes the issue."""
    state_dir = tmp_path / "alarm-pending-close"
    t0 = 1_796_100_000.0
    sub = _subject(version="1.0.97", digest="e" * 64)
    transport = FakeIssueTransport()

    qa.record_observation(state_dir, sub, source="release_watcher", cause="worker_unavailable", now=t0)
    qa.evaluate_alarms(state_dir, now=t0 + qa.ALARM_THRESHOLD_S, issue_transport=transport)
    assert len(transport.opened) == 1

    # Offline resolve (no transport, e.g. CLI): alarm resolves but retains pending_issue_closure.
    resolved = qa.resolve_alarms(
        state_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version="1.0.97",
        qualified_binary_sha256="e" * 64,
        now=t0 + 20_000,
    )
    assert resolved == [sub.alarm_key()]
    assert transport.closed == []
    persisted = qa.load_state(state_dir)["alarms"][sub.alarm_key()]
    assert persisted["status"] == "resolved"
    assert persisted["pending_issue_closure"] is True

    # Next tick with authenticated transport closes the issue once and clears pending_issue_closure.
    report = qa.evaluate_alarms(state_dir, now=t0 + 21_000, issue_transport=transport)
    assert report["overdue_keys"] == []
    assert report["closed_issues"] == ["Consiliency/agent-harness#9001"]
    assert len(transport.closed) == 1
    assert qa.load_state(state_dir)["alarms"][sub.alarm_key()]["pending_issue_closure"] is False

    # Subsequent tick does not double-close.
    report2 = qa.evaluate_alarms(state_dir, now=t0 + 22_000, issue_transport=transport)
    assert report2["closed_issues"] == []
    assert len(transport.closed) == 1


def test_reobserving_offline_resolved_build_preserves_pending_issue_closure(tmp_path: Path) -> None:
    """observe -> auth evaluate -> offline resolve -> observe -> auth evaluate still closes original issue."""
    state_dir = tmp_path / "alarm-reobserve-close"
    t0 = 1_796_100_000.0
    sub = _subject(version="1.0.97", digest="f" * 64)
    transport = FakeIssueTransport()

    qa.record_observation(state_dir, sub, source="release_watcher", cause="worker_unavailable", now=t0)
    qa.evaluate_alarms(state_dir, now=t0 + qa.ALARM_THRESHOLD_S, issue_transport=transport)
    assert len(transport.opened) == 1
    orig_ref = transport.opened[0]["ref"]

    # Offline resolve without transport.
    qa.resolve_alarms(
        state_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version="1.0.97",
        qualified_binary_sha256="f" * 64,
        now=t0 + 20_000,
    )
    assert transport.closed == []

    # Same build is observed unqualified again BEFORE any authenticated flush runs.
    qa.record_observation(
        state_dir, sub, source="dotfiles_selector_event", cause="sign_in_expired", now=t0 + 21_000
    )

    # Next authenticated evaluation MUST still close the original issue!
    report = qa.evaluate_alarms(state_dir, now=t0 + 22_000, issue_transport=transport)
    assert report["closed_issues"] == [orig_ref]
    assert len(transport.closed) == 1
    assert transport.closed[0]["issue_ref"] == orig_ref


def test_concurrent_observers_and_evaluators_serialize_without_data_loss_or_duplicate_issues(
    tmp_path: Path,
) -> None:
    """Concurrent record_observation and evaluate_alarms serialize via state lock."""
    import threading
    import time

    state_dir = tmp_path / "alarm-concurrent"
    t0 = 1_796_100_000.0
    subjects = [_subject(version=f"1.0.{90 + i}", digest=f"{i:064x}") for i in range(6)]
    barrier = threading.Barrier(len(subjects))

    def _observe(sub: qa.AlarmSubject) -> None:
        barrier.wait()
        qa.record_observation(state_dir, sub, source="release_watcher", cause="worker_unavailable", now=t0)

    threads = [threading.Thread(target=_observe, args=(s,)) for s in subjects]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    state = qa.load_state(state_dir)
    assert len(state["alarms"]) == len(subjects)

    class _SlowTransport(FakeIssueTransport):
        def open_issue(self, *, repository: str, title: str, body: str, alarm_key: str) -> str:
            time.sleep(0.01)
            return super().open_issue(repository=repository, title=title, body=body, alarm_key=alarm_key)

    transport = _SlowTransport()
    eval_barrier = threading.Barrier(4)

    def _eval() -> None:
        eval_barrier.wait()
        qa.evaluate_alarms(state_dir, now=t0 + qa.ALARM_THRESHOLD_S + 10, issue_transport=transport)

    eval_threads = [threading.Thread(target=_eval) for _ in range(4)]
    for t in eval_threads:
        t.start()
    for t in eval_threads:
        t.join()

    # Exactly 1 issue per subject despite 4 concurrent evaluators!
    assert len(transport.opened) == len(subjects)


def test_offline_evaluate_without_notice_sink_does_not_suppress_later_delivery(tmp_path: Path) -> None:
    """observe -> overdue evaluate without sink -> evaluate with sink delivers the notice once."""
    state_dir = tmp_path / "alarm-no-sink"
    t0 = 1_796_100_000.0
    sub = _subject(version="1.0.99", digest="a" * 64)

    qa.record_observation(state_dir, sub, source="release_watcher", cause="standing_grant_disabled", now=t0)
    offline_report = qa.evaluate_alarms(state_dir, now=t0 + qa.ALARM_THRESHOLD_S)
    assert len(offline_report["emitted_notices"]) == 1
    assert qa.load_state(state_dir)["alarms"][sub.alarm_key()]["notified_causes"] == []

    delivered: list[qa.OwnerNotice] = []
    qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S + 60,
        notice_sink=delivered.append,
    )
    assert len(delivered) == 1
    assert delivered[0].cause == "standing_grant_disabled"
    assert qa.load_state(state_dir)["alarms"][sub.alarm_key()]["notified_causes"] == [
        "standing_grant_disabled"
    ]

    # Second call with sink does not duplicate delivery.
    qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S + 120,
        notice_sink=delivered.append,
    )
    assert len(delivered) == 1


def test_reconciles_unresolved_observation_when_binary_digest_becomes_known(tmp_path: Path) -> None:
    """Watcher (binary_sha256=None) -> selector (digest known) -> watcher re-observe keeps one alarm."""
    state_dir = tmp_path / "alarm-reconcile"
    t0 = 1_796_200_000.0
    unresolved = _subject(version="1.0.100", digest=None)
    resolved_sub = _subject(version="1.0.100", digest="b" * 64)
    transport = FakeIssueTransport()
    notices: list[qa.OwnerNotice] = []

    qa.record_observation(
        state_dir,
        unresolved,
        source="release_watcher",
        cause="install_or_import_blocked",
        now=t0,
    )
    qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S,
        issue_transport=transport,
        notice_sink=notices.append,
    )
    assert len(transport.opened) == 1
    assert len(notices) == 1
    original_issue_ref = qa.load_state(state_dir)["alarms"][unresolved.alarm_key()]["issue_ref"]

    # Selector supplies the binary digest; unresolved entry must be promoted rather than duplicated.
    promoted = qa.record_observation(
        state_dir,
        resolved_sub,
        source="dotfiles_selector_event",
        cause="standing_grant_disabled",
        now=t0 + qa.ALARM_THRESHOLD_S + 60,
    )
    state = qa.load_state(state_dir)
    assert list(state["alarms"]) == [resolved_sub.alarm_key()]
    assert promoted["first_observed_at"] == t0
    assert promoted["issue_ref"] == original_issue_ref
    assert promoted["binary_sha256"] == "b" * 64
    assert promoted["cause"] == "standing_grant_disabled"
    assert promoted["sources"] == ["release_watcher", "dotfiles_selector_event"]

    # Subsequent evaluation updates the existing issue rather than opening a second one.
    qa.evaluate_alarms(
        state_dir,
        now=t0 + qa.ALARM_THRESHOLD_S + 120,
        issue_transport=transport,
        notice_sink=notices.append,
    )
    assert len(transport.opened) == 1
    assert len(notices) == 2  # one new cause notice for standing_grant_disabled

    # Watcher re-observing with binary_sha256=None neither duplicates nor regresses cause.
    again = qa.record_observation(
        state_dir,
        unresolved,
        source="release_watcher",
        cause="install_or_import_blocked",
        now=t0 + qa.ALARM_THRESHOLD_S + 180,
    )
    assert list(qa.load_state(state_dir)["alarms"]) == [resolved_sub.alarm_key()]
    assert again["cause"] == "standing_grant_disabled"
    assert again["binary_sha256"] == "b" * 64


def test_fail_closed_on_invalid_inputs_and_unsafe_state_files(tmp_path: Path) -> None:
    with pytest.raises(qa.AlarmStateError):
        qa.AlarmSubject(host_identity="bad host!", vendor="grok", release_version="1.0.97")
    with pytest.raises(qa.AlarmStateError):
        qa.AlarmSubject(host_identity="dev0", vendor="unknown", release_version="1.0.97")
    with pytest.raises(qa.AlarmStateError):
        qa.AlarmSubject(host_identity="dev0", vendor="grok", release_version="1.0.97", binary_sha256="not-hex")

    state_dir = tmp_path / "unsafe-dir"
    state_dir.mkdir(mode=0o755)
    os.chmod(state_dir, 0o755)
    with pytest.raises(qa.AlarmStateError):
        qa.load_state(state_dir)

    symlink_dir = tmp_path / "sym-dir"
    symlink_dir.mkdir(mode=0o700)
    target = tmp_path / "target.json"
    target.write_text(json.dumps({"schema": qa.SCHEMA, "alarms": {}}), encoding="utf-8")
    os.chmod(target, 0o600)
    (symlink_dir / qa.STATE_FILENAME).symlink_to(target)
    with pytest.raises(qa.AlarmStateError):
        qa.load_state(symlink_dir)


def test_cli_observe_check_resolve_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state_dir = tmp_path / "cli-state"
    t0 = 1_796_100_000.0
    rc = qa.main([
        "--state-dir", str(state_dir), "observe",
        "--host", "dev0", "--vendor", "codex", "--version", "0.55.0",
        "--binary-sha256", "c" * 64, "--source", "release_watcher", "--cause", "worker_unavailable",
        "--now", str(t0),
    ])
    assert rc == 0
    capsys.readouterr()

    # Under 4h -> exit 0.
    rc = qa.main(["--state-dir", str(state_dir), "check", "--now", str(t0 + qa.ALARM_THRESHOLD_S - 1)])
    assert rc == 0
    capsys.readouterr()

    # At 4h -> overdue -> exit 1.
    rc = qa.main(["--state-dir", str(state_dir), "check", "--now", str(t0 + qa.ALARM_THRESHOLD_S)])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert len(out["overdue_keys"]) == 1
    assert len(out["emitted_notices"]) == 1

    # Resolve -> exit 0, then check -> exit 0.
    rc = qa.main([
        "--state-dir", str(state_dir), "resolve",
        "--host", "dev0", "--vendor", "codex", "--version", "0.55.0", "--binary-sha256", "c" * 64,
        "--now", str(t0 + qa.ALARM_THRESHOLD_S + 60),
    ])
    assert rc == 0
    capsys.readouterr()

    rc = qa.main(["--state-dir", str(state_dir), "check", "--now", str(t0 + qa.ALARM_THRESHOLD_S + 120)])
    assert rc == 0
