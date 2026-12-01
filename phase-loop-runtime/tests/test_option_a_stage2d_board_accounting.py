"""Option A Stage 2D (part 2): board-route verifiable HTTP POST accounting wiring & validation."""

from __future__ import annotations

import contextlib
import copy
import threading
from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker as pi
from phase_loop_runtime import seat_egress_proxy, seat_window


def _synthetic_proxy(
    *,
    allowlist_id: str = "grok-review",
    request_accounting: bool = True,
    requests: int = 3,
    allowed_posts: int = 2,
    complete: bool = True,
    killed: bool = False,
) -> seat_egress_proxy.SeatEgressProxy:
    proxy = seat_egress_proxy.SeatEgressProxy(
        socket=None,  # type: ignore[arg-type]
        proxy_url="http://127.0.0.1:0",
        allowlist_id=allowlist_id,
        allowlist_digest="a" * 64,
        ca_cert=None,  # type: ignore[arg-type]
        ca_sha256="b" * 64,
        inner_sni_check=True,
        process=None,  # type: ignore[arg-type]
        request_budget=None,
        request_accounting=request_accounting,
    )
    proxy._cond = threading.Condition()
    items: list[tuple[str, object]] = []
    for idx in range(requests):
        method = "POST" if idx < allowed_posts else "GET"
        items.append(
            (
                "request",
                seat_egress_proxy.RequestEvent(
                    method=method,
                    host="cli-chat-proxy.grok.com",
                    path="/v1/chat/completions",
                    decision="allow",
                    cause=None,
                ),
            )
        )
    proxy._items = items
    proxy._exited = True
    proxy._eof = complete
    proxy._returncode = 0 if complete else -9
    proxy._killed = killed
    proxy._protocol_error = False
    if complete:
        proxy._end = {
            "event": "end",
            "requests": requests,
            "counted": allowed_posts,
            "budget": None,
        }
    else:
        proxy._end = None
    return proxy


def test_grok_board_leg_egress_captures_complete_and_interrupted_post_accounting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    complete_proxy = _synthetic_proxy(requests=4, allowed_posts=3, complete=True)
    interrupted_proxy = _synthetic_proxy(requests=2, allowed_posts=1, complete=False, killed=True)
    seen_accounting_flags: list[bool] = []
    proxies = iter([complete_proxy, interrupted_proxy])

    @contextlib.contextmanager
    def fake_review_egress(*, timeout_s, request_budget=None, request_accounting=False):
        seen_accounting_flags.append(bool(request_accounting))
        yield next(proxies), ("bwrap-proxy-prefix",)

    monkeypatch.setattr(pi, "_grok_review_egress", fake_review_egress)
    monkeypatch.setattr(pi._grok_surface, "bridged_to", lambda prefix, proxy: True)

    run = pi._WindowBoardLegRuntime(qualification_input=SimpleNamespace(), leg="grok")
    sink: list[dict[str, object]] = []

    # 1. Clean board leg completion -> complete=True, incomplete=False, allowed_posts=3.
    with pi._grok_board_leg_egress(timeout_s=60.0, window_run=run, accounting_sink=sink):
        pass
    assert seen_accounting_flags == [True]
    assert len(sink) == 1
    assert sink[0]["complete"] is True
    assert sink[0]["incomplete"] is False
    assert sink[0]["allowed_posts"] == 3
    assert sink[0]["requests"] == 4

    obs_complete = run.board_post_accounting_observation()
    assert obs_complete is not None
    ok, status = seat_window.validate_board_post_accounting_observation(obs_complete)
    assert (ok, status) == (True, "complete")
    assert obs_complete["summary"]["observed_allowed_posts"] == 3

    # 2. Interrupted board leg (exception raised while proxy killed) -> explicitly incomplete=True.
    with pytest.raises(RuntimeError, match="interrupted"):
        with pi._grok_board_leg_egress(timeout_s=60.0, window_run=run, accounting_sink=sink):
            raise RuntimeError("interrupted")

    assert seen_accounting_flags == [True, True]
    assert len(sink) == 2
    assert sink[1]["complete"] is False
    assert sink[1]["incomplete"] is True

    obs_partial = run.board_post_accounting_observation()
    assert obs_partial is not None
    ok, status = seat_window.validate_board_post_accounting_observation(obs_partial)
    assert (ok, status) == (True, "incomplete")
    assert obs_partial["summary"]["complete"] is False
    assert obs_partial["summary"]["incomplete"] is True
    assert obs_partial["summary"]["start_count"] == 2
    assert obs_partial["summary"]["complete_starts"] == 1
    assert obs_partial["summary"]["incomplete_starts"] == 1
    assert obs_partial["summary"]["observed_allowed_posts"] == 4


def test_seat_window_egress_observation_retains_and_validates_board_post_accounting() -> None:
    complete_rec = seat_egress_proxy.board_post_accounting(
        _synthetic_proxy(requests=3, allowed_posts=2, complete=True)
    ).to_record()
    accounting = {
        "schema": seat_window.BOARD_POST_ACCOUNTING_OBSERVATION_SCHEMA,
        "starts": [complete_rec],
        "summary": seat_egress_proxy.summarize_board_post_observations([complete_rec]),
    }
    board = SimpleNamespace(
        board_sha256="1" * 64,
        delivered_turn_sha256="2" * 64,
        exec_record_sha256="3" * 64,
        tool_receipt_sha256="4" * 64,
        board_post_accounting=accounting,
    )
    leg_obs = SimpleNamespace(stream=None, input_sha256="5" * 64)
    measured = SimpleNamespace(stream=None, bracket=None)

    egress_obs = seat_window._egress_observation("ctx-1", measured, board, leg_obs)
    assert "board_post_accounting" in egress_obs
    assert seat_window.validate_board_post_accounting_observation(
        egress_obs["board_post_accounting"]
    ) == (True, "complete")

    # Without board_post_accounting (legacy/golden path), key stays omitted.
    legacy_board = SimpleNamespace(
        board_sha256="1" * 64,
        delivered_turn_sha256="2" * 64,
        exec_record_sha256="3" * 64,
        tool_receipt_sha256="4" * 64,
    )
    legacy_obs = seat_window._egress_observation("ctx-1", measured, legacy_board, leg_obs)
    assert "board_post_accounting" not in legacy_obs


def test_validate_board_post_accounting_rejects_tampering_and_inconsistencies() -> None:
    complete_rec = seat_egress_proxy.board_post_accounting(
        _synthetic_proxy(requests=3, allowed_posts=2, complete=True)
    ).to_record()
    base = {
        "schema": seat_window.BOARD_POST_ACCOUNTING_OBSERVATION_SCHEMA,
        "starts": [complete_rec],
        "summary": seat_egress_proxy.summarize_board_post_observations([complete_rec]),
    }
    assert seat_window.validate_board_post_accounting_observation(base) == (True, "complete")

    # 1. Tampered summary allowed_posts fails closed.
    tampered_summary = copy.deepcopy(base)
    tampered_summary["summary"]["observed_allowed_posts"] = 99
    assert seat_window.validate_board_post_accounting_observation(tampered_summary) == (
        False,
        "board_post_accounting_summary_mismatch",
    )

    # 2. Forged complete=True on killed/marker-missing detail fails closed.
    forged_complete = copy.deepcopy(base)
    forged_complete["starts"][0]["detail"]["killed"] = True
    assert seat_window.validate_board_post_accounting_observation(forged_complete) == (
        False,
        "board_post_accounting_complete_detail_inconsistent",
    )

    # 3. Forged complete=True with non-"complete" reason fails closed.
    bad_reason = copy.deepcopy(base)
    bad_reason["starts"][0]["reason"] = "proxy_killed"
    assert seat_window.validate_board_post_accounting_observation(bad_reason) == (
        False,
        "board_post_accounting_reason_inconsistent",
    )

    # 4. Inconsistent complete/incomplete flags fail closed.
    bad_flags = copy.deepcopy(base)
    bad_flags["starts"][0]["incomplete"] = True
    assert seat_window.validate_board_post_accounting_observation(bad_flags) == (
        False,
        "board_post_accounting_flags_inconsistent",
    )

    # 5. Empty starts list fails closed.
    empty_starts = copy.deepcopy(base)
    empty_starts["starts"] = []
    assert seat_window.validate_board_post_accounting_observation(empty_starts) == (
        False,
        "board_post_accounting_starts_invalid",
    )

    # 6. Complete=True with stdout_eof=False or nonzero exit_status fails closed.
    no_eof = copy.deepcopy(base)
    no_eof["starts"][0]["detail"]["stdout_eof"] = False
    assert seat_window.validate_board_post_accounting_observation(no_eof) == (
        False,
        "board_post_accounting_complete_detail_inconsistent",
    )
    nonzero_exit = copy.deepcopy(base)
    nonzero_exit["starts"][0]["detail"]["exit_status"] = 1
    assert seat_window.validate_board_post_accounting_observation(nonzero_exit) == (
        False,
        "board_post_accounting_complete_detail_inconsistent",
    )


def test_window_board_launch_flushes_accounting_to_sink_on_keyboard_interrupt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    interrupted_proxy = _synthetic_proxy(requests=2, allowed_posts=1, complete=False, killed=True)

    monkeypatch.setattr(
        pi,
        "prepare_review_isolation_authorization",
        lambda *a, **k: SimpleNamespace(staged_tree_sha256="c" * 64),
    )
    monkeypatch.setattr(pi, "close_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(
        "phase_loop_runtime.advisor_board.composition.compose_review_board_report",
        lambda: SimpleNamespace(
            board=SimpleNamespace(name="b", purpose="p", seats=()),
            policy_outcome=lambda _tier: SimpleNamespace(status="admitted"),
        ),
    )
    monkeypatch.setattr(
        "phase_loop_runtime.president_adapter.build_president_invoke",
        lambda *a, **k: (lambda *_a, **_k: {"status": "ok"}),
    )

    def interrupted_invoke_board(*args, **kwargs):
        auth = kwargs["review_authorization"]
        run = pi._registered_window_board(auth)
        assert run is not None
        run.record_proxy_accounting(interrupted_proxy)
        raise KeyboardInterrupt("simulated host interruption")

    monkeypatch.setattr(pi, "invoke_board", interrupted_invoke_board)

    sink: list[dict[str, object]] = []
    spec = pi.WindowBoardSpec(
        qualification_input=SimpleNamespace(repo=repo),
        monitoring_policy="bounded",
        leg="grok",
    )
    with pytest.raises(KeyboardInterrupt, match="simulated host interruption"):
        with pi.window_board_post_accounting_sink(sink):
            pi.window_board_launch(spec)

    assert len(sink) == 1
    assert sink[0]["summary"]["incomplete"] is True
    assert sink[0]["summary"]["complete"] is False
    assert sink[0]["summary"]["observed_allowed_posts"] == 1
    assert seat_window.validate_board_post_accounting_observation(sink[0]) == (True, "incomplete")
