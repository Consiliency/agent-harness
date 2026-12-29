"""Option A Stage 2 tests: universal fail-closed live qualification fence (Plan Rev 5 §1 & §6).

Zero network calls, zero live Grok launches, and zero operator credentials. Proves that
all Grok qualification/measurement paths (including Grok co-seat participation in non-Grok
qualification boards) fail closed by default (enabled=False), durably enforce per-version
and UTC-day request usage caps under flock, and cryptographically verify owner-signed
single-use board_cost_measurement tokens before consumption.
"""

from __future__ import annotations

import argparse
import dataclasses
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    grok_jail_surface as gjs,
    grok_tool_surface as gts,
    live_qualification_fence as lqf,
    seat_profiles,
    seat_window,
)
from phase_loop_runtime.seat_jail import SeatSandboxRefused

NOW = datetime(2026, 12, 1, 9, 30, 0, tzinfo=timezone.utc)
NEXT_DAY = datetime(2026, 12, 2, 0, 5, 0, tzinfo=timezone.utc)
ACTIVATED_ISO = (NOW - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
EXPIRES_ISO = (NOW + timedelta(days=29)).isoformat().replace("+00:00", "Z")
PAST_ISO = (NOW - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
TOO_LONG_ISO = (NOW + timedelta(days=31)).isoformat().replace("+00:00", "Z")

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
TEST_OWNER_KEY = bytes.fromhex("11" * 32)
TEST_OWNER_KEY_ID = "owner-key-2026-12"

RULES = {
    "staged_config_sha256": HEX_A,
    "production_launch_digest": HEX_B,
    "egress_allowlist_digest": HEX_C,
}


def _valid_grok_grant(**overrides) -> dict:
    grant = {
        "schema": lqf.GROK_STANDING_GRANT_SCHEMA,
        "vendor": "grok",
        "enabled": True,
        "owner_approval_id": "owner-approval-2026-12-01",
        "authorized_hosts": ["dev0"],
        "activated_at": ACTIVATED_ISO,
        "expires_at": EXPIRES_ISO,
        "max_requests_per_version": 4,
        "max_requests_per_utc_day": 15,
        "sandbox_rule_digests": dict(RULES),
    }
    grant.update(overrides)
    return grant


def _write_owner_key_file(tmp_path: Path, *, key: bytes = TEST_OWNER_KEY, key_id: str = TEST_OWNER_KEY_ID) -> Path:
    path = tmp_path / "owner_signing_keys.v1.json"
    path.write_text(
        json.dumps(
            {
                "schema": lqf.OWNER_TRUST_BUNDLE_SCHEMA,
                "keys": {key_id: key.hex()},
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def _valid_board_token_and_context(
    *,
    token_id: str = "bcm-token-001",
    owner_key: bytes = TEST_OWNER_KEY,
    key_id: str = TEST_OWNER_KEY_ID,
) -> tuple[dict, dict]:
    ctx = {
        "run_id": "board-measure-001",
        "host_identity": "dev0",
        "board_composition": ["claude", "codex", "grok"],
        "subject_digests": {
            "claude": f"sha256:{HEX_A}",
            "codex": f"sha256:{HEX_B}",
            "grok": f"sha256:{HEX_C}",
        },
        "policy_version": "grok-jail-policy.v2",
        "policy_context_digest": HEX_A,
        "launch_digest": HEX_B,
    }
    unsigned = {
        "schema": lqf.BOARD_COST_MEASUREMENT_TOKEN_SCHEMA,
        "token_id": token_id,
        "single_use": True,
        "cost_evidence_only": True,
        "expires_at": EXPIRES_ISO,
        "max_process_starts": 13,
        "max_http_posts": 30,
        **ctx,
        "board_composition": list(ctx["board_composition"]),
        "subject_digests": dict(ctx["subject_digests"]),
    }
    signed = lqf.sign_board_cost_measurement_token(unsigned, owner_key=owner_key, key_id=key_id)
    return signed, ctx


def test_standing_grant_disabled_by_default_and_host_exclusions(tmp_path: Path) -> None:
    ledger = tmp_path / "usage-ledger.json"
    # Missing grant file -> disabled by default.
    with pytest.raises(lqf.LiveQualificationFenceError) as missing:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key=f"grok:{HEX_A}",
            usage_ledger_path=ledger,
            grant_path=tmp_path / "absent.json",
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert missing.value.code == "live_qualification_grant_disabled"

    # Explicit enabled=False -> disabled.
    with pytest.raises(lqf.LiveQualificationFenceError) as disabled:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key=f"grok:{HEX_A}",
            usage_ledger_path=ledger,
            standing_grant=_valid_grok_grant(enabled=False),
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert disabled.value.code == "live_qualification_grant_disabled"

    # String "true" is rejected (strict bool required).
    with pytest.raises(lqf.LiveQualificationFenceError) as str_bool:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key=f"grok:{HEX_A}",
            usage_ledger_path=ledger,
            standing_grant=_valid_grok_grant(enabled="true"),
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert str_bool.value.code == "live_qualification_grant_disabled"

    # Explicitly refused hosts: display and ai ALWAYS fail closed.
    for forbidden_host in ("display", "ai", "DISPLAY.local", "ai.lan"):
        with pytest.raises(lqf.LiveQualificationFenceError) as host_err:
            lqf.require_live_qualification_authority(
                "grok",
                host=forbidden_host,
                version_key=f"grok:{HEX_A}",
                usage_ledger_path=ledger,
                standing_grant=_valid_grok_grant(),
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert host_err.value.code == "live_qualification_host_unauthorized"

    # Grant attempting to authorize display or ai or a non-dev0 host refuses.
    for bad_hosts in (["display"], ["ai"], ["dev0", "ai"], ["workstation"]):
        with pytest.raises(lqf.LiveQualificationFenceError) as bad_grant_host:
            lqf.require_live_qualification_authority(
                "grok",
                host="dev0",
                version_key=f"grok:{HEX_A}",
                usage_ledger_path=ledger,
                standing_grant=_valid_grok_grant(authorized_hosts=bad_hosts),
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert bad_grant_host.value.code == "live_qualification_host_unauthorized"


def test_standing_grant_caps_ttl_sandbox_rule_auto_void_and_file_permissions(tmp_path: Path) -> None:
    ledger = tmp_path / "usage-ledger.json"
    # Valid dev0 grant passes when enabled=True, within caps/TTL, sandbox rules match, and version_key given.
    ok = lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        version_key=f"grok:{HEX_A}",
        usage_ledger_path=ledger,
        standing_grant=_valid_grok_grant(),
        current_sandbox_rule_digests=RULES,
        now=NOW,
    )
    assert ok.allowed is True
    assert ok.authority_id == "owner-approval-2026-12-01"
    assert ok.version_used == 1
    assert ok.daily_used == 1

    # Missing canonical version_key fails closed.
    with pytest.raises(lqf.LiveQualificationFenceError) as no_ver:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            usage_ledger_path=ledger,
            standing_grant=_valid_grok_grant(),
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert no_ver.value.code == "live_qualification_version_required"

    # Exceeding per-version (>4) or daily (>15) caps refuses.
    for bad_caps in (
        {"max_requests_per_version": 5},
        {"max_requests_per_utc_day": 16},
        {"max_requests_per_version": 0},
        {"max_requests_per_version": True},
    ):
        with pytest.raises(lqf.LiveQualificationFenceError) as cap_err:
            lqf.require_live_qualification_authority(
                "grok",
                host="dev0",
                version_key=f"grok:{HEX_A}",
                usage_ledger_path=ledger,
                standing_grant=_valid_grok_grant(**bad_caps),
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert cap_err.value.code == "live_qualification_caps_exceeded"

    # Expired or >30-day TTL refuses.
    for bad_ttl in (
        {"expires_at": PAST_ISO},
        {"expires_at": TOO_LONG_ISO},
    ):
        with pytest.raises(lqf.LiveQualificationFenceError) as ttl_err:
            lqf.require_live_qualification_authority(
                "grok",
                host="dev0",
                version_key=f"grok:{HEX_A}",
                usage_ledger_path=ledger,
                standing_grant=_valid_grok_grant(**bad_ttl),
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert ttl_err.value.code == "live_qualification_grant_expired"

    # Sandbox-rule digest change auto-voids standing grant immediately.
    drifted = {**RULES, "egress_allowlist_digest": "f" * 64}
    with pytest.raises(lqf.LiveQualificationFenceError) as drift_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key=f"grok:{HEX_A}",
            usage_ledger_path=ledger,
            standing_grant=_valid_grok_grant(),
            current_sandbox_rule_digests=drifted,
            now=NOW,
        )
    assert drift_err.value.code == "live_qualification_sandbox_rule_drift"

    # Non-Grok vendors refuse a Grok grant and require separate owner approval.
    with pytest.raises(lqf.LiveQualificationFenceError) as vendor_err:
        lqf.require_live_qualification_authority(
            "codex",
            host="dev0",
            version_key=f"codex:{HEX_A}",
            usage_ledger_path=ledger,
            standing_grant=_valid_grok_grant(),
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert vendor_err.value.code == "live_qualification_vendor_unapproved"

    # File loader refuses loose permissions (0644) and symlinks, accepts strict 0600 regular file.
    grant_file = tmp_path / "grok_standing_grant.v1.json"
    grant_file.write_text(json.dumps(_valid_grok_grant()), encoding="utf-8")
    grant_file.chmod(0o644)
    with pytest.raises(lqf.LiveQualificationFenceError, match="live_qualification_grant_invalid"):
        lqf.load_active_standing_grant("grok", grant_path=grant_file)

    grant_file.chmod(0o600)
    link_file = tmp_path / "symlink_grant.json"
    link_file.symlink_to(grant_file)
    with pytest.raises(lqf.LiveQualificationFenceError, match="live_qualification_grant_invalid"):
        lqf.load_active_standing_grant("grok", grant_path=link_file)

    loaded = lqf.load_active_standing_grant("grok", grant_path=grant_file)
    assert loaded is not None and loaded["enabled"] is True


def test_standing_grant_durable_usage_enforcement_per_version_and_utc_day(tmp_path: Path) -> None:
    """Falsifier: standing grant caps=1 admits exactly 1 call and refuses subsequent calls,
    and UTC-day caps are enforced durably across distinct canonical versions."""
    ledger = tmp_path / "strict-usage.json"
    cap1_grant = _valid_grok_grant(max_requests_per_version=1, max_requests_per_utc_day=2)

    # First call for version A succeeds.
    first = lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        version_key=f"grok:{HEX_A}",
        usage_ledger_path=ledger,
        standing_grant=cap1_grant,
        current_sandbox_rule_digests=RULES,
        now=NOW,
    )
    assert first.allowed is True and first.version_used == 1 and first.daily_used == 1

    # Second call for same version A fails closed with version cap exhausted (even across 19 retries).
    for _ in range(5):
        with pytest.raises(lqf.LiveQualificationFenceError) as ver_err:
            lqf.require_live_qualification_authority(
                "grok",
                host="dev0",
                version_key=f"grok:{HEX_A}",
                usage_ledger_path=ledger,
                standing_grant=cap1_grant,
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert ver_err.value.code == "live_qualification_version_cap_exhausted"

    # First call for version B succeeds and consumes daily budget 2/2.
    second = lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        version_key=f"grok:{HEX_B}",
        usage_ledger_path=ledger,
        standing_grant=cap1_grant,
        current_sandbox_rule_digests=RULES,
        now=NOW,
    )
    assert second.allowed is True and second.version_used == 1 and second.daily_used == 2

    # First call for version C on the SAME UTC day fails closed with daily cap exhausted.
    with pytest.raises(lqf.LiveQualificationFenceError) as day_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key=f"grok:{HEX_C}",
            usage_ledger_path=ledger,
            standing_grant=cap1_grant,
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert day_err.value.code == "live_qualification_daily_cap_exhausted"

    # On the NEXT UTC day, version C succeeds (daily counter resets) while version A stays exhausted.
    next_day_ok = lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        version_key=f"grok:{HEX_C}",
        usage_ledger_path=ledger,
        standing_grant=cap1_grant,
        current_sandbox_rule_digests=RULES,
        now=NEXT_DAY,
    )
    assert next_day_ok.allowed is True and next_day_ok.version_used == 1 and next_day_ok.daily_used == 1

    with pytest.raises(lqf.LiveQualificationFenceError) as ver_still_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key=f"grok:{HEX_A}",
            usage_ledger_path=ledger,
            standing_grant=cap1_grant,
            current_sandbox_rule_digests=RULES,
            now=NEXT_DAY,
        )
    assert ver_still_err.value.code == "live_qualification_version_cap_exhausted"

    # Full 4-step jailed sequence under cap=4: rehearse (budget=0, reserve_usage=False) +
    # pilot + planted + confirm (budget=1 each, reserve_usage=True once at launch boundary)
    # consumes exactly 3/4 requests (not 6/4), leaving room for 1 retry.
    seq_ledger = tmp_path / "jailed-seq-usage.json"
    cap4_grant = _valid_grok_grant(max_requests_per_version=4, max_requests_per_utc_day=15)
    seq_ver = f"grok:{HEX_A}"
    for stage_budget in (0, 1, 1, 1):
        # Early CLI / _run_stage / prepare_measurement pre-checks are non-reserving.
        pre = lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="measure_tools:route" if stage_budget else "measure_tools:rehearse",
            version_key=seq_ver,
            reserve_usage=False,
            usage_ledger_path=seq_ledger,
            standing_grant=cap4_grant,
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
        assert pre.allowed is True
        # Launch boundary reserves once when budget > 0 (0-budget rehearsal checks without charging).
        launch_dec = lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="grok_jail_launch_measurement",
            version_key=seq_ver,
            reserve_usage=bool(stage_budget > 0),
            usage_ledger_path=seq_ledger,
            standing_grant=cap4_grant,
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
        assert launch_dec.allowed is True
    assert launch_dec.version_used == 3 and launch_dec.daily_used == 3


def test_offline_preflight_and_signed_single_use_board_cost_measurement_modes(tmp_path: Path) -> None:
    # Isolated offline_preflight passes ONLY when all three isolation assertions hold.
    ok_pre = lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        mode="offline_preflight",
        allow_offline_preflight=True,
        external_egress_disabled=True,
        uses_operator_credentials=False,
    )
    assert ok_pre.allowed is True and ok_pre.mode == "offline_preflight"

    for bad_kw in (
        {"allow_offline_preflight": False, "external_egress_disabled": True, "uses_operator_credentials": False},
        {"allow_offline_preflight": True, "external_egress_disabled": False, "uses_operator_credentials": False},
        {"allow_offline_preflight": True, "external_egress_disabled": True, "uses_operator_credentials": True},
    ):
        with pytest.raises(lqf.LiveQualificationFenceError) as pre_err:
            lqf.require_live_qualification_authority("grok", host="dev0", mode="offline_preflight", **bad_kw)
        assert pre_err.value.code == "offline_preflight_isolation_unmet"

    key_file = _write_owner_key_file(tmp_path)
    store = tmp_path / "consumed-tokens.json"

    # Forged / arbitrary non-cryptographic signature MUST fail closed without consuming the token store.
    forged, ctx = _valid_board_token_and_context()
    forged["owner_signature"] = "not-a-signature"
    with pytest.raises(lqf.LiveQualificationFenceError) as forged_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=forged,
            board_context=ctx,
            consumed_token_store=store,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert forged_err.value.code == "board_cost_measurement_signature_invalid"
    assert not store.exists()

    # Tampering with a signed field (e.g., raising max_http_posts) invalidates the signature without consuming.
    tampered, ctx_t = _valid_board_token_and_context()
    tampered["max_http_posts"] = 999
    with pytest.raises(lqf.LiveQualificationFenceError) as tamper_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=tampered,
            board_context=ctx_t,
            consumed_token_store=store,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert tamper_err.value.code == "board_cost_measurement_signature_invalid"
    assert not store.exists()

    # Loose permissions (0644) on owner key file fail closed.
    token_ok, ctx_ok = _valid_board_token_and_context()
    key_file.chmod(0o644)
    with pytest.raises(lqf.LiveQualificationFenceError) as perm_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=token_ok,
            board_context=ctx_ok,
            consumed_token_store=store,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert perm_err.value.code == "board_cost_measurement_signature_invalid"
    key_file.chmod(0o600)

    # Valid owner-signed single-use board_cost_measurement token succeeds ONCE with cost_evidence_only=True.
    admitted = lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        kind="row_window_board",
        mode="board_cost_measurement",
        board_measurement_token=token_ok,
        board_context=ctx_ok,
        consumed_token_store=store,
        trusted_owner_key_path=key_file,
        now=NOW,
    )
    assert admitted.allowed is True
    assert admitted.emits_cost_evidence_only is True

    # Replay is durably refused.
    with pytest.raises(lqf.LiveQualificationFenceError) as replay_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=token_ok,
            board_context=ctx_ok,
            consumed_token_store=store,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert replay_err.value.code == "board_cost_measurement_token_reused"

    # Subject digest drift fails closed before consuming a fresh token.
    token2, ctx2 = _valid_board_token_and_context(token_id="bcm-token-002")
    ctx2["subject_digests"]["grok"] = "sha256:" + ("9" * 64)
    with pytest.raises(lqf.LiveQualificationFenceError) as scope_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=token2,
            board_context=ctx2,
            consumed_token_store=store,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert scope_err.value.code == "board_cost_measurement_scope_mismatch"


def test_legacy_grok_cli_jail_measurement_and_row_window_fail_closed_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Isolate HOME so no host file exists (true disabled-by-default state).
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(lqf, "_normalize_host", lambda host=None: "dev0")

    # 1. seat-window measure-tools --rehearse and --route refuse BEFORE opening grant/binary/output.
    for stage_argv in (
        ["--rehearse", "--route", "staged"],
        ["--route", "staged"],
    ):
        parser = argparse.ArgumentParser()
        seat_window.register_parser(parser.add_subparsers(dest="command"))
        args = parser.parse_args(
            [
                "seat-window",
                "measure-tools",
                "--vendor",
                "grok",
                "--grant",
                "g-test",
                "--binary",
                str(tmp_path / "nonexistent"),
                "--expect-binary-sha256",
                HEX_A,
                "--output",
                str(tmp_path / "out"),
                *stage_argv,
            ]
        )
        code, report = gts.measure_tools_cli(args)
        assert code == 1
        assert report["status"] == "refused"
        assert report["code"] == "live_qualification_grant_disabled"

    # 2. grok_jail_surface.prepare_measurement refuses BEFORE route/sink inspection.
    with pytest.raises(SeatSandboxRefused) as prep_err:
        gjs.prepare_measurement(
            object(),  # type: ignore[arg-type]
            SimpleNamespace(),
            proxy=SimpleNamespace(),
            holder=1,
            command=("/seat/bin/grok",),
            check_route=False,
        )
    assert prep_err.value.code == "grok_tool_surface_unverified"
    assert "live_qualification_grant_disabled" in str(prep_err.value)

    # 3. seat_window.qualify(window="row", vendor="grok") refuses BEFORE claiming attempt or preflight.
    row_result = seat_window.qualify(
        window="row",
        monitoring_policy="bounded",
        repo=str(tmp_path),
        host_class="standard",
        attended=True,
        vendor="grok",
    )
    assert row_result["status"] == "candidate"
    assert row_result["code"] == "live_qualification_grant_disabled"

    # 4. Non-Grok row qualification (e.g. vendor="codex") with an ACTIVE (non-degraded) Grok co-seat
    #    on the composed board MUST ALSO refuse BEFORE claim/preflight/credential staging.
    active_grok = dataclasses.replace(
        seat_profiles.profile_for("grok"),
        preconditions=(),
    )
    monkeypatch.setitem(seat_profiles._REGISTRY, "grok", active_grok)
    monkeypatch.setattr(
        seat_window,
        "claim_window_attempt",
        lambda *a, **k: pytest.fail("must refuse before claiming window attempt"),
    )
    monkeypatch.setattr(
        seat_window,
        "preflight",
        lambda *a, **k: pytest.fail("must refuse before preflight or credential staging"),
    )
    codex_with_active_grok = seat_window.qualify(
        window="row",
        monitoring_policy="bounded",
        repo=str(tmp_path),
        host_class="standard",
        attended=True,
        vendor="codex",
    )
    assert codex_with_active_grok["status"] == "candidate"
    assert codex_with_active_grok["code"] == "live_qualification_grant_disabled"

    # And on an explicitly refused host (display/ai), active Grok co-seat refuses host_unauthorized.
    monkeypatch.setattr(lqf, "_normalize_host", lambda host=None: "display")
    codex_on_display = seat_window.qualify(
        window="row",
        monitoring_policy="bounded",
        repo=str(tmp_path),
        host_class="standard",
        attended=True,
        vendor="codex",
    )
    assert codex_on_display["status"] == "candidate"
    assert codex_on_display["code"] == "live_qualification_host_unauthorized"


def test_window_worker_propagation_canonical_row_version_and_legacy_multi_route_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    import os
    from phase_loop_runtime import panel_invoker, seat_window_supply

    # 1. Board worker threads restore seat_window_supply.ledger_scope(...) without copying
    #    _ACTIVE_QUALIFICATION_WINDOW; in_qualification_window() must return True inside them.
    assert lqf.in_qualification_window() is False
    dummy_ledger = SimpleNamespace(tag="window-ledger")

    def _worker_probe(use_ledger: bool) -> bool:
        if use_ledger:
            with seat_window_supply.ledger_scope(dummy_ledger):  # type: ignore[arg-type]
                return lqf.in_qualification_window()
        return lqf.in_qualification_window()

    with lqf.qualification_window_context("codex"):
        assert lqf.in_qualification_window() is True
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(_worker_probe, False).result() is False
            assert pool.submit(_worker_probe, True).result() is True
    assert lqf.in_qualification_window() is False

    # 2. Row-window early check is non-reserving and binds to the canonical Grok binary digest,
    #    so exhausted build HEX_A refuses while a new build HEX_B is admitted cleanly.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(lqf, "_normalize_host", lambda host=None: "dev0")
    monkeypatch.setattr(lqf, "current_grok_sandbox_rule_digests", lambda: dict(RULES))
    monkeypatch.setattr(lqf, "_resolve_now", lambda now=None: NOW)
    cap1_grant = _valid_grok_grant(max_requests_per_version=1, max_requests_per_utc_day=4)
    grant_dir = tmp_path / ".config" / "consiliency" / "qualification"
    grant_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    grant_path = grant_dir / "grok_standing_grant.v1.json"
    grant_path.write_text(json.dumps(cap1_grant), encoding="utf-8")
    grant_path.chmod(0o600)
    usage_path = tmp_path / ".local" / "state" / "consiliency" / "qualification" / "grok_usage_ledger.v1.json"

    # Simulate _row_ready_codes stopping right after the early fence so no real claim runs.
    monkeypatch.setattr(seat_window, "_row_ready_codes", lambda vendor: ("window_vendor_unavailable", None))
    monkeypatch.setattr(seat_window, "_resolve_grok_version_key", lambda: f"grok:{HEX_A}")
    for _ in range(5):
        res = seat_window._qualify_row(
            vendor="grok",
            monitoring_policy="bounded",
            repo=str(tmp_path),
            host_class="standard",
            attended=True,
            model=None,
            peer_record=None,
        )
        assert res == {"status": "candidate", "code": "window_vendor_unavailable"}
    # Early pre-checks must NOT have mutated/created a synthetic or version usage count.
    assert not usage_path.exists()

    # Now exhaust HEX_A at the launch boundary (1/1).
    lqf.require_live_qualification_authority(
        "grok",
        host="dev0",
        kind="grok_jail_launch_window_board",
        version_key=f"grok:{HEX_A}",
        reserve_usage=True,
        now=NOW,
    )
    refused_old = seat_window._qualify_row(
        vendor="grok",
        monitoring_policy="bounded",
        repo=str(tmp_path),
        host_class="standard",
        attended=True,
        model=None,
        peer_record=None,
    )
    assert refused_old == {"status": "candidate", "code": "live_qualification_version_cap_exhausted"}

    # Switching to a fresh build HEX_B passes the early fence cleanly (no static key exhaustion).
    monkeypatch.setattr(seat_window, "_resolve_grok_version_key", lambda: f"grok:{HEX_B}")
    admitted_new = seat_window._qualify_row(
        vendor="grok",
        monitoring_policy="bounded",
        repo=str(tmp_path),
        host_class="standard",
        attended=True,
        model=None,
        peer_record=None,
    )
    assert admitted_new == {"status": "candidate", "code": "window_vendor_unavailable"}

    # 3. Legacy non-jailed multi-route invocation charges standing usage ONLY inside
    #    _measure_route() AFTER _prepare_route() and _plan_reservation() pass:
    #    - a non-launching validation refusal (rehearsal_required) spends 0 units;
    #    - a validated route launch charges 1 unit before launch, exhausting cap=1 before route 2.
    launched_routes: list[str] = []
    grant_dir_path = tmp_path / "grant-dir"
    grant_dir_path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(grant_dir_path, 0o700)
    results_dir = grant_dir_path / "results"
    results_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(results_dir, 0o700)
    out_dir = tmp_path / "out-dir"
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(out_dir, 0o700)
    grant_dir_fd = os.open(grant_dir_path, os.O_RDONLY)
    try:
        from contextlib import nullcontext

        fake_stage = SimpleNamespace(
            grant_dir=grant_dir_fd,
            output_path=out_dir,
            grant=SimpleNamespace(jailed=False, binary_sha256=HEX_C),
            binary="/usr/bin/grok",
            env={},
            identity=("id", HEX_C),
            help_bytes=b"",
            version_bytes=b"",
            reserved=None,
            local_copy_failed=set(),
        )
        monkeypatch.setattr(gts, "_read_ledger", lambda gd, g: SimpleNamespace())
        monkeypatch.setattr(gts, "_help_and_version", lambda b, e: (b"help", b"ver"))
        monkeypatch.setattr(panel_invoker, "_grok_probe_identity", lambda argv, env: ("id", HEX_C))
        monkeypatch.setattr(gts, "_prepare_route", lambda route: (["grok", route], "grok-4", "ctx", "allow"))
        monkeypatch.setattr(gts, "launch_argv", lambda form, cwd: list(form))
        monkeypatch.setattr(panel_invoker, "_grok_argv_digest", lambda argv: "argv-digest")
        monkeypatch.setattr(gts, "_publication", lambda sha: nullcontext(tmp_path / "pub"))
        monkeypatch.setattr(gts, "_record_attempt", lambda *a, **k: None)
        monkeypatch.setattr(gts, "_withdraw", lambda *a, **k: None)
        monkeypatch.setattr(gts, "_write_reservation", lambda *a, **k: None)

        # 3a. Non-launching _plan_reservation refusal (rehearsal_required) MUST NOT spend standing usage.
        monkeypatch.setattr(
            gts,
            "_plan_reservation",
            lambda ledger, route, argv_digest, context: (_ for _ in ()).throw(
                gts.MeasurementRefused("rehearsal_required")
            ),
        )
        reh_exit, reh_report = gts._run_stage(
            fake_stage, "route", SimpleNamespace(attended=True, route=["route-1"]), {"stage": "route"}
        )
        assert reh_exit == 1 and reh_report["routes"][0]["code"] == "rehearsal_required"
        stored_before = json.loads(usage_path.read_text(encoding="utf-8"))
        assert stored_before["by_version"].get(f"grok:{HEX_C}", 0) == 0

        # 3b. Once _plan_reservation succeeds, _measure_route reserves 1 unit before launch and stops route 2.
        monkeypatch.setattr(
            gts,
            "_plan_reservation",
            lambda ledger, route, argv_digest, context: SimpleNamespace(id=f"res-{route}"),
        )

        def _fake_run_reserved(stage_obj, reservation, *, route, **kwargs) -> dict[str, object]:
            launched_routes.append(route)
            return {"reservation": reservation.id, "revision": 1, "status": "measured"}

        monkeypatch.setattr(gts, "_run_reserved", _fake_run_reserved)
        exit_code, report = gts._run_stage(
            fake_stage,
            "route",
            SimpleNamespace(attended=True, route=["route-1", "route-2"]),
            {"stage": "route"},
        )
    finally:
        os.close(grant_dir_fd)

    assert exit_code == 1
    assert report["status"] == "refused"
    assert launched_routes == ["route-1"]
    assert report["routes"][0]["route"] == "route-1" and report["routes"][0]["status"] == "measured"
    assert report["routes"][1] == {
        "route": "route-2",
        "reserved": False,
        "code": "live_qualification_version_cap_exhausted",
    }
    stored_usage = json.loads(usage_path.read_text(encoding="utf-8"))
    assert stored_usage["by_version"][f"grok:{HEX_C}"] == 1

    # 4. Qualification-window Grok board launches in grok_jail_surface._verify():
    #    - unbudgeted proxy (request_budget=None) MUST fail closed without consuming quota;
    #    - bounded proxy (request_budget=2) MUST reserve the full budget=2 (refusing if remaining < 2).
    from phase_loop_runtime import seat_jail

    fake_jail = seat_jail.SeatJail(
        leg="grok",
        process_owner=("bwrap",),
        path_map={},
        env={},
        pass_fds=(),
        seccomp_fd=-1,
        profile_id="grok-profile",
        profile_digest=HEX_A,
        filter_digest=HEX_A,
        review_dir=str(tmp_path / "rev"),
        tree_dir=str(tmp_path / "tree"),
        provider_path=str(tmp_path / "grok-bin"),
        provider_argv0="/seat/bin/grok",
        gemini_config_dir=str(tmp_path / "cfg"),
        egress_ca=str(tmp_path / "ca.pem"),
        dependency=None,
        dependency_destinations=(),
        dependency_mount_args=(),
    )
    (tmp_path / "grok-bin").write_bytes(b"fake")
    monkeypatch.setattr(gjs, "_names_managed_root", lambda p: False, raising=False)
    monkeypatch.setattr("phase_loop_runtime.seat_subject._names_managed_root", lambda p: False)
    monkeypatch.setattr(gjs, "root_owned_digest", lambda p: HEX_B)
    monkeypatch.setattr(gjs, "production_command", lambda argv0: (argv0, "--staged"))
    expected_argv_digest = gjs.staged_argv_digest()
    monkeypatch.setattr(panel_invoker, "_grok_argv_digest", lambda cmd: expected_argv_digest)
    monkeypatch.setattr(gjs, "_check_mount_policy", lambda j: None)
    monkeypatch.setattr(gjs, "_check_mount_points", lambda j: None)
    monkeypatch.setattr(gjs, "_check_staged_bytes", lambda j, c, p: None)
    monkeypatch.setattr(gjs, "launch_digest", lambda j, cmd, measurement=False: HEX_A)
    monkeypatch.setattr(gjs, "_expected_launch", lambda b: HEX_A)
    checked_budgets: list[int | None] = []
    monkeypatch.setattr(gjs, "_check_proxy", lambda p, h, budget=None: checked_budgets.append(budget))
    monkeypatch.setattr(gjs, "eligibility", lambda b: None)
    monkeypatch.setattr(gjs, "jail_receipt_matches", lambda b, l: SimpleNamespace(surface_digest=HEX_C))
    monkeypatch.setattr(gjs, "jail_context_digest", lambda b: HEX_A)

    # Raise grant cap to per_version=2, per_utc_day=10 for HEX_B budget test.
    cap2_grant = _valid_grok_grant(max_requests_per_version=2, max_requests_per_utc_day=10)
    grant_path.write_text(json.dumps(cap2_grant), encoding="utf-8")

    with seat_window_supply.ledger_scope(dummy_ledger):  # type: ignore[arg-type]
        # Unbudgeted proxy refuses immediately.
        with pytest.raises(SeatSandboxRefused) as unb_err:
            gjs._verify(
                fake_jail,
                mode="board",
                proxy=SimpleNamespace(request_budget=None, socket="/tmp/proxy.sock"),
                holder=1,
                cwd=gjs.SEAT_CWD,
                command=("/seat/bin/grok", "--staged"),
                credential=SimpleNamespace(),
                measurement=None,
            )
        assert "live_qualification_board_proxy_unbudgeted" in str(unb_err.value)
        assert checked_budgets == []

        # Bounded proxy requesting 3 exceeds per_version=2 -> refused before spawn.
        with pytest.raises(SeatSandboxRefused) as over_err:
            gjs._verify(
                fake_jail,
                mode="board",
                proxy=SimpleNamespace(request_budget=3, socket="/tmp/proxy.sock"),
                holder=1,
                cwd=gjs.SEAT_CWD,
                command=("/seat/bin/grok", "--staged"),
                credential=SimpleNamespace(),
                measurement=None,
            )
        assert "live_qualification_version_cap_exhausted" in str(over_err.value)
        assert checked_budgets == []

        # Bounded proxy requesting 2 fits per_version=2 -> passes _check_proxy(budget=2) and charges 2.
        ctx = gjs._verify(
            fake_jail,
            mode="board",
            proxy=SimpleNamespace(request_budget=2, socket="/tmp/proxy.sock"),
            holder=1,
            cwd=gjs.SEAT_CWD,
            command=("/seat/bin/grok", "--staged"),
            credential=SimpleNamespace(),
            measurement=None,
        )
        assert ctx.binary_sha256 == HEX_B
        assert checked_budgets == [2]

    stored_after_board = json.loads(usage_path.read_text(encoding="utf-8"))
    assert stored_after_board["by_version"][f"grok:{HEX_B}"] == 2

    # 5. Legacy W1 qualification boards MUST also fence active Grok co-seat BEFORE
    #    owner_w1_approved()/preflight() AND propagate qualification_window_context inside
    #    panel_invoker._window_worker_scope() even when in_window=False (W1 has no ledger).
    monkeypatch.setattr(
        seat_window,
        "owner_w1_approved",
        lambda *a, **k: pytest.fail("W1 must refuse before owner_w1_approved when Grok co-seat is unauthorized"),
    )
    active_grok = dataclasses.replace(seat_profiles.profile_for("grok"), preconditions=())
    monkeypatch.setitem(seat_profiles._REGISTRY, "grok", active_grok)
    # Remove standing grant so Grok co-seat is disabled-by-default.
    grant_path.unlink()
    w1_refused = seat_window.qualify(
        window="W1",
        monitoring_policy="bounded",
        repo=str(tmp_path),
        host_class="standard",
        attended=True,
        vendor="gemini",
    )
    assert w1_refused == {"status": "candidate", "code": "live_qualification_grant_disabled"}

    # Even in a W1 worker thread (registered board with in_window=False, ledger=None),
    # _window_worker_scope() must set qualification_window_context so in_qualification_window() is True.
    fake_auth = SimpleNamespace(tag="w1-auth")
    with panel_invoker._window_board_registration(
        fake_auth,  # type: ignore[arg-type]
        SimpleNamespace(),
        leg="gemini",
        ledger=None,
        in_window=False,
    ):
        def _w1_worker_check() -> bool:
            with panel_invoker._window_worker_scope(fake_auth, "grok"):  # type: ignore[arg-type]
                return lqf.in_qualification_window()

        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(_w1_worker_check).result() is True
    assert lqf.in_qualification_window() is False


def test_dangling_symlinks_symlink_locks_and_missing_fcntl_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = _valid_grok_grant()
    key_file = _write_owner_key_file(tmp_path)

    # 1. Dangling symlink at usage_ledger_path MUST fail closed (never reset spend caps).
    dangling_ledger = tmp_path / "dangling-usage.json"
    dangling_ledger.symlink_to(tmp_path / "does-not-exist-ledger.json")
    with pytest.raises(lqf.LiveQualificationFenceError) as err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key="grok:1.0.0",
            usage_ledger_path=dangling_ledger,
            standing_grant=grant,
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert err.value.code == "live_qualification_usage_ledger_invalid"
    assert dangling_ledger.is_symlink()

    # 2. Symlink lock file for usage ledger MUST raise LiveQualificationFenceError (not raw OSError).
    ledger_with_sym_lock = tmp_path / "usage-symlock.json"
    (tmp_path / f".{ledger_with_sym_lock.name}.lock").symlink_to(tmp_path / "lock-target")
    with pytest.raises(lqf.LiveQualificationFenceError) as lock_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key="grok:1.0.0",
            usage_ledger_path=ledger_with_sym_lock,
            standing_grant=grant,
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert lock_err.value.code == "live_qualification_usage_ledger_invalid"

    # 3. Dangling symlink at consumed_token_store MUST fail closed (never reset single-use tokens).
    dangling_store = tmp_path / "dangling-consumed.json"
    dangling_store.symlink_to(tmp_path / "does-not-exist-store.json")
    token, ctx = _valid_board_token_and_context(token_id="bcm-dangling-001")
    with pytest.raises(lqf.LiveQualificationFenceError) as store_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=token,
            board_context=ctx,
            consumed_token_store=dangling_store,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert store_err.value.code == "board_cost_measurement_token_invalid"
    assert dangling_store.is_symlink()

    # 4. Symlink lock file for consumed token store MUST raise LiveQualificationFenceError.
    store_with_sym_lock = tmp_path / "consumed-symlock.json"
    (tmp_path / f".{store_with_sym_lock.name}.lock").symlink_to(tmp_path / "store-lock-target")
    with pytest.raises(lqf.LiveQualificationFenceError) as slock_err:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=token,
            board_context=ctx,
            consumed_token_store=store_with_sym_lock,
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert slock_err.value.code == "board_cost_measurement_token_invalid"

    # 5. Missing fcntl (Windows / non-POSIX) MUST fail closed cleanly for both ledger & token store.
    monkeypatch.setattr(lqf, "fcntl", None)
    with pytest.raises(lqf.LiveQualificationFenceError) as nf_ledger:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            version_key="grok:1.0.0",
            usage_ledger_path=tmp_path / "clean-ledger.json",
            standing_grant=grant,
            current_sandbox_rule_digests=RULES,
            now=NOW,
        )
    assert nf_ledger.value.code == "live_qualification_usage_ledger_invalid"

    with pytest.raises(lqf.LiveQualificationFenceError) as nf_store:
        lqf.require_live_qualification_authority(
            "grok",
            host="dev0",
            kind="row_window_board",
            mode="board_cost_measurement",
            board_measurement_token=token,
            board_context=ctx,
            consumed_token_store=tmp_path / "clean-store.json",
            trusted_owner_key_path=key_file,
            now=NOW,
        )
    assert nf_store.value.code == "board_cost_measurement_token_invalid"


def test_refused_display_prefix_fqdn_hosts_and_board_composition_type_strictness(
    tmp_path: Path,
) -> None:
    key_file = _write_owner_key_file(tmp_path)
    store = tmp_path / "consumed.json"
    ledger = tmp_path / "usage.json"

    # 1. display* and FQDN ai/display hosts are refused unconditionally in live & board measurement modes.
    for bad_host in ("display1", "display-box.internal", "AI.local", "display.example.com"):
        with pytest.raises(lqf.LiveQualificationFenceError) as live_err:
            lqf.require_live_qualification_authority(
                "codex",
                host=bad_host,
                version_key="codex:1.0.0",
                usage_ledger_path=ledger,
                standing_grant=_valid_grok_grant(
                    schema="codex_standing_grant.v1",
                    vendor="codex",
                    authorized_hosts=[bad_host],
                ),
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert live_err.value.code == "live_qualification_host_unauthorized"

        tok, ctx = _valid_board_token_and_context(token_id="bcm-bad-host")
        with pytest.raises(lqf.LiveQualificationFenceError) as meas_err:
            lqf.require_live_qualification_authority(
                "grok",
                host=bad_host,
                kind="row_window_board",
                mode="board_cost_measurement",
                board_measurement_token=tok,
                board_context=ctx,
                consumed_token_store=store,
                trusted_owner_key_path=key_file,
                now=NOW,
            )
        assert meas_err.value.code == "live_qualification_host_unauthorized"

    # 2. authorized_hosts rejects non-string, blank, FQDN ai.*, or display* entries.
    for bad_hosts in (
        ["dev0", "ai.internal"],
        ["dev0", "display1.local"],
        ["dev0", ""],
        ["dev0", 42],
    ):
        with pytest.raises(lqf.LiveQualificationFenceError) as ah_err:
            lqf.require_live_qualification_authority(
                "codex",
                host="dev0",
                version_key="codex:1.0.0",
                usage_ledger_path=ledger,
                standing_grant=_valid_grok_grant(
                    schema="codex_standing_grant.v1",
                    vendor="codex",
                    authorized_hosts=bad_hosts,
                ),
                current_sandbox_rule_digests=RULES,
                now=NOW,
            )
        assert ah_err.value.code == "live_qualification_host_unauthorized"

    # 3. Non-sequence board_context["board_composition"] fails closed with scope mismatch (never TypeError).
    tok_s, ctx_s = _valid_board_token_and_context(token_id="bcm-bad-comp")
    for bad_comp in (123, "grok", {"a": 1}):
        bad_ctx = dict(ctx_s, board_composition=bad_comp)
        with pytest.raises(lqf.LiveQualificationFenceError) as comp_err:
            lqf.require_live_qualification_authority(
                "grok",
                host="dev0",
                kind="row_window_board",
                mode="board_cost_measurement",
                board_measurement_token=tok_s,
                board_context=bad_ctx,
                consumed_token_store=store,
                trusted_owner_key_path=key_file,
                now=NOW,
            )
        assert comp_err.value.code == "board_cost_measurement_scope_mismatch"
    assert not store.exists()


def test_private_json_io_strictness_overflow_floats_locks_and_umask_002(tmp_path: Path) -> None:
    import os

    # 1. Duplicate keys, NaN/Infinity, overflowing JSON floats (1e400), and dangling symlinks fail closed.
    for payload in (
        b'{"enabled":true,"enabled":false}',
        b'{"enabled":false,"x":NaN}',
        b'{"enabled":false,"x":1e400}',
    ):
        grant_file = tmp_path / "grant.json"
        grant_file.write_bytes(payload)
        grant_file.chmod(0o600)
        with pytest.raises(lqf.LiveQualificationFenceError) as err:
            lqf.load_active_standing_grant("grok", grant_path=grant_file)
        assert err.value.code == "live_qualification_grant_invalid"

    dangling = tmp_path / "dangling-grant.json"
    dangling.symlink_to(tmp_path / "does-not-exist.json")
    with pytest.raises(lqf.LiveQualificationFenceError) as sym_err:
        lqf.load_active_standing_grant("grok", grant_path=dangling)
    assert sym_err.value.code == "live_qualification_grant_invalid"

    # 2. Oversized private JSON file fails closed before decoding.
    oversized = tmp_path / "big.json"
    oversized.write_bytes(b" " * (lqf._MAX_PRIVATE_JSON_BYTES + 1))
    oversized.chmod(0o600)
    with pytest.raises(lqf.LiveQualificationFenceError) as size_err:
        lqf.load_active_standing_grant("grok", grant_path=oversized)
    assert size_err.value.code == "live_qualification_grant_invalid"

    # 3. allow_nan=False on atomic writes and canonical token signing payload.
    with pytest.raises(ValueError):
        lqf._atomic_write_private_json(tmp_path / "nan.json", {"x": float("inf")})
    with pytest.raises(ValueError):
        lqf._canonical_token_payload_bytes({"x": float("nan")})

    # 4. World/group-readable lock file fails closed.
    ledger = tmp_path / "locks" / "usage.json"
    ledger.parent.mkdir(mode=0o700)
    lock_file = ledger.parent / f".{ledger.name}.lock"
    lock_file.write_bytes(b"")
    lock_file.chmod(0o644)
    with pytest.raises(lqf.LiveQualificationFenceError) as lock_err:
        lqf._check_and_reserve_standing_usage(
            ledger_path=ledger,
            vendor="grok",
            version_key="grok:1.0.0",
            utc_day="2026-12-02",
            max_per_version=4,
            max_per_utc_day=15,
            requested_count=1,
            reserve_usage=False,
        )
    assert lock_err.value.code == "live_qualification_usage_ledger_invalid"

    # 5. Stepwise parent creation sets 0700 on missing intermediate parents under umask 002.
    old_umask = os.umask(0o002)
    try:
        nested_ledger = tmp_path / "umask-root" / "phase-loop" / "fence" / "usage.json"
        lqf._check_and_reserve_standing_usage(
            ledger_path=nested_ledger,
            vendor="grok",
            version_key="grok:1.0.0",
            utc_day="2026-12-02",
            max_per_version=4,
            max_per_utc_day=15,
            requested_count=1,
            reserve_usage=True,
        )
        assert (tmp_path / "umask-root").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "umask-root" / "phase-loop").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "umask-root" / "phase-loop" / "fence").stat().st_mode & 0o777 == 0o700
        assert nested_ledger.stat().st_mode & 0o777 == 0o600
    finally:
        os.umask(old_umask)


@pytest.fixture
def standalone_grok(tmp_path, monkeypatch):
    """A ``grok`` command outside the managed releases. It is never run. Yields its path and
    the paths whose digest was asked for: a real one must belong to root."""
    stub = tmp_path / "bin" / "grok"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(stub.parent))
    monkeypatch.setattr(lqf, "_normalize_host", lambda host=None: "dev0")
    asked: list[str] = []
    monkeypatch.setattr(gjs, "root_owned_digest", lambda path: asked.append(path) or HEX_A)
    return stub.resolve(), asked


def test_the_version_key_of_a_standalone_grok_is_its_digest(standalone_grok, monkeypatch):
    stub, asked = standalone_grok
    assert seat_window._resolve_grok_version_key() == f"grok:{HEX_A}"
    assert asked == [str(stub)]

    def refuse(path):
        raise gjs.JailRefused("ownership chain")

    monkeypatch.setattr(gjs, "root_owned_digest", refuse)
    assert seat_window._resolve_grok_version_key() is None


@pytest.mark.parametrize("vendor", ["claude", "codex", "grok"])
def test_a_row_window_beside_a_standalone_grok_ends_in_a_typed_refusal(
        standalone_grok, monkeypatch, vendor):
    """Grok is ready as a co-seat, and no standing grant exists."""
    monkeypatch.setattr(gjs, "precondition_code", lambda: None)
    result = seat_window.qualify(
        window="row", monitoring_policy="bounded", repo=str(standalone_grok[0].parent),
        host_class="standard", attended=True, vendor=vendor)
    assert result == {"status": "candidate", "code": "live_qualification_grant_disabled"}
    assert standalone_grok[1] == [str(standalone_grok[0])]
