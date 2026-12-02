"""agent-harness#1132, plan amendment A2: the jail is qualified on first use.

Every case runs on fakes: a fake qualification and a fake pass store. No test here runs the
real falsifier qualification (the suite-wide guard in conftest fails any test that would).
"""

from __future__ import annotations

import os
import threading
import time

import pytest

from phase_loop_runtime import seat_jail, seat_uid
from phase_loop_runtime import seat_jail_autoqualify as aq
from phase_loop_runtime.seat_jail_qualification import QualificationError


@pytest.fixture(autouse=True)
def _state(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    aq._RECENT.clear()


class _Store:
    """A fake pass store and a fake qualification that records into it."""

    def __init__(self, *, passes: bool = True, delay: float = 0.0, raises=None):
        self.passed: set[str] = set()
        self.runs = 0
        self.passes, self.delay, self.raises = passes, delay, raises
        self._lock = threading.Lock()

    def verdict(self, digest):
        return (digest in self.passed, "pass" if digest in self.passed else "no_record")

    def qualify(self, leg):
        with self._lock:
            self.runs += 1
        time.sleep(self.delay)
        if self.raises is not None:
            raise self.raises
        if self.passes:
            self.passed.add(seat_jail.jail_profile_digest(leg))
            return {"result": "pass"}
        return {"result": "fail"}


def _ensure(store, **kw):
    return aq.ensure_qualified("claude", verdict=store.verdict, qualify=store.qualify, **kw)


def test_an_existing_pass_skips_the_qualification():
    store = _Store()
    store.passed.add(seat_jail.jail_profile_digest("claude"))
    assert _ensure(store) == aq.Outcome(aq.QUALIFIED) and store.runs == 0


def test_no_record_qualifies_on_first_use_then_reuses_the_pass():
    store = _Store()
    assert _ensure(store) == aq.Outcome(aq.QUALIFIED_NOW)
    assert _ensure(store) == aq.Outcome(aq.QUALIFIED) and store.runs == 1
    assert aq.recent_outcome(seat_jail.jail_profile_digest("claude")).state == aq.QUALIFIED


def test_a_failure_is_typed_cached_and_not_retried_within_its_ttl():
    store = _Store(passes=False)
    clock = [1000.0]
    first = _ensure(store, now=lambda: clock[0], retry_after_s=600)
    assert first == aq.Outcome(aq.FAILED, "falsifiers_failed") and store.runs == 1
    clock[0] += 599
    assert _ensure(store, now=lambda: clock[0], retry_after_s=600) == first
    assert store.runs == 1                                       # not retried on every seat
    clock[0] += 2
    _ensure(store, now=lambda: clock[0], retry_after_s=600)
    assert store.runs == 2                                       # retried after the TTL


@pytest.mark.parametrize("change", ["digest", "layout", "host"])
def test_a_cached_failure_is_retried_as_soon_as_the_digest_or_layout_changes(monkeypatch,
                                                                            change):
    store = _Store(passes=False)
    _ensure(store, now=lambda: 1000.0, retry_after_s=3600)
    if change == "digest":
        real = seat_jail.jail_profile_digest
        monkeypatch.setattr(seat_jail, "jail_profile_digest", lambda leg: "b" * len(real(leg)))
    elif change == "layout":
        monkeypatch.setattr(seat_jail, "falsifier_layout_identity", lambda: "another-layout")
    else:
        # A failure recorded on another host (a shared state directory) is not this host's.
        monkeypatch.setattr(seat_jail, "host_identity", lambda: "another-host")
    _ensure(store, now=lambda: 1001.0, retry_after_s=3600)
    assert store.runs == 2


def test_concurrent_first_use_runs_the_qualification_once():
    store = _Store(delay=0.5)
    outcomes: list[aq.Outcome] = []
    threads = [threading.Thread(target=lambda: outcomes.append(_ensure(store)))
               for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert store.runs == 1
    assert len(outcomes) == 4 and all(o.qualified for o in outcomes)
    assert all(o.state == aq.QUALIFIED_NOW for o in outcomes)   # the waiters see it as new


@pytest.mark.parametrize("exc, reason", [
    (QualificationError(seat_uid.PREREQUISITE), "prerequisite_missing"),
    (QualificationError("egress isolation unavailable"), "prerequisite_missing"),
    (QualificationError("no /etc/machine-id: this host has no identity"), "prerequisite_missing"),
    (QualificationError("/x must be a directory you own ...; no pass recorded"), "store_unsafe"),
    (QualificationError("sentinel never became ready: {}"), "falsifiers_failed"),
    (QualificationError("probe failed to run: setpriv: setresuid failed: Operation not permitted"),
     "uid_switch_denied"),
    (QualificationError("probe failed to run: setpriv: setresgid failed: Operation not permitted"),
     "uid_switch_denied"),
    (TimeoutError("run"), "timeout"),
    (RuntimeError("boom"), "error"),
])
def test_a_qualification_that_cannot_run_falls_back_with_a_typed_reason(exc, reason):
    outcome = _ensure(_Store(raises=exc))
    assert outcome == aq.Outcome(aq.FAILED, reason)
    assert aq.REASON_FIXES[reason]


@pytest.mark.parametrize("why, reason", [("store_unsafe:group_writable:/s", "store_unsafe"),
                                         ("error:ValueError", "error")])
def test_a_store_a_run_cannot_fix_is_reported_without_a_run_or_a_cache(why, reason):
    store = _Store()
    store.verdict = lambda digest: (False, why)
    assert _ensure(store) == aq.Outcome(aq.FAILED, reason)
    assert store.runs == 0
    digest = seat_jail.jail_profile_digest("claude")
    assert aq.cached_failure(digest, now=time.time(), retry_after_s=3600) is None


def test_a_held_lock_times_out_typed_and_uncached():
    import fcntl

    store = _Store()
    aq._private_dirs(seat_jail.state_home(), aq._state_dir())
    holder = os.open(aq.lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        assert _ensure(store, lock_wait_s=0.3) == aq.Outcome(aq.FAILED, "timeout")
    finally:
        os.close(holder)
    assert store.runs == 0
    assert _ensure(store) == aq.Outcome(aq.QUALIFIED_NOW)       # the timeout was not cached


@pytest.mark.parametrize("value, expected", [
    ("", aq.DEFAULT_RETRY_S), ("60", 60.0), ("0", 0.0), ("-1", aq.DEFAULT_RETRY_S),
    ("soon", aq.DEFAULT_RETRY_S)])
def test_the_retry_ttl_is_configurable(value, expected):
    assert aq.retry_s({aq.RETRY_ENV: value}) == expected


def test_the_suite_never_runs_a_real_first_use_qualification():
    # The conftest guard replaces the real qualification for every test.
    with pytest.raises(pytest.fail.Exception):
        aq._default_qualify("claude")


def test_a_qualifier_that_reports_a_pass_but_records_none_is_a_failure():
    # Only a recorded pass jails a seat: the qualifier's own word is not one.
    store = _Store()
    outcome = aq.ensure_qualified("claude", verdict=store.verdict,
                                  qualify=lambda leg: {"result": "pass"})
    assert outcome == aq.Outcome(aq.FAILED, "error") and not outcome.qualified


def test_private_dir_refusal_is_typed_persisted_and_reloaded_from_cache():
    # agent-harness#1287: SeatSandboxRefused("private directory owner or mode") gets a typed
    # reason, actionable chmod 700 fix, and persisted refusal metadata in the failure cache.
    import json

    exc = seat_jail.SeatSandboxRefused(
        seat_jail.refused("identity"), "private directory owner or mode",
    )
    clock = [2000.0]
    store = _Store(raises=exc)
    first = _ensure(store, now=lambda: clock[0], retry_after_s=3600)
    assert first == aq.Outcome(aq.FAILED, "private_dir_unsafe")
    assert first.exception_class == "SeatSandboxRefused"
    assert first.refusal_code == "seat_sandbox_refused:identity"
    assert first.refusal_message == "private directory owner or mode"
    assert "chmod 700 /tmp/phase-loop-<uid>" in aq.fix_for("private_dir_unsafe")
    assert aq.format_reason(first) == (
        "private_dir_unsafe (SeatSandboxRefused: private directory owner or mode)"
    )

    digest = seat_jail.jail_profile_digest("claude")
    record_path = aq.failure_dir() / f"{digest}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["reason"] == "private_dir_unsafe"
    assert record["exception_class"] == "SeatSandboxRefused"
    assert record["refusal_code"] == "seat_sandbox_refused:identity"
    assert record["refusal_message"] == "private directory owner or mode"

    # Reload from the on-disk failure cache in a fresh in-memory state.
    aq._RECENT.clear()
    clock[0] += 10.0
    second = _ensure(store, now=lambda: clock[0], retry_after_s=3600)
    assert store.runs == 1
    assert second == aq.Outcome(aq.FAILED, "private_dir_unsafe")
    assert second.exception_class == "SeatSandboxRefused"
    assert second.refusal_code == "seat_sandbox_refused:identity"
    assert second.refusal_message == "private directory owner or mode"


@pytest.mark.parametrize("exc, expected_reason, expected_msg", [
    (
        seat_jail.SeatSandboxRefused(seat_jail.refused("pass_store_unsafe")),
        "store_unsafe",
        None,
    ),
    (
        seat_jail.SeatSandboxRefused(
            seat_jail.refused("identity"), "writable private directory ancestor",
        ),
        "private_dir_unsafe",
        "writable private directory ancestor",
    ),
    (
        seat_jail.SeatSandboxRefused(
            seat_jail.refused("identity"),
            "OSError: '/home/alice/my secret dir' token=sk-live-secret",
        ),
        "sandbox_refused",
        None,
    ),
    (
        seat_jail.SeatSandboxRefused(seat_jail.refused("stage_not_private")),
        "sandbox_refused",
        None,
    ),
])
def test_sandbox_refused_variants_only_allowlist_approved_messages(
        exc, expected_reason, expected_msg):
    import json

    outcome = _ensure(_Store(raises=exc), now=lambda: 3000.0, retry_after_s=3600)
    assert outcome == aq.Outcome(aq.FAILED, expected_reason)
    assert outcome.exception_class == "SeatSandboxRefused"
    assert outcome.refusal_code == exc.code
    assert outcome.refusal_message == expected_msg
    assert aq.REASON_FIXES[expected_reason]
    digest = seat_jail.jail_profile_digest("claude")
    raw = (aq.failure_dir() / f"{digest}.json").read_text(encoding="utf-8")
    record = json.loads(raw)
    assert record["refusal_code"] == exc.code
    assert "/home/alice" not in raw and "sk-live-secret" not in raw
    if expected_msg is None:
        assert "refusal_message" not in record
        assert aq.format_reason(outcome) == f"{expected_reason} (SeatSandboxRefused: {exc.code})"
    else:
        assert record["refusal_message"] == expected_msg
        assert aq.format_reason(outcome) == f"{expected_reason} (SeatSandboxRefused: {expected_msg})"


def test_cached_failure_readback_drops_unapproved_refusal_message():
    import json

    digest = seat_jail.jail_profile_digest("claude")
    aq._private_dirs(seat_jail.state_home(), aq._state_dir(), aq.failure_dir())
    (aq.failure_dir() / f"{digest}.json").write_text(json.dumps({
        "schema": aq._SCHEMA,
        "profile_digest": digest,
        "reason": "sandbox_refused",
        "exception_class": "SeatSandboxRefused",
        "refusal_code": "seat_sandbox_refused:identity",
        "refusal_message": "OSError: '/home/alice/my secret dir' token=sk-live-secret",
        "failed_at": 5500.0,
        "host_identity": seat_jail.host_identity(),
        "falsifier_layout": seat_jail.falsifier_layout_identity(),
    }), encoding="utf-8")
    outcome = _ensure(_Store(), now=lambda: 5510.0, retry_after_s=3600)
    assert outcome == aq.Outcome(aq.FAILED, "sandbox_refused")
    assert outcome.refusal_code == "seat_sandbox_refused:identity"
    assert outcome.refusal_message is None
    assert aq.format_reason(outcome) == (
        "sandbox_refused (SeatSandboxRefused: seat_sandbox_refused:identity)"
    )


def test_generic_exception_persists_class_only_and_never_message():
    # agent-harness#1287: persist exception_class without leaking arbitrary exception text.
    import json

    store = _Store(raises=RuntimeError("token=shh /home/alice/private"))
    outcome = _ensure(store, now=lambda: 4000.0, retry_after_s=3600)
    assert outcome == aq.Outcome(aq.FAILED, "error")
    assert outcome.exception_class == "RuntimeError"
    assert outcome.refusal_code is None
    assert outcome.refusal_message is None
    assert aq.format_reason(outcome) == "error (RuntimeError)"

    digest = seat_jail.jail_profile_digest("claude")
    raw = (aq.failure_dir() / f"{digest}.json").read_text(encoding="utf-8")
    record = json.loads(raw)
    assert record["exception_class"] == "RuntimeError"
    assert "refusal_code" not in record and "refusal_message" not in record
    assert "token=shh" not in raw and "/home/alice/private" not in raw


def test_legacy_v1_failure_record_without_diagnostic_fields_still_loads():
    import json

    digest = seat_jail.jail_profile_digest("claude")
    aq._private_dirs(seat_jail.state_home(), aq._state_dir(), aq.failure_dir())
    (aq.failure_dir() / f"{digest}.json").write_text(json.dumps({
        "schema": aq._SCHEMA,
        "profile_digest": digest,
        "reason": "error",
        "failed_at": 5000.0,
        "host_identity": seat_jail.host_identity(),
        "falsifier_layout": seat_jail.falsifier_layout_identity(),
    }), encoding="utf-8")
    assert aq.cached_failure(digest, now=5010.0, retry_after_s=3600) == "error"
    outcome = _ensure(_Store(), now=lambda: 5010.0, retry_after_s=3600)
    assert outcome == aq.Outcome(aq.FAILED, "error")
    assert outcome.exception_class is None
    assert aq.format_reason(outcome) == "error"


def test_cached_failure_reassembles_short_reads_and_rejects_non_finite_and_cleans_up_temp(
        monkeypatch):
    import os

    digest = seat_jail.jail_profile_digest("claude")
    aq._private_dirs(seat_jail.state_home(), aq._state_dir(), aq.failure_dir())
    path = aq.failure_dir() / f"{digest}.json"
    valid_bytes = (
        '{"falsifier_layout": "' + seat_jail.falsifier_layout_identity()
        + '", "failed_at": 5000.0, "host_identity": "' + seat_jail.host_identity()
        + '", "profile_digest": "' + digest
        + '", "reason": "error", "schema": "' + aq._SCHEMA + '"}'
    ).encode("utf-8")
    path.write_bytes(valid_bytes)

    real_read = os.read
    monkeypatch.setattr(aq.os, "read", lambda fd, n: real_read(fd, min(n, 4)))
    assert aq.cached_failure(digest, now=5010.0, retry_after_s=3600) == "error"
    monkeypatch.setattr(aq.os, "read", real_read)

    for bad_failed_at in ("NaN", "Infinity", "1e400"):
        path.write_bytes(valid_bytes.replace(b"5000.0", bad_failed_at.encode("ascii")))
        assert aq.cached_failure(digest, now=999999.0, retry_after_s=1.0) is None

    path.write_bytes(valid_bytes.replace(b'"reason": "error"', b'"reason": "error", "reason": "error"'))
    assert aq.cached_failure(digest, now=5010.0, retry_after_s=3600) is None
    path.unlink()

    # Non-finite now must not write any record or leak temp files.
    aq._record_failure(digest, "error", float("nan"))
    assert list(aq.failure_dir().iterdir()) == []

    # A failed os.replace cleans up its temp file so subsequent writes succeed.
    real_replace = os.replace
    monkeypatch.setattr(aq.os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("boom")))
    aq._record_failure(digest, "error", 5000.0)
    assert list(aq.failure_dir().iterdir()) == []
    monkeypatch.setattr(aq.os, "replace", real_replace)
    aq._record_failure(digest, "error", 5000.0)
    assert aq.cached_failure(digest, now=5010.0, retry_after_s=3600) == "error"
