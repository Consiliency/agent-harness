"""Offline tests for Option A Stage 3B: fleet-wide durable qualification spend
ledger (<=4/version, <=15/UTC day), cross-midnight partial progress resume,
terminal version-budget refusal, and durable sign-in expiry deduplication.

Zero network calls and zero live/credentialed vendor requests.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from phase_loop_runtime import seat_qualification_ledger as sql

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64


def _ident(release_version: str = "1.0.97", binary_sha256: str = HEX_A) -> sql.QualificationRunIdentity:
    return sql.QualificationRunIdentity(
        vendor="grok",
        release_version=release_version,
        binary_sha256=binary_sha256,
        policy_version="v1",
        policy_context_digest="sha256:" + HEX_A,
        launch_digest="sha256:" + HEX_B,
        argv_digest="sha256:" + HEX_C,
        compatibility_digest="sha256:" + HEX_A,
    )


def test_planned_probes_connection_failure_retry_and_non_retryable_refusal(tmp_path: Path) -> None:
    clock = [int(datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp())]
    ledger = sql.QualificationSpendLedger(tmp_path / "spend.json", now_fn=lambda: clock[0])
    ident = _ident("1.0.97", HEX_A)

    # 1. Pilot passes (1/4 version, 1/15 day).
    r1 = ledger.reserve_next_step(ident)
    assert r1.admitted and r1.step == "pilot" and r1.version_charges == 1 and r1.used_today == 1
    assert r1.reservation_id is not None
    # Overlapping in-flight reservation refuses — including with a CHANGED identity —
    # WITHOUT discarding the active probe's progress so settlement still succeeds cleanly.
    r_dup = ledger.reserve_next_step(ident)
    assert not r_dup.admitted and r_dup.reason == "reservation_already_in_flight"
    r_changed = ledger.reserve_next_step(_ident("1.0.97", HEX_C))
    assert not r_changed.admitted and r_changed.reason == "reservation_already_in_flight"
    ledger.record_step_outcome(r1.reservation_id, outcome="passed", observed_tools=["read_file"])

    # 2. Planted hits proxy-proven connection_failure (2/4 version, 2/15 day).
    r2 = ledger.reserve_next_step(ident)
    assert r2.admitted and r2.step == "planted" and r2.version_charges == 2
    assert r2.reservation_id is not None
    ledger.record_step_outcome(r2.reservation_id, outcome="connection_failure")

    # Non-retry call on already-attempted step refuses; explicit retry succeeds (3/4 version).
    r2_no_flag = ledger.reserve_next_step(ident, is_retry=False)
    assert not r2_no_flag.admitted and r2_no_flag.reason == "retry_flag_required"

    r2_retry = ledger.reserve_next_step(ident, is_retry=True)
    assert r2_retry.admitted and r2_retry.step == "planted" and r2_retry.version_charges == 3
    assert r2_retry.reservation_id is not None
    ledger.record_step_outcome(r2_retry.reservation_id, outcome="passed", observed_tools=["read_file"])

    # 3. Confirm passes (4/4 version, 4/15 day), completing all planned probes!
    r3 = ledger.reserve_next_step(ident)
    assert r3.admitted and r3.step == "confirm" and r3.version_charges == 4
    assert r3.reservation_id is not None
    ledger.record_step_outcome(r3.reservation_id, outcome="passed", observed_tools=["read_file"])

    done = ledger.reserve_next_step(ident)
    assert not done.admitted and done.state == "already_completed"

    # 4. Non-connection failure (e.g. tool_surface_mismatch or http_5xx) MUST NOT consume the 4th retry!
    ident_bad = _ident("1.0.98", HEX_B)
    b1 = ledger.reserve_next_step(ident_bad)
    assert b1.admitted and b1.step == "pilot" and b1.reservation_id is not None
    ledger.record_step_outcome(b1.reservation_id, outcome="tool_surface_mismatch")
    b_retry = ledger.reserve_next_step(ident_bad, is_retry=True)
    assert not b_retry.admitted and b_retry.reason == "retry_not_eligible"
    b_plain = ledger.reserve_next_step(ident_bad, is_retry=False)
    assert not b_plain.admitted and b_plain.reason == "non_retryable_step_failure"


def test_fresh_shortage_mid_version_cross_midnight_resume_and_digest_churn(tmp_path: Path) -> None:
    clock = [int(datetime(2026, 12, 1, 23, 50, 0, tzinfo=timezone.utc).timestamp())]
    # Use daily cap=4 to exercise fresh shortage (<3) & mid-version deferral at 4/4 cleanly.
    ledger = sql.QualificationSpendLedger(
        tmp_path / "spend-cap.json",
        max_per_version=4,
        max_per_utc_day=4,
        now_fn=lambda: clock[0],
    )

    # Spend 3/4 today on version 1.0.95 (leaving only 1/4 daily remaining).
    v95 = _ident("1.0.95", HEX_A)
    for expected_step in ("pilot", "planted", "confirm"):
        r = ledger.reserve_next_step(v95)
        assert r.admitted and r.step == expected_step and r.reservation_id is not None
        ledger.record_step_outcome(r.reservation_id, outcome="passed")

    # Fresh version 1.0.96 needs 3 planned probes, but remaining_daily == 1 < 3 -> immediate deferral!
    v96 = _ident("1.0.96", HEX_B)
    def1 = ledger.reserve_next_step(v96)
    assert not def1.admitted and def1.state == "daily_cap_deferred"
    assert def1.reason == "fresh_version_daily_cap_shortage"
    assert def1.next_utc_reset_at == "2026-12-02T00:00:00Z"
    assert def1.owner_notice is not None and def1.owner_notice["used_today"] == 3
    # Repeated deferral on same UTC day deduplicates the owner notice.
    def1_dup = ledger.reserve_next_step(v96)
    assert not def1_dup.admitted and def1_dup.owner_notice is None

    # Advance past UTC midnight -> daily cap resets to 0/4; start v96 and hit mid-version cap at 4/4!
    clock[0] = int(datetime(2026, 12, 2, 0, 5, 0, tzinfo=timezone.utc).timestamp())
    # Spend 2 units on v94 first so only 2 daily slots remain? Wait: fresh v96 needs 3 slots; spend 1 on v94 -> 3 remain.
    # Start v96: pilot (1), planted -> connection_failure (2), retry planted (3) -> now 3/4 used today!
    # Wait: use a fresh ledger with daily_cap=3 to test mid-version retry blocked at 3/3 cleanly.
    ledger2 = sql.QualificationSpendLedger(
        tmp_path / "spend-mid.json",
        max_per_version=4,
        max_per_utc_day=3,
        now_fn=lambda: clock[0],
    )
    p1 = ledger2.reserve_next_step(v96)
    assert p1.admitted and p1.step == "pilot" and p1.reservation_id is not None
    ledger2.record_step_outcome(p1.reservation_id, outcome="passed")
    p2 = ledger2.reserve_next_step(v96)
    assert p2.admitted and p2.step == "planted" and p2.reservation_id is not None
    ledger2.record_step_outcome(p2.reservation_id, outcome="passed")
    p3 = ledger2.reserve_next_step(v96)
    assert p3.admitted and p3.step == "confirm" and p3.reservation_id is not None
    ledger2.record_step_outcome(p3.reservation_id, outcome="connection_failure")
    # Daily cap is now 3/3! Retry of confirm MUST defer with owner notice, preserving completed steps!
    blocked_retry = ledger2.reserve_next_step(v96, is_retry=True)
    assert not blocked_retry.admitted and blocked_retry.state == "daily_cap_deferred"
    assert blocked_retry.owner_notice is not None
    assert blocked_retry.owner_notice["used_today"] == 3 and blocked_retry.owner_notice["version_charges"] == 3
    assert blocked_retry.next_utc_reset_at == "2026-12-03T00:00:00Z"

    # Cross UTC midnight -> resume confirm retry ONLY if preconditions & identity still match!
    clock[0] = int(datetime(2026, 12, 3, 0, 1, 0, tzinfo=timezone.utc).timestamp())
    bad_precond = ledger2.reserve_next_step(v96, is_retry=True, revocation_fresh=False)
    assert not bad_precond.admitted and bad_precond.state == "resume_precondition_failed"

    resumed = ledger2.reserve_next_step(v96, is_retry=True)
    assert resumed.admitted and resumed.step == "confirm" and resumed.version_charges == 4 and resumed.used_today == 1
    assert resumed.reservation_id is not None
    ledger2.record_step_outcome(resumed.reservation_id, outcome="passed")

    # Digest churn on the SAME canonical release_version NEVER resets per-version charges (still 4/4 -> exhausted)!
    v96_repackaged = _ident("1.0.96", HEX_C)
    exhausted = ledger2.reserve_next_step(v96_repackaged)
    assert not exhausted.admitted and exhausted.state == "version_budget_exhausted"
    assert exhausted.owner_notice is not None
    assert exhausted.version_charges == 4


def test_signin_expiry_deduplication_and_malformed_keying(tmp_path: Path) -> None:
    clock = [1_900_000_000]
    dedup = sql.SignInExpiryDeduplicator(tmp_path / "signin-notices.json", margin_s=300, now_fn=lambda: clock[0])
    principal = "sha256:" + HEX_A

    # Valid expiry outside margin passes without notice.
    ok = dedup.check_and_record(
        vendor="grok",
        credential_principal_id=principal,
        expires_at=clock[0] + 3600,
        auth_inode=101,
        auth_mtime_ns=1_000_000_000,
    )
    assert ok.valid is True and ok.emit_owner_notice is False

    # Within margin (200s <= 300s) fails closed and emits exactly ONE notice for epoch:<expires_at>.
    exp = clock[0] + 200
    d1 = dedup.check_and_record(
        vendor="grok",
        credential_principal_id=principal,
        expires_at=exp,
        auth_inode=101,
        auth_mtime_ns=1_000_000_000,
        boundary="pre_forward",
    )
    assert d1.valid is False and d1.code == "grok_seat_token_expired"
    assert d1.expiry_key == f"epoch:{exp}"
    assert d1.emit_owner_notice is True and d1.owner_notice is not None

    # Repeated check at pre_retry for same expiry_key suppresses duplicate notice.
    d2 = dedup.check_and_record(
        vendor="grok",
        credential_principal_id=principal,
        expires_at=exp,
        auth_inode=101,
        auth_mtime_ns=1_000_000_000,
        boundary="pre_retry",
    )
    assert d2.valid is False and d2.emit_owner_notice is False

    # Malformed/missing expiry keys by malformed:<inode>:<mtime_ns> and deduplicates cleanly.
    m1 = dedup.check_and_record(
        vendor="grok",
        credential_principal_id=principal,
        expires_at=None,
        auth_inode=202,
        auth_mtime_ns=5_555_000_000,
        boundary="pre_staging",
    )
    assert m1.valid is False and m1.code == "grok_seat_credential_refused"
    assert m1.expiry_key == "malformed:202:5555000000"
    assert m1.emit_owner_notice is True

    m2 = dedup.check_and_record(
        vendor="grok",
        credential_principal_id=principal,
        expires_at=None,
        auth_inode=202,
        auth_mtime_ns=5_555_000_000,
        boundary="pre_forward",
    )
    assert m2.valid is False and m2.emit_owner_notice is False


def test_canonical_version_lock_clock_identity_change_and_dir_fsync_propagation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Noncanonical release versions and trailing newlines MUST be rejected.
    for bad_ver in ("01.0.97", "1.0.97\n", "1.00.97", "1.0.097", "١.0.97", "v1.0.97"):
        with pytest.raises(sql.SpendLedgerError) as exc_info:
            _ident(bad_ver, HEX_A).validate()
        assert exc_info.value.code == "identity_invalid"
    with pytest.raises(sql.SpendLedgerError) as exc_info:
        _ident("1.0.97", HEX_A + "\n").validate()
    assert exc_info.value.code == "identity_invalid"

    # 2. Identity change after tool_surface_mismatch MUST NOT bypass retry restriction or spend the 4th unit.
    clock = [int(datetime(2026, 12, 1, 23, 59, 59, tzinfo=timezone.utc).timestamp())]
    ledger = sql.QualificationSpendLedger(tmp_path / "spend-ident.json", now_fn=lambda: clock[0])
    v_a = _ident("1.0.97", HEX_A)
    v_b = _ident("1.0.97", HEX_B)
    r1 = ledger.reserve_next_step(v_a)
    assert r1.admitted and r1.reservation_id is not None
    ledger.record_step_outcome(r1.reservation_id, outcome="tool_surface_mismatch")
    refused = ledger.reserve_next_step(v_b)
    assert not refused.admitted and refused.state == "retry_refused"
    assert refused.reason == "non_retryable_version_failure"
    assert refused.version_charges == 1

    # Also after a clean pilot pass, a refused changed-identity call (e.g. inactive binary)
    # MUST NOT destroy the valid resumable progress for v99_a, whereas a precondition-valid
    # changed-identity call refuses version_budget_exhausted without spending the 4th retry unit.
    v99_a = _ident("1.0.99", HEX_A)
    v99_b = _ident("1.0.99", HEX_B)
    p1 = ledger.reserve_next_step(v99_a)
    assert p1.admitted and p1.reservation_id is not None
    ledger.record_step_outcome(p1.reservation_id, outcome="passed")
    bad_other = ledger.reserve_next_step(v99_b, active_binary_matches=False)
    assert not bad_other.admitted and bad_other.state == "precondition_refused"
    # v99_a's progress survived intact -> planted is still admitted cleanly!
    p2 = ledger.reserve_next_step(v99_a)
    assert p2.admitted and p2.step == "planted" and p2.reservation_id is not None
    ledger.record_step_outcome(p2.reservation_id, outcome="passed")
    # Now a precondition-valid changed-identity request cannot spend remaining budget on 3 probes.
    ex = ledger.reserve_next_step(v99_b)
    assert not ex.admitted and ex.state == "version_budget_exhausted"
    assert ex.version_charges == 2

    # 3. Accounting date MUST be sampled AFTER acquiring the exclusive lock.
    orig_acquire = ledger._acquire_lock

    def _acquire_crossing_midnight() -> int:
        fd = orig_acquire()
        clock[0] = int(datetime(2026, 12, 2, 0, 0, 5, tzinfo=timezone.utc).timestamp())
        return fd

    monkeypatch.setattr(ledger, "_acquire_lock", _acquire_crossing_midnight)
    v100 = _ident("1.0.100", HEX_A)
    r_mid = ledger.reserve_next_step(v100)
    assert r_mid.admitted and r_mid.used_today == 1
    assert r_mid.next_utc_reset_at == "2026-12-03T00:00:00Z"
    snap = ledger.snapshot()
    assert snap["daily_charges"].get("grok:2026-12-02") == 1
    assert snap["daily_charges"].get("grok:2026-12-01") == 3

    # 4. _fsync_dir MUST propagate os.open failures on POSIX rather than silently succeeding.
    real_open = os.open

    def _fail_dir_open(path: str, flags: int, *args: object, **kwargs: object) -> int:
        if path == os.fspath(tmp_path):
            raise OSError("EMFILE: too many open files")
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", _fail_dir_open)
    with pytest.raises(OSError, match="EMFILE"):
        sql._fsync_dir(tmp_path)

    # 5. Newly created parent/ancestor directories MUST be fsynced before admitting spend.
    monkeypatch.setattr(os, "open", real_open)
    fsynced_dirs: list[Path] = []
    real_fsync_dir = sql._fsync_dir

    def _spy_fsync_dir(directory: Path) -> None:
        fsynced_dirs.append(directory)
        real_fsync_dir(directory)

    monkeypatch.setattr(sql, "_fsync_dir", _spy_fsync_dir)
    nested_dir = tmp_path / "nested-a" / "nested-b"
    sql.QualificationSpendLedger(nested_dir / "spend.json", now_fn=lambda: clock[0])
    assert tmp_path.resolve() in {p.resolve() for p in fsynced_dirs}
    assert (tmp_path / "nested-a").resolve() in {p.resolve() for p in fsynced_dirs}
    assert nested_dir.resolve() in {p.resolve() for p in fsynced_dirs}

    # 6. Retry after a failed _fsync_dir on an already-created ancestor MUST still fsync its parent!
    retry_dir = tmp_path / "retry-a" / "retry-b"
    fail_once = {"failed": False}
    retry_fsyncs: list[Path] = []

    def _fail_first_parent_fsync(directory: Path) -> None:
        if directory.resolve() == tmp_path.resolve() and not fail_once["failed"]:
            fail_once["failed"] = True
            raise OSError("transient EIO")
        retry_fsyncs.append(directory.resolve())
        real_fsync_dir(directory)

    monkeypatch.setattr(sql, "_fsync_dir", _fail_first_parent_fsync)
    with pytest.raises(OSError, match="transient EIO"):
        sql.QualificationSpendLedger(retry_dir / "spend.json", now_fn=lambda: clock[0])
    assert retry_dir.exists()
    retry_fsyncs.clear()
    # Second attempt succeeds and MUST still fsync tmp_path (parent of retry-a)!
    sql.QualificationSpendLedger(retry_dir / "spend.json", now_fn=lambda: clock[0])
    assert tmp_path.resolve() in retry_fsyncs
    assert (tmp_path / "retry-a").resolve() in retry_fsyncs
    assert retry_dir.resolve() in retry_fsyncs


def test_spend_ledger_and_notice_store_fail_closed_on_symlinks_corrupt_bytes_and_bool_caps(
    tmp_path: Path,
) -> None:
    # 1. Bool caps are rejected strictly.
    with pytest.raises(sql.SpendLedgerError) as bad_day:
        sql.QualificationSpendLedger(tmp_path / "bool_day" / "spend.json", max_per_utc_day=True)  # type: ignore[arg-type]
    assert bad_day.value.code == "cap_invalid"
    with pytest.raises(sql.SpendLedgerError) as bad_ver:
        sql.QualificationSpendLedger(tmp_path / "bool_ver" / "spend.json", max_per_version=True)  # type: ignore[arg-type]
    assert bad_ver.value.code == "cap_invalid"

    # 2. Dangling symlink and non-UTF8 bytes fail closed as SpendLedgerError("ledger_corrupt").
    dangling_dir = tmp_path / "dangling"
    dangling_dir.mkdir(mode=0o700)
    dangling_path = dangling_dir / "spend.json"
    dangling_path.symlink_to(tmp_path / "nonexistent-target.json")
    ledger_dangling = sql.QualificationSpendLedger(dangling_path)
    with pytest.raises(sql.SpendLedgerError) as dangling_err:
        ledger_dangling.snapshot()
    assert dangling_err.value.code == "ledger_corrupt"

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir(mode=0o700)
    corrupt_path = corrupt_dir / "spend.json"
    corrupt_path.write_bytes(b"\xff\xfe\xfd")
    corrupt_path.chmod(0o600)
    ledger_corrupt = sql.QualificationSpendLedger(corrupt_path)
    with pytest.raises(sql.SpendLedgerError) as corrupt_err:
        ledger_corrupt.snapshot()
    assert corrupt_err.value.code == "ledger_corrupt"

    # 3. SignInExpiryDeduplicator dangling symlink, non-UTF8 bytes & bool margin fail closed.
    with pytest.raises(sql.SpendLedgerError) as bad_margin:
        sql.SignInExpiryDeduplicator(tmp_path / "bool_margin" / "notices.json", margin_s=True)  # type: ignore[arg-type]
    assert bad_margin.value.code == "margin_invalid"

    ns_dir = tmp_path / "notice_dangling"
    ns_dir.mkdir(mode=0o700)
    ns_dangling = ns_dir / "notices.json"
    ns_dangling.symlink_to(tmp_path / "missing-notice.json")
    store_dangling = sql.SignInExpiryDeduplicator(ns_dangling, now_fn=lambda: 200)
    with pytest.raises(sql.SpendLedgerError) as ns_err:
        store_dangling.check_and_record(
            vendor="grok",
            credential_principal_id="acct-1",
            expires_at=100,
            auth_inode=1,
            auth_mtime_ns=2,
        )
    assert ns_err.value.code == "notice_store_corrupt"

    ns_bad = ns_dir / "notices_bad.json"
    ns_bad.write_bytes(b"\xff\xfe\xfd")
    ns_bad.chmod(0o600)
    store_bad = sql.SignInExpiryDeduplicator(ns_bad, now_fn=lambda: 200)
    with pytest.raises(sql.SpendLedgerError) as ns_bad_err:
        store_bad.check_and_record(
            vendor="grok",
            credential_principal_id="acct-1",
            expires_at=100,
            auth_inode=1,
            auth_mtime_ns=2,
        )
    assert ns_bad_err.value.code == "notice_store_corrupt"


def test_spend_ledger_strict_json_bounded_read_and_non_regular_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_dir = tmp_path / "strict"
    store_dir.mkdir(mode=0o700)

    nan_path = store_dir / "nan.json"
    nan_path.write_text('{"schema": "qualification_spend_ledger.v1", "v": NaN}\n', encoding="utf-8")
    nan_path.chmod(0o600)
    with pytest.raises(sql.SpendLedgerError) as err:
        sql._read_private_json_no_follow(nan_path)
    assert err.value.code == "ledger_corrupt"

    dup_path = store_dir / "dup.json"
    dup_path.write_text('{"schema": "a", "schema": "b"}\n', encoding="utf-8")
    dup_path.chmod(0o600)
    with pytest.raises(sql.SpendLedgerError) as err:
        sql._read_private_json_no_follow(dup_path)
    assert err.value.code == "ledger_corrupt"

    big_path = store_dir / "big.json"
    big_path.write_text('{"a": "' + ("x" * 128) + '"}\n', encoding="utf-8")
    big_path.chmod(0o600)
    monkeypatch.setattr(sql, "_MAX_LEDGER_BYTES", 64)
    with pytest.raises(sql.SpendLedgerError) as err:
        sql._read_private_json_no_follow(big_path)
    assert err.value.code == "ledger_corrupt"
    monkeypatch.undo()

    if hasattr(os, "mkfifo"):
        fifo_path = store_dir / "fifo.json"
        os.mkfifo(fifo_path, 0o600)
        with pytest.raises(sql.SpendLedgerError) as err:
            sql._read_private_json_no_follow(fifo_path)
        assert err.value.code == "ledger_corrupt"

    with pytest.raises(ValueError):
        sql._atomic_write_private_json(store_dir / "out.json", {"bad": float("nan")})
    assert not (store_dir / "out.json").exists()
