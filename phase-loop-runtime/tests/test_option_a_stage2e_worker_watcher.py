"""Offline tests for Option A Stage 2E: multi-user SO_PEERCRED qualification
worker, managed cgroup recovery, shared-compute headroom gating, non-circular
launch predicates, authoritative release channels, shared 1-2m conditional
watcher, and dotfiles_selector_event.v1 consumer.

Zero network calls and zero live/credentialed vendor launches.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import stat
from pathlib import Path

import pytest

from phase_loop_runtime import seat_qualify_worker as sqw
from phase_loop_runtime import seat_release_watcher as srw

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64


def test_so_peercred_socket_fixed_interface_and_deduplication(tmp_path: Path) -> None:
    state_dir = tmp_path / "worker-state"
    sock_path = tmp_path / "run" / "seat-qualify.sock"
    svc = sqw.QualificationWorkerService(
        state_dir=state_dir,
        socket_path=sock_path,
        host_identity="dev0",
    )
    svc.start(socket_mode=0o600)
    try:
        assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(sock_path.stat().st_mode) == 0o600

        # Valid fixed-interface claim submission succeeds and deduplicates cleanly.
        payload = sqw.ClaimSubmission("grok", "1.0.97", mode="offline_preflight").to_payload()
        resp1 = sqw.submit_claim_over_socket(sock_path, payload)
        assert resp1["status"] == "queued"
        assert resp1["record"]["submitted_by"]["uid"] == os.geteuid()
        assert resp1["record"]["submitted_by"]["pid"] == os.getpid()

        resp2 = sqw.submit_claim_over_socket(sock_path, payload)
        assert resp2["status"] == "duplicate"
        assert resp2["queue_id"] == resp1["queue_id"]

        # Any caller-controlled override (executable_path, env, credential_path, proxy_url, signer) refuses.
        for bad_key in ("executable_path", "env", "credential_path", "proxy_url", "signer"):
            tampered = dict(payload)
            tampered[bad_key] = "/tmp/override"
            resp = sqw.submit_claim_over_socket(sock_path, tampered)
            assert resp["status"] == "refused"
            assert resp["code"] == "caller_override_forbidden"

        # A 5,000-digit integer (ValueError in json.loads) returns submission_invalid WITHOUT killing the listener.
        import socket as _socket

        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as raw_sock:
            raw_sock.settimeout(5.0)
            raw_sock.connect(os.fspath(sock_path))
            raw_sock.sendall(b'{"x": ' + (b"9" * 5000) + b"}\n")
            raw_sock.shutdown(_socket.SHUT_WR)
            raw_resp = b""
            while True:
                chunk = raw_sock.recv(4096)
                if not chunk:
                    break
                raw_resp += chunk
        import json as _json

        bad_int_resp = _json.loads(raw_resp.decode("utf-8"))
        assert bad_int_resp["status"] == "refused"
        assert bad_int_resp["code"] == "submission_invalid"
        # Listener MUST still be alive for subsequent valid requests.
        after_bad_int = sqw.submit_claim_over_socket(sock_path, payload)
        assert after_bad_int["status"] == "duplicate"

        # Starting a second service instance on the same socket path MUST refuse without clobbering the live socket.
        dup_svc = sqw.QualificationWorkerService(
            state_dir=state_dir,
            socket_path=sock_path,
            host_identity="dev0",
        )
        with pytest.raises(sqw.WorkerBoundaryError, match="worker_already_running"):
            dup_svc.start(socket_mode=0o600)
        dup_svc.stop()
        assert sock_path.exists()
        still_alive = sqw.submit_claim_over_socket(sock_path, payload)
        assert still_alive["status"] == "duplicate"

        # A transient fsync/write failure cleans up its temp file so subsequent retry succeeds cleanly.
        orig_fsync = os.fsync
        fail_once = [True]

        def _flaky_fsync(fd: int) -> None:
            if fail_once[0]:
                fail_once[0] = False
                raise OSError("ENOSPC simulated")
            orig_fsync(fd)

        target_tmp_test = state_dir / "transient.json"
        import unittest.mock as _mock

        with _mock.patch.object(os, "fsync", side_effect=_flaky_fsync):
            with pytest.raises(OSError, match="ENOSPC simulated"):
                sqw._atomic_write_private_json(target_tmp_test, {"k": 1})
        assert list(state_dir.glob(".*.tmp")) == []
        sqw._atomic_write_private_json(target_tmp_test, {"k": 2})
        assert _json.loads(target_tmp_test.read_text(encoding="utf-8")) == {"k": 2}

        # Unauthorized peer UID is refused before parsing payload.
        denied_svc = sqw.QualificationWorkerService(
            state_dir=tmp_path / "denied-state",
            socket_path=tmp_path / "run" / "denied.sock",
            host_identity="dev0",
            allowed_uids=frozenset({os.geteuid() + 9999}),
            allowed_gids=frozenset(),
        )
        denied_svc.start(socket_mode=0o600)
        try:
            denied_resp = sqw.submit_claim_over_socket(denied_svc.socket_path, payload)
            assert denied_resp["status"] == "refused"
            assert denied_resp["code"] == "peer_unauthorized"
        finally:
            denied_svc.stop()
    finally:
        svc.stop()


def test_host_vendor_policy_refuses_display_grok_and_ai() -> None:
    sqw.enforce_host_vendor_policy(host_identity="dev0", vendor="grok")
    with pytest.raises(sqw.WorkerBoundaryError, match="display_grok_unauthorized"):
        sqw.enforce_host_vendor_policy(host_identity="display", vendor="grok")
    with pytest.raises(sqw.WorkerBoundaryError, match="qualification_host_unauthorized"):
        sqw.enforce_host_vendor_policy(host_identity="ai", vendor="grok")


def test_claim_identity_jcs_determinism_and_open_fd_verification(tmp_path: Path) -> None:
    ident = sqw.QualificationClaimIdentity(
        host_identity="dev0",
        vendor="grok",
        binary_sha256=HEX_A,
        runtime_digest="sha256:" + HEX_B,
        launch_digest="sha256:" + HEX_C,
        policy_context_digest="sha256:" + HEX_A,
        policy_version="v1",
        compatibility_digest="sha256:" + HEX_B,
    )
    cid = ident.claim_id()
    assert len(cid) == 64
    assert ident.scope_name() == f"seat-qualify-{cid[:16]}.scope"

    binary = tmp_path / "grok-bin"
    binary_bytes = b"\x7fELFfake-grok-binary-bytes"
    binary.write_bytes(binary_bytes)
    os.chmod(binary, 0o755)
    expected = hashlib.sha256(binary_bytes).hexdigest()

    fd, observed = sqw.open_verified_binary_fd(binary, expected_sha256=expected, require_root_owned=False)
    try:
        assert observed == expected
        assert os.read(fd, 4) == b"\x7fELF"
    finally:
        os.close(fd)

    # Symlink refuses with ELOOP / binary_symlink_refused.
    link = tmp_path / "grok-link"
    link.symlink_to(binary)
    with pytest.raises(sqw.WorkerBoundaryError, match="binary_symlink_refused"):
        sqw.open_verified_binary_fd(link, expected_sha256=expected, require_root_owned=False)

    # Group/world-writable binary refuses.
    os.chmod(binary, 0o775)
    with pytest.raises(sqw.WorkerBoundaryError, match="binary_writable_refused"):
        sqw.open_verified_binary_fd(binary, expected_sha256=expected, require_root_owned=False)

    # Non-root binary refuses when require_root_owned=True (if running non-root).
    os.chmod(binary, 0o755)
    if os.geteuid() != 0:
        with pytest.raises(sqw.WorkerBoundaryError, match="binary_owner_refused"):
            sqw.open_verified_binary_fd(binary, expected_sha256=expected, require_root_owned=True)


def test_managed_cgroup_recovery_never_reclaims_with_survivors_or_held_lock(tmp_path: Path) -> None:
    cgroup_dir = tmp_path / "seat-qualify-1234.scope"
    cgroup_dir.mkdir(mode=0o700)
    procs_file = cgroup_dir / "cgroup.procs"
    procs_file.write_text("4242\n4243\n", encoding="utf-8")
    lock_path = tmp_path / "claim.lock"

    # Without terminating survivors, reclamation refuses even if lock is free.
    res1 = sqw.reclaim_managed_cgroup_claim(
        cgroup_dir=cgroup_dir,
        lock_path=lock_path,
        terminate_survivors=False,
    )
    assert not res1.reclaimed
    assert res1.reason == "claim_descendants_alive"
    assert res1.surviving_pids == (4242, 4243)

    # If kill hook fails to clear cgroup.procs, reclamation still refuses.
    res2 = sqw.reclaim_managed_cgroup_claim(
        cgroup_dir=cgroup_dir,
        lock_path=lock_path,
        terminate_survivors=True,
        kill_hook=lambda _cg, pids: pids,
    )
    assert not res2.reclaimed
    assert res2.reason == "claim_descendants_still_alive_after_kill"

    # If survivors are cleared but exclusive lock is still held, reclamation refuses.
    held_fd = os.open(os.fspath(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def _clear_cgroup(cg: Path, pids):
            (cg / "cgroup.procs").write_text("", encoding="utf-8")
            return pids

        res3 = sqw.reclaim_managed_cgroup_claim(
            cgroup_dir=cgroup_dir,
            lock_path=lock_path,
            terminate_survivors=True,
            kill_hook=_clear_cgroup,
        )
        assert not res3.reclaimed
        assert res3.reason == "claim_lock_still_held"
        assert res3.killed_pids == (4242, 4243)
    finally:
        fcntl.flock(held_fd, fcntl.LOCK_UN)
        os.close(held_fd)

    # Once both cgroup.procs is empty AND lock is released, reclamation succeeds.
    res4 = sqw.reclaim_managed_cgroup_claim(
        cgroup_dir=cgroup_dir,
        lock_path=lock_path,
        terminate_survivors=False,
    )
    assert res4.reclaimed
    assert res4.reason == "reclaimed"

    # Child cgroup descendants or cgroup.events populated=1 MUST block reclaim even when root cgroup.procs is empty.
    child_cg = cgroup_dir / "nested-child"
    child_cg.mkdir(mode=0o700)
    (child_cg / "cgroup.procs").write_text("9001\n", encoding="utf-8")
    (cgroup_dir / "cgroup.events").write_text("populated 1\nfrozen 0\n", encoding="utf-8")
    res_child = sqw.reclaim_managed_cgroup_claim(
        cgroup_dir=cgroup_dir,
        lock_path=lock_path,
        terminate_survivors=False,
    )
    assert not res_child.reclaimed
    assert res_child.reason == "claim_descendants_alive"
    assert res_child.surviving_pids == (9001,)

    # Even if child cgroup.procs is cleared, populated=1 alone still blocks reclaim until populated 0.
    (child_cg / "cgroup.procs").write_text("", encoding="utf-8")
    res_pop = sqw.reclaim_managed_cgroup_claim(
        cgroup_dir=cgroup_dir,
        lock_path=lock_path,
        terminate_survivors=False,
    )
    assert not res_pop.reclaimed
    assert res_pop.reason == "claim_descendants_alive"

    (cgroup_dir / "cgroup.events").write_text("populated 0\nfrozen 0\n", encoding="utf-8")
    res_clean = sqw.reclaim_managed_cgroup_claim(
        cgroup_dir=cgroup_dir,
        lock_path=lock_path,
        terminate_survivors=False,
    )
    assert res_clean.reclaimed is True


def test_sample_host_headroom_walks_cgroup_ancestors(tmp_path: Path) -> None:
    proc_root = tmp_path / "proc"
    (proc_root / "pressure").mkdir(parents=True)
    (proc_root / "meminfo").write_text(
        f"MemAvailable: {16 * 1024 * 1024} kB\nSwapTotal: {8 * 1024 * 1024} kB\nSwapFree: {8 * 1024 * 1024} kB\n",
        encoding="utf-8",
    )
    (proc_root / "loadavg").write_text("1.50 1.20 1.00 1/500 1234\n", encoding="utf-8")
    (proc_root / "pressure" / "memory").write_text("some avg10=0.00\nfull avg10=0.00\n", encoding="utf-8")

    # Parent slice caps memory to 4 GiB with 3 GiB used (1 GiB remaining), while leaf is "max".
    cg_root = tmp_path / "sys_cgroup"
    slice_dir = cg_root / "user.slice"
    leaf_dir = slice_dir / "seat-qualify-leaf.scope"
    leaf_dir.mkdir(parents=True)
    (cg_root / "memory.max").write_text("max\n", encoding="utf-8")
    (cg_root / "cpu.max").write_text("max 100000\n", encoding="utf-8")
    (slice_dir / "memory.max").write_text(f"{4 * 1024**3}\n", encoding="utf-8")
    (slice_dir / "memory.current").write_text(f"{3 * 1024**3}\n", encoding="utf-8")
    (slice_dir / "cpu.max").write_text("100000 100000\n", encoding="utf-8")  # 1.0 core cap
    (leaf_dir / "memory.max").write_text("max\n", encoding="utf-8")
    (leaf_dir / "memory.current").write_text(f"{128 * 1024**2}\n", encoding="utf-8")
    (leaf_dir / "cpu.max").write_text("max 100000\n", encoding="utf-8")

    sample = sqw.sample_host_headroom(proc_root=proc_root, cgroup_dir=leaf_dir, cgroup_root=cg_root)
    assert sample.cgroup_memory_available_bytes == 1 * 1024**3
    assert sample.cgroup_cpu_quota_cores == pytest.approx(1.0)
    decision = sqw.evaluate_headroom(sample)
    assert decision.admitted is False
    assert decision.reason == "cgroup_memory_headroom_low"


def test_headroom_gating_respects_host_and_cgroup_limits() -> None:
    healthy = sqw.HostHeadroomSample(
        mem_available_bytes=16 * 1024**3,
        swap_total_bytes=8 * 1024**3,
        swap_free_bytes=7 * 1024**3,
        load_avg_1m=2.0,
        cpu_count=24,
        psi_some_avg10=0.1,
        psi_full_avg10=0.0,
    )
    assert sqw.evaluate_headroom(healthy).admitted is True

    # Unknown headroom fails closed.
    unknown = sqw.HostHeadroomSample(None, None, None, None, None)
    assert sqw.evaluate_headroom(unknown).reason == "headroom_unknown"

    # Cgroup memory cap lower than host available defers cleanly.
    cg_tight = sqw.HostHeadroomSample(
        mem_available_bytes=20 * 1024**3,
        swap_total_bytes=8 * 1024**3,
        swap_free_bytes=8 * 1024**3,
        load_avg_1m=1.0,
        cpu_count=24,
        cgroup_memory_max_bytes=6 * 1024**3,
        cgroup_memory_current_bytes=3 * 1024**3,
    )
    dec = sqw.evaluate_headroom(cg_tight)
    assert dec.admitted is False
    assert dec.reason == "cgroup_memory_headroom_low"

    # Load exceeding effective cgroup CPU quota defers.
    cpu_tight = sqw.HostHeadroomSample(
        mem_available_bytes=16 * 1024**3,
        swap_total_bytes=8 * 1024**3,
        swap_free_bytes=8 * 1024**3,
        load_avg_1m=5.0,
        cpu_count=24,
        cgroup_cpu_quota_cores=4.0,
    )
    assert sqw.evaluate_headroom(cpu_tight).reason == "load_exceeds_cores"


def test_non_circular_launch_predicates_and_board_measurement_token() -> None:
    # 1. offline_preflight needs NO prior receipt or grant, but refuses operator credentials / external routes.
    off_ok = sqw.evaluate_launch_predicate(
        mode="offline_preflight",
        verified_open_fd_sha256=HEX_A,
        expected_binary_sha256=HEX_A,
        approved_jail_projection=True,
        loopback_only_proxy=True,
        synthetic_dummy_credentials=True,
    )
    assert off_ok.admitted is True
    assert off_ok.emits_qualification_receipt is False
    assert off_ok.admits_build is False

    off_bad = sqw.evaluate_launch_predicate(
        mode="offline_preflight",
        verified_open_fd_sha256=HEX_A,
        expected_binary_sha256=HEX_A,
        approved_jail_projection=True,
        loopback_only_proxy=True,
        synthetic_dummy_credentials=True,
        operator_credentials_staged=True,
    )
    assert off_bad.admitted is False
    assert off_bad.reason == "offline_preflight_requires_dummy_credentials"

    # 2. live_qualification requires CI/OIDC portable proof + active grant + ledger reservation, NOT prior live receipt.
    live_disabled = sqw.evaluate_launch_predicate(
        mode="live_qualification",
        verified_open_fd_sha256=HEX_A,
        expected_binary_sha256=HEX_A,
        approved_jail_projection=True,
        revocation_fresh=True,
        revoked=False,
        ci_oidc_portable_proof_verified=True,
        owner_standing_grant_active=False,
        spend_ledger_reserved=True,
        sign_in_valid=True,
    )
    assert live_disabled.admitted is False
    assert live_disabled.reason == "standing_grant_disabled"

    live_ok = sqw.evaluate_launch_predicate(
        mode="live_qualification",
        verified_open_fd_sha256=HEX_A,
        expected_binary_sha256=HEX_A,
        approved_jail_projection=True,
        revocation_fresh=True,
        revoked=False,
        ci_oidc_portable_proof_verified=True,
        owner_standing_grant_active=True,
        spend_ledger_reserved=True,
        sign_in_valid=True,
        exact_key_receipt_verified=False,
    )
    assert live_ok.admitted is True
    assert live_ok.emits_qualification_receipt is True
    assert live_ok.admits_build is False

    # 3. production requires completed exact-key receipt + local execfind.
    prod_missing = sqw.evaluate_launch_predicate(
        mode="production",
        verified_open_fd_sha256=HEX_A,
        expected_binary_sha256=HEX_A,
        approved_jail_projection=True,
        revocation_fresh=True,
        revoked=False,
        sign_in_valid=True,
        exact_key_receipt_verified=False,
        local_execfind_passed=True,
    )
    assert prod_missing.admitted is False
    assert prod_missing.reason == "exact_key_receipt_unverified"

    # 4. board_cost_measurement binds exact host, board, subject_digests, policy, expiry, caps; never admits.
    signing_key = b"test-owner-measurement-key-material"
    unsigned = sqw.BoardMeasurementToken(
        run_id="measure-20261201-01",
        host_identity="dev0",
        board_composition=("grok", "codex"),
        subject_digests={"grok": HEX_A, "codex": HEX_B},
        policy_version="v1",
        policy_context_digest="sha256:" + HEX_C,
        launch_digest="sha256:" + HEX_B,
        expires_at=2_000_000_000,
        max_process_starts=13,
        max_http_posts=40,
        signature_hex="",
    )
    sig = sqw.sign_board_measurement_token(unsigned, signing_key)
    token = sqw.BoardMeasurementToken(**{**unsigned.__dict__, "signature_hex": sig})
    ok, reason = sqw.verify_board_measurement_token(
        token,
        signing_key=signing_key,
        expected_run_id="measure-20261201-01",
        expected_host_identity="dev0",
        expected_board_composition=("grok", "codex"),
        expected_subject_digests={"grok": HEX_A, "codex": HEX_B},
        expected_policy_version="v1",
        expected_policy_context_digest="sha256:" + HEX_C,
        expected_launch_digest="sha256:" + HEX_B,
        now_epoch=1_900_000_000,
    )
    assert ok is True and reason == "ok"

    # Mismatched binary digest fails closed.
    bad_ok, bad_reason = sqw.verify_board_measurement_token(
        token,
        signing_key=signing_key,
        expected_run_id="measure-20261201-01",
        expected_host_identity="dev0",
        expected_board_composition=("grok", "codex"),
        expected_subject_digests={"grok": HEX_C, "codex": HEX_B},
        expected_policy_version="v1",
        expected_policy_context_digest="sha256:" + HEX_C,
        expected_launch_digest="sha256:" + HEX_B,
        now_epoch=1_900_000_000,
    )
    assert bad_ok is False and bad_reason == "measurement_token_subject_digests_mismatch"

    meas_dec = sqw.evaluate_launch_predicate(
        mode="board_cost_measurement",
        verified_open_fd_sha256=HEX_A,
        expected_binary_sha256=HEX_A,
        approved_jail_projection=True,
        revocation_fresh=True,
        revoked=False,
        sign_in_valid=True,
        local_execfind_passed=True,
        ci_oidc_portable_proof_verified=True,
        board_measurement_token_verified=True,
        board_measurement_token_consumed=True,
        unqualified_grok_leg_present=True,
    )
    assert meas_dec.admitted is True
    assert meas_dec.emits_qualification_receipt is False
    assert meas_dec.admits_build is False


def test_release_channels_conditional_watcher_and_selector_event_consumer(tmp_path: Path) -> None:
    # Grok disagreement refuses promotion & starts 4h alarm clock.
    grok_disagree = srw.resolve_channel_observation(
        srw.ChannelObservation(
            vendor="grok",
            primary_version="1.0.97",
            primary_signature_verified=True,
            secondary_version="1.0.96",
        )
    )
    assert grok_disagree.accepted is False
    assert grok_disagree.reason == "grok_channel_disagreement"
    assert grok_disagree.start_alarm_clock is True

    # agy second-channel mismatch fails closed.
    agy_mismatch = srw.resolve_channel_observation(
        srw.ChannelObservation(
            vendor="agy",
            primary_version="v1.2.3",
            primary_signature_verified=True,
            secondary_version="1.2.2",
        )
    )
    assert agy_mismatch.accepted is False
    assert agy_mismatch.reason == "agy_second_channel_mismatch"

    # Codex & Claude secondary mismatch emits advisory warning without overriding verified npm provenance.
    codex_warn = srw.resolve_channel_observation(
        srw.ChannelObservation(
            vendor="codex",
            primary_version="0.99.0",
            primary_signature_verified=True,
            secondary_version="0.98.0",
        )
    )
    assert codex_warn.accepted is True
    assert codex_warn.release_version == "0.99.0"
    assert codex_warn.advisory_warning is not None

    # Shared 1-2m conditional watcher ETag + 304 + 429 backoff + deduplication.
    clock = [10_000]
    watcher = srw.SharedReleaseWatcher(
        state_path=tmp_path / "watcher-state.json",
        poll_interval_s=90,
        now_fn=lambda: clock[0],
    )
    enqueued: list[sqw.ClaimSubmission] = []

    def _enqueue(sub: sqw.ClaimSubmission) -> dict[str, str]:
        enqueued.append(sub)
        return {"status": "queued"}

    seen_etags: list[str | None] = []

    def _fetch_200(vendor: str, etag: str | None) -> srw.ConditionalFetchResult:
        seen_etags.append(etag)
        return srw.ConditionalFetchResult(
            status_code=200,
            etag='W/"etag-1"',
            observation=srw.ChannelObservation(
                vendor=vendor,
                primary_version="1.0.97",
                primary_signature_verified=True,
                secondary_version="1.0.97",
            ),
        )

    r1 = watcher.poll_vendor("grok", fetch_fn=_fetch_200, enqueue_fn=_enqueue)
    assert r1["status"] == "enqueued"
    assert len(enqueued) == 1
    assert seen_etags == [None]

    # Immediate re-poll before 90s interval defers cleanly.
    r_defer = watcher.poll_vendor("grok", fetch_fn=_fetch_200, enqueue_fn=_enqueue)
    assert r_defer["status"] == "backoff_deferred"

    # After 90s, 304 sends prior ETag and does not re-enqueue.
    clock[0] += 90
    r_304 = watcher.poll_vendor(
        "grok",
        fetch_fn=lambda v, e: (seen_etags.append(e) or srw.ConditionalFetchResult(status_code=304)),
        enqueue_fn=_enqueue,
    )
    assert r_304["status"] == "not_modified"
    assert seen_etags[-1] == 'W/"etag-1"'
    assert len(enqueued) == 1

    # 429 respects Retry-After backoff.
    clock[0] += 90
    r_429 = watcher.poll_vendor(
        "grok",
        fetch_fn=lambda v, e: srw.ConditionalFetchResult(status_code=429, retry_after_s=300),
        enqueue_fn=_enqueue,
    )
    assert r_429["status"] == "rate_limited_backoff"
    assert r_429["retry_at"] == clock[0] + 300

    # dotfiles_selector_event.v1 consumer validates, enforces host policy, deduplicates, and enqueues only.
    event = {
        "schema": srw.DOTFILES_SELECTOR_EVENT_SCHEMA,
        "event_id": "dotfiles:dev0:grok:1.0.98",
        "host_identity": "dev0",
        "vendor": "grok",
        "release_version": "1.0.98",
        "binary_sha256": HEX_A,
        "selector_path": "/opt/consiliency/selectors/grok/active",
        "observed_at": clock[0],
    }
    ev1 = watcher.consume_dotfiles_selector_event(event, enqueue_fn=_enqueue)
    assert ev1["status"] == "enqueued"
    ev2 = watcher.consume_dotfiles_selector_event(event, enqueue_fn=_enqueue)
    assert ev2["status"] == "duplicate_event"
    assert len(enqueued) == 2

    # Display Grok selector event fails closed.
    bad_event = dict(event, event_id="dotfiles:display:grok:1.0.98", host_identity="display")
    with pytest.raises(sqw.WorkerBoundaryError, match="display_grok_unauthorized"):
        watcher.consume_dotfiles_selector_event(bad_event, enqueue_fn=_enqueue)

    # ETag MUST NOT advance when enqueue_fn temporarily refuses or channel corroboration fails,
    # so recovery happens on the next poll instead of stalling behind HTTP 304.
    retry_watcher = srw.SharedReleaseWatcher(
        state_path=tmp_path / "watcher-retry.json",
        poll_interval_s=90,
        now_fn=lambda: clock[0],
    )
    retry_etags: list[str | None] = []

    def _fetch_v99(vendor: str, etag: str | None) -> srw.ConditionalFetchResult:
        retry_etags.append(etag)
        return srw.ConditionalFetchResult(
            status_code=200,
            etag='W/"etag-v99"',
            observation=srw.ChannelObservation(
                vendor=vendor,
                primary_version="1.0.99",
                primary_signature_verified=True,
                secondary_version="1.0.99",
            ),
        )

    refused_poll = retry_watcher.poll_vendor(
        "grok",
        fetch_fn=_fetch_v99,
        enqueue_fn=lambda _sub: {"status": "refused", "code": "worker_busy"},
    )
    assert refused_poll["status"] == "enqueue_refused"
    assert retry_etags == [None]

    # Next poll after interval MUST still send prior ETag (None), NOT W/"etag-v99", and succeed once worker recovers!
    clock[0] += 90
    recovered_poll = retry_watcher.poll_vendor("grok", fetch_fn=_fetch_v99, enqueue_fn=_enqueue)
    assert recovered_poll["status"] == "enqueued"
    assert retry_etags == [None, None]

    # Only AFTER successful enqueue does the next poll send W/"etag-v99".
    clock[0] += 90
    after_ok = retry_watcher.poll_vendor(
        "grok",
        fetch_fn=lambda _v, e: (retry_etags.append(e) or srw.ConditionalFetchResult(status_code=304)),
        enqueue_fn=_enqueue,
    )
    assert after_ok["status"] == "not_modified"
    assert retry_etags[-1] == 'W/"etag-v99"'


def test_grok_channel_resolves_meta_latest_and_optional_dep_ignoring_stale_platform_latest() -> None:
    """Regression for §8.1 / GROKROLL §0: resolve @xai-official/grok@latest -> exact
    optionalDependencies['@xai-official/grok-linux-x64'] pin and ignore stale platform latest (0.1.220)."""
    assert srw.AUTHORITATIVE_CHANNELS["grok"].primary_source == "npm:@xai-official/grok@latest"
    assert (
        srw.AUTHORITATIVE_CHANNELS["grok"].secondary_source
        == "npm:@xai-official/grok-linux-x64@optionalDependencies"
    )

    # Real-world npm state: meta latest is 1.0.97 pinning linux-x64 1.0.97, while platform
    # package's own 'latest' dist-tag is stale at 0.1.220 (must be ignored).
    meta_packument = {
        "name": "@xai-official/grok",
        "dist-tags": {"latest": "1.0.97"},
        "versions": {
            "1.0.97": {
                "version": "1.0.97",
                "optionalDependencies": {
                    "@xai-official/grok-linux-x64": "1.0.97",
                },
            }
        },
    }
    _stale_platform_dist_tag = "0.1.220"  # intentionally unused by resolver
    assert _stale_platform_dist_tag != meta_packument["dist-tags"]["latest"]

    obs = srw.resolve_grok_meta_observation(
        meta_packument,
        platform_signature_verified=True,
    )
    res = srw.resolve_channel_observation(obs)
    assert res.accepted is True
    assert res.release_version == "1.0.97"
    assert res.reason == "ok"

    # Non-exact semver range in optionalDependencies fails closed and starts alarm clock.
    ranged_packument = {
        "name": "@xai-official/grok",
        "dist-tags": {"latest": "1.0.97"},
        "versions": {
            "1.0.97": {
                "optionalDependencies": {
                    "@xai-official/grok-linux-x64": "^1.0.97",
                }
            }
        },
    }
    ranged_res = srw.resolve_channel_observation(
        srw.resolve_grok_meta_observation(ranged_packument, platform_signature_verified=True)
    )
    assert ranged_res.accepted is False
    assert ranged_res.reason == "grok_channel_disagreement"
    assert ranged_res.start_alarm_clock is True

    # Missing optionalDependencies pin fails closed and starts alarm clock.
    missing_packument = {
        "name": "@xai-official/grok",
        "dist-tags": {"latest": "1.0.97"},
        "versions": {"1.0.97": {"optionalDependencies": {}}},
    }
    missing_res = srw.resolve_channel_observation(
        srw.resolve_grok_meta_observation(missing_packument, platform_signature_verified=True)
    )
    assert missing_res.accepted is False
    assert missing_res.reason == "grok_secondary_channel_missing"
    assert missing_res.start_alarm_clock is True

    # Invalid npm ECDSA signature on the pinned platform tarball fails closed.
    bad_sig = srw.resolve_channel_observation(
        srw.resolve_grok_meta_observation(meta_packument, platform_signature_verified=False)
    )
    assert bad_sig.accepted is False
    assert bad_sig.reason == "grok_signature_invalid"
    assert bad_sig.start_alarm_clock is True


def test_submit_claim_over_socket_reads_early_peer_refusal_on_epipe(tmp_path: Path) -> None:
    """When the worker writes a refusal (e.g. SO_PEERCRED mismatch) and closes before the
    client calls sendall(), submit_claim_over_socket() must still read the JSON refusal
    instead of raising BrokenPipeError; an empty early close still raises."""
    import socket
    import threading

    sock_path = tmp_path / "early_refuse.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(2)

    def _serve_early_refusal() -> None:
        conn, _ = server.accept()
        with conn:
            conn.sendall(b'{"code": "peer_uid_unauthorized", "ok": false}\n')
            conn.shutdown(socket.SHUT_WR)
        conn2, _ = server.accept()
        conn2.close()

    t = threading.Thread(target=_serve_early_refusal, daemon=True)
    t.start()
    try:
        # Large payload ensures the client triggers BrokenPipeError against the already-closed peer
        # while the refusal response sits ready in the receive buffer.
        resp = sqw.submit_claim_over_socket(
            sock_path,
            {"vendor": "grok", "release_version_or_selector_event_id": "1.0.99", "pad": "x" * 262144},
            timeout_s=5.0,
        )
        assert resp == {"ok": False, "code": "peer_uid_unauthorized"}

        # A peer that closes without writing any refusal bytes still raises cleanly.
        with pytest.raises((BrokenPipeError, ConnectionResetError, ValueError)):
            sqw.submit_claim_over_socket(
                sock_path,
                {"vendor": "grok", "release_version_or_selector_event_id": "1.0.99", "pad": "y" * 262144},
                timeout_s=5.0,
            )
    finally:
        server.close()
        t.join(timeout=5.0)


@pytest.mark.parametrize("display_host", ["display", "display.local", "DISPLAY.tailnet", "display-grok"])
def test_worker_host_vendor_policy_refuses_display_grok_fqdn_even_if_listed(display_host: str) -> None:
    with pytest.raises(sqw.WorkerBoundaryError) as exc:
        sqw.enforce_host_vendor_policy(
            host_identity=display_host,
            vendor="grok",
            authorized_hosts=frozenset({display_host.lower(), "dev0"}),
        )
    assert exc.value.code == "display_grok_unauthorized"


@pytest.mark.parametrize("ai_host", ["ai", "ai.internal", "AI.tailnet.ts.net"])
def test_worker_host_vendor_policy_refuses_ai_fqdn_even_if_listed(ai_host: str) -> None:
    with pytest.raises(sqw.WorkerBoundaryError) as exc:
        sqw.enforce_host_vendor_policy(
            host_identity=ai_host,
            vendor="codex",
            authorized_hosts=frozenset({ai_host.lower(), "dev0"}),
        )
    assert exc.value.code == "qualification_host_unauthorized"


def test_worker_regex_anchors_reject_trailing_newline() -> None:
    with pytest.raises(sqw.WorkerBoundaryError, match="submission_invalid"):
        sqw.parse_claim_submission(
            {"vendor": "grok", "release_version_or_selector_event_id": "1.0.99\n"}
        )
    bad_ident = sqw.QualificationClaimIdentity(
        host_identity="dev0\n",
        vendor="grok",
        binary_sha256="a" * 64,
        runtime_digest="r",
        launch_digest="l",
        policy_context_digest="p",
        policy_version="v1",
        compatibility_digest="c",
    )
    with pytest.raises(sqw.WorkerBoundaryError, match="claim_identity_invalid"):
        bad_ident.validate()
    decision = sqw.evaluate_launch_predicate(
        mode="offline_preflight",
        verified_open_fd_sha256=("a" * 64) + "\n",
        expected_binary_sha256=("a" * 64) + "\n",
        approved_jail_projection=True,
        loopback_only_proxy=True,
        synthetic_dummy_credentials=True,
    )
    assert decision.admitted is False and decision.reason == "binary_fd_digest_unverified"


def test_evaluate_headroom_rejects_nan_inf_bool_and_negative_metrics() -> None:
    good = sqw.HostHeadroomSample(
        mem_available_bytes=12 * 1024**3,
        swap_total_bytes=4 * 1024**3,
        swap_free_bytes=4 * 1024**3,
        load_avg_1m=1.0,
        cpu_count=8,
        psi_some_avg10=0.0,
        psi_full_avg10=0.0,
    )
    assert sqw.evaluate_headroom(good).admitted is True

    bad_samples = [
        sqw.HostHeadroomSample(12 * 1024**3, 0, 0, float("nan"), 8),
        sqw.HostHeadroomSample(12 * 1024**3, 0, 0, -0.5, 8),
        sqw.HostHeadroomSample(12 * 1024**3, 0, 0, 1.0, 8, psi_some_avg10=float("nan")),
        sqw.HostHeadroomSample(12 * 1024**3, 0, 0, 1.0, 8, psi_full_avg10=float("inf")),
        sqw.HostHeadroomSample(12 * 1024**3, 0, 0, 1.0, 8, cgroup_cpu_quota_cores=float("nan")),
        sqw.HostHeadroomSample(12 * 1024**3, 0, 0, 1.0, 8, cgroup_cpu_quota_cores=0.0),
        sqw.HostHeadroomSample(12 * 1024**3, 100, 200, 1.0, 8),
    ]
    for sample in bad_samples:
        res = sqw.evaluate_headroom(sample)
        assert res.admitted is False and res.reason == "headroom_unknown"
    assert sqw.evaluate_headroom(good, max_swap_used_ratio=float("nan")).reason == "headroom_unknown"
    assert sqw.evaluate_headroom(good, min_mem_available_bytes=True).reason == "headroom_unknown"  # type: ignore[arg-type]


def test_reclaim_and_cgroup_helpers_harden_fcntl_none_and_nonpositive_pids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "cgroup.procs").write_text("0\n-5\n²\n42\n", encoding="utf-8")
    assert sqw.read_cgroup_pids(cg) == (42,)

    killed_calls: list[int] = []
    monkeypatch.setattr(sqw.os, "kill", lambda pid, _sig: killed_calls.append(pid))
    assert sqw._default_kill_cgroup(cg, [0, -1, True, 99]) == (99,)  # type: ignore[list-item]
    assert killed_calls == [99]

    monkeypatch.setattr(sqw, "fcntl", None)
    with pytest.raises(sqw.WorkerBoundaryError) as exc:
        sqw.reclaim_managed_cgroup_claim(cgroup_dir=cg, lock_path=tmp_path / "claim.lock")
    assert exc.value.code == "claim_lock_unavailable"


def test_verify_board_measurement_token_rejects_empty_key_bool_and_non_hex_sig() -> None:
    digests = {"claude": "a" * 64, "codex": "b" * 64}
    base_token = sqw.BoardMeasurementToken(
        run_id="run-1",
        host_identity="dev0",
        board_composition=("claude", "codex"),
        subject_digests=digests,
        policy_version="v1",
        policy_context_digest="c" * 64,
        launch_digest="d" * 64,
        expires_at=2000,
        max_process_starts=2,
        max_http_posts=4,
        signature_hex="0" * 64,
    )
    key = b"fixture-signing-bytes"
    signed = sqw.BoardMeasurementToken(
        **{**base_token.__dict__, "signature_hex": sqw.sign_board_measurement_token(base_token, key)}
    )
    kwargs = dict(
        expected_run_id="run-1",
        expected_host_identity="dev0",
        expected_board_composition=("claude", "codex"),
        expected_subject_digests=digests,
        expected_policy_version="v1",
        expected_policy_context_digest="c" * 64,
        expected_launch_digest="d" * 64,
        now_epoch=1000,
    )
    assert sqw.verify_board_measurement_token(signed, signing_key=key, **kwargs) == (True, "ok")
    assert sqw.verify_board_measurement_token(signed, signing_key=b"", **kwargs)[0] is False
    assert sqw.verify_board_measurement_token(signed, signing_key=key, **{**kwargs, "now_epoch": True})[0] is False  # type: ignore[arg-type]
    bad_budget = sqw.BoardMeasurementToken(**{**signed.__dict__, "max_process_starts": True})  # type: ignore[arg-type]
    assert sqw.verify_board_measurement_token(bad_budget, signing_key=key, **kwargs)[0] is False
    bad_sig = sqw.BoardMeasurementToken(**{**signed.__dict__, "signature_hex": "non-ascii-\u00e9"})
    assert sqw.verify_board_measurement_token(bad_sig, signing_key=key, **kwargs) == (
        False,
        "measurement_token_signature_invalid",
    )


def test_worker_socket_rejects_world_writable_mode_duplicate_keys_and_oversized_response(
    tmp_path: Path,
) -> None:
    import json
    import socket

    svc = sqw.QualificationWorkerService(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "worker.sock",
        host_identity="dev0",
    )
    with pytest.raises(sqw.WorkerBoundaryError) as exc:
        svc.start(socket_mode=0o666)
    assert exc.value.code == "socket_mode_invalid"

    svc.start(socket_mode=0o600)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(3.0)
            s.connect(str(tmp_path / "worker.sock"))
            s.sendall(
                b'{"vendor":"codex","vendor":"grok","release_version_or_selector_event_id":"1.0.99"}\n'
            )
            s.shutdown(socket.SHUT_WR)
            resp = json.loads(s.recv(4096).decode("utf-8"))
        assert resp["status"] == "refused" and resp["code"] == "submission_invalid"

        # Overflowing JSON float (1e400 -> inf) in a persisted queue record must fail closed
        # as queue_record_corrupt without crashing the listener thread.
        first = sqw.submit_claim_over_socket(
            tmp_path / "worker.sock",
            {"vendor": "codex", "release_version_or_selector_event_id": "1.0.99", "mode": "offline_preflight"},
        )
        assert first["status"] == "queued"
        rec_path = tmp_path / "state" / "queue" / f"{first['queue_id']}.json"
        rec_path.write_text('{"enqueued_at": 1e400, "state": "queued"}\n', encoding="utf-8")
        corrupt_resp = sqw.submit_claim_over_socket(
            tmp_path / "worker.sock",
            {"vendor": "codex", "release_version_or_selector_event_id": "1.0.99", "mode": "offline_preflight"},
        )
        assert corrupt_resp["status"] == "refused" and corrupt_resp["code"] == "queue_record_corrupt"
        # Listener thread remains alive for subsequent claims.
        next_resp = sqw.submit_claim_over_socket(
            tmp_path / "worker.sock",
            {"vendor": "codex", "release_version_or_selector_event_id": "1.0.100", "mode": "offline_preflight"},
        )
        assert next_resp["status"] == "queued"
    finally:
        svc.stop()

    with pytest.raises(sqw.WorkerBoundaryError) as bad_t:
        sqw.submit_claim_over_socket(tmp_path / "worker.sock", {}, timeout_s=float("nan"))
    assert bad_t.value.code == "timeout_invalid"

