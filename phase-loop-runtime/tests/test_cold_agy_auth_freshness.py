"""Regression tests ensuring bounded cold-agy preflight requalification runs
after ReviewIsolationAuthorization activation (Consiliency/agent-harness#2473)."""

from __future__ import annotations

import platform
from pathlib import Path
from types import SimpleNamespace

import pytest

from phase_loop_runtime import cli
from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_window as sw
from phase_loop_runtime import seat_window_supply as supply
from phase_loop_runtime.advisor_board import DEFAULT_BOARD
from phase_loop_runtime.advisor_board import backing as backing_mod
from phase_loop_runtime.advisor_board.advisory_contract import ADVISORY_CONTRACT

_linux_only = pytest.mark.skipif(
    platform.system() != "Linux", reason="HARDEN review isolation requires Linux"
)


def _prepare_bundle_and_auth(tmp_path: Path):
    brief_path = tmp_path / "advisory-contract.md"
    brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
    bundle = tmp_path / "bundle.md"
    bundle.write_text("clean review bundle\n", encoding="utf-8")
    authority = cli._advisory_review_authority(tmp_path)
    token = backing_mod.set_review_instruction_digest(ADVISORY_CONTRACT)
    try:
        auth = backing_mod.prepare_review_isolation_authorization(
            DEFAULT_BOARD,
            bundle.read_text(encoding="utf-8"),
            mode="review",
            canonical_repo_authority=authority,
            stage_review_tree=False,
        )
    finally:
        backing_mod.reset_review_instruction_digest(token)
    return brief_path, bundle, authority, auth


@_linux_only
def test_slow_cold_agy_requalify_past_pre_activation_window_does_not_expire_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock_ns = [1_000_000_000_000]
    monkeypatch.setattr(backing_mod.time, "monotonic_ns", lambda: clock_ns[0])

    brief_path, bundle, authority, auth = _prepare_bundle_and_auth(tmp_path)
    lease = backing_mod._lease_for(auth)
    seen: dict[str, object] = {}

    class _StopAfterRequalify(RuntimeError):
        pass

    def _slow_requalify(board, env=None, cancel_event=None, stream_dir=None, *, heartbeat=False):
        assert heartbeat is False
        # Lease MUST already be active before cold agy requalification starts.
        seen["active_during_requalify"] = lease.active
        seen["closed_during_requalify"] = lease.closed
        # Simulate a 90s cold agy qualification (3x the 30s pre-activation freshness window).
        clock_ns[0] += 3 * backing_mod._PRE_ACTIVATION_FRESHNESS_NS

    def _stop_after_preflight(*args, **kwargs):
        seen["reached_post_requalify"] = True
        seen["active_post_requalify"] = lease.active
        raise _StopAfterRequalify("verified activation before cold requalify")

    monkeypatch.setattr(pi, "board_preflight_requalify", _slow_requalify)
    monkeypatch.setattr(pi, "_resolve_and_validate_board", _stop_after_preflight)

    with pytest.raises(_StopAfterRequalify):
        pi.invoke_board(
            DEFAULT_BOARD,
            "",
            artifact_ref=str(bundle),
            brief_ref=str(brief_path),
            repo_dir=str(tmp_path),
            review_authorization=auth,
            canonical_repo_authority=authority,
        )

    assert seen == {
        "active_during_requalify": True,
        "closed_during_requalify": False,
        "reached_post_requalify": True,
        "active_post_requalify": True,
    }
    assert lease.closed is True


@_linux_only
def test_expired_and_forged_authorizations_are_refused_before_board_preflight_requalify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock_ns = [2_000_000_000_000]
    monkeypatch.setattr(backing_mod.time, "monotonic_ns", lambda: clock_ns[0])
    brief_path, bundle, authority, auth = _prepare_bundle_and_auth(tmp_path)

    requalify_calls: list[object] = []
    monkeypatch.setattr(
        pi,
        "board_preflight_requalify",
        lambda *a, **k: requalify_calls.append((a, k)),
    )

    # 1. Expired pre-minted authorization (>30s before invoke_board).
    clock_ns[0] += backing_mod._PRE_ACTIVATION_FRESHNESS_NS + 1_000_000_000
    expired_result = pi.invoke_board(
        DEFAULT_BOARD,
        "",
        artifact_ref=str(bundle),
        brief_ref=str(brief_path),
        repo_dir=str(tmp_path),
        review_authorization=auth,
        canonical_repo_authority=authority,
    )
    assert requalify_calls == []
    assert all(leg.status == "UNAVAILABLE" for leg in expired_result.legs)
    assert all(
        "HARDEN review authorization expired before activation" in str(leg.detail or "")
        for leg in expired_result.legs
    )

    # 2. Forged authorization object.
    forged_result = pi.invoke_board(
        DEFAULT_BOARD,
        "",
        artifact_ref=str(bundle),
        brief_ref=str(brief_path),
        repo_dir=str(tmp_path),
        review_authorization=SimpleNamespace(monitoring_policy="bounded"),
        canonical_repo_authority=authority,
    )
    assert requalify_calls == []
    assert all(leg.status == "UNAVAILABLE" for leg in forged_result.legs)
    assert all(
        "missing or forged HARDEN review authorization" in str(leg.detail or "")
        for leg in forged_result.legs
    )


@_linux_only
def test_value_error_from_board_preflight_requalify_returns_policy_refusal_and_closes_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_path, bundle, authority, auth = _prepare_bundle_and_auth(tmp_path)
    lease = backing_mod._lease_for(auth)

    def _raise_value_error(*args, **kwargs):
        assert lease.active is True
        raise ValueError("gemini_heartbeat_capability_unavailable")

    monkeypatch.setattr(pi, "board_preflight_requalify", _raise_value_error)

    result = pi.invoke_board(
        DEFAULT_BOARD,
        "",
        artifact_ref=str(bundle),
        brief_ref=str(brief_path),
        repo_dir=str(tmp_path),
        review_authorization=auth,
        canonical_repo_authority=authority,
    )

    assert len(result.legs) == len(DEFAULT_BOARD.seats)
    for index, leg in enumerate(result.legs):
        assert leg.status == "UNAVAILABLE"
        assert leg.detail == "gemini_heartbeat_capability_unavailable"
        assert getattr(leg, "_review_monitoring", None) == {
            "schema": "review_monitoring.v1",
            "requested_policy": "bounded",
            "effective_policy": None,
            "seat_position": index,
            "model_deadline_s": None,
            "terminal_reason": "policy_refusal",
        }
    assert lease.closed is True


@_linux_only
def test_registered_k1_window_refused_in_agy_reservation_propagates_and_closes_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_path, bundle, authority, auth = _prepare_bundle_and_auth(tmp_path)
    lease = backing_mod._lease_for(auth)

    # Exhaust agy_cold_help (0 budget) so _window_agy_reservation raises WindowRefused
    # directly inside invoke_board (after agy_first_use=3 reserves) without any wrapper.
    envelope = dict(supply.required_envelope("gemini"), agy_cold_help=0)
    ledger = supply.WindowLedger(
        tmp_path / "k1-ledger.jsonl",
        envelope,
        clock=lambda: 1_776_000_000.0,
    )
    ledger.bind(
        sw._snapshot_entries("gemini", ["claude", "codex", "grok"]),
        sw.ledger_routes("gemini"),
    )
    requalify_called = False

    def _forbid_requalify(*args, **kwargs):
        nonlocal requalify_called
        requalify_called = True

    monkeypatch.setattr(pi, "board_preflight_requalify", _forbid_requalify)

    with pi._window_board_registration(auth, SimpleNamespace(), ledger=ledger):
        with pytest.raises(supply.WindowRefused):
            pi.invoke_board(
                DEFAULT_BOARD,
                "",
                artifact_ref=str(bundle),
                brief_ref=str(brief_path),
                repo_dir=str(tmp_path),
                review_authorization=auth,
                canonical_repo_authority=authority,
            )
        # Lease MUST already be closed by invoke_board's own finally before any wrapper cleanup.
        assert lease.closed is True

    assert requalify_called is False
    assert ledger.counts()["agy_first_use"] == 3
    assert ledger.counts().get("agy_cold_help", 0) == 0


@_linux_only
def test_unbound_direct_spawn_refusal_skips_board_preflight_requalify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requalify_calls: list[object] = []
    monkeypatch.setattr(
        pi,
        "board_preflight_requalify",
        lambda *a, **k: requalify_calls.append((a, k)),
    )

    result = pi.invoke_board(
        DEFAULT_BOARD,
        "fixture",
        base_env={"HOME": str(tmp_path), "PATH": str(tmp_path)},
        monitoring_policy="bounded",
        spawn=lambda *_a, **_k: pytest.fail("direct spawn executed"),
    )

    assert requalify_calls == []
    assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
    assert all(
        leg.detail == "unbound_direct_review_invocation_refused" for leg in result.legs
    )


@_linux_only
def test_heartbeat_only_still_runs_preflight_before_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brief_path = tmp_path / "advisory-contract.md"
    brief_path.write_text(ADVISORY_CONTRACT, encoding="utf-8")
    bundle = tmp_path / "bundle.md"
    bundle.write_text("clean review bundle\n", encoding="utf-8")
    authority = cli._advisory_review_authority(tmp_path)
    token = backing_mod.set_review_instruction_digest(ADVISORY_CONTRACT)
    try:
        auth = backing_mod.prepare_review_isolation_authorization(
            DEFAULT_BOARD,
            bundle.read_text(encoding="utf-8"),
            mode="review",
            canonical_repo_authority=authority,
            monitoring_policy="heartbeat_only",
            stage_review_tree=False,
        )
    finally:
        backing_mod.reset_review_instruction_digest(token)
    lease = backing_mod._lease_for(auth)
    seen: dict[str, object] = {}

    def _preflight_hb(board, monitoring_policy, env=None, cancel_event=None, stream_dir=None):
        assert monitoring_policy == "heartbeat_only"
        seen["active_during_heartbeat_preflight"] = lease.active
        raise ValueError("gemini_heartbeat_capability_unavailable")

    monkeypatch.setattr(pi, "_preflight_gemini_heartbeat", _preflight_hb)

    result = pi.invoke_board(
        DEFAULT_BOARD,
        "",
        artifact_ref=str(bundle),
        brief_ref=str(brief_path),
        repo_dir=str(tmp_path),
        review_authorization=auth,
        canonical_repo_authority=authority,
        monitoring_policy="heartbeat_only",
    )

    assert seen == {"active_during_heartbeat_preflight": False}
    assert all(leg.status == "UNAVAILABLE" for leg in result.legs)
    assert all(leg.detail == "gemini_heartbeat_capability_unavailable" for leg in result.legs)
    assert lease.active is False
