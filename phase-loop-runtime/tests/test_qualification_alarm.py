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


def test_github_issue_transport_idempotent_open_comment_close_and_token_checks(tmp_path: Path) -> None:
    # Private 0600 token file works; world-readable fails closed.
    tok_dir = tmp_path / "secrets"
    tok_dir.mkdir(mode=0o700)
    tok_file = tok_dir / "gh.tok"
    tok_file.write_text("ghp_synthetic_unit_test_value\n", encoding="utf-8")
    tok_file.chmod(0o600)
    assert qa.load_github_token(token_file=tok_file) == "ghp_synthetic_unit_test_value"

    tok_file.chmod(0o644)
    with pytest.raises(qa.AlarmStateError, match="mode 0600"):
        qa.load_github_token(token_file=tok_file)

    calls: list[tuple[str, str, dict[str, object] | None]] = []
    open_issues: list[dict[str, object]] = []

    def fake_request(method: str, path: str, payload: dict[str, object] | None) -> tuple[int, object]:
        calls.append((method, path, payload))
        if method == "GET" and "/issues?state=open" in path:
            return 200, list(open_issues)
        if method == "POST" and path.endswith("/issues"):
            assert payload is not None
            issue = {"number": 4200 + len(open_issues) + 1, "body": payload["body"]}
            open_issues.append(issue)
            return 201, issue
        if method == "POST" and path.endswith("/comments"):
            return 201, {"id": 99}
        if method == "PATCH" and "/issues/" in path:
            return 200, {"state": "closed"}
        raise AssertionError(f"unexpected request {method} {path}")

    transport = qa.GitHubIssueTransport(token="synthetic-tok", request_fn=fake_request)
    body = "<!-- qualification-alarm:v1 key=abc123 -->\nTest alarm."
    ref1 = transport.open_issue(
        repository="Consiliency/agent-harness",
        title="Alarm",
        body=body,
        alarm_key="abc123",
    )
    assert ref1 == "Consiliency/agent-harness#4201"

    # Second open_issue with the same alarm_key adopts #4201 instead of creating a duplicate.
    ref2 = transport.open_issue(
        repository="Consiliency/agent-harness",
        title="Alarm",
        body=body,
        alarm_key="abc123",
    )
    assert ref2 == "Consiliency/agent-harness#4201"
    assert len(open_issues) == 1

    transport.comment_issue(
        repository="Consiliency/agent-harness",
        issue_ref=ref1,
        body="cause update",
    )
    transport.close_issue(
        repository="Consiliency/agent-harness",
        issue_ref=ref1,
        body="resolved",
    )
    assert any(m == "PATCH" and p.endswith("/issues/4201") for m, p, _ in calls)


def test_file_owner_notice_sink_writes_private_jsonl_and_rejects_bad_mode(tmp_path: Path) -> None:
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(mode=0o700)
    spool_path = spool_dir / "owner-notices.jsonl"
    seen: list[str] = []
    sink = qa.FileOwnerNoticeSink(spool_path, on_notice=lambda n: seen.append(n.alarm_key), now_fn=lambda: 1_800_000_000.0)

    notice = qa.OwnerNotice(
        alarm_key="deadbeef00001111",
        host_identity="dev0",
        vendor="grok",
        release_version="1.0.99",
        binary_sha256="a" * 64,
        cause="standing_grant_disabled",
        elapsed_s=14400,
        issue_ref="Consiliency/agent-harness#4201",
        message="[4h Alarm] test",
    )
    sink(notice)
    assert seen == ["deadbeef00001111"]
    assert (spool_path.stat().st_mode & 0o777) == 0o600
    rows = [json.loads(line) for line in spool_path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["alarm_key"] == "deadbeef00001111"

    # Tampered permissions fail closed.
    spool_path.chmod(0o644)
    with pytest.raises(qa.AlarmStateError, match="mode 0600"):
        sink(notice)


def test_stopped_or_missing_watcher_alarms_and_auto_closes_on_recovery(tmp_path: Path) -> None:
    state_dir = tmp_path / "alarm_state"
    transport = FakeIssueTransport()
    spool = qa.FileOwnerNoticeSink(state_dir / qa.NOTICE_SPOOL_FILENAME, now_fn=lambda: 1_800_000_000.0)
    t0 = 1_800_000_000.0

    # 1. Expected watcher host that never starts -> starts missing clock at t0, alarms at t0 + 900s.
    r0 = qa.run_scheduled_tick(
        state_dir,
        now=t0,
        expected_watcher_hosts=["dev0"],
        issue_transport=transport,
        notice_sink=spool,
    )
    assert r0["stale_watcher_keys"] == []
    assert r0["opened_issues"] == []

    r1 = qa.run_scheduled_tick(
        state_dir,
        now=t0 + qa.HEARTBEAT_STALE_THRESHOLD_S,
        expected_watcher_hosts=["dev0"],
        issue_transport=transport,
        notice_sink=spool,
    )
    assert r1["stale_watcher_keys"] == ["watcher-dev0"]
    assert len(r1["opened_issues"]) == 1
    assert len(r1["emitted_notices"]) == 1

    # Re-evaluating while still stale does NOT duplicate issue or notice.
    r2 = qa.run_scheduled_tick(
        state_dir,
        now=t0 + qa.HEARTBEAT_STALE_THRESHOLD_S + 300,
        expected_watcher_hosts=["dev0"],
        issue_transport=transport,
        notice_sink=spool,
    )
    assert r2["stale_watcher_keys"] == ["watcher-dev0"]
    assert r2["opened_issues"] == []
    assert r2["emitted_notices"] == []

    # 2. Heartbeat recovers -> auto-closes the open stale-watcher issue.
    hb = qa.record_watcher_heartbeat(
        state_dir,
        host_identity="dev0",
        now=t0 + qa.HEARTBEAT_STALE_THRESHOLD_S + 360,
        issue_transport=transport,
    )
    assert hb["closed_issues"] == r1["opened_issues"]
    assert len(transport.closed) == 1

    # 3. Watcher stops again later -> opens a fresh alarm after HEARTBEAT_STALE_THRESHOLD_S.
    r3 = qa.run_scheduled_tick(
        state_dir,
        now=t0 + qa.HEARTBEAT_STALE_THRESHOLD_S + 360 + qa.HEARTBEAT_STALE_THRESHOLD_S,
        expected_watcher_hosts=["dev0"],
        issue_transport=transport,
        notice_sink=spool,
    )
    assert r3["stale_watcher_keys"] == ["watcher-dev0"]
    assert len(r3["opened_issues"]) == 1
    assert len(r3["emitted_notices"]) == 1


def test_shared_release_watcher_wired_to_qualification_alarm_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from phase_loop_runtime import seat_release_watcher as srw

    alarm_dir = tmp_path / "alarm_state"
    watcher_state = tmp_path / "watcher" / "state.json"
    clock = [1_800_000_000]
    watcher = srw.SharedReleaseWatcher(
        state_path=watcher_state,
        now_fn=lambda: clock[0],
        alarm_state_dir=alarm_dir,
        host_identity="dev0",
    )

    # 1. Release watcher polls 'agy' (normalized to 'gemini') -> records heartbeat + unresolved observation.
    poll_res = watcher.poll_vendor(
        "agy",
        fetch_fn=lambda _v, _etag: srw.ConditionalFetchResult(
            status_code=200,
            etag='"etag-1"',
            observation=srw.ChannelObservation(
                vendor="agy",
                primary_version="1.5.9",
                primary_signature_verified=True,
                secondary_version="1.5.9",
            ),
        ),
        enqueue_fn=lambda _sub: {"status": "queued"},
    )
    assert poll_res["status"] == "enqueued"

    # 2. Dotfiles selector event arrives with binary_sha256 -> reconciles same alarm (no duplicate).
    clock[0] += 120
    sel_res = watcher.consume_dotfiles_selector_event(
        {
            "schema": srw.DOTFILES_SELECTOR_EVENT_SCHEMA,
            "event_id": "evt-agy-1.5.9",
            "host_identity": "dev0",
            "vendor": "agy",
            "release_version": "1.5.9",
            "binary_sha256": "d" * 64,
            "selector_path": "/opt/consiliency/operational-clis/agy/current",
            "observed_at": clock[0],
        },
        enqueue_fn=lambda _sub: {"status": "queued"},
    )
    assert sel_res["status"] == "enqueued"

    state = qa.load_state(alarm_dir)
    assert len(state["alarms"]) == 1
    assert "dev0" in state["watchers"]

    # 3. 4 hours after initial watcher poll, run-tick reports both overdue alarm and stale watcher.
    transport = FakeIssueTransport()
    spool = qa.FileOwnerNoticeSink(alarm_dir / qa.NOTICE_SPOOL_FILENAME, now_fn=lambda: float(clock[0] + 15000))
    report = qa.run_scheduled_tick(
        alarm_dir,
        now=float(1_800_000_000 + qa.ALARM_THRESHOLD_S),
        expected_watcher_hosts=["dev0"],
        issue_transport=transport,
        notice_sink=spool,
    )
    assert len(report["overdue_keys"]) == 1
    assert report["stale_watcher_keys"] == ["watcher-dev0"]
    assert len(report["opened_issues"]) == 2
    assert len(report["emitted_notices"]) == 2

    # CLI heartbeat + run-tick offline check work cleanly.
    rc_hb = qa.main([
        "--state-dir", str(alarm_dir), "heartbeat", "--host", "dev0",
        "--now", str(1_800_000_000 + qa.ALARM_THRESHOLD_S + 10),
    ])
    assert rc_hb == 0
    capsys.readouterr()
    rc_tick = qa.main([
        "--state-dir", str(alarm_dir), "run-tick", "--expected-watcher-host", "dev0",
        "--now", str(1_800_000_000 + qa.ALARM_THRESHOLD_S + 20),
    ])
    assert rc_tick == 1  # release alarm still overdue; watcher heartbeat is fresh
    tick_out = json.loads(capsys.readouterr().out)
    assert tick_out["stale_watcher_keys"] == []
    assert len(tick_out["overdue_keys"]) == 1


def test_watcher_persists_alarm_before_dedup_state_and_prunes_completed_resolved_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from phase_loop_runtime import seat_release_watcher as srw

    # 1. Transient alarm write failure must NOT commit observed_versions / etag or consumed_event_ids.
    alarm_dir = tmp_path / "alarm_state"
    watcher = srw.SharedReleaseWatcher(
        state_path=tmp_path / "watcher" / "state.json",
        now_fn=lambda: 1_800_000_000,
        alarm_state_dir=alarm_dir,
        host_identity="dev0",
    )
    real_record = qa.record_observation
    fail_once = [True]

    def flaky_record(*args, **kwargs):
        if fail_once[0]:
            fail_once[0] = False
            raise qa.AlarmStateError("transient disk failure")
        return real_record(*args, **kwargs)

    monkeypatch.setattr(qa, "record_observation", flaky_record)
    with pytest.raises(qa.AlarmStateError, match="transient"):
        watcher.poll_vendor(
            "codex",
            fetch_fn=lambda _v, _etag: srw.ConditionalFetchResult(
                status_code=200,
                etag='"etag-flaky"',
                observation=srw.ChannelObservation(
                    vendor="codex",
                    primary_version="0.99.5",
                    primary_signature_verified=True,
                    secondary_version="0.99.5",
                ),
            ),
            enqueue_fn=lambda _sub: {"status": "queued"},
        )
    # Reload fresh watcher from disk; retry succeeds and records the alarm (not already_observed).
    watcher2 = srw.SharedReleaseWatcher(
        state_path=tmp_path / "watcher" / "state.json",
        now_fn=lambda: 1_800_000_200,
        alarm_state_dir=alarm_dir,
        host_identity="dev0",
    )
    ok_res = watcher2.poll_vendor(
        "codex",
        fetch_fn=lambda _v, _etag: srw.ConditionalFetchResult(
            status_code=200,
            etag='"etag-flaky"',
            observation=srw.ChannelObservation(
                vendor="codex",
                primary_version="0.99.5",
                primary_signature_verified=True,
                secondary_version="0.99.5",
            ),
        ),
        enqueue_fn=lambda _sub: {"status": "queued"},
    )
    assert ok_res["status"] == "enqueued"
    assert len(qa.load_state(alarm_dir)["alarms"]) == 1

    # 2. Completed resolved history is pruned to MAX_RETAINED_RESOLVED_ALARMS while keeping active & pending closures.
    prune_dir = tmp_path / "prune_state"
    doc = qa._empty_state()
    alarms = doc["alarms"]
    assert isinstance(alarms, dict)
    for i in range(qa.MAX_RETAINED_RESOLVED_ALARMS + 25):
        alarms[f"resolved-{i:04d}"] = {
            "host_identity": "dev0",
            "vendor": "codex",
            "release_version": f"1.0.{i}",
            "binary_sha256": f"{i:064x}",
            "status": "resolved",
            "resolved_at": 1_800_000_000.0 + i,
            "pending_issue_closure": False,
        }
    alarms["pending-close-1"] = {
        "host_identity": "dev0",
        "vendor": "codex",
        "release_version": "0.1.0",
        "binary_sha256": "f" * 64,
        "status": "resolved",
        "resolved_at": 1.0,
        "issue_ref": "Consiliency/agent-harness#9999",
        "pending_issue_closure": True,
    }
    alarms["active-1"] = {
        "host_identity": "dev0",
        "vendor": "grok",
        "release_version": "1.0.99",
        "binary_sha256": "e" * 64,
        "status": "pending",
        "first_observed_at": 1_800_000_500.0,
        "cause": "standing_grant_disabled",
    }
    qa.save_state(prune_dir, doc)
    saved = qa.load_state(prune_dir)
    saved_alarms = saved["alarms"]
    assert isinstance(saved_alarms, dict)
    assert "active-1" in saved_alarms
    assert "pending-close-1" in saved_alarms
    assert len(saved_alarms) == qa.MAX_RETAINED_RESOLVED_ALARMS + 2
    assert "resolved-0000" not in saved_alarms
    assert f"resolved-{qa.MAX_RETAINED_RESOLVED_ALARMS + 24:04d}" in saved_alarms

    # 3. Closing a pending resolved issue mid-loop while at MAX_RETAINED_RESOLVED_ALARMS prunes
    #    the oldest completed entry without raising KeyError on later sorted keys.
    loop_dir = tmp_path / "loop_prune_state"
    loop_doc = qa._empty_state()
    loop_alarms = loop_doc["alarms"]
    assert isinstance(loop_alarms, dict)
    # Key "a-pending-close" sorts BEFORE "z-resolved-0000" (the oldest completed entry).
    loop_alarms["a-pending-close"] = {
        "alarm_key": "a-pending-close",
        "host_identity": "dev0",
        "vendor": "codex",
        "release_version": "2.0.0",
        "binary_sha256": "a" * 64,
        "status": "resolved",
        "resolved_at": 1_800_009_999.0,
        "issue_ref": "Consiliency/agent-harness#8888",
        "pending_issue_closure": True,
        "resolution": "qualified",
    }
    for i in range(qa.MAX_RETAINED_RESOLVED_ALARMS):
        loop_alarms[f"z-resolved-{i:04d}"] = {
            "alarm_key": f"z-resolved-{i:04d}",
            "host_identity": "dev0",
            "vendor": "codex",
            "release_version": f"1.0.{i}",
            "binary_sha256": f"{i:064x}",
            "status": "resolved",
            "resolved_at": 1_800_000_000.0 + i,
            "pending_issue_closure": False,
        }
    loop_alarms["zz-overdue-after-pruned"] = {
        "alarm_key": "zz-overdue-after-pruned",
        "host_identity": "dev0",
        "vendor": "grok",
        "release_version": "1.0.99",
        "binary_sha256": "e" * 64,
        "status": "pending",
        "first_observed_at": 1_800_000_000.0,
        "last_observed_at": 1_800_000_000.0,
        "cause": "standing_grant_disabled",
        "sources": ["watcher"],
        "notified_causes": [],
        "issue_ref": None,
        "last_issue_cause": None,
    }
    qa.save_state(loop_dir, loop_doc)
    transport = FakeIssueTransport()
    notices: list[qa.OwnerNotice] = []
    report = qa.run_scheduled_tick(
        loop_dir,
        now=1_800_000_000.0 + qa.ALARM_THRESHOLD_S + 60.0,
        issue_transport=transport,
        notice_sink=notices.append,
    )
    assert report["closed_issues"] == ["Consiliency/agent-harness#8888"]
    assert report["overdue_keys"] == ["zz-overdue-after-pruned"]
    assert len(report["opened_issues"]) == 1
    assert len(notices) == 1
    final_alarms = qa.load_state(loop_dir)["alarms"]
    assert isinstance(final_alarms, dict)
    assert "z-resolved-0000" not in final_alarms
    assert "a-pending-close" in final_alarms
    assert "zz-overdue-after-pruned" in final_alarms

    # 4. GitHubIssueTransport fails closed when lookup pagination exhausts max_lookup_pages
    #    with full pages rather than treating an incomplete search as absent and POSTing duplicates.
    calls: list[tuple[str, str]] = []

    def full_pages_req(method: str, path: str, body: object) -> tuple[int, object]:
        calls.append((method, path))
        if method == "GET":
            return 200, [{"number": i, "body": "unrelated issue"} for i in range(1, 101)]
        pytest.fail(f"unexpected write {method} {path} when lookup page budget was exhausted")

    gh_transport = qa.GitHubIssueTransport(
        token="test-token-value",
        request_fn=full_pages_req,
        max_lookup_pages=3,
    )
    with pytest.raises(qa.AlarmStateError, match="page budget"):
        gh_transport.open_issue(
            repository="Consiliency/agent-harness",
            title="alarm",
            body="<!-- qualification-alarm:v1 key=k1 -->",
            alarm_key="k1",
        )
    assert len(calls) == 3
    assert all(m == "GET" for m, _ in calls)

    # 5. Resolved pending issue closures flush BEFORE active-alarm issue lookups so a
    #    re-observed release without a digest never attaches to the old issue being closed.
    order_dir = tmp_path / "closure_before_open_state"
    t0 = 1_800_000_000.0
    sub_unres = qa.AlarmSubject("dev0", "grok", "1.0.97", None)
    sub_dig = qa.AlarmSubject("dev0", "grok", "1.0.97", "a" * 64)

    class _MarkerTrackingTransport:
        def __init__(self) -> None:
            self.open_issues: dict[str, str] = {}
            self.closed: list[str] = []
            self.opened: list[str] = []
            self._seq = 100

        def open_issue(self, *, repository: str, title: str, body: str, alarm_key: str) -> str:
            marker = f"<!-- qualification-alarm:v1 key={alarm_key} -->"
            for ref, existing_body in self.open_issues.items():
                if marker in existing_body:
                    return ref
            self._seq += 1
            ref = f"{repository}#{self._seq}"
            self.open_issues[ref] = body
            self.opened.append(ref)
            return ref

        def comment_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
            pass

        def close_issue(self, *, repository: str, issue_ref: str, body: str) -> None:
            self.open_issues.pop(issue_ref, None)
            self.closed.append(issue_ref)

    tracker = _MarkerTrackingTransport()
    qa.record_observation(order_dir, sub_unres, source="release_watcher", cause="standing_grant_disabled", now=t0)
    r1 = qa.run_scheduled_tick(order_dir, now=t0 + qa.ALARM_THRESHOLD_S + 10, issue_transport=tracker)
    assert r1["opened_issues"] == ["Consiliency/agent-harness#101"]
    # Promote to digest-bearing alarm, resolve offline (leaving issue #101 pending closure),
    # then re-observe the same version without a digest (which sorts before the digest key).
    qa.record_observation(
        order_dir, sub_dig, source="release_watcher", cause="standing_grant_disabled", now=t0 + qa.ALARM_THRESHOLD_S + 20
    )
    qa.resolve_alarms(
        order_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version="1.0.97",
        qualified_binary_sha256="a" * 64,
        now=t0 + qa.ALARM_THRESHOLD_S + 30,
    )
    qa.record_observation(
        order_dir, sub_unres, source="release_watcher", cause="standing_grant_disabled", now=t0 + qa.ALARM_THRESHOLD_S + 40
    )
    r2 = qa.run_scheduled_tick(
        order_dir,
        now=t0 + 2 * qa.ALARM_THRESHOLD_S + 100,
        issue_transport=tracker,
    )
    assert r2["closed_issues"] == ["Consiliency/agent-harness#101"]
    assert r2["opened_issues"] == ["Consiliency/agent-harness#102"]
    assert "Consiliency/agent-harness#102" in tracker.open_issues
    assert "Consiliency/agent-harness#101" not in tracker.open_issues

    # 6. Worker socket connection exceptions during poll_vendor or consume_dotfiles_selector_event
    #    still durably persist the 4h alarm under cause="worker_unavailable".
    outage_dir = tmp_path / "worker_outage_alarm_state"
    outage_clock = [1_800_000_000]
    outage_watcher = srw.SharedReleaseWatcher(
        state_path=tmp_path / "outage_watcher" / "state.json",
        now_fn=lambda: outage_clock[0],
        alarm_state_dir=outage_dir,
        host_identity="dev0",
    )

    def _raise_missing_socket(_sub: object) -> dict[str, object]:
        raise FileNotFoundError("worker socket missing")

    with pytest.raises(FileNotFoundError, match="worker socket missing"):
        outage_watcher.poll_vendor(
            "codex",
            fetch_fn=lambda _v, _etag: srw.ConditionalFetchResult(
                status_code=200,
                etag='"etag-down"',
                observation=srw.ChannelObservation(
                    vendor="codex",
                    primary_version="0.99.9",
                    primary_signature_verified=True,
                    secondary_version="0.99.9",
                ),
            ),
            enqueue_fn=_raise_missing_socket,
        )
    outage_clock[0] += qa.ALARM_THRESHOLD_S + 30
    with pytest.raises(FileNotFoundError, match="worker socket missing"):
        outage_watcher.consume_dotfiles_selector_event(
            {
                "schema": srw.DOTFILES_SELECTOR_EVENT_SCHEMA,
                "event_id": "dotfiles:dev0:codex:0.99.9",
                "host_identity": "dev0",
                "vendor": "codex",
                "release_version": "0.99.9",
                "binary_sha256": "c" * 64,
                "selector_path": "/opt/consiliency/selectors/codex/active",
                "observed_at": outage_clock[0],
            },
            enqueue_fn=_raise_missing_socket,
        )
    outage_transport = FakeIssueTransport()
    outage_report = qa.run_scheduled_tick(
        outage_dir,
        now=float(outage_clock[0]),
        issue_transport=outage_transport,
    )
    assert len(outage_report["overdue_keys"]) == 1
    assert len(outage_report["opened_issues"]) == 1
    saved_outage = qa.load_state(outage_dir)["alarms"]
    assert isinstance(saved_outage, dict)
    assert next(iter(saved_outage.values()))["cause"] == "worker_unavailable"


def test_grok_meta_optional_dep_channel_avoids_false_alarm_and_alarms_on_bad_pin(
    tmp_path: Path,
) -> None:
    """Regression: @xai-official/grok@latest -> optionalDependencies['@xai-official/grok-linux-x64']
    matches cleanly without firing a false channel-disagreement alarm even when the platform
    package's own 'latest' dist-tag is stale (0.1.220); ranged/missing pins do fire at 4h."""
    from phase_loop_runtime import seat_release_watcher as srw

    alarm_dir = tmp_path / "grok_channel_alarm"
    clock = [1_800_000_000]
    watcher = srw.SharedReleaseWatcher(
        state_path=tmp_path / "grok_watcher" / "state.json",
        now_fn=lambda: clock[0],
        alarm_state_dir=alarm_dir,
        host_identity="dev0",
    )
    enqueued: list[object] = []

    meta_ok = {
        "name": "@xai-official/grok",
        "dist-tags": {"latest": "1.0.97"},
        "versions": {
            "1.0.97": {
                "version": "1.0.97",
                "optionalDependencies": {"@xai-official/grok-linux-x64": "1.0.97"},
            }
        },
    }
    res_ok = watcher.poll_vendor(
        "grok",
        fetch_fn=lambda _v, _etag: srw.ConditionalFetchResult(
            status_code=200,
            etag='"etag-1097"',
            observation=srw.resolve_grok_meta_observation(
                meta_ok,
                platform_signature_verified=True,
            ),
        ),
        enqueue_fn=lambda sub: (enqueued.append(sub), {"status": "queued"})[1],
    )
    assert res_ok["status"] == "enqueued"
    assert res_ok["release_version"] == "1.0.97"
    assert len(enqueued) == 1
    alarms_after_ok = qa.load_state(alarm_dir)["alarms"]
    assert isinstance(alarms_after_ok, dict)
    assert len(alarms_after_ok) == 1
    assert next(iter(alarms_after_ok.values()))["cause"] != "channel_disagreement"
    qa.resolve_alarms(
        alarm_dir,
        host_identity="dev0",
        vendor="grok",
        qualified_release_version="1.0.97",
        qualified_binary_sha256="a" * 64,
        now=float(clock[0] + 60),
    )

    # A non-exact range in optionalDependencies must fail closed and fire the 4h alarm.
    clock[0] += 3600
    meta_ranged = {
        "name": "@xai-official/grok",
        "dist-tags": {"latest": "1.0.98"},
        "versions": {
            "1.0.98": {
                "version": "1.0.98",
                "optionalDependencies": {"@xai-official/grok-linux-x64": "^1.0.98"},
            }
        },
    }
    res_bad = watcher.poll_vendor(
        "grok",
        fetch_fn=lambda _v, _etag: srw.ConditionalFetchResult(
            status_code=200,
            etag='"etag-1098"',
            observation=srw.resolve_grok_meta_observation(
                meta_ranged,
                platform_signature_verified=True,
            ),
        ),
        enqueue_fn=lambda sub: {"status": "queued"},
    )
    assert res_bad["status"] == "channel_refused"
    assert res_bad["reason"] == "grok_channel_disagreement"
    assert res_bad["start_alarm_clock"] is True
    clock[0] += qa.ALARM_THRESHOLD_S + 60
    qa.record_watcher_heartbeat(alarm_dir, host_identity="dev0", now=float(clock[0]))
    tracker = FakeIssueTransport()
    tick = qa.run_scheduled_tick(alarm_dir, now=float(clock[0]), issue_transport=tracker)
    assert len(tick["overdue_keys"]) == 1
    assert len(tick["opened_issues"]) == 1
    saved_bad = qa.load_state(alarm_dir)["alarms"]
    assert isinstance(saved_bad, dict)
    assert any(
        entry.get("release_version") == "1.0.98" and entry.get("status") == "alarmed"
        for entry in saved_bad.values()
        if isinstance(entry, dict)
    )


def _private_state_dir(tmp_path: Path) -> Path:
    d = tmp_path / "alarm-state-priv"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    d.chmod(0o700)
    return d


def test_alarm_subject_and_helpers_reject_trailing_newline_and_unicode_digits() -> None:
    with pytest.raises(qa.AlarmStateError, match="host_identity"):
        qa.AlarmSubject("dev0\n", "grok", "1.0.99", "a" * 64)
    with pytest.raises(qa.AlarmStateError, match="release_version"):
        qa.AlarmSubject("dev0", "grok", "1.0.99\n", "a" * 64)
    with pytest.raises(qa.AlarmStateError, match="binary_sha256"):
        qa.AlarmSubject("dev0", "grok", "1.0.99", ("a" * 64) + "\n")
    with pytest.raises(qa.AlarmStateError, match="host_identity"):
        qa.AlarmSubject(123, "grok", "1.0.99")  # type: ignore[arg-type]
    with pytest.raises(qa.AlarmStateError, match="vendor"):
        qa.normalize_vendor(123)  # type: ignore[arg-type]
    assert qa._parse_comparable_version("١.٢.٣") is None
    with pytest.raises(qa.AlarmStateError, match="issue number"):
        qa._parse_issue_number("Consiliency/agent-harness", "Consiliency/agent-harness#²")


@pytest.mark.parametrize("bad_num", [float("nan"), float("inf"), float("-inf"), True, False])
def test_non_finite_and_bool_timestamps_or_thresholds_fail_closed(
    tmp_path: Path, bad_num: object
) -> None:
    state_dir = _private_state_dir(tmp_path)
    subject = qa.AlarmSubject("dev0", "grok", "1.0.99", "a" * 64)
    with pytest.raises(qa.AlarmStateError):
        qa.record_observation(
            state_dir,
            subject,
            source="release_watcher",
            cause="standing_grant_disabled",
            now=bad_num,  # type: ignore[arg-type]
        )
    with pytest.raises(qa.AlarmStateError):
        qa.record_watcher_heartbeat(state_dir, host_identity="dev0", now=bad_num)  # type: ignore[arg-type]
    with pytest.raises(qa.AlarmStateError):
        qa.evaluate_alarms(state_dir, now=1000.0, threshold_s=bad_num)  # type: ignore[arg-type]
    with pytest.raises(qa.AlarmStateError):
        qa.evaluate_alarms(state_dir, now=1000.0, heartbeat_stale_s=bad_num)  # type: ignore[arg-type]
    with pytest.raises(qa.AlarmStateError):
        qa.evaluate_alarms(state_dir, now=bad_num)  # type: ignore[arg-type]
    with pytest.raises(qa.AlarmStateError):
        qa.resolve_alarms(
            state_dir,
            host_identity="dev0",
            vendor="grok",
            qualified_release_version="1.0.99",
            qualified_binary_sha256="a" * 64,
            now=bad_num,  # type: ignore[arg-type]
        )


def test_load_state_rejects_dangling_symlink_duplicate_keys_nan_and_deep_nesting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dangling = tmp_path / "dangling-state"
    dangling.symlink_to(tmp_path / "does-not-exist")
    with pytest.raises(qa.AlarmStateError):
        qa.load_state(dangling)

    state_dir = _private_state_dir(tmp_path)
    state_file = state_dir / qa.STATE_FILENAME

    # Duplicate JSON keys must fail closed.
    state_file.write_text(
        '{"schema": "qualification_alarm_state.v1", "alarms": {}, "alarms": {}}',
        encoding="utf-8",
    )
    state_file.chmod(0o600)
    with pytest.raises(qa.AlarmStateError, match="duplicate JSON key"):
        qa.load_state(state_dir)

    # Non-finite JSON constants must fail closed.
    state_file.write_text(
        '{"schema": "qualification_alarm_state.v1", "alarms": {"k": NaN}}',
        encoding="utf-8",
    )
    state_file.chmod(0o600)
    with pytest.raises(qa.AlarmStateError, match="non-finite JSON constant"):
        qa.load_state(state_dir)

    # RecursionError during JSON decode must fail closed as AlarmStateError.
    state_file.write_text('{"schema": "qualification_alarm_state.v1", "alarms": {}}', encoding="utf-8")
    state_file.chmod(0o600)
    monkeypatch.setattr(qa.json, "loads", lambda *a, **kw: (_ for _ in ()).throw(RecursionError("deep")))
    with pytest.raises(qa.AlarmStateError, match="corrupt alarm state JSON"):
        qa.load_state(state_dir)


def test_load_github_token_rejects_header_injection_invalid_utf8_and_transport_bounds(
    tmp_path: Path,
) -> None:
    with pytest.raises(qa.AlarmStateError, match="control or non-ASCII"):
        qa.load_github_token(token="fixture-part1\r\nX-Injected: 1")
    with pytest.raises(qa.AlarmStateError, match="control or non-ASCII"):
        qa.load_github_token(token="fixture-nonascii-\u00e9")

    tok_dir = _private_state_dir(tmp_path)
    tok_file = tok_dir / "tok.bin"
    tok_file.write_bytes(b"\xff\xfe\xfd")
    tok_file.chmod(0o600)
    with pytest.raises(qa.AlarmStateError, match="not valid UTF-8"):
        qa.load_github_token(token_file=tok_file)

    with pytest.raises(qa.AlarmStateError, match="timeout_s"):
        qa.GitHubIssueTransport(token="fixture-val", timeout_s=float("nan"))
    with pytest.raises(qa.AlarmStateError, match="max_lookup_pages"):
        qa.GitHubIssueTransport(token="fixture-val", max_lookup_pages=True)  # type: ignore[arg-type]
    with pytest.raises(qa.AlarmStateError, match="max_lookup_pages"):
        qa.GitHubIssueTransport(token="fixture-val", max_lookup_pages=0)


def test_record_observation_preserves_alarmed_status_when_merging_unresolved_entry(
    tmp_path: Path,
) -> None:
    state_dir = _private_state_dir(tmp_path)
    unresolved_sub = qa.AlarmSubject("dev0", "grok", "1.0.99", None)
    digest_sub = qa.AlarmSubject("dev0", "grok", "1.0.99", "b" * 64)

    qa.record_observation(
        state_dir,
        unresolved_sub,
        source="release_watcher",
        cause="install_or_import_blocked",
        now=1000.0,
    )
    tracker = FakeIssueTransport()
    qa.evaluate_alarms(
        state_dir,
        now=1000.0 + qa.ALARM_THRESHOLD_S + 10.0,
        issue_transport=tracker,
    )
    # Simulate an existing pending digest-bearing record alongside the alarmed unresolved one.
    doc = qa.load_state(state_dir)
    alarms = doc["alarms"]
    assert isinstance(alarms, dict)
    alarms[digest_sub.alarm_key()] = {
        "alarm_key": digest_sub.alarm_key(),
        "host_identity": "dev0",
        "vendor": "grok",
        "release_version": "1.0.99",
        "binary_sha256": "b" * 64,
        "first_observed_at": 1000.0 + qa.ALARM_THRESHOLD_S + 5.0,
        "last_observed_at": 1000.0 + qa.ALARM_THRESHOLD_S + 5.0,
        "sources": ["dotfiles_selector_event"],
        "cause": "standing_grant_disabled",
        "status": "pending",
        "issue_ref": None,
        "last_issue_cause": None,
        "notified_causes": [],
        "resolved_at": None,
        "resolution": None,
        "pending_issue_closure": False,
    }
    qa.save_state(state_dir, doc)

    merged = qa.record_observation(
        state_dir,
        digest_sub,
        source="dotfiles_selector_event",
        cause="standing_grant_disabled",
        now=1000.0 + qa.ALARM_THRESHOLD_S + 20.0,
    )
    assert merged["status"] == "alarmed"
    assert merged["issue_ref"] is not None
    assert merged["first_observed_at"] == 1000.0


def test_file_owner_notice_sink_rejects_non_finite_clock(tmp_path: Path) -> None:
    spool = _private_state_dir(tmp_path) / "notices.jsonl"
    sink = qa.FileOwnerNoticeSink(spool, now_fn=lambda: float("nan"))
    notice = qa.OwnerNotice(
        alarm_key="a" * 16,
        host_identity="dev0",
        vendor="grok",
        release_version="1.0.99",
        binary_sha256=None,
        cause="standing_grant_disabled",
        elapsed_s=15000,
        issue_ref=None,
        message="msg",
    )
    with pytest.raises(qa.AlarmStateError, match="now"):
        sink(notice)


def test_alarm_state_and_github_api_reject_overflowing_json_floats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client

    state_dir = _private_state_dir(tmp_path)
    state_path = state_dir / qa.STATE_FILENAME
    state_path.write_bytes(b'{"schema":"qualification_alarm_state.v1","alarms":{"k":{"elapsed":1e400}}}')
    state_path.chmod(0o600)
    with pytest.raises(qa.AlarmStateError, match="non-finite JSON float"):
        qa.load_state(state_dir)

    class _FakeResp:
        status = 200

        def read(self, _n: int = -1) -> bytes:
            return b'[{"number": 1, "score": 1e400}]'

    class _FakeConn:
        def __init__(self, *_a: object, **_kw: object) -> None:
            pass

        def request(self, *_a: object, **_kw: object) -> None:
            pass

        def getresponse(self) -> _FakeResp:
            return _FakeResp()

        def close(self) -> None:
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", _FakeConn)
    publisher = qa.GitHubIssueTransport(token="test-token-value")
    with pytest.raises(qa.AlarmStateError, match="non-JSON response"):
        publisher._request("GET", "/repos/Consiliency/agent-harness/issues", None)


def test_option_a_private_state_dirs_set_0700_parents_under_umask_002(tmp_path: Path) -> None:
    from phase_loop_runtime import (
        agy_watch,
        seat_credentials,
        seat_qualification_receipt,
        seat_qualify_worker,
        seat_release_watcher,
    )

    old_umask = os.umask(0o002)
    try:
        # 1. qualification_alarm
        alarm_dir = tmp_path / "alarm-root" / "phase-loop" / "alarms"
        fd = qa._open_private_dir(alarm_dir, create=True)
        assert fd is not None
        os.close(fd)
        assert (tmp_path / "alarm-root" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert alarm_dir.stat().st_mode & 0o777 == 0o700

        # 2. seat_credentials
        cred_root = tmp_path / "cred-root" / "state" / "phase-loop"
        seat_credentials._mkdir_private_tree(cred_root)
        assert (tmp_path / "cred-root" / "state").stat().st_mode & 0o777 == 0o700
        assert cred_root.stat().st_mode & 0o777 == 0o700

        # 3. seat_qualification_receipt spool
        spool_dir = tmp_path / "spool-root" / "phase-loop" / "outbox"
        seat_qualification_receipt.QualificationOutboxSpool(spool_dir)
        assert (tmp_path / "spool-root" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert spool_dir.stat().st_mode & 0o777 == 0o700

        # 4. seat_qualify_worker atomic write + allow_nan=False
        worker_file = tmp_path / "worker-root" / "phase-loop" / "queue" / "item.json"
        seat_qualify_worker._atomic_write_private_json(worker_file, {"ok": True})
        assert (tmp_path / "worker-root" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert worker_file.stat().st_mode & 0o777 == 0o600
        with pytest.raises(ValueError):
            seat_qualify_worker._atomic_write_private_json(worker_file, {"x": float("inf")})

        # 5. seat_release_watcher atomic write
        watcher_file = tmp_path / "watcher-root" / "phase-loop" / "watcher" / "state.json"
        seat_release_watcher._atomic_write_json(watcher_file, {"ok": True})
        assert (tmp_path / "watcher-root" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert watcher_file.stat().st_mode & 0o777 == 0o600

        # 6. agy_watch option-a completed state
        watch_outbox = tmp_path / "watch-root" / "phase-loop" / "agy-outbox"
        agy_watch._record_completed_qualification(
            watch_outbox,
            identity_key="k1",
            receipt_id="a" * 64,
            release_version="1.5.16",
            binary_sha256="b" * 64,
            qualified_at=1_796_120_000,
        )
        assert (tmp_path / "watch-root" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert watch_outbox.stat().st_mode & 0o777 == 0o700
    finally:
        os.umask(old_umask)

