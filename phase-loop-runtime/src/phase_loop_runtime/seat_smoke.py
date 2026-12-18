"""One bounded, locally jailed subscription review and its public metadata receipt."""

from __future__ import annotations

import contextlib
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time

from . import panel_invoker as panel
from . import review_stage, sandbox_policy, seat_jail, seat_profiles, seat_route, seat_window
from .advisor_board import backing
from .advisor_board.schema import Board, Seat
from .seat_isolation_pass import BoundaryObservation, BoundaryUnavailable, preflight, read_pass

LEGS = ("claude", "codex", "gemini", "grok")
_BUNDLE = """# Synthetic owned-seat smoke review

A health check reports OK only after its dependency responds.
The check returns an error when the dependency times out.
"""
_BRIEF_APPEND = (
    "\n\nRead proposal.md in the staged review tree using a local read-only tool. "
    "Review the health check described in that file and return one standard terminal verdict.\n"
)
_PHASES = ("admission", "qualification", "inference", "cleanup")
_LABELS = dict(claude="Claude", codex="Codex", gemini="Gemini", grok="Grok")
_COLD_BUDGET = "seat_jail_qualification_deadline_insufficient"
_DISABLED = "sandbox_launch_route_disabled"
_FALLBACK = "leg_execution_failed"

# Public v1 vocabulary. Each code has an owning runtime registry or typed route.
DETAIL_CODES = frozenset({
    _COLD_BUDGET, _DISABLED, _FALLBACK, "timeout", "review_operation_cancelled",
    "board_seat_cli_not_on_path", "board_seat_not_logged_in", "board_seat_unauthenticated",
    "seat_profile_unavailable", "seat_profile_unregistered", "seat_route_row_remote",
    "sandbox_placement_required_unavailable", "sandbox_placement_driver_unavailable",
    "sandbox_placement_capacity_exhausted", "sandbox_placement_operation_timeout",
    "seat_cli_unqualified", "seat_local_capacity_exhausted",
    "seat_dependency_authority_missing", "seat_resource_caps_unavailable",
    "seat_route_exception_expired", "seat_sandbox_not_staged",
    "seat_sandbox_unavailable_host", "seat_sandbox_unavailable_seat_uid",
    "seat_sandbox_unavailable_tiocsti", "seat_sandbox_egress_opt_out",
    "seat_egress_not_installed", "seat_egress_integrity_failed", "seat_egress_start_failed",
    "seat_egress_tls_unterminated", "seat_egress_allowlist_missing",
    "seat_sandbox_refused:identity", "seat_sandbox_refused:jail_build",
    "seat_sandbox_refused:namespace", "seat_sandbox_refused:stage_changed",
    "seat_sandbox_refused:stage_not_private", "seat_sandbox_refused:jail_unqualified",
    "seat_sandbox_refused:output_unsafe", "seat_sandbox_retained_after_teardown",
    "seat_identity_unverified", "seat_owner_unavailable", "seat_output_staging_unavailable",
    "seat_jail_qualification_timeout", "seat_jail_qualification_retry_exhausted",
    "seat_jail_qualification_prerequisite_missing", "seat_jail_qualification_falsifiers_failed",
    "seat_jail_qualification_store_unsafe", "seat_jail_qualification_private_dir_unsafe",
    "seat_jail_qualification_sandbox_refused", "seat_jail_qualification_uid_switch_denied",
    "seat_jail_qualification_binding_changed", "seat_jail_qualification_error",
    "boundary_projection_invalid", "boundary_egress_unavailable", "boundary_probe_source_unavailable",
    "panel_claude_route_invalid", "panel_claude_transport_not_admitted",
    "claude_sdk_worker_unavailable", "claude_sdk_dependency_unavailable",
    "claude_sdk_provenance_refused", "claude_sdk_worker_contract_violation",
    "claude_seat_token_missing", "claude_seat_login_token_expiring",
    "claude_seat_login_unproven", "claude_seat_api_key_source", "claude_seat_token_in_output",
    "codex_seat_credential_missing", "codex_seat_token_expiring", "codex_seat_token_in_output",
    "codex_seat_token_refreshed_in_jail", "codex_seat_cli_shape", "codex_seat_api_key_refused",
    "codex_seat_tools_unavailable", "codex_seat_unknown_event", "codex_seat_token_scope_excess",
    "gemini_seat_credential_missing", "gemini_seat_token_expired", "gemini_seat_token_in_output",
    "gemini_seat_token_refreshed_in_jail", "gemini_seat_subagent_or_unknown_event",
    "gemini_seat_token_scope_excess", "gemini_seat_profile_unqualified",
    "gemini_seat_egress_unavailable", "gemini_credential_near_expiry", "agy_image_unqualified",
    "gemini_heartbeat_self_qualification_store_unsafe",
    "gemini_heartbeat_self_qualification_unavailable",
    "grok_seat_credential_missing", "grok_seat_token_expired", "grok_seat_credential_refused",
    "grok_tool_surface_unverified", "grok_seat_token_in_output", "codex_expired_leg_unfenced",
})

_ALIASES = {
    "seat_provider_unavailable": "board_seat_cli_not_on_path",
    "seat_route_identity_invalid": "seat_profile_unavailable",
    "under_claude_code": _DISABLED,
    "seat_jail_qualification_cancelled": "review_operation_cancelled",
    "leg_auth_signed_out": "board_seat_not_logged_in",
    "leg_auth_unavailable": "board_seat_unauthenticated",
    "auth_missing": "board_seat_not_logged_in",
    "auth_failure": "board_seat_unauthenticated",
    **{f"{leg} leg deadline exceeded": "timeout" for leg in LEGS},
}


def _detail(code):
    return _ALIASES.get(code, code)


class Attempt:
    """Launch constraint, deadlines and metadata for one synchronous seat dispatch."""

    def __init__(self, leg: str, timeout: int):
        self.leg = leg
        self.timeout = timeout
        self.started = self.phase_started = time.monotonic()
        self.deadline = self.started + timeout
        self.qualification_deadline = self.deadline - 150
        self.inference_deadline = None
        self.phase = "admission"
        self.times = dict.fromkeys(_PHASES)
        self.deadline_phase = None
        self.boundary = BoundaryObservation()
        self.qualified = None
        self.mode = None
        self.refusal = None
        self.exec_record = None
        self.launched = False
        self.cleanup_failed = False
        self.agy_binding = None
        self.grok_digest = None
        self.cancel = panel._BOARD_CANCEL.get()

    def transition(self, phase):
        if phase != self.phase:
            now = time.monotonic()
            elapsed = now - self.phase_started
            self.times[self.phase] = (self.times[self.phase] or 0.0) + elapsed
            self.phase, self.phase_started = phase, now

    def refuse(self, code):
        self.refusal = self.refusal or _detail(code)
        raise seat_jail.SeatSandboxRefused(code)

    def check(self):
        if self.cancel is not None and self.cancel.is_set():
            self.refuse("review_operation_cancelled")
        if time.monotonic() >= self.deadline:
            self.deadline_phase = self.deadline_phase or self.phase
            self.refuse("timeout")

    def admission_time(self):
        self.check()
        return max(0.001, self.deadline - time.monotonic())

    def broker_time(self):
        self.check()
        cleanup = 30 if self.boundary.outcome in {"freshly_qualified", "concurrently_published"} else min(
            30, self.timeout / 5,
        )
        available = self.deadline - cleanup - time.monotonic()
        if available <= 0:
            self.deadline_phase = "inference"
            self.refuse("timeout")
        return available

    def inference_time(self):
        return min(120.0, self.broker_time())

    def before_provider(self, jail, *, review):
        self.check_policy()
        if jail.leg != self.leg or self.mode != "jailed":
            self.refuse(_DISABLED)
        if review:
            if self.inference_deadline is not None:
                self.refuse(_DISABLED)
            budget = self.inference_time()
            self.inference_deadline = time.monotonic() + budget
            self.transition("inference")

    def boundary_preflight(self, verify, projection):
        def active():
            # Cancellation is attempt-local and must never poison the boundary cache.
            if self.cancel is not None and self.cancel.is_set():
                raise BoundaryUnavailable("cancelled")
            if time.monotonic() >= self.deadline:
                raise BoundaryUnavailable("timeout")

        self.transition("qualification")
        try:
            self.qualified = preflight(
                verify, projection, deadline_at=self.qualification_deadline,
                observation=self.boundary, check_active=active,
            )
            return self.qualified
        except BoundaryUnavailable as exc:
            if exc.reason in {"timeout", "deadline_insufficient"}:
                self.deadline_phase = "qualification"
            raise
        finally:
            self.transition("admission")

    def bind_boundary(self, verify):
        # The resolver may have released its read-only projection. Consume only
        # the same pass against the exact projection held by the provider launch.
        previous = self.phase
        self.transition("qualification")
        try:
            self.check()
            live = verify()
            snapshots = []
            if (self.qualified is None or self.qualified[1] != live
                    or read_pass(live, observed=snapshots.append) is None
                    or snapshots[0] != self.boundary.after):
                self.refuse("seat_jail_qualification_binding_changed")
            self.check()
        finally:
            self.transition(previous)

    def check_policy(self):
        self.check()
        profile = seat_profiles.profile_for(self.leg)
        if profile is None:
            self.refuse("seat_profile_unregistered")
        rows = [row for row in seat_window.readiness_rows()
                if row.get("kind") == "vendor" and row.get("vendor") == self.leg]
        if profile.vendor != self.leg or len(rows) != 1:
            self.refuse("seat_profile_unavailable")
        row, = rows
        policy = seat_route.load_route_policy()
        host_class = os.environ.get("PHASE_LOOP_SEAT_HOST_CLASS", "standard")
        if host_class not in {"team", "standard"}:
            host_class = "standard"
        if ((self.leg, host_class) in policy.routed_remote
                or row.get("route") == "remote" or row.get("status") == "remote-pending"):
            self.refuse("seat_route_row_remote")
        if sandbox_policy.remote_required():
            self.refuse("sandbox_placement_required_unavailable")
        if row.get("route") != "jailed" or row.get("credential_lane") != "subscription":
            self.refuse(_DISABLED)
        if row.get("status") not in {"candidate", "done-local"}:
            code = row.get("code")
            self.refuse(code if type(code) is str and code in DETAIL_CODES else _DISABLED)
        from . import seat_window_supply

        hold = getattr(seat_window_supply.load(self.leg), "ROW_WINDOW_HOLD", None)
        if hold is not None:
            self.refuse(hold if type(hold) is str and hold in DETAIL_CODES else _DISABLED)

    def check_grok(self, digest):
        from .grok_roll import status

        if self.grok_digest is not None and self.grok_digest != digest:
            self.refuse("grok_tool_surface_unverified")
        try:
            selected = status.query(binary_digest=digest)["subject"]
        except (ValueError, OSError, status.StatusUnavailable):
            selected = None
        if (not isinstance(selected, dict) or selected.get("binary_sha256") != digest
                or selected.get("measured") is not True):
            self.refuse("grok_tool_surface_unverified")
        self.grok_digest = digest

    def finish(self, status, code):
        if self.cancel is not None and self.cancel.is_set() and status == "OK":
            status, code = "FAILED", "review_operation_cancelled"
        if code == "timeout" and self.deadline_phase is None:
            self.deadline_phase = "inference" if self.launched else self.phase
        if time.monotonic() >= self.deadline:
            self.deadline_phase = self.deadline_phase or self.phase
            if status == "OK":
                status, code = "FAILED", "timeout"
        self.transition("done")
        detail = None if status == "OK" else (
            code if code in DETAIL_CODES else "timeout" if self.deadline_phase else _FALLBACK
        )
        fix = None
        if detail == _COLD_BUDGET:
            fix = ("Retry with --timeout 900 to allow cold jail qualification, inference, and cleanup."
                   if self.timeout < 900 else "Retry when the full cold qualification budget is available.")
        elif self.boundary.cached and detail and detail.startswith("seat_jail_qualification_"):
            fix = "Retry after the qualification backoff."
        elif detail == "agy_image_unqualified":
            fix = "Run phase-loop agy-qualification run."
        isolation = asdict(self.boundary)
        del isolation["cached"]
        return {
            "leg": self.leg, "status": status, "detail": detail, "fix": fix,
            "mode_line": None if self.mode is None else (
                f"{_LABELS[self.leg]}: {self.mode}" + (f" [{detail}]" if detail is not None else "")
            ),
            "timing_ms": {phase: None if value is None else max(0, int(value * 1000))
                          for phase, value in self.times.items()},
            "deadline_phase": self.deadline_phase,
            "exec": _exec_projection(self.exec_record, self.launched),
            "isolation": isolation,
        }


def _exec_projection(record, launched):
    if not record:
        return None

    native_observed = launched and record.get("provider_stage_reached") in (
        panel._AGY_STAGES - {"not_launched"}
    )

    def count(key):
        value = record.get(key) if launched else None
        return value if type(value) is int and value >= 0 else None

    event_count = count("provider_stream_incoming_event_count")
    events = record.get("provider_event_type_counts")
    if launched and isinstance(events, dict) and all(type(v) is int and v >= 0 for v in events.values()):
        event_count = sum(events.values())
    native_signal = count("native_signal")
    signal = panel._exec_signal_name(native_signal) if native_signal is not None else record.get("signal")
    stage = record.get("provider_stage_reached") if launched else None
    if not native_observed:
        stage = record.get("stage")
    return {
        "exit_code": None if signal is not None else (
            count("native_exit_code") if count("native_exit_code") is not None else count("exit_code")
        ),
        "signal": signal,
        "stage": stage if stage in panel._EXEC_STAGES | panel._AGY_STAGES else None,
        "duration_ms": count("native_duration_ms") if native_observed else None,
        "stdout_bytes": count("native_stdout_bytes") if native_observed else None,
        "stderr_bytes": count("native_stderr_bytes") if native_observed else None,
        "event_count": event_count if native_observed else None,
        "tool_call_count": count("provider_tool_calls_attempted") if native_observed else None,
    }


def _stage_authority(repo: Path, attempt: Attempt):
    (repo / "proposal.md").write_text(_BUNDLE, encoding="utf-8")
    for args in (
        ("init", "--quiet", "--template=", "--initial-branch=main"),
        ("add", "-f", "proposal.md"),
        ("-c", "user.name=Seat smoke", "-c", "user.email=seat-smoke@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Synthetic smoke review"),
    ):
        review_stage.host_git(repo, *args, offline=True, check=True,
                              capture_output=True, timeout=attempt.admission_time())


def _attempt(leg, timeout):
    attempt = Attempt(leg, timeout)
    token = panel._OWNED_REVIEW_ATTEMPT.set(attempt)
    git_token = review_stage._HOST_GIT_DEADLINE_AT.set(attempt.deadline)
    status, code = "UNAVAILABLE", _FALLBACK
    try:
        attempt.check_policy()
        if not sandbox_policy.sandbox_enabled():
            attempt.refuse("seat_sandbox_not_staged")
        with tempfile.TemporaryDirectory(prefix="pl-seat-smoke-") as directory:
            repo = Path(directory).resolve()
            authorization = None
            instructions = backing.set_review_instruction_digest(
                panel._resolve_brief("review", None) + _BRIEF_APPEND,
            )
            try:
                _stage_authority(repo, attempt)
                attempt.check()
                model = backing.harden_subscription_model(leg, panel.DEFAULT_LEG_MODELS[leg])
                seat = Seat(model, "high", harness=leg)
                board = Board("seat-smoke", "review", (seat,))
                authorization = backing.prepare_review_isolation_authorization(
                    board, _BUNDLE, mode="review", canonical_repo_authority=repo,
                )
                backing.activate_review_isolation_authorization(
                    authorization, board, _BUNDLE, mode="review", canonical_repo_authority=repo,
                )
                attempt.check()
                result = panel._default_spawn_via_provider(
                    leg, _BUNDLE, model=model, effort=seat.effort, seat_key=seat.seat_key,
                    brief_append=_BRIEF_APPEND,
                    repo_dir=repo, canonical_repo_authority=repo,
                    review_authorization=authorization,
                )
                code = attempt.refusal or _detail(panel._exec_returned_reason(result))
                if attempt.cleanup_failed or "seat_sandbox_retained_after_teardown" in getattr(result, "seat_notices", ()):
                    code = code or "seat_sandbox_retained_after_teardown"
                if result[0] == "OK" and attempt.launched and panel.terminal_verdict(result[1]) and not code:
                    status = "OK"
                elif attempt.launched or (attempt.inference_deadline is not None and result[0] != "UNAVAILABLE"):
                    status = "FAILED"
                if code is None and result[0] == "TIMEOUT":
                    code = "timeout"
            except (TimeoutError, subprocess.TimeoutExpired):
                attempt.deadline_phase = attempt.deadline_phase or attempt.phase
                raise
            finally:
                attempt.transition("cleanup")
                backing.close_review_isolation_authorization(authorization)
                backing.reset_review_instruction_digest(instructions)
    except (KeyboardInterrupt, panel._ReviewOperationCancelled):
        status = "FAILED" if attempt.launched else "UNAVAILABLE"
        code = attempt.refusal or "review_operation_cancelled"
    except (TimeoutError, subprocess.TimeoutExpired):
        status = "FAILED" if attempt.launched else "UNAVAILABLE"
        code = attempt.refusal or "timeout"
    except Exception as exc:  # the CLI only returns the closed receipt
        status = "FAILED" if attempt.launched else "UNAVAILABLE"
        code = attempt.refusal or _detail(panel._caused_refusal_code(exc))
    finally:
        review_stage._HOST_GIT_DEADLINE_AT.reset(git_token)
        panel._OWNED_REVIEW_ATTEMPT.reset(token)
    return attempt.finish(status, code)


@contextlib.contextmanager
def _private_output():
    # The CLI is synchronous. Suppress Python logging/warnings and inherited
    # descriptors as well as explicit Python prints for the lifetime of the run.
    with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.ExitStack() as stack:
        stack.callback(logging.disable, logging.root.manager.disable)
        logging.disable(logging.CRITICAL)
        for fd in (1, 2):
            original = os.dup(fd)
            stack.callback(os.close, original)
            stack.callback(os.dup2, original, fd)
            os.dup2(sink.fileno(), fd)
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            yield


class _SmokeCancellation:
    """Expose cancellation without taking the Event lock from a signal handler."""

    def __init__(self, event: threading.Event):
        self.event = event
        self.signalled = False

    def stop(self, *_):
        # A signal can interrupt Event.wait while its non-reentrant lock is held.
        self.signalled = True

    def set(self):
        self.event.set()

    def is_set(self):
        return self.signalled or self.event.is_set()

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            remaining = 0.25 if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                break
            if self.event.wait(min(remaining, 0.25)):
                return True
        return self.is_set()

    def propagate(self):
        if self.signalled:
            self.event.set()


@contextlib.contextmanager
def _command_cancellation():
    """Share one cooperative stop across the broker, preflight and both attempts."""
    cancel = _SmokeCancellation(panel._BOARD_CANCEL.get() or threading.Event())
    with contextlib.ExitStack() as stack:
        stack.callback(panel._BOARD_CANCEL.reset, panel._BOARD_CANCEL.set(cancel))
        if threading.current_thread() is threading.main_thread():
            stack.callback(cancel.propagate)
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(signum, cancel.stop)
                stack.callback(signal.signal, signum, previous)
        yield cancel


def cli_main(leg: str, timeout: int, *, repeat: bool, json_output: bool) -> int:
    with _command_cancellation() as cancel, _private_output():
        attempts = [_attempt(leg, timeout)]
        if repeat and attempts[0]["status"] == "OK" and not cancel.is_set():
            attempts.append(_attempt(leg, timeout))
    status = attempts[-1]["status"]
    receipt = {"schema": "seat_smoke.v1", "leg": leg, "status": status, "legs": attempts}
    if json_output:
        print(json.dumps(receipt, sort_keys=True))
    else:
        print(f"{_LABELS[leg]} smoke {status}")
        for index, attempt in enumerate(attempts, start=1):
            _print_attempt(index, attempt)
    return 0 if status == "OK" else 1


def _print_attempt(index, attempt):
    def fields(mapping):
        return "  ".join(f"{key}={value if value is not None else '-'}" for key, value in mapping.items())

    print(f"  Attempt {index}  {attempt['status']}")
    print("    " + fields({key: attempt[key] for key in ("detail", "deadline_phase", "mode_line")}))
    print("    Timing (ms)  " + fields(attempt["timing_ms"]))
    isolation = attempt["isolation"]
    print(f"    Isolation  {isolation['outcome']}")
    for when in ("before", "after"):
        print(f"      {when}  " + (fields(isolation[when]) if isolation[when] is not None else "-"))
    print("    Exec  " + (fields(attempt["exec"]) if attempt["exec"] is not None else "-"))
    if attempt["fix"] is not None:
        print(f"    {attempt['fix']}")
