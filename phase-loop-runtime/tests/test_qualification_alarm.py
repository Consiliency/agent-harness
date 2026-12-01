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
