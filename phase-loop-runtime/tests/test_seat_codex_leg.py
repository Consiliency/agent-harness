"""Codex preparation and parent-held post-launch decisions, without a provider."""
import contextlib
from dataclasses import replace
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import panel_invoker as pi, seat_codex_credential as cred, seat_jail
from phase_loop_runtime.seat_subject import SeatSubject
from test_seat_codex_credential import _login, _claims
from test_seat_codex_evidence import stream
from test_seat_resource_caps import isolated as isolated, memory_host as memory_host, _memory_readings
from test_seat_profile_codex import codex_profile as _codex_profile

codex_profile = _codex_profile


@pytest.mark.parametrize("mask", [0o077, 0o027])
def test_egress_ca_copy_is_readable_by_the_seat_under_a_private_umask(tmp_path, mask):
    source = tmp_path / "source-ca.pem"
    source.write_bytes(b"public certificate bytes")
    seat = tmp_path / "seat"
    seat.mkdir(mode=0o700)
    previous = os.umask(mask)
    try:
        copied = pi._write_egress_ca(seat, source)
    finally:
        os.umask(previous)
    assert copied.read_bytes() == source.read_bytes()
    assert copied.stat().st_mode & 0o777 == 0o444
    assert seat.stat().st_mode & 0o777 == 0o700


def prepare(tmp_path, monkeypatch, *, expiry=None):
    from phase_loop_runtime.seat_codex_runtime import CODEX_RUNTIME_FILES
    root = tmp_path / "vendor/x86_64-unknown-linux-musl"
    for relative in CODEX_RUNTIME_FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        path.chmod(0o755 if relative.startswith(("bin/", "codex-path/")) else 0o644)
    for directory in (tmp_path / "vendor", root, root / "bin", root / "codex-path"):
        directory.chmod(0o755)
    review = tmp_path / "review"
    tree = review / "reviewed-tree"
    tree.mkdir(parents=True)
    tree_fd = seat_jail.open_dir_nofollow(tree)
    try:
        digest = seat_jail.tree_manifest_sha256_at(tree_fd)
    finally:
        os.close(tree_fd)
    auth = tmp_path / "operator/.codex/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps(_login(claims=_claims(exp=expiry or int(time.time()) + 7200))))
    auth.chmod(0o600)
    resolutions = []
    def resolve(*args):
        resolutions.append(args)
        return SeatSubject("codex", "standalone", root / "bin/codex", None, None), None
    monkeypatch.setattr(pi, "_resolved_jail_subject", resolve)
    from test_seat_codex_cli_shape import EXEC_HELP_0_167_0, FEATURES_0_167_0
    monkeypatch.setattr(pi, "run_provider", lambda cmd, **k: SimpleNamespace(
        returncode=0, stdout=EXEC_HELP_0_167_0 if "--help" in cmd else FEATURES_0_167_0))
    ca = tmp_path / "ca.pem"
    ca.write_bytes(b"certificate")
    proxy = SimpleNamespace(ca_cert=ca, proxy_url="http://127.0.0.1:3128",
                            private_proxy_token=b"synthetic-proxy-password",
                            allowlist_digest=pi._seat_egress_proxy.allowlist_ref("codex").content_digest)
    authorization = SimpleNamespace(staged_tree_sha256=digest)
    seat = pi._prepare_jailed_codex(review, tmp_path / "seat", authorization, 1, 1,
                                   ("bundle", "instructions"), proxy,
                                   env={"HOME": str(auth.parents[1])})
    assert len(resolutions) == 1, "admission must measure the already-resolved jailed binary"
    return seat


def local_reads(monkeypatch):
    def read(holder, root, relative, cap):
        fd = seat_jail.open_dir_nofollow(root)
        try:
            return seat_jail.read_regular_file_at(fd, relative, cap)
        except FileNotFoundError as exc:
            raise pi._seat_uid.SeatObjectMissing(relative) from exc
        finally:
            os.close(fd)
    monkeypatch.setattr(pi._seat_uid, "read_in_h", read)
    def cleanup(seat, **kwargs):
        seat_jail.close_jail_fds(seat.jail)
        seat_jail.close_jail_fds(seat.probe_jail)
        for jail in (seat.jail, seat.probe_jail):
            runtime_handle = getattr(jail, "standalone_runtime", None)
            if runtime_handle is not None and callable(getattr(runtime_handle, "close", None)):
                runtime_handle.close()
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", cleanup)


def test_clock_margin_refuses_before_install(tmp_path, monkeypatch, codex_profile):
    installed = []
    monkeypatch.setattr(cred, "install_seat_copy", lambda *a: installed.append(True))
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        prepare(tmp_path, monkeypatch, expiry=int(time.time()) + 2099)
    assert refused.value.code == "codex_seat_token_expiring"
    assert installed == []


def test_production_and_probe_views_agree_without_a_probe_credential(tmp_path, monkeypatch, codex_profile):
    seat = prepare(tmp_path, monkeypatch)
    try:
        assert seat.jail.profile_digest == seat.probe_jail.profile_digest == seat_jail.jail_profile_digest("codex")
        assert seat.jail.env == seat.probe_jail.env
        copied = seat.seat_dir / "seat-home/.codex/auth.json"
        assert copied.read_bytes() == seat.codex_copy.data
        assert copied.stat().st_mode & 0o777 == 0o600
        assert not (Path(seat.probe_jail.review_dir) / "seat-home/.codex/auth.json").exists()
    finally:
        seat_jail.close_jail_fds(seat.jail)
        seat_jail.close_jail_fds(seat.probe_jail)


def test_clock_margin_is_rechecked_immediately_before_delivery(tmp_path, monkeypatch, codex_profile):
    installed = []
    calls = []
    def margin(raw, *, now):
        calls.append(now)
        return None if len(calls) == 1 else "codex_seat_token_expiring"
    monkeypatch.setattr(cred, "token_margin_problem", margin)
    monkeypatch.setattr(cred, "install_seat_copy", lambda *a: installed.append(True))
    with pytest.raises(seat_jail.SeatSandboxRefused) as refused:
        prepare(tmp_path, monkeypatch)
    assert refused.value.code == "codex_seat_token_expiring" and len(calls) == 2
    assert installed == []


@pytest.mark.parametrize("case,expected", [
    ("success", None), ("zero_commands", "codex_seat_tools_unavailable"),
    ("unknown", "codex_seat_unknown_event"), ("refresh", "codex_seat_token_refreshed_in_jail"),
    ("expired", "codex_seat_token_expiring"), ("secret", "codex_seat_token_in_output"),
    ("expired_no_command", "codex_seat_token_expiring"),
    ("failed_commands", "codex_seat_tools_unavailable"),
    ("stderr", "codex_seat_token_in_output"), ("output", "codex_seat_token_in_output"),
    ("proxy", "codex_seat_token_in_output"),
])
def test_real_liveness_output_and_post_launch_order(tmp_path, monkeypatch, codex_profile, case, expected):
    seat = prepare(tmp_path, monkeypatch)
    local_reads(monkeypatch)
    copy = seat.codex_copy
    if case in {"secret", "stderr", "output", "proxy", "refresh"}:
        path = seat.seat_dir / "seat-home/.codex/auth.json"
        path.write_text('{}')
    if case in {"expired", "refresh", "expired_no_command"}:
        seat.codex_copy = replace(copy, expires_at=0)
    data = stream(command=case not in {"zero_commands", "expired_no_command"},
                  exit_code=1 if case == "failed_commands" else 0,
                  extra=({"type": "new.event"},) if case == "unknown" else ())
    secret = copy.secrets[0] if case != "proxy" else b"synthetic-proxy-password"
    out = data + (secret if case in {"secret", "proxy"} else b"")
    err = secret if case == "stderr" else b""
    review = secret if case == "output" else b"The fixture was read.\n\nAGREE"
    (seat.seat_dir / "seat-out/panel-codex.txt").write_bytes(review)
    child = "import sys; sys.stdin.read(); sys.stdout.buffer.write(" + repr(out) + "); sys.stderr.buffer.write(" + repr(err) + "); sys.exit(" + str(1 if case in {"expired", "refresh", "expired_no_command"} else 0) + ")"
    def launch(argv, **kwargs):
        assert kwargs["process_owner"] is seat.jail and kwargs["probe_owner"] is seat.probe_jail
        assert "model_reasoning_effort=xhigh" in argv
        assert not any('model_reasoning_effort=max' in arg for arg in argv)
        return subprocess.Popen([sys.executable, "-c", child], stdin=kwargs["stdin"],
                                stdout=kwargs["stdout"], stderr=kwargs["stderr"], start_new_session=True)
    monkeypatch.setattr(pi, "launch_provider", launch)
    sink, evidence = [], {}
    result = pi._exec_jailed_codex_leg(seat, deadline_s=20, model="fixture", prompt="fixture",
                                      broker_evidence=evidence, failure_detail_sink=sink, effort="max")
    if expected:
        assert result == ("DEGRADED", "") and sink[-1].template == expected
    else:
        assert result == ("OK", review.decode()) and not sink
        assert evidence["provider_stream_tool_steps"] == 1


@pytest.mark.parametrize("case,expected", [
    ("success", None), ("zero_commands", "codex_seat_tools_unavailable"),
    ("early_exit", "codex_seat_tools_unavailable"), ("signalled", "codex_seat_tools_unavailable"),
    ("quota", "quota_exhausted"),
    ("unknown", "codex_seat_unknown_event"), ("refresh", "codex_seat_token_refreshed_in_jail"),
    ("expired", "codex_seat_token_expiring"), ("secret", "codex_seat_token_in_output"),
    ("expired_no_command", "codex_seat_token_expiring"),
    ("failed_commands", "codex_seat_tools_unavailable"),
])
def test_default_spawn_holds_route_lease_through_codex_leg(tmp_path, monkeypatch, codex_profile, case, expected, root_applied=True, retained=False):
    from test_seat_notices import _brokered
    # This dispatch test owns its temporary tree; global host scratch collection
    # is unrelated and can scan thousands of sibling suite sandboxes in CI.
    monkeypatch.setattr(pi, "_gc_stale_panel_scratch", lambda: None)
    seat = prepare(tmp_path, monkeypatch)
    local_reads(monkeypatch)
    cleanup = pi._cleanup_jailed_seat
    def cleanup_with_notice(seat, **kwargs):
        cleanup(seat, **kwargs)
        if retained:
            seat.notices.append("seat_sandbox_retained_after_teardown")
    monkeypatch.setattr(pi, "_cleanup_jailed_seat", cleanup_with_notice)
    if case in {"refresh", "secret"}:
        (seat.seat_dir / "seat-home/.codex/auth.json").write_text("{}")
    if case in {"expired", "refresh", "secret", "expired_no_command"}:
        seat.codex_copy = replace(seat.codex_copy, expires_at=0)
    (seat.seat_dir / "seat-out/panel-codex.txt").write_text("Fixture read.\n\nAGREE")
    data = stream(command=case not in {"zero_commands", "expired_no_command"},
                  exit_code=1 if case == "failed_commands" else 0,
                  extra=({"type": "private event name"},) if case == "unknown" else ())
    if case == "secret":
        data += seat.codex_copy.secrets[0]
    if case == "early_exit":
        data = b'{"type":"error","message":"private startup error","code":"private upstream code"}\n'
    if case == "quota":
        data = b'{"type":"error","message":"HTTP 429: quota exhausted"}\n'
    if case == "signalled":
        data = b'{"type":"thread.started"}\n'
    stderr = b"private stderr \xff"
    exit_code = int(case in {"early_exit", "quota", "expired", "refresh", "secret", "expired_no_command"})
    child = (
        "import os, signal, sys; sys.stdin.read(); "
        f"sys.stdout.buffer.write({data!r}); sys.stderr.buffer.write({stderr!r}); "
        "sys.stdout.flush(); sys.stderr.flush(); "
        + ("os.kill(os.getpid(), signal.SIGTERM)" if case == "signalled" else f"sys.exit({exit_code})")
    )
    released = []
    lease = SimpleNamespace(seat_id=7, release=lambda: released.append(True))
    route = SimpleNamespace(jailed=True, lease=lease)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (route, [], None))
    monkeypatch.setattr(pi._seat_uid, "holder_pid_from_prefix", lambda _: 42)
    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_proxy", lambda **k: contextlib.nullcontext(
        SimpleNamespace(socket="fixture", proxy_url="http://127.0.0.1:3128",
                        private_proxy_token=b"fixture")))
    monkeypatch.setattr(pi._seat_egress_proxy, "egress_evidence", lambda _: {})
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network", lambda **k: contextlib.nullcontext(("fixture",)))
    monkeypatch.setattr(pi._sandbox_egress, "enforcement_report", lambda **k: {})
    monkeypatch.setattr(pi._sandbox_egress, "egress_required", lambda: False)
    def staged(repo, review):
        tree = Path(review) / "pl-panel-stage-fixture"
        (tree / ".git").mkdir(parents=True)
        (tree / ".git/phase-loop-source-commit").write_text("c" * 40)
        return tree
    # The authorization/staging seams keep this dispatch test provider-free.
    monkeypatch.setattr(pi._review_stage, "stage_review_tree", staged)
    monkeypatch.setattr(pi._sandbox_policy, "select_sandbox_root",
                        lambda **k: pi._sandbox_policy.SandboxRootChoice(
                            host=None, path=k["fallback"] if root_applied else tmp_path, fell_back=False, reason=""))
    monkeypatch.setattr(pi._sandbox_policy, "ensure_staging_space", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_retention, "mark_as_sandbox", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_exception_failure", lambda exc: (_ for _ in ()).throw(exc))
    def prepared(*a, **k):
        assert not released
        return seat
    monkeypatch.setattr(pi, "_prepare_jailed_codex", prepared)
    monkeypatch.setattr(pi, "_bind_route_qualification", lambda seat, route: seat)
    def launch(argv, **kwargs):
        assert not released
        return subprocess.Popen([sys.executable, "-c", child], stdin=kwargs["stdin"],
                                stdout=kwargs["stdout"], stderr=kwargs["stderr"], start_new_session=True)
    monkeypatch.setattr(pi, "launch_provider", launch)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    spawned = _brokered(monkeypatch, tmp_path, "codex", "a" * 64)
    assert tuple(spawned)[0] == ("DEGRADED" if expected else "OK")
    expected_notices = (["seat_sandbox_root_unapplied"] if not root_applied else [])
    if retained:
        expected_notices.append("seat_sandbox_retained_after_teardown")
    if expected and case != "quota":
        expected_notices.append(expected)
    assert released == [True]

    command_turn = {"thread.started": 1, "turn.started": 1, "item.started": 1,
                    "item.completed": 1, "turn.completed": 1}
    counts = {
        "early_exit": {"error": 1},
        "quota": {"error": 1},
        "signalled": {"thread.started": 1},
        "zero_commands": {"thread.started": 1, "turn.started": 1, "turn.completed": 1},
        "success": command_turn,
        "failed_commands": command_turn,
        "unknown": {**command_turn, "unknown": 1},
    }
    if case in counts:
        detail = spawned[2] if len(spawned) > 2 else None
        leg = pi.PanelLegResult("codex", spawned[0], spawned[1], detail=detail)
        object.__setattr__(leg, "_leg_exec_metadata", spawned.leg_exec_metadata)
        pi._write_incremental_verdict(tmp_path / "verdicts", 0, leg)
        verdict = next((tmp_path / "verdicts").glob("*.verdict.json")).read_text()
        retained = next((state / "agent-harness/seat-records").glob("leg-*.json")).read_text()
        event_counts = counts[case]
        if case == "quota":
            leg_record, run_verdict = json.loads(retained), json.loads(verdict)
            assert leg_record["provider_error_class"] == expected
            assert leg_record["outcome"] == "leg_execution_failed"
            assert leg_record["model_turn"] is False
            assert not leg.usable and not run_verdict["usable"]
            assert run_verdict["provider_error_class"] == run_verdict["detail"] == expected
            assert leg_record["reason"] == expected
        tool_count = event_counts.get("item.completed", 0)
        expected_fields = {
            "native_exit_code": None if case == "signalled" else exit_code,
            "native_signal": signal.SIGTERM if case == "signalled" else None,
            "native_stdout_bytes": len(data), "native_stderr_bytes": len(stderr),
            "provider_stage_reached": (
                "terminal_event" if "turn.completed" in event_counts else "first_incoming_event"
            ),
            "provider_event_type_counts": event_counts,
            "provider_tool_calls_attempted": tool_count,
            "provider_tool_calls_completed": tool_count,
            "provider_tool_calls_failed": int(case == "failed_commands"),
            "provider_tool_error_codes": {"command_nonzero_exit": 1} if case == "failed_commands" else {},
        }
        for payload in (retained, verdict):
            record = json.loads(payload)
            assert {key: record[key] for key in expected_fields} == expected_fields
            assert type(record["native_duration_ms"]) is int and record["native_duration_ms"] >= 0
            for content in ("private startup error", "private upstream code", "private event name",
                            "private stderr", "cat SENTINEL", "sentinel", "ARTIFACT", str(tmp_path)):
                assert content not in payload
    assert tuple(spawned.seat_notices) == tuple(expected_notices)


def test_jailed_codex_keeps_real_placement_and_retention_notices(tmp_path, monkeypatch, codex_profile):
    test_default_spawn_holds_route_lease_through_codex_leg(
        tmp_path, monkeypatch, codex_profile, "zero_commands", "codex_seat_tools_unavailable",
        root_applied=False, retained=True)


@pytest.mark.real_seat_caps
@pytest.mark.parametrize("terminal", ["refused", "cancelled", "monitor_failed", "monitor_oserror"])
def test_jailed_codex_board_streams_diagnostics_without_reusing_replaced_identity(
    tmp_path, monkeypatch, codex_profile, terminal, memory_host,
):
    from hashlib import sha256
    from threading import Event

    from phase_loop_runtime import seat_window
    from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
    from harden_tdd_guard import invoke_sanctioned_board_control

    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setattr(pi, "_publish_seat_modes", lambda *a, **kw: None)
    seat = prepare(tmp_path, monkeypatch)
    local_reads(monkeypatch)
    stdout = stream(command=False)
    child = f"import sys; sys.stdin.read(); sys.stdout.buffer.write({stdout!r})"

    def launch(argv, **kwargs):
        assert argv
        process = memory_host.launch(
            "codex", child, stdin=kwargs["stdin"], stdout=kwargs["stdout"],
            stderr=kwargs["stderr"], start_new_session=True,
        )
        _memory_readings(memory_host.scope(process).parent, current=321, peak=789)
        memory_host.drain(process)
        return process

    monkeypatch.setattr(pi, "launch_provider", launch)
    cancel = Event()
    finished = Event()
    observe = pi._ReviewMonitor.observe
    monitors = []

    def observe_monitor(monitor, *args, **kwargs):
        if not monitors:
            monitors.append(monitor)
        if kwargs.get("terminal") and finished.is_set() and terminal == "monitor_oserror":
            raise OSError("fixture monitor write failed")
        observe(monitor, *args, **kwargs)

    monkeypatch.setattr(pi._ReviewMonitor, "observe", observe_monitor)

    @pi._retained_leg_exec
    def spawn(leg, prompt):
        failures = []
        status, text = pi._exec_jailed_codex_leg(
            seat, deadline_s=5, model="fixture", prompt=prompt,
            broker_evidence={}, failure_detail_sink=failures,
        )
        finished.set()
        if terminal == "cancelled":
            cancel.set()
        elif terminal == "monitor_failed":
            monitors[0].write_failed = True
        return status, text, failures[-1]

    board = replace(DEFAULT_BOARD, seats=tuple(s for s in DEFAULT_BOARD.seats if s.harness == "codex"))
    stream_dir = tmp_path / "stream"
    result = invoke_sanctioned_board_control(
        board, "fixture prompt", spawn=spawn, stream_dir=stream_dir,
        cancel_event=cancel, max_concurrency=1, monitoring_policy="heartbeat_only",
    )
    leg, = result.legs
    assert leg.detail == {
        "refused": "codex_seat_tools_unavailable",
        "cancelled": "review_operation_cancelled",
        "monitor_failed": "review_monitoring_write_failed",
        "monitor_oserror": "review_monitoring_write_failed",
    }[terminal]
    assert leg.status == ("DEGRADED" if terminal == "refused" else "UNAVAILABLE")

    # The existing retention fallback gives a replaced leg its own unobserved
    # record. The window must see that record's attempt and digest.
    metadata = leg._leg_exec_metadata
    record_root = state / "agent-harness/seat-records"
    leg_record = (record_root / f"leg-{metadata['attempt_id']}.json").read_bytes()
    expected_outcome = "leg_execution_refused" if terminal == "refused" else "leg_execution_unobserved"
    assert json.loads(leg_record)["outcome"] == expected_outcome
    assert metadata["record_digest"] == sha256(leg_record).hexdigest()
    assert seat_window.candidate_observations(
        [{"id": "codex", "kind": "vendor", "vendor": "codex"}], result.legs,
    ) == [{"id": "codex", "outcome": "observed", "exec_record_digest": metadata["record_digest"]}]
    assert pi.integrated_board_outcome(replace(result, president=object())) == "terminated"

    verdict = json.loads(next(stream_dir.glob("*.verdict.json")).read_bytes())
    snapshot = verdict["seat_memory"]
    assert snapshot == json.loads(leg_record)["seat_memory"]
    assert (snapshot["peak_bytes"], snapshot["state"]) == (789, "final")
    assert verdict["native_exit_code"] == 0
    assert verdict["native_stdout_bytes"] == len(stdout)
    assert verdict["provider_stage_reached"] == "terminal_event"
    assert verdict["provider_tool_calls_attempted"] == 0
