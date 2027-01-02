from __future__ import annotations

import builtins
import codecs
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import select
import signal
import shlex
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, Queue, SimpleQueue
from typing import Any, Callable, Mapping

_BUILTIN_PRINT = builtins.print
_STREAM_CHUNK_BYTES = 512

_MAX_JSON_DEPTH = 128


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _loads_strict(raw: str | bytes | bytearray) -> Any:
    text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
_LIVE_STDOUT_LOCK = threading.RLock()
_LIVE_STDOUT_ACTIVE = threading.local()

from .capability_registry import capability_registry
from .advisor_board.harness_mapping import agy_model_effort, render_agy_model
from .claude_agent_view import (
    AGENT_VIEW_NONCE_PREFIX,
    AgentViewLifecycleResult,
    BlockerSummary,
    ClaudeAgentViewAdapter,
    workspace_trust_state,
)
from .claude_channel_sidecar import ChannelSidecarClient, ChannelSidecarClientError, ClaudeRouteResult, is_loopback_http_url
from .discovery import classify_phase_team_eligibility
from .harness_env_signatures import child_executor_env
from .sandbox_policy import CHILD_SCRATCH_RELOCATE, SandboxSpaceError, child_scratch_env
from .injection import materialize_claude_plugin_bundle, materialize_skill_references
from .models import (
    ClaudeTeamPolicy,
    DelegationRequest,
    DispatchDecision,
    ExecutorCapabilityRecord,
    HarnessLaneAssignment,
    PhaseTeamEligibility,
    InjectionMetadata,
    LaunchRequest,
    ModelSelection,
    metadata_command,
    ParentChildRunMetadata,
    PermissionPolicy,
    PromptBundle,
)
from . import lease_supervisor as _lease_supervisor
from .lease_supervisor import LeaseSupervisor  # noqa: F401 -- re-exported; the exec'd supervisor's reaper
from .observability import heartbeat_path_for_log, run_heartbeat_summary, write_run_heartbeat
from .review_stage import host_git


STUB_EXECUTOR_REASONS = {
    "manual": "Manual executor is metadata-only in ADAPTER; resume through a TUI after INJECT/CAPREG wire manual handoff execution.",
}

CLAUDE_CONTEXT_PLACEHOLDER = "__PHASE_LOOP_CONTEXT_FILE__"
CLAUDE_PLUGIN_DIR_PLACEHOLDER = "__PHASE_LOOP_CLAUDE_PLUGIN_DIR__"
CLAUDE_SETTINGS_PLACEHOLDER = "__PHASE_LOOP_CLAUDE_SETTINGS__"
CLAUDE_AGENTS_PLACEHOLDER = "__PHASE_LOOP_CLAUDE_AGENTS__"
CLAUDE_MCP_CONFIG_PLACEHOLDER = "__PHASE_LOOP_CLAUDE_MCP_CONFIG__"
# Build-time sentinel for the Codex `--output-schema` path. The real file is
# materialized at LAUNCH time inside launch_with_spec's try/finally (see #63), so
# build-without-launch never creates a temp file and there is nothing to leak.
CODEX_OUTPUT_SCHEMA_PLACEHOLDER = "__PHASE_LOOP_CODEX_OUTPUT_SCHEMA__"
CLAUDE_ADAPTER_ALLOWED_TOOLS = "Bash,Read,Edit,MultiEdit,Write,Glob,Grep,LS"
CLAUDE_ADAPTER_DISALLOWED_TOOLS = (
    "Agent,TaskCreate,TaskUpdate,TaskList,TeamCreate,TeamDelete,SendMessage,"
    "EnterWorktree,ExitWorktree,AskUserQuestion,ExitPlanMode,ToolSearch,advisor"
)
GEMINI_CONTEXT_PLACEHOLDER = "__PHASE_LOOP_CONTEXT_FILE__"
GROK_CONTEXT_PLACEHOLDER = "__PHASE_LOOP_CONTEXT_FILE__"
OPENCODE_CONTEXT_PLACEHOLDER = "__PHASE_LOOP_CONTEXT_FILE__"
PI_CONTEXT_PLACEHOLDER = "__PHASE_LOOP_CONTEXT_FILE__"
COMMAND_CONTEXT_PLACEHOLDER = "__PHASE_LOOP_CONTEXT_FILE__"
COMMAND_TEMPLATE_ALLOWED_FIELDS = frozenset({"action", "repo", "roadmap", "phase", "plan", "context_file", "model", "effort", "cwd"})
CLAUDE_ROUTE_ALIASES = {
    "channel": "claude_channel",
    "claude_channel": "claude_channel",
    "agent_view": "claude_agent_view",
    "claude_agent_view": "claude_agent_view",
    "print": "claude_print",
    "claude_print": "claude_print",
}
CLAUDE_CHANNEL_SIDECAR_URL_ENV = "PHASE_LOOP_CLAUDE_CHANNEL_URL"
# Single source of truth for the default loopback sidecar URL (#66 CR): the
# build-time preflight gate and the URL actually launched must not drift apart.
DEFAULT_CLAUDE_CHANNEL_SIDECAR_URL = "http://127.0.0.1:8765"
CLAUDE_CHANNEL_SESSION_ID_ENV = "PHASE_LOOP_CHANNEL_SESSION_ID"
CLAUDE_CHANNEL_SESSION_ID_ALT_ENV = "PHASE_LOOP_CLAUDE_CHANNEL_SESSION_ID"
CLAUDE_CHANNEL_BEARER_TOKEN_ENV = "PHASE_LOOP_CLAUDE_CHANNEL_BEARER_TOKEN"

# Executors whose CLI has no structured-output schema flag on the phase-loop path,
# so the closeout contract is injected into the PROMPT (and text-parsed from plain
# output) rather than enforced by the provider. A named registry, not an inline
# literal, so adding a plain-output executor is a single obvious edit here (CR:
# codex+grok reviewers). Deliberately NOT derived from a capability field —
# `output_capture_format="terminal_summary"` also matches claude (which enforces a
# real JSON schema) and opencode carries `structured_output`, so no existing field
# cleanly delimits this set.
PROMPT_INJECTED_CLOSEOUT_EXECUTORS = frozenset({"gemini", "grok", "opencode", "pi"})

# grok read-only-review tool allow-list (CR: hard read-only enforcement). Headless
# grok auto-approves writes, so review passes ONLY these read/search built-ins —
# grok's write built-ins (`write`, `search_replace`, `run_terminal_command`) are
# omitted, so the review action cannot mutate the workspace. Verified against the
# live grok tool set (`read_file`/`grep`/`list_dir`/`search_tool`).
GROK_REVIEW_READONLY_TOOLS = "read_file,grep,list_dir,search_tool"

# agy (gemini) review-leg sandbox (IF-0-SANDBOX-1). Unlike grok's `--tools`
# allow-list or codex's honored `--sandbox read-only`, agy exposes NO CLI lever
# that makes a headless run read-only (`--sandbox` still permits file writes and
# there is no per-tool restriction), so a review leg pointed at `--add-dir <repo>`
# can mutate the live worktree. The ONLY sound mechanism for agy is to point it at
# a STAGED COPY of the tree — never the live repo. `build_gemini_command` emits the
# repo path behind this prefix for the `review` action; `_resolve_command_context`
# decodes it at LAUNCH time, materializes a gitignore-aware copy, and substitutes
# the staged path. The copy is cleaned in `launch_with_spec`'s `finally`. Build
# without launch never materializes anything (the placeholder stays inert).
GEMINI_REVIEW_STAGE_PREFIX = "__PHASE_LOOP_REVIEW_STAGE__:"
# codex review-leg sandbox (IF-0-SANDBOX-1, agent-harness#177). `--sandbox read-only`
# scopes only codex's model-generated SHELL commands; MCP servers (declared across the
# user/system/enterprise config layers) run OUTSIDE that sandbox (openai/codex#4152), so
# flag-based hardening cannot fully guarantee the reviewed tree is unwritable. The sound
# mechanism — matching agy — is to point codex `--cd` at a STAGED COPY, never the live
# repo: a write can only ever hit the throwaway copy regardless of config layer. Same
# lifecycle as the agy prefix: `build_codex_command` emits the repo path behind this
# prefix for the read-only `review` path; `_resolve_command_context` materializes the
# copy at LAUNCH and substitutes it; cleaned in `launch_with_spec`'s `finally`.
CODEX_REVIEW_STAGE_PREFIX = "__PHASE_LOOP_CODEX_REVIEW_STAGE__:"
# Directory name prefix for a materialized review-stage copy — the launch-time
# cleanup detects staged dirs among the resolved `--add-dir`/`--cd` values by this prefix.
_REVIEW_STAGE_DIR_PREFIX = "pl-review-stage-"

# grok execute-time tool DENY-list (#154). Removes the privileged non-coding
# built-ins that have no place in a single-turn headless execute leg — scheduling,
# image/video generation, and (best-effort) subagent fanout — while keeping grok's
# coding built-ins (read/search + write/edit + terminal) so it can still implement a
# phase. Names are grok's REAL built-in tool ids (verified live against grok 0.2.93,
# `grok -p "list your tools"`): `scheduler`→scheduler_create/delete/list, `image`→
# image_gen/image_edit/image_to_video/reference_to_video, plus the monitor + subagent
# family. (`memory` is NOT a built-in tool — it is the `--experimental-memory` flag,
# which the harness never passes, so it is already off.)
#
# WHY a deny-list and not an allow-list (the review leg uses `--tools`): a write-capable
# `--tools` ALLOW-LIST is unusable on grok 0.2.93 — grok force-adds `run_terminal_command`
# and its default config trips `auto_background_on_timeout requires enabled_background`,
# aborting the session before launch (reproduced across every write allow-list). The
# deny-list keeps grok's working default config and subtracts the privileged tools. If
# a future grok fixes the allow-list constraint, this can revert to the review-style
# `--tools` shape.
#
# LIMITATION (grok 0.2.93, verified behaviorally): the subagent family CANNOT be
# disabled from the CLI. NEITHER `--disallowed-tools spawn_subagent` NOR the dedicated
# `--no-subagents` flag actually stops a headless `grok -p` leg from spawning — a forced
# spawn still succeeds under both (proven: a subagent returned its token with a live
# subagent_id even with `--no-subagents` set). So subagent fanout persists at runtime.
# We pass BOTH levers anyway (deny-list entry below + `--no-subagents` on the execute
# argv) as forward-compat belt-and-suspenders: a future grok that honors either will
# then genuinely disable spawning, and `test_grok_spawn_subagent_denial_tripwire`
# (a BEHAVIORAL spawn-attempt test) trips at that moment so the #154 guarantee is
# tightened rather than silently over-claimed. `--disallowed-tools` also SILENTLY
# ignores unknown names. Execute still runs `--permission-mode bypassPermissions`
# (headless writes auto-approve regardless).
#
# The task tools (`get_task_output`/`kill_task`, formerly
# `get_command_or_subagent_output`/`kill_command_or_subagent`) are NOT denied: grok
# 1.0.52 refuses to start a session whose terminal runs in background mode without
# them ("run_terminal_cmd enabled_background=true requires get_task_output and
# kill_task"), and background mode is only configurable in the operator's grok
# config, not from the CLI. The implementer cannot spawn subagents: `spawn_subagent`
# and `workflow` are denied (grok documents workflows as running subagents), and
# `--no-subagents` is passed.
GROK_EXECUTE_DISALLOWED_TOOLS = (
    "scheduler_create,scheduler_delete,scheduler_list,monitor,"
    "image_gen,image_edit,image_to_video,reference_to_video,"
    "spawn_subagent,workflow"
)


@dataclass(frozen=True)
class LaunchSpec:
    executor: str
    command: list[str]
    prompt_bundle: PromptBundle
    injection_metadata: InjectionMetadata
    delivery_mode: str
    dispatch_decision: DispatchDecision | None
    available: bool
    harness_lane_assignment: HarnessLaneAssignment | None = None
    dry_run_only: bool = False
    reason: str | None = None
    live_proof_gate: str = "disposable_proof_required"
    promotion_status: str = "proof_gated"
    promotion_requirements: tuple[str, ...] = ()
    auth_preflight_mode: str = "none"
    auth_preflight_probes: tuple[str, ...] = ()
    timeout_posture: str = "runner_managed"
    output_capture_format: str = "combined_output"
    terminal_summary_artifact: str = "terminal-summary.json"
    permission_posture: str = "unknown"
    selected_agent: str | None = None
    selected_model: str | None = None
    selected_effort: str | None = None
    requested_effort: str | None = None
    policy_effort: str | None = None
    effective_effort: str | None = None
    profile_source: str | None = None
    override_reason: str | None = None
    selected_variant: str | None = None
    command_adapter_name: str | None = None
    command_template: str | None = None
    wrapped_cwd: str | None = None
    launch_timeout_seconds: int | None = None
    claude_execution_mode: str | None = None
    claude_team_policy: ClaudeTeamPolicy | None = None
    phase_team_eligibility: PhaseTeamEligibility | None = None
    claude_route: str | None = None
    claude_route_reason: str | None = None
    # DFCHROUTE: billing-sensitive (and other) route warnings recorded on the spec
    # so they reach the launch event metadata (e.g. the explicit-print billing alert).
    claude_route_warnings: tuple[str, ...] = ()
    claude_sidecar_url: str | None = None
    claude_channel_session_id: str | None = None
    cleanup_paths: tuple[str, ...] = ()
    # Codex closeout schema carried for LAUNCH-time materialization (#63). The
    # command holds CODEX_OUTPUT_SCHEMA_PLACEHOLDER until launch substitutes a
    # run-scoped path. Never serialized raw (would dump the schema body).
    codex_output_schema: dict[str, Any] | None = None
    # Internal blocker class carried when a spec fails closed at build time
    # (e.g. unmapped Gemini model id in Consiliency/agent-harness#302). Not
    # serialized in to_json() so LaunchSpec golden keys stay unchanged.
    unavailable_blocker_class: str | None = None
    lane_parent_repo: Path | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "executor": self.executor,
            "command": metadata_command(self.command, self.prompt_bundle.render_prompt()),
            "prompt_bundle": self.prompt_bundle.to_json(),
            "injection_metadata": self.injection_metadata.to_json(),
            "delivery_mode": self.delivery_mode,
            "dispatch_decision": self.dispatch_decision.to_json() if self.dispatch_decision else None,
            "harness_lane_assignment": self.harness_lane_assignment.to_json() if self.harness_lane_assignment else None,
            "available": self.available,
            "dry_run_only": self.dry_run_only,
            "reason": self.reason,
            "live_proof_gate": self.live_proof_gate,
            "promotion_status": self.promotion_status,
            "promotion_requirements": list(self.promotion_requirements),
            "auth_preflight_mode": self.auth_preflight_mode,
            "auth_preflight_probes": list(self.auth_preflight_probes),
            "timeout_posture": self.timeout_posture,
            "output_capture_format": self.output_capture_format,
            "terminal_summary_artifact": self.terminal_summary_artifact,
            "permission_posture": self.permission_posture,
            "selected_agent": self.selected_agent,
            "selected_model": self.selected_model,
            "selected_effort": self.selected_effort,
            "requested_effort": self.requested_effort or self.selected_effort,
            "policy_effort": self.policy_effort or self.selected_effort,
            "effective_effort": (
                self.effective_effort
                if self.effective_effort is not None
                or (not self.available and self.unavailable_blocker_class is not None)
                else _adapter_effective_effort(
                    self.executor, self.selected_model, self.selected_effort
                )
            ),
            "profile_source": self.profile_source,
            "override_reason": self.override_reason,
            "selected_variant": self.selected_variant,
            "command_adapter_name": self.command_adapter_name,
            "command_template": self.command_template,
            "wrapped_cwd": self.wrapped_cwd,
            "launch_timeout_seconds": self.launch_timeout_seconds,
            "claude_execution_mode": self.claude_execution_mode,
            "claude_team_policy": self.claude_team_policy.to_json() if self.claude_team_policy else None,
            "phase_team_eligibility": self.phase_team_eligibility.to_json() if self.phase_team_eligibility else None,
            "claude_route": self.claude_route,
            "claude_route_reason": self.claude_route_reason,
            "claude_route_warnings": list(self.claude_route_warnings),
            # DFCHTELEMETRY: record billing + fallback posture for every Claude route
            # (derived from route/reason, so no per-branch plumbing).
            "claude_billing_posture": claude_route_billing_posture(self.claude_route, self.claude_route_reason) if self.claude_route else None,
            "claude_fallback_posture": claude_route_fallback_posture(self.claude_route, self.claude_route_reason) if self.claude_route else None,
            "claude_sidecar_url": self.claude_sidecar_url,
            "claude_channel_session_id": self.claude_channel_session_id,
            "cleanup_paths": list(self.cleanup_paths),
        }

    def delivery_payload(self) -> str | None:
        if self.delivery_mode == "prompt_only":
            return self.prompt_bundle.render_prompt()
        if self.delivery_mode in {"inline", "stdin", "context_file"}:
            return self.prompt_bundle.render_context()
        return None


@dataclass(frozen=True)
class LaunchResult:
    command: list[str]
    returncode: int | None
    output: str = ""
    dry_run: bool = False
    log_path: str | None = None
    heartbeat_path: str | None = None
    terminal_path: str | None = None
    heartbeat_summary: dict[str, Any] | None = None
    executor: str | None = None
    injection_mode: str | None = None
    context_sha256: str | None = None
    expected_skill_pack: tuple[str, ...] = ()
    available: bool = True
    dry_run_only: bool = False
    unavailable_reason: str | None = None
    live_proof_gate: str = "disposable_proof_required"
    promotion_status: str = "proof_gated"
    promotion_requirements: tuple[str, ...] = ()
    auth_preflight_mode: str = "none"
    auth_preflight_probes: tuple[str, ...] = ()
    timeout_posture: str = "runner_managed"
    output_capture_format: str = "combined_output"
    terminal_summary_artifact: str = "terminal-summary.json"
    permission_posture: str = "unknown"
    selected_agent: str | None = None
    selected_model: str | None = None
    requested_effort: str | None = None
    policy_effort: str | None = None
    effective_effort: str | None = None
    selected_variant: str | None = None
    process_pid: int | None = None
    process_group_id: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    timed_out: bool = False
    interrupted: bool = False
    stalled: bool = False
    drain_incomplete: bool = False
    claude_route: str | None = None
    claude_route_result: dict[str, Any] | None = None
    # CR round-5/6/7/8 finding C: route-level provenance warnings (e.g. the channel route's
    # session_model_unbound stamp) carried onto the DURABLE record. PRECISE per-destination
    # consumer map (each VERIFIED at its source, not described from intent):
    #   • EVENT layer — LaunchResult.event_metadata (emitted below): CARRIES the warning +
    #     selected_model + claude_route.
    #   • LAUNCH.JSON artifact — observability.run_artifacts persists claude_route always and
    #     claude_route_warnings when present, beside selected_model, so the durable artifact an
    #     auditor reads carries the caveat (round-8; mutation-proven).
    #   • HANDOFF / STATUS metrics chain — handoff's `_metrics_summary_lines` (the `by_model`
    #     bucket) and render's Models bucket DO surface the model, sourced from WorkUnitMetric.model
    #     ← launch_metadata["selected_model"]. This aggregate carries NO route context — a channel
    #     run's model shows uncaveated. RESIDUAL LIMIT (round-8; the round-7 "handoff renders no
    #     model" claim was WRONG — the model arrives INDIRECTLY via metrics). Threading route
    #     context into the versioned WorkUnitMetric aggregate is tracked as agent-harness#308.
    #   • STATE layer — StateSnapshot.model shows a model with NO route context = a second NAMED
    #     residual limit (a state-layer stamp is out of scope).
    claude_route_warnings: tuple[str, ...] = ()
    cleanup_evidence: dict[str, Any] | None = None
    supervisor_receipt: dict[str, Any] | None = None
    changed_paths: tuple[str, ...] | None = None
    codex_turn_completion: dict[str, Any] | None = None
    codex_final_message: str | None = None
    jevdrill_execution_run: dict[str, Any] | None = None
    jevdrill_usage: dict[str, Any] | None = None
    executor_input_manifest: dict[str, Any] | None = None
    jevdrill_protocol_diagnostics: dict[str, Any] | None = None
    failure_category: str | None = None
    retry_after_seconds: int | None = None
    jevdrill_timings: dict[str, Any] | None = None


    @property
    def failed(self) -> bool:
        return self.returncode not in (None, 0)

    def event_metadata(self) -> dict[str, object]:
        data: dict[str, object] = {
            "returncode": self.returncode,
            "dry_run": self.dry_run,
            "executor": self.executor,
            "injection_mode": self.injection_mode,
            "context_sha256": self.context_sha256,
            "expected_skill_pack": list(self.expected_skill_pack),
            "available": self.available,
            "dry_run_only": self.dry_run_only,
            "unavailable_reason": self.unavailable_reason,
            "live_proof_gate": self.live_proof_gate,
            "promotion_status": self.promotion_status,
            "promotion_requirements": list(self.promotion_requirements),
            "auth_preflight_mode": self.auth_preflight_mode,
            "auth_preflight_probes": list(self.auth_preflight_probes),
            "timeout_posture": self.timeout_posture,
            "output_capture_format": self.output_capture_format,
            "terminal_summary_artifact": self.terminal_summary_artifact,
            "permission_posture": self.permission_posture,
            "selected_agent": self.selected_agent,
            "selected_model": self.selected_model,
            "requested_effort": self.requested_effort,
            "policy_effort": self.policy_effort,
            "effective_effort": self.effective_effort,
            "selected_variant": self.selected_variant,
        }
        if self.log_path:
            data["log_path"] = self.log_path
        if self.heartbeat_path:
            data["heartbeat_path"] = self.heartbeat_path
        if self.terminal_path:
            data["terminal_path"] = self.terminal_path
        if self.heartbeat_summary:
            data["heartbeat"] = self.heartbeat_summary
        if self.process_pid is not None:
            data["process_pid"] = self.process_pid
        if self.process_group_id is not None:
            data["process_group_id"] = self.process_group_id
        if self.started_at is not None:
            data["started_at"] = self.started_at
        if self.finished_at is not None:
            data["finished_at"] = self.finished_at
        if self.timed_out:
            data["timed_out"] = self.timed_out
        if self.interrupted:
            data["interrupted"] = self.interrupted
        if self.stalled:
            data["stalled"] = self.stalled
        if self.drain_incomplete:
            data["drain_incomplete"] = self.drain_incomplete
        if self.claude_route is not None:
            data["claude_route"] = self.claude_route
        if self.claude_route_warnings:
            data["claude_route_warnings"] = list(self.claude_route_warnings)
        if self.claude_route_result is not None:
            data["claude_route_result"] = self.claude_route_result
        if self.cleanup_evidence:
            data["cleanup_evidence"] = self.cleanup_evidence
        if self.supervisor_receipt is not None:
            data["supervisor_receipt"] = self.supervisor_receipt
        if self.changed_paths is not None:
            data["changed_paths"] = list(self.changed_paths)
        if self.codex_turn_completion is not None:
            data["codex_turn_completion"] = self.codex_turn_completion
        if self.jevdrill_execution_run is not None:
            data["jevdrill_execution_run"] = self.jevdrill_execution_run
        if self.executor_input_manifest is not None:
            data["executor_input_manifest"] = self.executor_input_manifest
        if self.jevdrill_protocol_diagnostics is not None:
            data["jevdrill_protocol_diagnostics"] = self.jevdrill_protocol_diagnostics
        if self.jevdrill_timings is not None:
            data["jevdrill_timings"] = self.jevdrill_timings
        return {key: value for key, value in data.items() if value not in (None, [])}


_LEASE_SUPERVISOR_SCRIPT = Path(_lease_supervisor.__file__).resolve()


def _lease_supervisor_command(command: list[str], lease_fd: int, exec_status_fd: int,
                              seat_fds: tuple[int, ...] = ()) -> list[str]:
    """Wrap ``command`` in the exec'd lease supervisor (agent-harness#1140).

    The supervisor is a separate program, not a ``preexec_fn``: Python must not
    run in a child forked from this possibly threaded process before ``exec``.
    It is started by path with ``-I`` so neither the launcher's ``PYTHONPATH``
    nor an installed copy of this package can substitute another supervisor,
    and with ``-S`` so no site hook can start a thread before its own fork.
    """
    return [
        sys.executable,
        "-I",
        "-S",
        str(_LEASE_SUPERVISOR_SCRIPT),
        "--lease-fd",
        str(lease_fd),
        "--exec-status-fd",
        str(exec_status_fd),
        *(("--pass-fds", ",".join(str(fd) for fd in seat_fds)) if seat_fds else ()),
        "--",
        *command,
    ]


def _supervisor_status_pipe() -> tuple[int, int]:
    """A status pipe whose ends sit above stdio, so Popen's stdio setup cannot clobber them."""
    import fcntl  # POSIX-only; this module must import on Windows (panel_invoker)

    ends = list(os.pipe())
    try:
        for index, fd in enumerate(ends):
            if fd <= 2:
                ends[index] = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3)
                os.close(fd)
    except BaseException:
        for fd in ends:
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    return ends[0], ends[1]


def _read_supervisor_status(process: subprocess.Popen, status_fd: int, command: list[str]) -> bool:
    """Read the supervisor's status records; raise as a direct ``Popen`` would.

    Returns whether the executor was released to ``exec`` (the ``released``
    record); without it the executor never ran.  An
    ``exec:<errno>`` record raises the executor's ``OSError``; a
    ``setup:<reason>`` record raises the ``SubprocessError`` a failing
    ``preexec_fn`` used to.  See ``lease_supervisor`` for the protocol.
    """
    chunks: list[bytes] = []
    try:
        while True:
            chunk = os.read(status_fd, 256)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(status_fd)
    records = b"".join(chunks).decode("ascii", "replace").splitlines()
    exec_failures = [record for record in records if record.startswith("exec:")]
    setup_failures = [record for record in records if record.startswith("setup:")]
    if not exec_failures and not setup_failures:
        if "released" in records:
            return True
        # No record: the executor was never released.  With the status pipe
        # handed through, EOF then means the supervisor is gone or going, so
        # settle it now rather than feed stdin to a dead process; if it is still
        # running (the pipe never reached it), the caller checks at exit.
        try:
            returncode = process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            return False
        if returncode == 0:
            return False
        setup_failures = ["setup:unreported"]
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    process.wait()
    if exec_failures and not setup_failures:
        errno_num = int(exec_failures[0].partition(":")[2] or 0)
        raise OSError(errno_num, os.strerror(errno_num), command[0])
    # Same type and message as a failing preexec_fn; the supervisor's reason
    # (e.g. ``setup:EAGAIN``) rides along as the cause.
    if setup_failures == ["setup:unreported"]:
        raise subprocess.SubprocessError("Exception occurred in preexec_fn.")
    raise subprocess.SubprocessError("Exception occurred in preexec_fn.") from RuntimeError(
        f"lease supervisor {', '.join(setup_failures or exec_failures)}"
    )


@dataclass(frozen=True)
class AuthPreflightResult:
    ok: bool
    blocker_class: str | None = None
    blocker_summary: str | None = None
    metadata: dict[str, Any] | None = None
    suggested_ttl_seconds: int | None = None
    demoted_to: str | None = None
    next_action: str | None = None


#: ``LaunchResult.unavailable_reason`` when the executor's program is gone at launch.
EXECUTOR_CLI_MISSING = "executor_cli_missing"
#: Refusals that a missing program can cause. Every one of them has other causes as well.
_PROGRAM_NOT_FOUND_CODES = frozenset({
    "seat_provider_unavailable", "agy_image_unqualified", "grok_tool_surface_unverified",
})
_CLI_LABELS = {
    "claude": "Claude",
    "codex": "Codex",
    "gemini": "Gemini",
    "opencode": "OpenCode",
    "pi": "Pi Agent",
    "command": "command adapter",
    "manual": "manual handoff",
}


def missing_cli_summary(
    executor: str, program: str, failure: BaseException, *, cwd: str | None = None,
) -> str | None:
    """A summary that names ``program`` if ``failure`` came from its absence, else ``None``.

    The failure alone does not say so: a missing interpreter, helper or directory raises the
    same error. So look for the program again; one that is there in any form, also as a broken
    link or without the execute bit, is not "not installed"."""
    if not isinstance(failure, FileNotFoundError) and str(failure) not in _PROGRAM_NOT_FOUND_CODES:
        return None
    # Pi is checked as `pi` and launched through a wrapper, which is installed separately.
    label = "Pi launch wrapper" if program == "pi-agent-watch" else f"{_CLI_LABELS.get(executor, executor)} CLI"
    if os.path.dirname(program):
        if os.path.lexists(os.path.join(cwd or os.getcwd(), program)):
            return None
        return f"{label} is not installed: `{program}` does not exist."
    from .panel_invoker import _PROVIDER_SEARCH_PATH

    search_path = _PROVIDER_SEARCH_PATH or os.environ.get("PATH", os.defpath)
    if shutil.which(program, path=search_path) is not None or any(
        os.path.lexists(os.path.join(entry or os.curdir, program)) for entry in search_path.split(os.pathsep)
    ):
        return None
    return f"{label} is not installed: `{program}` was not found on PATH."


# Codex CLI reasoning-effort ceiling is 'xhigh'. The internal 'max' tier (codex's
# top tier, used by the max-effort planner of record) must be emitted to the CLI
# as 'xhigh' — emitting 'max' verbatim is rejected ("Invalid value: 'max'. Supported
# values are: 'none', 'minimal', 'low', 'medium', 'high', and 'xhigh'"). #49.
# Translating here (the CLI boundary) keeps codex max-ELIGIBLE in the policy/tier
# layer: a 'max' planner request is honored, at the codex CLI's real ceiling.
_CODEX_CLI_EFFORT_OVERRIDES = {"max": "xhigh"}


def _codex_cli_effort(effort: str) -> str:
    """Map an internal effort tier to a codex-CLI-supported value (#49).

    The codex CLI accepts none/minimal/low/medium/high/xhigh; the internal 'max'
    tier maps to 'xhigh' (codex's ceiling). Every other tier passes through.
    """
    return _CODEX_CLI_EFFORT_OVERRIDES.get(effort, effort)


# ah#224: the grok CLI `--reasoning-effort` accepts a SUBSET of our internal tiers. That
# subset is established by probe and has MOVED: ah#222 measured 'high | medium | low'; a
# 2026-09-22 re-probe measures 'xhigh | high | medium | low' ('max' -> "unknown effort
# level 'max'; use one of: xhigh, high, medium, low"). The internal `minimal`/`max`
# tiers (in NORMALIZED_EFFORT_LEVELS) still crash grok if emitted
# verbatim, so translate them to grok's floor/ceiling HERE at the CLI boundary — same pattern
# as `_codex_cli_effort` (max->xhigh) and the panel path's `_grok_panel_effort`/
# `_GROK_EFFORT_OVERRIDES` (max->xhigh, kept verbatim-identical to this map for parity, ah#231).
# This keeps a 'max' request for grok honored at its real ceiling ('xhigh' as of the 2026-09-22
# probe; see harness_mapping for the probe output and why the ceiling moved) at the CLI-emit
# boundary rather than rejected — deliberately independent of ah#231's eligibility decoupling
# (`profiles.max_effort_planner_eligible` / the `planner_max_class` capability flag), which
# governs only whether grok is represented as the max-effort PLANNER OF RECORD, not whether a
# 'max' request reaching this layer gets clamped. grok keeps a broad `supported_efforts` so a
# 'max' request stays valid at the policy layer and is clamped HERE, exactly as before ah#231.
# ``xhigh`` is deliberately ABSENT: the CLI accepts it now, so it passes through unchanged.
# Kept verbatim-identical to ``harness_mapping._GROK_EFFORT_OVERRIDES`` (ah#231 parity).
_GROK_CLI_EFFORT_OVERRIDES = {"minimal": "low", "max": "xhigh"}


def _grok_cli_effort(effort: str) -> str:
    """Map an internal effort tier to a grok-CLI-supported value (ah#224).

    The grok CLI's accepted set is established by probe, not assumption. As of 2026-09-22 it
    is xhigh/high/medium/low: 'minimal' clamps to 'low', 'max' clamps to 'xhigh' (the current
    ceiling), and every valid tier including 'xhigh' passes through unchanged. The set grew
    once already (it was high/medium/low at ah#224), which silently under-drove every grok
    seat until re-probed — re-probe before trusting this docstring.
    """
    return _GROK_CLI_EFFORT_OVERRIDES.get(effort, effort)


def build_codex_command(
    repo: Path,
    selection: ModelSelection,
    prompt: str,
    json_output: bool = False,
    bypass_approvals: bool = False,
    closeout_schema: dict[str, Any] | None = None,
    read_only: bool = False,
) -> list[str]:
    # agent-harness#177 (IF-0-SANDBOX-1): a read-only `review` leg points `--cd` at a
    # STAGED COPY placeholder, not the live repo — the airtight guarantee that a write
    # can never reach the reviewed tree, resolved at launch by `_resolve_command_context`
    # (dry-run/build-without-launch leaves the placeholder pointing at the live repo).
    cd_value = f"{CODEX_REVIEW_STAGE_PREFIX}{repo}" if read_only else str(repo)
    command = [
        "codex",
        "exec",
        "--cd",
        cd_value,
        "--model",
        selection.model,
        "-c",
        f'model_reasoning_effort="{_codex_cli_effort(selection.effort)}"',
    ]
    if read_only:
        # agent-harness#177 (IF-0-SANDBOX-1): the product-loop `review` action must NOT be
        # able to write the reviewed live tree. Defense in depth, all winning over
        # bypass_approvals (a review is never granted write/exec on the worktree):
        #   0. `--cd <staged copy>` (above) is the PRIMARY, airtight barrier — codex
        #      cannot reach the live tree at all, regardless of which config layer (user/
        #      system/enterprise) declares an out-of-sandbox MCP server (openai/codex#4152).
        #   1. `--sandbox read-only` blocks writes by codex's model-generated SHELL
        #      commands (per `codex exec --help`, the sandbox scopes shell execution).
        #   2. `--ignore-user-config` drops `$CODEX_HOME/config.toml` (where user MCP
        #      servers live); auth still resolves via CODEX_HOME, and --model /
        #      model_reasoning_effort are passed explicitly, so the review run is hermetic.
        #   3. `--skip-git-repo-check` — the staged copy excludes `.git`, so codex exec
        #      must be told not to require a git checkout at --cd.
        command.extend(
            ["--sandbox", "read-only", "--ignore-user-config", "--skip-git-repo-check"]
        )
    elif bypass_approvals:
        command.append("--dangerously-bypass-approvals-and-sandbox")
    else:
        command.extend(["--sandbox", "danger-full-access"])
    if json_output:
        command.append("--json")
    if closeout_schema is not None:
        # Defer materialization to launch time (#63): emit a placeholder here; the
        # real run-scoped file is written + substituted in _resolve_command_context
        # and cleaned in launch_with_spec's finally. No temp is created at build.
        command.extend(["--output-schema", CODEX_OUTPUT_SCHEMA_PLACEHOLDER])
    command.append(prompt)
    return command


# ah#291: the Claude CLI's `--json-schema` validates with Ajv against a DEFAULT draft-07
# registry, so a schema declaring `$schema: .../draft/2020-12/schema` is rejected at
# ARG-PARSE time — before any model turn — with:
#
#     Error: --json-schema is not a valid JSON Schema: no schema with key or ref
#     "https://json-schema.org/draft/2020-12/schema"
#
# `CLOSEOUT_SCHEMA` declares exactly that, so every claude execute/repair/review launch
# failed instantly. Codex's `--output-schema` ACCEPTS 2020-12, which is why resume worked
# and masked it.
#
# Down-convert at THIS adapter boundary rather than at the schema source: the schema is
# shared with executors that accept 2020-12, and the declaration is the only
# incompatibility — the body uses no 2020-12-only constructs (no `prefixItems`,
# `$dynamicRef`, or `unevaluated*`), so dropping the declaration is CONSTRAINT-PRESERVING
# (Ajv then applies its draft-07 default, under which the body is valid). Doing it at the
# chokepoint also covers any future caller-supplied schema, whatever its own `$schema`.
def _claude_json_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """The schema as the Claude CLI will accept it: same constraints, no `$schema`."""
    return {k: v for k, v in schema.items() if k != "$schema"}


def build_claude_command(
    repo: Path,
    selection: ModelSelection,
    prompt: str,
    *,
    permission_mode: str,
    allowed_tools: str = CLAUDE_ADAPTER_ALLOWED_TOOLS,
    disallowed_tools: str = CLAUDE_ADAPTER_DISALLOWED_TOOLS,
    bypass_approvals: bool = False,
    closeout_schema: dict[str, Any] | None = None,
) -> list[str]:
    command = [
        "claude",
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--plugin-dir",
        CLAUDE_PLUGIN_DIR_PLACEHOLDER,
        "--settings",
        CLAUDE_SETTINGS_PLACEHOLDER,
        "--agents",
        CLAUDE_AGENTS_PLACEHOLDER,
        "--mcp-config",
        CLAUDE_MCP_CONFIG_PLACEHOLDER,
        "--tools",
        allowed_tools,
        "--disallowedTools",
        disallowed_tools,
        "--permission-mode",
        permission_mode,
        "--add-dir",
        str(repo),
        "--model",
        selection.model,
        "--effort",
        selection.effort,
    ]
    if closeout_schema is not None:
        command.extend([
            "--json-schema",
            json.dumps(_claude_json_schema(closeout_schema), separators=(",", ":"), sort_keys=True, allow_nan=False),
        ])
    if bypass_approvals:
        command.append("--dangerously-skip-permissions")
    command.append(prompt)
    return command


@dataclass(frozen=True)
class ClaudeRouteSelection:
    route: str
    reason: str
    sidecar_url: str | None = None
    session_id: str | None = None
    error: str | None = None
    warnings: tuple[str, ...] = ()


CLAUDE_CHANNEL_SESSION_IGNORED_WARNING = (
    "a Claude Channel session id is set, but PHASE_LOOP_CLAUDE_ROUTE is not and the sidecar "
    "does not report that session, so this launch uses Agent View; register the session to use "
    "Channel, or set PHASE_LOOP_CLAUDE_ROUTE=channel to stop instead when it is missing."
)

# DFCHROUTE (IF-0-DFCHROUTE-1): claude_print is an explicit, billing-sensitive
# compatibility route — never an automatic fallback. Selecting it records this.
CLAUDE_PRINT_BILLING_WARNING = (
    "claude_print is a billing-sensitive compatibility route: it runs `claude -p` "
    "and spends API/usage credit. It is an explicit operator/CI selection, not a "
    "fallback from Channel or Agent View failure."
)

# CR round-5 finding 3 & agent-harness#1710: the `claude-channel send` transport binds
# neither `--model` nor `--effort` (unlike the print/agent_view routes), and a send into
# an EXISTING claude session cannot rebind that session's model or effort. So the channel
# route runs on the operator's AMBIENT session model and effort, not the resolved tier
# settings. This provenance warning is stamped on the channel LaunchSpec so `selected_model`
# and the recorded effort fields (`selected_effort`, `requested_effort`, `policy_effort`,
# `effective_effort`) are not read as launch-bound guarantees. This is a transport-inherent
# carve-out, mirroring the supervise carve-out (a coordinator/session the harness does not
# spawn has operator-selected settings). Fail-closed session-model verification (record +
# refuse on mismatch) needs sidecar support that does not exist today — tracked as a
# follow-up (the sidecar has no model-reporting surface).
_CHANNEL_SESSION_MODEL_UNBOUND_WARNING = (
    "session_model_unbound: the claude-channel `send` transport binds neither `--model` nor "
    "`--effort`; the run inherits the operator's ambient claude session model and effort. "
    "`selected_model` and the recorded effort fields (`selected_effort`, `requested_effort`, "
    "`policy_effort`, `effective_effort`) record the INTENDED tier settings, NOT launch-bound "
    "ones (a send cannot rebind an existing session)."
)

# DFCHTELEMETRY (IF-0-DFCHTELEMETRY-1): the flags that make `claude` a real print
# (billing-sensitive) execution, as opposed to Agent View (`--bg`) or a probe.
_CLAUDE_PRINT_FLAGS = ("-p", "--print", "--bare")
# Wrapper binaries that may prefix the real `claude` invocation.
_COMMAND_WRAPPERS = frozenset({"npx", "env", "sudo", "command", "exec", "time", "nohup", "stdbuf", "doas"})
# Route billing posture (CLAUDE_BILLING_POSTURES vocabulary).
_CLAUDE_ROUTE_BILLING_POSTURE = {
    "claude_channel": "subscription_included",
    "claude_agent_view": "subscription_included",
    "claude_print": "usage_credit",
}


def command_runs_claude_print(command) -> bool:
    """True iff `command` is a real `claude` print/bare invocation (`claude -p` /
    `--print` / `--bare`) — no-hidden-print telemetry (IF-0-DFCHTELEMETRY-1).

    Distinguishes real print execution from benign probe strings (`claude --help`,
    `claude --version`), Agent View (`claude --bg`), and the `claude-channel`
    transport. Robust to quoting (shlex), path-qualified / wrapper-prefixed claude
    (`/usr/bin/claude`, `npx claude`), env-var prefixes, and `--` end-of-options.
    Accepts a token list or a string. Mirrors schema.commandRunsClaudePrint.
    """
    if not command:
        return False
    tokens = shlex.split(command) if isinstance(command, str) else [str(token) for token in command]
    index = 0
    while index < len(tokens) and (
        ("=" in tokens[index] and tokens[index].split("=", 1)[0].isidentifier())
        or os.path.basename(tokens[index]) in _COMMAND_WRAPPERS
    ):
        index += 1
    if index >= len(tokens) or os.path.basename(tokens[index]) != "claude":
        return False
    for token in tokens[index + 1:]:
        if token == "--":
            break  # end-of-options: subsequent tokens are positional, not flags
        if token in _CLAUDE_PRINT_FLAGS:
            return True
    return False


def claude_route_billing_posture(route: str | None, reason: str | None = None) -> str:
    # A refused/blocked route never executes, so it carries no billing posture — a
    # blocked claude_print (e.g. invalid_route) must not report usage_credit spend.
    if reason in {"invalid_route", "ci_requires_explicit_route"}:
        return "unknown"
    return _CLAUDE_ROUTE_BILLING_POSTURE.get(route or "", "unknown")


def claude_route_fallback_posture(route: str | None, reason: str | None) -> str:
    """Fallback marker aligned with the validation evidence schema FALLBACK_MARKERS
    (none / explicit_compatibility / explicit_fallback / blocked). The runtime never
    auto-falls-back: print is explicit compatibility, primary routes are `none`, and
    route-resolution errors are `blocked`."""
    if reason in {"invalid_route", "ci_requires_explicit_route"}:
        return "blocked"
    if route == "claude_print":
        return "explicit_compatibility"
    return "none"


def _claude_route_is_ci(environment) -> bool:
    """True in a CI/non-interactive context. Per the route-default contract, CI
    must select a route explicitly rather than inherit the interactive Agent View
    default. Matches the `CI` env-var convention (e.g. GitHub Actions `CI=true`)."""
    value = environment.get("CI")
    return value is not None and str(value).strip().lower() not in {"", "0", "false", "no"}


def resolve_claude_route(value: str | None = None, *, env: dict[str, str] | None = None) -> ClaudeRouteSelection:
    environment = env if env is not None else os.environ
    raw_value = value if value is not None else environment.get("PHASE_LOOP_CLAUDE_ROUTE")
    if raw_value is None or not str(raw_value).strip():
        # An unset interactive route defaults to Agent View, which starts its own
        # session. `build_claude_launch_spec` uses Channel instead when the sidecar knows
        # the configured session; this function asks nobody. A CI/script context must
        # select a route explicitly and blocks otherwise — never a silent
        # billing-sensitive print default.
        if _claude_route_is_ci(environment):
            return ClaudeRouteSelection(
                route="claude_channel",
                reason="ci_requires_explicit_route",
                error=(
                    "CI/script context requires an explicit PHASE_LOOP_CLAUDE_ROUTE "
                    "(channel, agent_view, or print); refusing to default to a "
                    "billing-sensitive print route."
                ),
            )
        channel_session = environment.get(CLAUDE_CHANNEL_SESSION_ID_ENV) or environment.get(CLAUDE_CHANNEL_SESSION_ID_ALT_ENV)
        return ClaudeRouteSelection(
            route="claude_agent_view",
            reason="default_agent_view",
            warnings=(CLAUDE_CHANNEL_SESSION_IGNORED_WARNING,) if channel_session else (),
        )
    normalized = re.sub(r"[-\s]+", "_", str(raw_value).strip().lower())
    route = CLAUDE_ROUTE_ALIASES.get(normalized)
    if route is None:
        return ClaudeRouteSelection(route="claude_print", reason="invalid_route", error=f"unsupported Claude route `{raw_value}`")
    if route == "claude_channel":
        return ClaudeRouteSelection(
            route=route,
            reason="explicit_channel",
            sidecar_url=environment.get(CLAUDE_CHANNEL_SIDECAR_URL_ENV, DEFAULT_CLAUDE_CHANNEL_SIDECAR_URL),
            session_id=environment.get(CLAUDE_CHANNEL_SESSION_ID_ENV) or environment.get(CLAUDE_CHANNEL_SESSION_ID_ALT_ENV),
        )
    if route == "claude_agent_view":
        return ClaudeRouteSelection(route=route, reason="explicit_agent_view")
    return ClaudeRouteSelection(
        route=route,
        reason="explicit_print_compatibility",
        warnings=(CLAUDE_PRINT_BILLING_WARNING,),
    )


def _write_temp_schema(schema: dict[str, Any]) -> Path:
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix="-phase-loop-closeout-schema.json", delete=False)
    with handle:
        json.dump(schema, handle, sort_keys=True)
        handle.write("\n")
    return Path(handle.name)


def _schema_cleanup_paths(command: list[str]) -> tuple[str, ...]:
    paths: list[str] = []
    for index, part in enumerate(command):
        if part == "--output-schema" and index + 1 < len(command):
            paths.append(command[index + 1])
    return tuple(paths)


def _closeout_schema_for_request(request: LaunchRequest) -> dict[str, Any] | None:
    # Only the actions whose FINAL model response is the closeout JSON itself.
    # Plan/roadmap/maintain-skills produce markdown artifacts as the primary
    # output; constraining their response to CLOSEOUT_SCHEMA prevents them
    # from emitting the file contents at all (the provider's structured-output
    # mode forces the whole final response into the schema shape). Limit to
    # actions where the provider's response *is* the closeout.
    if request.action not in {"execute", "repair", "review"}:
        return None
    from .models import CLOSEOUT_SCHEMA

    # The lifecycle schema also describes live progress. A finished executor
    # cannot still be executing (agent-harness#785).
    properties = CLOSEOUT_SCHEMA["properties"]
    terminal = properties["terminal_status"]
    return {
        **CLOSEOUT_SCHEMA,
        "properties": {
            **properties,
            "terminal_status": {**terminal, "enum": [s for s in terminal["enum"] if s != "executing"]},
        },
    }


def _prompt_bundle_with_closeout_schema(
    executor: str,
    prompt_bundle: PromptBundle,
    closeout_schema: dict[str, Any] | None,
) -> PromptBundle:
    if closeout_schema is None or executor not in PROMPT_INJECTED_CLOSEOUT_EXECUTORS:
        return prompt_bundle
    from .baml_modular import inject_schema_description

    return replace(
        prompt_bundle,
        body=inject_schema_description(prompt_bundle.body, closeout_schema),
        context_body=(
            inject_schema_description(prompt_bundle.context_body, closeout_schema)
            if prompt_bundle.context_body is not None
            else None
        ),
    )


def _injection_metadata_for_prompt_bundle(metadata: InjectionMetadata, prompt_bundle: PromptBundle) -> InjectionMetadata:
    return replace(
        metadata,
        context_sha256=prompt_bundle.context_sha256(),
        context_line_count=prompt_bundle.context_line_count(),
        context_char_count=prompt_bundle.context_char_count(),
    )


def build_gemini_command(
    repo: Path,
    selection: ModelSelection,
    *,
    action: str,
    context_file: str,
) -> list[str]:
    # v46 EXEC (amended remove→rebuild): the gemini executor now drives the
    # Antigravity CLI (`agy`) — the standalone gemini CLI was sunset
    # (IneligibleTierError). agy runs headless with --add-dir (workspace). agy has no
    # --output-format, so the closeout is injected into the prompt
    # (_prompt_bundle_with_closeout_schema, which still targets "gemini") and parsed
    # from agy's plain-text output — the same path opencode/pi use. A spike on agy
    # 1.0.10 confirmed headless write + a parseable `automation:` closeout.
    #
    # Approval posture: agy has NO granular approval mode (and `--sandbox` still
    # permits file writes), so write actions auto-approve with
    # --dangerously-skip-permissions while `review` omits it. But omission alone is
    # NOT a read-only guarantee (agy exposes no honored read-only lever), so the
    # security-load-bearing constraint for a `review` leg is the STAGED-COPY
    # workspace: `--add-dir` carries the repo behind GEMINI_REVIEW_STAGE_PREFIX so
    # `_resolve_command_context` substitutes a launch-time gitignore-aware copy —
    # agy can only ever write the throwaway copy, never the reviewed tree
    # (IF-0-SANDBOX-1). (`bypass_approvals` is moot for agy's all-or-nothing model.)
    command = ["agy", "--model", _gemini_cli_model(selection.model, selection.effort)]
    if action != "review":
        command.append("--dangerously-skip-permissions")
    add_dir_value = f"{GEMINI_REVIEW_STAGE_PREFIX}{repo}" if action == "review" else str(repo)
    command += [
        "--add-dir",
        add_dir_value,
        "-p",
        (
            f"Read and follow the workflow instructions in `{context_file}` exactly. "
            "Use that file as the authoritative workflow bundle, do not try to read installed skill files outside the workspace, "
            "and emit the required shared automation closeout."
        ),
    ]
    return command


def _gemini_cli_model(model: str, effort: str | None = None) -> str:
    """Compatibility wrapper around the shared advisor-board/launcher renderer."""
    return render_agy_model(model, effort)


def _adapter_effective_effort(
    executor: str,
    model: str | None,
    policy_effort: str | None,
    action: str | None = None,
) -> str | None:
    """The effort token actually emitted at the final adapter boundary."""
    if policy_effort is None:
        return None
    if executor == "codex":
        return _codex_cli_effort(policy_effort)
    if executor == "grok":
        return _grok_cli_effort(policy_effort)
    if executor == "gemini":
        rendered = _gemini_cli_model(model or "", policy_effort)
        return agy_model_effort(rendered) or policy_effort
    if executor == "opencode":
        return _opencode_variant(action or "plan", policy_effort) or policy_effort
    return policy_effort


def build_grok_command(
    repo: Path,
    selection: ModelSelection,
    *,
    action: str,
    context_file: str,
    bypass_approvals: bool = False,
) -> list[str]:
    # GROKEXEC: the grok executor runs headless single-turn (`grok -p`), printing a
    # plain response to stdout and exiting — the same context-file delivery the
    # gemini/opencode/pi legs use. The prompt is a pointer at the staged workflow
    # bundle (files live under --cwd); the closeout is injected into the prompt
    # (_prompt_bundle_with_closeout_schema, which now targets "grok") and parsed from
    # grok's `--output-format plain` output.
    #
    # Effort is CLAMPED to a grok-CLI-supported value via `_grok_cli_effort` (ah#224).
    # grok's `--reasoning-effort` accepts xhigh/high/medium/low (probed 2026-09-22; it was
    # high/medium/low at ah#224) — still a SUBSET of NORMALIZED_EFFORT_LEVELS, not a
    # superset — so `minimal` and `max` are translated at this CLI boundary
    # (minimal->low, max->xhigh), exactly like codex's `max -> xhigh`, while `xhigh`
    # now passes through unchanged. The model is passed verbatim via `-m`.
    #
    # Permission posture (CR: verified empirically against grok 0.2.x). Headless
    # `grok -p` AUTO-APPROVES writes regardless of `--permission-mode`/`--sandbox`
    # (no interactive approver to pause), so those levers do NOT make review
    # read-only. Write actions therefore run with `--permission-mode bypassPermissions`
    # (explicit full-auto), and `review` is hard-constrained read-only by a
    # `--tools` ALLOW-LIST of grok's read/search built-ins only — with the write
    # built-ins (`write`, `search_replace`, `run_terminal_command`) absent, grok
    # cannot mutate the workspace. This is a stronger guarantee than gemini's
    # prompt-convention read-only review.
    command = [
        "grok",
        "-p",
        (
            f"Read and follow the workflow instructions in `{context_file}` exactly. "
            "Use that file as the authoritative workflow bundle, do not try to read installed skill files outside the workspace, "
            "and emit the required shared automation closeout."
        ),
        "--output-format",
        "plain",
        "--cwd",
        str(repo),
        "-m",
        selection.model,
        "--reasoning-effort",
        _grok_cli_effort(selection.effort),
    ]
    if action == "review":
        command.extend(["--tools", GROK_REVIEW_READONLY_TOOLS])
    else:
        # Write actions auto-approve (headless grok bypasses approval regardless).
        command.extend(["--permission-mode", "bypassPermissions"])
        # #154: the `execute` leg additionally carries a `--disallowed-tools` deny-list
        # that subtracts the privileged non-coding built-ins (scheduler/image/subagent
        # families) while keeping grok's coding tools — a write-capable `--tools`
        # allow-list is unusable on grok 0.2.93 (see GROK_EXECUTE_DISALLOWED_TOOLS).
        # `--no-subagents` is grok's DEDICATED subagent-disable flag; it is INEFFECTIVE
        # in 0.2.93 (verified behaviorally — a forced spawn still succeeds), so it buys
        # no guarantee today, but is passed as forward-compat belt-and-suspenders (a
        # future grok that honors it disables spawning, and the behavioral tripwire
        # catches that transition). Scoped to `execute` (its exact target);
        # repair/roadmap/plan keep the unrestricted write branch. bypassPermissions stays.
        if action == "execute":
            command.extend(["--no-subagents", "--disallowed-tools", GROK_EXECUTE_DISALLOWED_TOOLS])
    return command


def build_opencode_command(
    repo: Path,
    selection: ModelSelection,
    *,
    action: str,
    agent: str,
    context_file: str,
    bypass_approvals: bool = False,
) -> tuple[list[str], str | None]:
    model = _opencode_model(selection.model)
    variant = _opencode_variant(action, selection.effort)
    command = [
        "opencode",
        "run",
        (
            f"Read and follow the workflow instructions in `{context_file}` exactly. "
            "Use that file as the authoritative workflow bundle, do not try to read installed skill files outside the workspace, "
            "and emit the required shared automation closeout."
        ),
        "--dir",
        str(repo),
        "--agent",
        agent,
        "--model",
        model,
        "--format",
        "json",
    ]
    if variant:
        command.extend(["--variant", variant])
    if bypass_approvals:
        command.append("--dangerously-skip-permissions")
    return command, variant


def build_pi_command(
    repo: Path,
    selection: ModelSelection,
    *,
    action: str,
    context_file: str,
    plan: Path | None = None,
    bypass_approvals: bool = False,
) -> list[str]:
    command = [
        "pi-agent-watch",
        "--repo",
        str(repo),
        "--prompt-file",
        context_file,
        "--model",
        selection.model,
        "--thinking",
        selection.effort,
        "--closeout-mode",
        "manual",
        "--json",
    ]
    if plan is not None:
        command.extend(["--phase-model", selection.model])
    return command


def build_launch_request(
    *,
    executor: str,
    action: str,
    repo: Path,
    roadmap: Path,
    phase: str | None,
    plan: Path | None,
    model_selection: ModelSelection,
    prompt_bundle: PromptBundle,
    json_output: bool,
    bypass_approvals: bool,
    command_adapter=None,
    launch_timeout_seconds: int | None = None,
    dispatch_decision: DispatchDecision | None = None,
    harness_lane_assignment: HarnessLaneAssignment | None = None,
    delegation_request: DelegationRequest | None = None,
    parent_child_metadata: ParentChildRunMetadata | None = None,
    claude_execution_mode: str | None = None,
    claude_team_policy: ClaudeTeamPolicy | None = None,
    phase_team_eligibility: PhaseTeamEligibility | None = None,
) -> LaunchRequest:
    resolved_mode = None
    resolved_policy = None
    resolved_eligibility = None
    if executor == "claude":
        capability = capability_registry()["claude"]
        resolved_mode = claude_execution_mode or capability.default_claude_execution_mode or "solo"
        resolved_policy = claude_team_policy or _claude_policy_for_mode(capability, resolved_mode)
        resolved_eligibility = phase_team_eligibility or classify_phase_team_eligibility(repo, roadmap, plan)
    return LaunchRequest(
        executor=executor,
        action=action,
        repo=repo,
        roadmap=roadmap,
        phase=phase,
        plan=plan,
        model_selection=model_selection,
        prompt_bundle=prompt_bundle,
        injection_metadata=InjectionMetadata(
            harness_target=executor,
            injection_mode=prompt_bundle.injection_mode,
            context_sha256=prompt_bundle.context_sha256(),
            context_line_count=prompt_bundle.context_line_count(),
            context_char_count=prompt_bundle.context_char_count(),
            expected_skill_pack=prompt_bundle.expected_skill_pack,
            skill_bundle_id=prompt_bundle.skill_bundle_id,
            skill_bundle_sha256=prompt_bundle.skill_bundle_sha256,
            context_path=prompt_bundle.context_path,
            fallback_mode=prompt_bundle.fallback_mode,
            recommended_installed_roots=prompt_bundle.recommended_installed_roots,
            installed_skill_roots=prompt_bundle.installed_skill_roots,
            installed_skill_warnings=prompt_bundle.installed_skill_warnings,
            bridge_skill_inventory=prompt_bundle.bridge_skill_inventory,
        ),
        permission_policy=PermissionPolicy(
            sandbox_mode="danger-full-access",
            bypass_approvals=bypass_approvals,
        ),
        command_adapter=command_adapter,
        dispatch_decision=dispatch_decision,
        harness_lane_assignment=harness_lane_assignment,
        delegation_request=delegation_request,
        parent_child_metadata=parent_child_metadata,
        claude_execution_mode=resolved_mode,
        claude_team_policy=resolved_policy,
        phase_team_eligibility=resolved_eligibility,
        json_output=json_output,
        bypass_approvals=bypass_approvals,
        launch_timeout_seconds=launch_timeout_seconds,
    )


def _launch_preamble(request: LaunchRequest):
    """Executor-agnostic launch preamble (pure fn of request). Extracted so every
    per-executor build_command reproduces it byte-identically (EXECREG lane b)."""
    closeout_schema = _closeout_schema_for_request(request)
    prompt_bundle = _prompt_bundle_with_closeout_schema(request.executor, request.prompt_bundle, closeout_schema)
    injection_metadata = _injection_metadata_for_prompt_bundle(request.injection_metadata, prompt_bundle)
    return closeout_schema, prompt_bundle, injection_metadata


def build_codex_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    command = build_codex_command(
        request.repo,
        request.model_selection,
        prompt_bundle.render_prompt(),
        json_output=request.json_output,
        bypass_approvals=request.bypass_approvals,
        closeout_schema=closeout_schema,
        # agent-harness#177: the product-loop review action runs codex read-only so it
        # cannot mutate the reviewed live tree (parity with the grok/agy review legs).
        read_only=request.action == "review",
    )
    return LaunchSpec(
        executor="codex",
        command=command,
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        wrapped_cwd=str(request.repo),
        launch_timeout_seconds=request.launch_timeout_seconds,
        # No build-time temp to clean (#63): the command holds a placeholder;
        # the real path is materialized + cleaned at launch from the resolved
        # command. cleanup_paths stays empty here.
        cleanup_paths=(),
        codex_output_schema=closeout_schema,
    )


def _registered_channel_route() -> ClaudeRouteSelection | None:
    """The Channel route, when the sidecar knows the configured session."""
    channel = resolve_claude_route("channel")
    try:
        registered = ChannelSidecarClient(
            base_url=channel.sidecar_url or "",
            session_id=channel.session_id or "",
            bearer_token=os.environ.get(CLAUDE_CHANNEL_BEARER_TOKEN_ENV),
            timeout_seconds=2,
        ).is_registered()
    except ValueError:
        return None
    return replace(channel, reason="default_channel") if registered else None


def build_claude_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    delivery_mode = "context_file" if _claude_uses_context_file(prompt_bundle) else injection_metadata.injection_mode
    route_selection = resolve_claude_route()
    if route_selection.reason == "default_agent_view":
        # An operator who registered a Channel session keeps using it without naming a route.
        route_selection = _registered_channel_route() or route_selection
    requested_mode = request.claude_execution_mode or capability.default_claude_execution_mode or "solo"
    requested_policy = request.claude_team_policy or _claude_policy_for_mode(capability, requested_mode)
    # #153 authoring auto-degrade: a claude `subagent`/`agent_team` run whose
    # sub-step is an authoring action (`plan`/`roadmap`/`maintain-skills` — exactly
    # the modes' `disallowed_actions`) carries no team semantics to preserve (a
    # single authoring action is inherently solo work). Degrade to solo and dispatch
    # instead of returning the opaque TEAMGOV block.
    #
    # Relationship to the AUTO gate (`default_executor_resolver._gate_candidate`): the
    # gate removes claude from the AUTO DEFAULT SEED for this same predicate, so the
    # common path never selects claude for authoring+team. But that gate acts only on
    # the seed — `resolve_dispatch_decision`'s fallback can still route claude for an
    # authoring action (e.g. when the seeded executor is session-degraded). This degrade
    # is the BACKSTOP for exactly that case: whenever claude IS selected for an authoring
    # action under a team mode, it dispatches claude-solo rather than an opaque block.
    # The two are layered (seed-gate + launch-backstop), NOT mutually exclusive.
    # The authoring set is read from the mode's own policy (`disallowed_actions`), the
    # single source of truth, never re-hardcoded here.
    authoring_team_degrade = (
        requested_mode in {"subagent", "agent_team"}
        and request.action in requested_policy.disallowed_actions
    )
    if authoring_team_degrade:
        execution_mode = "solo"
        claude_policy = _claude_policy_for_mode(capability, "solo")
    else:
        execution_mode = requested_mode
        claude_policy = requested_policy
    eligibility = request.phase_team_eligibility or classify_phase_team_eligibility(request.repo, request.roadmap, request.plan)
    policy_error = _claude_team_policy_error(
        action=request.action,
        execution_mode=execution_mode,
        policy=claude_policy,
        eligibility=eligibility,
    )
    route_error = route_selection.error
    if route_error is None and route_selection.route == "claude_channel":
        # DFCHPREFLIGHT (IF-0-DFCHPREFLIGHT-1): a Channel route launch requires
        # a session id AND a loopback sidecar URL. Missing/blocked prerequisites
        # reduce to a metadata-only route blocker here (no claude -p built), not
        # a deferred failure at sidecar-client construction.
        # Guard on `route_error is None` so a route-resolution error (e.g. the
        # DFCHROUTE CI-requires-explicit-route block) is not overwritten by the
        # more-specific channel prerequisite message.
        if not route_selection.session_id:
            route_error = "Claude Channel route requires PHASE_LOOP_CHANNEL_SESSION_ID or PHASE_LOOP_CLAUDE_CHANNEL_SESSION_ID."
        elif not is_loopback_http_url(route_selection.sidecar_url or ""):
            # NB: resolve_claude_route already defaults an UNSET URL to the
            # loopback default, so an empty value here means the operator
            # explicitly set PHASE_LOOP_CLAUDE_CHANNEL_URL= (blank) — that is a
            # misconfiguration and must block, not silently use the default.
            route_error = (
                "Claude Channel route requires a loopback sidecar URL "
                f"({route_selection.sidecar_url or '<empty>'}); remote/non-loopback transport is blocked."
            )
    if policy_error is not None:
        return LaunchSpec(
            executor="claude",
            command=_stub_command(request, policy_error),
            prompt_bundle=prompt_bundle,
            injection_metadata=injection_metadata,
            delivery_mode=delivery_mode,
            dispatch_decision=request.dispatch_decision,
            available=False,
            harness_lane_assignment=request.harness_lane_assignment,
            dry_run_only=False,
            reason=policy_error,
            live_proof_gate=capability.live_proof_gate,
            promotion_status=capability.promotion_status,
            promotion_requirements=capability.promotion_requirements,
            auth_preflight_mode=capability.auth_preflight_mode,
            auth_preflight_probes=capability.auth_preflight_probes,
            timeout_posture=capability.timeout_posture,
            output_capture_format=capability.output_capture_format,
            terminal_summary_artifact=capability.terminal_summary_artifact,
            permission_posture=capability.permission_posture,
            selected_model=request.model_selection.model,
            selected_effort=request.model_selection.effort,
            profile_source=request.model_selection.source,
            override_reason=request.model_selection.override_reason,
            wrapped_cwd=str(request.repo),
            launch_timeout_seconds=request.launch_timeout_seconds,
            claude_execution_mode=execution_mode,
            claude_team_policy=claude_policy,
            phase_team_eligibility=eligibility,
            claude_route=route_selection.route,
            claude_route_reason=route_selection.reason,
            claude_sidecar_url=route_selection.sidecar_url,
            claude_channel_session_id=route_selection.session_id,
        )
    if route_error is not None:
        return LaunchSpec(
            executor="claude",
            command=_stub_command(request, route_error),
            prompt_bundle=prompt_bundle,
            injection_metadata=injection_metadata,
            delivery_mode=delivery_mode,
            dispatch_decision=request.dispatch_decision,
            available=False,
            harness_lane_assignment=request.harness_lane_assignment,
            dry_run_only=False,
            reason=route_error,
            live_proof_gate=capability.live_proof_gate,
            promotion_status=capability.promotion_status,
            promotion_requirements=capability.promotion_requirements,
            auth_preflight_mode=capability.auth_preflight_mode,
            auth_preflight_probes=capability.auth_preflight_probes,
            timeout_posture=capability.timeout_posture,
            output_capture_format=capability.output_capture_format,
            terminal_summary_artifact=capability.terminal_summary_artifact,
            permission_posture=capability.permission_posture,
            selected_model=request.model_selection.model,
            selected_effort=request.model_selection.effort,
            profile_source=request.model_selection.source,
            override_reason=request.model_selection.override_reason,
            wrapped_cwd=str(request.repo),
            launch_timeout_seconds=request.launch_timeout_seconds,
            claude_execution_mode=execution_mode,
            claude_team_policy=claude_policy,
            phase_team_eligibility=eligibility,
            claude_route=route_selection.route,
            claude_route_reason=route_selection.reason,
            claude_sidecar_url=route_selection.sidecar_url,
            claude_channel_session_id=route_selection.session_id,
        )
    if route_selection.route == "claude_channel":
        # CR round-5 finding 3 & agent-harness#1710: the channel `send` command binds neither
        # `--model` nor `--effort` (below) — the session's model and effort are operator-selected
        # and cannot be rebound by a send. selected_model and the recorded effort fields still
        # record the INTENDED tier settings, and claude_route_warnings carries an explicit
        # session_model_unbound stamp disclaiming both so provenance is not read as launch-bound.
        return LaunchSpec(
            executor="claude",
            command=[
                "claude-channel",
                "send",
                "--sidecar-url",
                route_selection.sidecar_url or DEFAULT_CLAUDE_CHANNEL_SIDECAR_URL,
                "--session-id",
                route_selection.session_id or "",
            ],
            prompt_bundle=prompt_bundle,
            injection_metadata=injection_metadata,
            delivery_mode="channel",
            dispatch_decision=request.dispatch_decision,
            available=True,
            harness_lane_assignment=request.harness_lane_assignment,
            live_proof_gate=capability.live_proof_gate,
            promotion_status=capability.promotion_status,
            promotion_requirements=capability.promotion_requirements,
            auth_preflight_mode=capability.auth_preflight_mode,
            auth_preflight_probes=capability.auth_preflight_probes,
            timeout_posture=capability.timeout_posture,
            output_capture_format=capability.output_capture_format,
            terminal_summary_artifact=capability.terminal_summary_artifact,
            permission_posture=capability.permission_posture,
            selected_model=request.model_selection.model,
            selected_effort=request.model_selection.effort,
            profile_source=request.model_selection.source,
            override_reason=request.model_selection.override_reason,
            claude_route_warnings=(_CHANNEL_SESSION_MODEL_UNBOUND_WARNING,),
            wrapped_cwd=str(request.repo),
            launch_timeout_seconds=request.launch_timeout_seconds,
            claude_execution_mode=execution_mode,
            claude_team_policy=claude_policy,
            phase_team_eligibility=eligibility,
            claude_route=route_selection.route,
            claude_route_reason=route_selection.reason,
            claude_sidecar_url=route_selection.sidecar_url,
            claude_channel_session_id=route_selection.session_id,
        )
    if route_selection.route == "claude_agent_view":
        for warning in route_selection.warnings:
            print(f"[claude-route] {warning}", file=sys.stderr)
        # Match the operator's own Claude settings (maintainer ruling on agent-harness#1101):
        # a permission mode is passed ONLY when the request explicitly asks for one. The
        # runner's one explicit request is --bypass-approvals; otherwise the session
        # inherits the operator's configured mode, and stops `blocked` at the first
        # prompt that mode requires.
        permission_mode = "bypassPermissions" if request.bypass_approvals else None
        return LaunchSpec(
            executor="claude",
            command=ClaudeAgentViewAdapter().launch_command(
                CLAUDE_CONTEXT_PLACEHOLDER if delivery_mode == "context_file" else prompt_bundle.render_context(),
                cwd=request.repo,
                model=request.model_selection.model,
                effort=request.model_selection.effort,
                permission=permission_mode,
                # Only the RESTRICTIVE half of the print route's tool policy, so an
                # unattended session cannot stall on AskUserQuestion / plan approval or
                # fan out. Never `--allowedTools`: those are permission allow rules that
                # would widen the operator's own settings (agent-harness#1101 round 1).
                disallowed_tools=",".join(claude_policy.disallowed_tools) if claude_policy.disallowed_tools else CLAUDE_ADAPTER_DISALLOWED_TOOLS,
            ),
            prompt_bundle=prompt_bundle,
            injection_metadata=injection_metadata,
            delivery_mode="agent_view",
            dispatch_decision=request.dispatch_decision,
            available=True,
            harness_lane_assignment=request.harness_lane_assignment,
            live_proof_gate=capability.live_proof_gate,
            promotion_status=capability.promotion_status,
            promotion_requirements=capability.promotion_requirements,
            auth_preflight_mode=capability.auth_preflight_mode,
            auth_preflight_probes=capability.auth_preflight_probes,
            timeout_posture=capability.timeout_posture,
            output_capture_format=capability.output_capture_format,
            terminal_summary_artifact=capability.terminal_summary_artifact,
            permission_posture=capability.permission_posture,
            selected_model=request.model_selection.model,
            selected_effort=request.model_selection.effort,
            profile_source=request.model_selection.source,
            override_reason=request.model_selection.override_reason,
            wrapped_cwd=str(request.repo),
            launch_timeout_seconds=request.launch_timeout_seconds,
            claude_execution_mode=execution_mode,
            claude_team_policy=claude_policy,
            phase_team_eligibility=eligibility,
            claude_route=route_selection.route,
            claude_route_reason=route_selection.reason,
            claude_route_warnings=route_selection.warnings,
        )
    return LaunchSpec(
        executor="claude",
        command=build_claude_command(
            request.repo,
            request.model_selection,
            CLAUDE_CONTEXT_PLACEHOLDER if delivery_mode == "context_file" else prompt_bundle.render_context(),
            permission_mode=_claude_permission_mode(request.action, request.bypass_approvals),
            allowed_tools=",".join(claude_policy.allowed_tools) if claude_policy.allowed_tools else CLAUDE_ADAPTER_ALLOWED_TOOLS,
            disallowed_tools=",".join(claude_policy.disallowed_tools) if claude_policy.disallowed_tools else CLAUDE_ADAPTER_DISALLOWED_TOOLS,
            bypass_approvals=request.bypass_approvals,
            closeout_schema=closeout_schema,
        ),
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=delivery_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        wrapped_cwd=str(request.repo),
        launch_timeout_seconds=request.launch_timeout_seconds,
        claude_execution_mode=execution_mode,
        claude_team_policy=claude_policy,
        phase_team_eligibility=eligibility,
        claude_route=route_selection.route,
        claude_route_reason=route_selection.reason,
        claude_route_warnings=route_selection.warnings,
        claude_sidecar_url=route_selection.sidecar_url,
        claude_channel_session_id=route_selection.session_id,
    )


def build_gemini_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    policy_effort = request.model_selection.policy_effort or request.model_selection.effort
    try:
        command = build_gemini_command(
            request.repo,
            request.model_selection,
            action=request.action,
            context_file=GEMINI_CONTEXT_PLACEHOLDER,
        )
        effective_effort = _adapter_effective_effort(
            "gemini", request.model_selection.model, policy_effort, request.action
        )
    except ValueError as exc:
        # Consiliency/agent-harness#302: keep build_gemini_command/_gemini_cli_model
        # fail-loud for direct callers, but wrap spec-build (including conflicting
        # policy_effort vs embedded model effort) so operator model-id/effort errors
        # route cleanly through the runner's `blocked` terminal summary instead of
        # surfacing as a raw traceback.
        reason = str(exc)
        return LaunchSpec(
            executor="gemini",
            command=_stub_command(request, reason),
            prompt_bundle=prompt_bundle,
            injection_metadata=injection_metadata,
            delivery_mode=injection_metadata.injection_mode,
            dispatch_decision=request.dispatch_decision,
            available=False,
            harness_lane_assignment=request.harness_lane_assignment,
            dry_run_only=False,
            reason=reason,
            live_proof_gate=capability.live_proof_gate,
            promotion_status=capability.promotion_status,
            promotion_requirements=capability.promotion_requirements,
            auth_preflight_mode=capability.auth_preflight_mode,
            auth_preflight_probes=capability.auth_preflight_probes,
            timeout_posture=capability.timeout_posture,
            output_capture_format=capability.output_capture_format,
            terminal_summary_artifact=capability.terminal_summary_artifact,
            permission_posture=capability.permission_posture,
            selected_model=request.model_selection.model,
            selected_effort=request.model_selection.effort,
            profile_source=request.model_selection.source,
            override_reason=request.model_selection.override_reason,
            launch_timeout_seconds=request.launch_timeout_seconds,
            unavailable_blocker_class="contract_bug",
        )
    return LaunchSpec(
        executor="gemini",
        command=command,
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        effective_effort=effective_effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        launch_timeout_seconds=request.launch_timeout_seconds,
    )


def build_grok_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    return LaunchSpec(
        executor="grok",
        command=build_grok_command(
            request.repo,
            request.model_selection,
            action=request.action,
            context_file=GROK_CONTEXT_PLACEHOLDER,
            bypass_approvals=request.bypass_approvals,
        ),
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        wrapped_cwd=str(request.repo),
        launch_timeout_seconds=request.launch_timeout_seconds,
    )


def build_opencode_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    selected_agent = _opencode_agent(request.action)
    selected_model = _opencode_model(request.model_selection.model)
    command, selected_variant = build_opencode_command(
        request.repo,
        request.model_selection,
        action=request.action,
        agent=selected_agent,
        context_file=OPENCODE_CONTEXT_PLACEHOLDER,
        bypass_approvals=request.bypass_approvals,
    )
    return LaunchSpec(
        executor="opencode",
        command=command,
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_agent=selected_agent,
        selected_model=selected_model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        selected_variant=selected_variant,
        launch_timeout_seconds=request.launch_timeout_seconds,
    )


def build_pi_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    return LaunchSpec(
        executor="pi",
        command=build_pi_command(
            request.repo,
            request.model_selection,
            action=request.action,
            context_file=PI_CONTEXT_PLACEHOLDER,
            plan=request.plan,
            bypass_approvals=request.bypass_approvals,
        ),
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        wrapped_cwd=str(request.repo),
        launch_timeout_seconds=request.launch_timeout_seconds,
    )


def build_command_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    return _build_command_launch_spec(request, capability)


def build_manual_launch_spec(request: LaunchRequest, record: ExecutorCapabilityRecord) -> LaunchSpec:
    capability = record
    closeout_schema, prompt_bundle, injection_metadata = _launch_preamble(request)
    reason = STUB_EXECUTOR_REASONS[request.executor]
    return LaunchSpec(
        executor=request.executor,
        command=_stub_command(request, reason),
        prompt_bundle=prompt_bundle,
        injection_metadata=injection_metadata,
        delivery_mode=injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=False,
        harness_lane_assignment=request.harness_lane_assignment,
        dry_run_only=True,
        reason=reason,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        launch_timeout_seconds=request.launch_timeout_seconds,
    )


# EXECREG (IF-0-EXECREG-1): runnable-command construction is registry-driven.
# build_launch_spec delegates to the record's build_command; adding an executor is
# a capability-record addition (+ its build fn here) referenced from the record,
# never an if-branch edit. command/manual are ordinary builders, not an exempt tail.
LAUNCH_COMMAND_BUILDERS: dict[str, Callable[[LaunchRequest, ExecutorCapabilityRecord], LaunchSpec]] = {
    "codex": build_codex_launch_spec,
    "claude": build_claude_launch_spec,
    "gemini": build_gemini_launch_spec,
    "grok": build_grok_launch_spec,
    "opencode": build_opencode_launch_spec,
    "pi": build_pi_launch_spec,
    "command": build_command_launch_spec,
    "manual": build_manual_launch_spec,
}


def grok_session_transcript(
    request: LaunchRequest, *, sessions_root: Path | None = None
) -> dict[str, Any] | None:
    """EXECREG session-preservation hook for the grok executor — METADATA ONLY.

    grok persists each headless session under
    ``~/.grok/sessions/<url-encoded-cwd>/<uuid>/events.jsonl`` (the cwd is
    percent-encoded whole, e.g. ``/repo`` -> ``%2Frepo``). This returns the path +
    event_count for the newest session under the launch cwd and NEVER any raw event
    body (no prompts, no tool output) — a pointer + count the runner/observability
    layer can record without capturing model content. Returns ``None`` when no grok
    session exists for the cwd yet.

    ``sessions_root`` defaults to ``~/.grok/sessions`` and is injectable so a test
    can fabricate a session tree without touching the real home dir. Bound onto the
    grok capability record via ``SESSION_TRANSCRIPT_HOOKS`` (registry-driven, like
    ``build_command``); other executors register no hook and resolve to ``None``.
    """
    root = Path(sessions_root) if sessions_root is not None else Path.home() / ".grok" / "sessions"
    encoded = urllib.parse.quote(str(request.repo), safe="")
    base = root / encoded
    if not base.is_dir():
        return None
    candidates = sorted(
        base.glob("*/events.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return None
    events_path = candidates[0]
    with events_path.open("r", encoding="utf-8") as handle:
        event_count = sum(1 for line in handle if line.strip())
    return {
        "executor": "grok",
        "session_dir": str(events_path.parent),
        "events_path": str(events_path),
        "event_count": event_count,
    }


# EXECREG session-preservation seam: executor -> metadata-only transcript hook.
# Registry-driven (mirrors LAUNCH_COMMAND_BUILDERS); capability_registry binds each
# record's get_session_transcript from this map. Only grok persists a discoverable
# session today, so it is the sole entry — every other executor resolves to None.
SESSION_TRANSCRIPT_HOOKS: dict[str, Callable[[LaunchRequest], Any]] = {
    "grok": grok_session_transcript,
}


def build_launch_spec(request: LaunchRequest) -> LaunchSpec:
    from .governed_review import (
        GovernedLaunchSpecContractError,
        active_run_mode,
        require_executor_allowed,
        require_executor_pinned,
    )

    # agent-harness#2051: a governed run never builds a launch spec for a routed executor.
    require_executor_allowed(request.executor, boundary="launch_spec")
    selected = request.executor
    record = capability_registry()[request.executor]
    builder = record.build_command
    if builder is None:
        raise ValueError(
            f"executor {request.executor!r} has no build_command bound on its "
            "capability record"
        )
    spec = builder(request, record)
    # agent-harness#2051: the builder's output is pinned too. In a governed run a typed spec
    # must carry the request's executor: a routed one, or a substituted native one (which
    # the ledger would not name as the author), is refused before it is returned.
    # A governed result without an executor is refused too (it cannot be attributed).
    require_executor_pinned(getattr(spec, "executor", None), expected=selected, boundary="launch_spec")
    if active_run_mode() == "governed" and type(spec) is not LaunchSpec:
        # The pinned executor must stay fixed through dispatch: a governed launch takes only
        # the frozen native spec itself. An opaque result is mutable, and a subclass can
        # change its fields when the effort decoration below reconstructs it.
        raise GovernedLaunchSpecContractError(
            f"registered builder for {selected!r} returned {type(spec).__name__}, not a LaunchSpec "
            "of the exact native type; a governed launch requires the frozen native launch spec"
        )
    # Registry extensions may intentionally return an opaque adapter result;
    # preserve that delegation contract and decorate only native LaunchSpecs.
    if not isinstance(spec, LaunchSpec) or not hasattr(request, "model_selection"):
        return spec
    policy_effort = request.model_selection.policy_effort or request.model_selection.effort
    effective_effort = (
        spec.effective_effort
        if spec.effective_effort is not None
        or (not spec.available and spec.unavailable_blocker_class is not None)
        else _adapter_effective_effort(
            request.executor, request.model_selection.model, policy_effort, request.action
        )
    )
    return replace(
        spec,
        requested_effort=request.model_selection.requested_effort or policy_effort,
        policy_effort=policy_effort,
        effective_effort=effective_effort,
    )


def _build_command_launch_spec(request: LaunchRequest, capability) -> LaunchSpec:
    config = request.command_adapter
    if config is None:
        return _unavailable_command_spec(
            request,
            capability,
            "Command executor requires explicit adapter inputs: pass `--command-name` and `--command-template`.",
        )
    if request.action not in config.supported_actions:
        return _unavailable_command_spec(
            request,
            capability,
            f"Command adapter `{config.name}` does not allow the `{request.action}` action.",
        )
    if config.delivery_mode != "context_file":
        return _unavailable_command_spec(
            request,
            capability,
            f"Command adapter `{config.name}` delivery mode `{config.delivery_mode}` is unsupported; use `context_file`.",
        )
    template_error = _validate_command_template(config.template, request)
    if template_error:
        return _unavailable_command_spec(request, capability, template_error, command_adapter_name=config.name, command_template=config.template)
    command = _render_command_template(config.template, request)
    return LaunchSpec(
        executor="command",
        command=command,
        prompt_bundle=request.prompt_bundle,
        injection_metadata=request.injection_metadata,
        delivery_mode=config.delivery_mode,
        dispatch_decision=request.dispatch_decision,
        available=True,
        harness_lane_assignment=request.harness_lane_assignment,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        command_adapter_name=config.name,
        command_template=config.template,
        wrapped_cwd=str(request.repo),
        launch_timeout_seconds=request.launch_timeout_seconds,
        claude_execution_mode=request.claude_execution_mode,
        claude_team_policy=request.claude_team_policy,
        phase_team_eligibility=request.phase_team_eligibility,
    )


def _unavailable_command_spec(
    request: LaunchRequest,
    capability,
    reason: str,
    *,
    command_adapter_name: str | None = None,
    command_template: str | None = None,
) -> LaunchSpec:
    return LaunchSpec(
        executor="command",
        command=_stub_command(request, reason),
        prompt_bundle=request.prompt_bundle,
        injection_metadata=request.injection_metadata,
        delivery_mode=request.injection_metadata.injection_mode,
        dispatch_decision=request.dispatch_decision,
        available=False,
        harness_lane_assignment=request.harness_lane_assignment,
        dry_run_only=False,
        reason=reason,
        live_proof_gate=capability.live_proof_gate,
        promotion_status=capability.promotion_status,
        promotion_requirements=capability.promotion_requirements,
        auth_preflight_mode=capability.auth_preflight_mode,
        auth_preflight_probes=capability.auth_preflight_probes,
        timeout_posture=capability.timeout_posture,
        output_capture_format=capability.output_capture_format,
        terminal_summary_artifact=capability.terminal_summary_artifact,
        permission_posture=capability.permission_posture,
        selected_model=request.model_selection.model,
        selected_effort=request.model_selection.effort,
        profile_source=request.model_selection.source,
        override_reason=request.model_selection.override_reason,
        command_adapter_name=command_adapter_name,
        command_template=command_template,
        wrapped_cwd=str(request.repo),
        launch_timeout_seconds=request.launch_timeout_seconds,
        claude_execution_mode=request.claude_execution_mode,
        claude_team_policy=request.claude_team_policy,
        phase_team_eligibility=request.phase_team_eligibility,
    )


def _claude_policy_for_mode(capability, execution_mode: str) -> ClaudeTeamPolicy:
    for policy in capability.claude_execution_policies:
        if policy.execution_mode == execution_mode:
            return policy
    raise ValueError(f"missing Claude team policy for mode `{execution_mode}`")


def _claude_team_policy_error(
    *,
    action: str,
    execution_mode: str,
    policy: ClaudeTeamPolicy,
    eligibility: PhaseTeamEligibility,
) -> str | None:
    if action in policy.disallowed_actions:
        return f"Claude {execution_mode} mode is denied for `{action}` by TEAMGOV policy."
    if execution_mode == "solo":
        return None
    if not eligibility.eligible_for_native_team:
        return (
            f"Claude {execution_mode} mode is denied because the active phase plan is not team-safe: "
            f"{eligibility.reason}."
        )
    if policy.requires_disjoint_owned_files and not (eligibility.has_disjoint_write_lanes or eligibility.has_only_read_only_lanes):
        return (
            f"Claude {execution_mode} mode requires disjoint write ownership or true read-only lanes; "
            "the active phase plan does not satisfy that contract."
        )
    return None


def _validate_command_template(template: str, request: LaunchRequest) -> str | None:
    if not template.strip():
        return "Command executor requires a non-empty command template."
    formatter = string.Formatter()
    field_names: set[str] = set()
    for _literal_text, field_name, _format_spec, _conversion in formatter.parse(template):
        if field_name is None:
            continue
        field_names.add(field_name)
        if field_name not in COMMAND_TEMPLATE_ALLOWED_FIELDS:
            allowed = ", ".join(sorted(COMMAND_TEMPLATE_ALLOWED_FIELDS))
            return f"Command template uses unsupported placeholder `{field_name}`. Allowed placeholders: {allowed}."
    if "context_file" not in field_names:
        return "Command template must include `{context_file}` so the runner can deliver the repo-sourced workflow bundle."
    if "plan" in field_names and request.plan is None:
        return "Command template requires `{plan}`, but the selected phase has no current plan artifact."
    if "phase" in field_names and request.phase is None:
        return "Command template requires `{phase}`, but no phase alias was selected."
    return None


def _render_command_template(template: str, request: LaunchRequest) -> list[str]:
    rendered = template.format(
        action=request.action,
        repo=str(request.repo),
        roadmap=str(request.roadmap),
        phase=request.phase or "",
        plan=str(request.plan) if request.plan is not None else "",
        context_file=COMMAND_CONTEXT_PLACEHOLDER,
        model=request.model_selection.model,
        effort=request.model_selection.effort,
        cwd=str(request.repo),
    )
    return shlex.split(rendered)


def _refuse_unwired_executor_spec(spec, dependency) -> None:
    if dependency is not None and (
        spec.claude_route in {"claude_channel", "claude_agent_view"}
        or (spec.prompt_bundle.product_action or "execute") != "review"
    ):
        from .executable_dependency import ExecutableDependencyError
        raise ExecutableDependencyError("dependency_route_unwired", "executor transport")


def refuse_unwired_executor_spec(spec, *, dry_run: bool = False) -> None:
    """agent-harness#1782: refuse an unsupported required-session executor spec before
    the runner allocates run artifacts or runs credential-bearing auth preflight probes.
    ``launch_with_spec`` repeats the same check."""
    if dry_run:
        return
    from .executable_dependency_startup import current_dependency_for_provider

    _refuse_unwired_executor_spec(spec, current_dependency_for_provider(spec.executor, spec.command))


def refuse_unwired_executor_action(action: str | None, *, dry_run: bool = False) -> None:
    """agent-harness#1782: refuse a required-session non-review executor action before
    default-executor selection, whose availability scan runs credential-bearing auth
    probes. ``refuse_unwired_executor_spec`` and ``launch_with_spec`` repeat the check."""
    if dry_run or (action or "execute") == "review":
        return
    from .executable_dependency_startup import refuse_unwired_dependency_route

    refuse_unwired_dependency_route("executor transport")


def run_auth_preflight(spec: LaunchSpec) -> AuthPreflightResult:
    if spec.auth_preflight_mode != "metadata_only":
        return AuthPreflightResult(ok=True, metadata={})

    metadata: dict[str, Any] = {"executor": spec.executor, "probes": []}
    probe_outputs: dict[str, str] = {}
    from .panel_invoker import run_provider
    for probe in spec.auth_preflight_probes:
        try:
            probe_env = child_scratch_env(os.environ, CHILD_SCRATCH_RELOCATE)
        except SandboxSpaceError as exc:  # refused under PHASE_LOOP_SANDBOX_REFUSE_RAM
            completed = subprocess.CompletedProcess(probe, 1, "", str(exc))
        else:
            try:
                completed = run_provider(shlex.split(probe), text=True, capture_output=True,
                                         check=False, env=probe_env)
            except Exception as exc:
                program = shlex.split(probe)[0]
                missing_cli = missing_cli_summary(spec.executor, program, exc)
                if missing_cli is None and not isinstance(exc, FileNotFoundError):
                    raise
                metadata["probes"].append({
                    "probe": probe, "returncode": None, "command_available": False,
                    "start_failure": "not_installed" if missing_cli else type(exc).__name__,
                })
                label = _CLI_LABELS.get(spec.executor, spec.executor)
                return AuthPreflightResult(
                    ok=False,
                    blocker_class="account_or_billing_setup",
                    blocker_summary=missing_cli or (
                        f"{label} CLI could not be started for `{probe}`: `{program}` is there. "
                        "Check that it is executable, that its PATH entry is absolute, and that its interpreter exists."
                    ),
                    metadata=metadata,
                    suggested_ttl_seconds=300,
                    demoted_to="proof_gated",
                    next_action=(
                        f"Install the {label} CLI or select another executor."
                        if missing_cli else f"Repair the {label} CLI installation or select another executor."
                    ),
                )
        stdout = completed.stdout.strip()
        stderr = completed.stderr.strip()
        probe_outputs[probe] = " ".join(part for part in (stdout, stderr) if part)
        probe_metadata = {
            "probe": probe,
            "returncode": completed.returncode,
            "command_available": completed.returncode == 0,
            "stdout_present": bool(stdout),
            "stderr_present": bool(stderr),
            "stdout_bytes": len(completed.stdout or ""),
            "stderr_bytes": len(completed.stderr or ""),
        }
        if _looks_like_help_surface(stdout) or _looks_like_help_surface(stderr):
            probe_metadata["help_surface_present"] = True
        if probe.endswith("--version") and completed.returncode == 0:
            probe_metadata["version_surface_present"] = True
        if "auth status" in probe or "login status" in probe:
            probe_metadata["auth_surface_present"] = completed.returncode == 0
        metadata["probes"].append(probe_metadata)
        if completed.returncode != 0:
            label = _CLI_LABELS.get(spec.executor, spec.executor)
            if _looks_like_capacity_exhaustion(probe_outputs[probe]):
                summary = f"{label} CLI metadata preflight for `{probe}` reported temporary provider capacity or quota exhaustion."
                return AuthPreflightResult(
                    ok=False,
                    blocker_class="unretryable_external_outage",
                    blocker_summary=summary,
                    metadata=metadata,
                    suggested_ttl_seconds=1800,
                    demoted_to="manual_only",
                )
            summary = f"{label} CLI metadata preflight failed for `{probe}`."
            return AuthPreflightResult(
                ok=False,
                blocker_class="account_or_billing_setup",
                blocker_summary=summary,
                metadata=metadata,
                suggested_ttl_seconds=300,
                demoted_to="proof_gated",
            )

    if spec.executor == "codex":
        status_text = probe_outputs.get("codex login status", "").lower()
        metadata["auth_status"] = {"logged_in": "logged in" in status_text, "source": "codex login status"}
        if "logged in" not in status_text:
            return AuthPreflightResult(
                ok=False,
                blocker_class="account_or_billing_setup",
                blocker_summary="Codex CLI is installed but not logged in to an authenticated local subscription session.",
                metadata=metadata,
                suggested_ttl_seconds=300,
                demoted_to="proof_gated",
            )
        return AuthPreflightResult(ok=True, metadata=metadata)

    if spec.executor == "claude":
        from . import panel_invoker, seat_credentials
        status_payload = _parse_json_object(probe_outputs.get("claude auth status", ""))
        status = status_payload or {}
        logged_in = status.get("loggedIn") is True
        # The probe runs in a seat holding the login's access token alone, whose status never
        # carries a subscription type (agent-harness#1444). The preflight holds the seat
        # gate's rule on the probe already collected: the seat report, the caller guard on
        # this process's env, and the subscription read from the login itself, only once the
        # probe reports a logged-in session.
        subscription_present = (
            logged_in
            and status.get("authMethod") == "oauth_token"
            and status.get("apiProvider") == "firstParty"
            and "apiKeySource" not in status
            and not panel_invoker._claude_caller_supplied_credential(os.environ)
            and seat_credentials.login_subscription_proven(os.environ)
        )
        metadata["auth_status"] = {
            "logged_in": logged_in,
            "subscription_present": subscription_present,
            "quota_signal_present": _claude_status_has_quota_signal(status_payload),
            "source": "claude auth status",
        }
        if _claude_status_has_quota_signal(status_payload) or _looks_like_capacity_exhaustion(probe_outputs.get("claude auth status", "")):
            return AuthPreflightResult(
                ok=False,
                blocker_class="unretryable_external_outage",
                blocker_summary="Claude CLI auth metadata reported temporary provider capacity or quota exhaustion.",
                metadata=metadata,
                suggested_ttl_seconds=1800,
                demoted_to="manual_only",
            )
        if not logged_in:
            return AuthPreflightResult(
                ok=False,
                blocker_class="account_or_billing_setup",
                blocker_summary="Claude CLI is installed but not logged in to an authenticated local subscription session.",
                metadata=metadata,
                suggested_ttl_seconds=300,
                demoted_to="proof_gated",
            )
        if not subscription_present:
            return AuthPreflightResult(
                ok=False,
                blocker_class="account_or_billing_setup",
                blocker_summary="Claude CLI is logged in, but the Claude subscription is not proven.",
                metadata=metadata,
                suggested_ttl_seconds=300,
                demoted_to="proof_gated",
            )
        return AuthPreflightResult(ok=True, metadata=metadata)

    if spec.executor == "opencode":
        metadata["selected_agent"] = spec.selected_agent
        metadata["selected_model"] = spec.selected_model
        metadata["selected_variant"] = spec.selected_variant
        metadata["permission_posture"] = spec.permission_posture
        if not spec.selected_agent:
            return AuthPreflightResult(
                ok=False,
                blocker_class="repeated_verification_failure",
                blocker_summary="OpenCode live launch requires an explicit agent selection, but none was recorded in launch metadata.",
                metadata=metadata,
            )
        if not spec.permission_posture or spec.permission_posture == "permissive":
            return AuthPreflightResult(
                ok=False,
                blocker_class="product_decision_missing",
                blocker_summary="OpenCode live launch detected a permissive agent posture without an explicit runner opt-in.",
                metadata=metadata,
            )
        return AuthPreflightResult(ok=True, metadata=metadata)

    return AuthPreflightResult(ok=True, metadata=metadata)


def _looks_like_capacity_exhaustion(text: str) -> bool:
    normalized = re.sub(r"[\s_-]+", ".", text.lower())
    return bool(re.search(r"capacity|exhausted|rate\.?limit|503|temporarily\.?unavailable", normalized))


def _claude_status_has_quota_signal(payload: dict[str, Any]) -> bool:
    if not payload:
        return False
    return _looks_like_capacity_exhaustion(json.dumps(payload, sort_keys=True, allow_nan=False))


def _codex_executor_input_manifest(spec: LaunchSpec, command: list[str], stdin_text: str | None) -> dict[str, Any] | None:
    """Describe resolved submission bytes, never provider receipt or full context."""
    if (not sys.platform.startswith("linux") or spec.executor != "codex"
            or len(command) < 3 or command[1] != "exec"
            or {"resume", "fork"}.intersection(command[2:-1])
            or spec.delivery_mode not in {"prompt_only", "inline", "stdin"}):
        return None
    payload = spec.delivery_payload()
    if payload is None or stdin_text != payload or command[-1] != "-":
        return None

    def component(data: bytes) -> dict[str, Any]:
        return {"byte_count": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    schema = None
    schema_status = "not_supplied"
    if "--output-schema" in command:
        schema_status = "unknown"
        # Only inspect a file materialized by this launch, never a caller's path.
        if (command.count("--output-schema") == 1 and spec.codex_output_schema is not None
                and CODEX_OUTPUT_SCHEMA_PLACEHOLDER in spec.command):
            index = command.index("--output-schema")
            if index + 1 < len(command):
                try:
                    schema = component(Path(command[index + 1]).read_bytes())
                    schema_status = "observed"
                except OSError:
                    pass
    return {"method": "codex_executor_input_v1", "scope": "prepared_submission",
            "encoding": "utf-8", "prompt": component(payload.encode("utf-8")),
            "output_schema": schema, "output_schema_status": schema_status,
            "provider_context": "unknown", "provider_receipt": "unknown"}


def launch_with_spec(
    spec: LaunchSpec,
    *,
    dry_run: bool = False,
    log_path: Path | None = None,
    stream_output: bool = False,
    heartbeat_path: Path | None = None,
    heartbeat_interval_seconds: int = 30,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    caller_run_id: str | None = None,
    lease_authority: object | None = None,
    codex_usage_capture: bool = False,
    codex_input_capture: bool = False,
    cancel_event: threading.Event | None = None,
    run_tmp_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> LaunchResult:
    from .governed_review import require_executor_allowed
    from .run_scratch import active_run_tmp_dir, apply_run_tmp_env, run_tmp_context, run_tmp_dir_str

    # agent-harness#2051: a governed run never launches a routed executor.
    require_executor_allowed(getattr(spec, "executor", None), boundary="launcher")
    effective_run_tmp = run_tmp_dir if run_tmp_dir is not None else active_run_tmp_dir()
    with run_tmp_context(effective_run_tmp):
        try:
            return _launch_with_spec_impl(
                spec,
                dry_run=dry_run,
                log_path=log_path,
                stream_output=stream_output,
                heartbeat_path=heartbeat_path,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
                caller_run_id=caller_run_id,
                lease_authority=lease_authority,
                codex_usage_capture=codex_usage_capture,
                codex_input_capture=codex_input_capture,
                cancel_event=cancel_event,
                run_tmp_dir=effective_run_tmp,
                extra_env=extra_env,
                _apply_run_tmp_env=apply_run_tmp_env,
                _run_tmp_dir_str=run_tmp_dir_str,
            )
        except Exception as exc:
            # agent-harness#2811: the preflight found the program, or did not look for it (a
            # command adapter), and now it is not there. The caller records a failed launch.
            missing_cli = None if dry_run or not spec.command else missing_cli_summary(
                spec.executor, spec.command[0], exc, cwd=getattr(spec, "wrapped_cwd", None),
            )
            if missing_cli is None:
                raise
            return _result_with_spec(
                LaunchResult(
                    command=list(spec.command), returncode=127, output=missing_cli, available=False,
                    unavailable_reason=EXECUTOR_CLI_MISSING,
                ),
                spec,
            )


def _launch_with_spec_impl(
    spec: LaunchSpec,
    *,
    dry_run: bool = False,
    log_path: Path | None = None,
    stream_output: bool = False,
    heartbeat_path: Path | None = None,
    heartbeat_interval_seconds: int = 30,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    caller_run_id: str | None = None,
    lease_authority: object | None = None,
    codex_usage_capture: bool = False,
    codex_input_capture: bool = False,
    cancel_event: threading.Event | None = None,
    run_tmp_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    _apply_run_tmp_env=None,
    _run_tmp_dir_str=None,
) -> LaunchResult:
    launch_started = time.monotonic()
    dependency = None
    if not dry_run:
        # Dependency admission is deliberately before availability checks and the
        # Channel/AgentView early returns: every managed provider-capable route must
        # hold an explicit startup task before it can resolve or launch a provider.
        from .executable_dependency_startup import current_dependency_for_provider

        dependency = current_dependency_for_provider(spec.executor, spec.command)
    _refuse_unwired_executor_spec(spec, dependency)
    from . import t3_thread_runner

    if t3_thread_runner.enabled_for(spec, dry_run=dry_run):
        result = t3_thread_runner.run_lane(spec, cancel_event=cancel_event, run_tmp_dir=run_tmp_dir)
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(result.output, encoding="utf-8")
            result = replace(result, log_path=str(log_path))
        if stream_output and result.output:
            print(result.output, flush=True)
        cleanup_evidence = _cleanup_paths(spec.cleanup_paths)
        if cleanup_evidence:
            result = replace(result, cleanup_evidence={"schema_cleanup": cleanup_evidence})
        return _result_with_spec(result, replace(spec, available=True, reason=None))
    if not spec.available and not dry_run:
        raise ValueError("live launch requested for unavailable executor")
    action = spec.prompt_bundle.product_action or "execute"
    if action == "review" and not dry_run and spec.claude_route in {"claude_channel", "claude_agent_view"}:
        from .sandbox_egress import SeatIdentityUnverified
        raise SeatIdentityUnverified("executor_review_route_unsupported")
    if (
        sys.platform == "darwin"
        and lease_authority is not None
        and not dry_run
        and spec.executor == "claude"
        and spec.claude_route in {"claude_channel", "claude_agent_view"}
    ):
        return _result_with_spec(
            LaunchResult(
                command=list(spec.command),
                returncode=1,
                available=False,
                unavailable_reason="native_macos_leased_execution_requires_linux_worker",
                output="Run leased worktree execution on a Linux worker. Ordinary local macOS routing remains available.",
            ),
            spec,
        )
    if spec.executor == "claude" and spec.claude_route == "claude_channel" and not dry_run:
        if dependency is not None:
            dependency.validate_command(spec.command, provider=spec.executor)
        return _result_with_spec(_launch_claude_channel(spec, log_path=log_path), spec)
    if spec.executor == "claude" and spec.claude_route == "claude_agent_view" and not dry_run:
        if dependency is not None:
            dependency.validate_command(spec.command, provider=spec.executor)
        return _result_with_spec(
            _launch_claude_agent_view(
                spec,
                log_path=log_path,
                heartbeat_path=heartbeat_path,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
            ),
            spec,
        )
    command, staged_review_paths = _resolve_command_context(spec, log_path, dry_run=dry_run)
    if dependency is not None:
        dependency.validate_command(command, provider=spec.executor)
    # DFCHTELEMETRY (IF-0-DFCHTELEMETRY-1): runtime no-hidden-print guard. A primary
    # Claude route (Channel / Agent View) must never resolve to a real `claude -p`
    # invocation; the build path guarantees this structurally, so a violation is a
    # contract bug, not an operator error — fail loudly rather than silently spend
    # API/usage credit under a primary route.
    if spec.executor == "claude" and spec.claude_route in {"claude_channel", "claude_agent_view"} and command_runs_claude_print(command):
        raise RuntimeError(
            f"no-hidden-print violation: {spec.claude_route} resolved to a real claude print command"
        )
    final_dir = None
    final_path = None
    stdin_text = spec.delivery_payload() if spec.delivery_mode == "stdin" else None
    try:
        if spec.executor == "codex" and not dry_run:
            # A unique, initially absent file witnesses the CLI's completed turn.
            # Never infer completion from progress text or a zero exit status.
            if log_path is not None:
                log_path.parent.mkdir(parents=True, exist_ok=True)
            turn_parent = log_path.parent if log_path else (
                _run_tmp_dir_str(run_tmp_dir) if _run_tmp_dir_str is not None else None
            )
            final_dir = tempfile.mkdtemp(prefix="codex-turn-", dir=turn_parent)
            final_path = Path(final_dir) / "last-message.txt"
            if command[-1] == spec.delivery_payload():
                stdin_text = command[-1]
                command = [*command[:-1], "-"]
            command = [*command[:2], "--output-last-message", str(final_path), *command[2:]]
        if dependency is not None:
            # JEVHOST S2: the usage probe below runs ``command[0]``, so the admitted
            # subject inode is bound before it as well as before the process boundary.
            dependency.validate_command(command, provider=spec.executor)
        timeout = spec.launch_timeout_seconds
        input_manifest = _codex_executor_input_manifest(spec, command, stdin_text) if codex_input_capture and not dry_run else None
        observer = None
        usage_deadline = None
        child_env = {**os.environ, "AGENT_DETACHED_WORK": "1"}
        if run_tmp_dir is not None and _apply_run_tmp_env is not None:
            _apply_run_tmp_env(child_env, run_tmp_dir, include_claude=True)
        if caller_run_id:
            child_env["PHASE_LOOP_CALLER_RUN_ID"] = caller_run_id
        if extra_env:
            child_env.update(extra_env)
        # JEVHOST S2 [P2]: the usage probe never runs on a review launch; a review
        # provider start is never made under EXECUTOR_TRUSTED.
        if (codex_usage_capture and action != "review" and spec.executor == "codex"
                and sys.platform.startswith("linux")
                and not dry_run and len(command) > 1 and command[1] == "exec"
                and "--json" in command and not {"resume", "fork"}.intersection(command[2:-1])):
            usage_deadline = None if timeout is None else launch_started + timeout
            remaining = None if timeout is None else timeout - (time.monotonic() - launch_started)
            if remaining is None or remaining > 0:
                try:
                    supported = _codex_usage_version(command[0], child_executor_env(child_env), spec.wrapped_cwd,
                                                    min(1.0, remaining) if remaining is not None else 1.0)
                except KeyboardInterrupt:
                    return _result_with_spec(LaunchResult(command=command, returncode=130, interrupted=True,
                                                         executor_input_manifest=input_manifest), spec)
                if supported:
                    observer = _CodexUsageCollector()
            if timeout is not None:
                timeout -= time.monotonic() - launch_started
        if timeout is not None and timeout <= 0:
            return _result_with_spec(LaunchResult(command=command, returncode=124, timed_out=True,
                                                 executor_input_manifest=input_manifest), spec)
        if dependency is not None:
            # Bind the final path lookup to the admitted subject inode as late as
            # this path-based launcher permits, after every command rewrite and
            # immediately before the process boundary.
            dependency.validate_command(command, provider=spec.executor)
        result = None
        assignment = spec.harness_lane_assignment
        if (spec.executor == "pi" and action == "execute" and assignment is not None
                # A caller that places the lane itself skips this route. A variable of the runner's
                # own environment does not: run_lane answers that one.
                and "PI_SANDBOX_PLACEMENT" not in (extra_env or {})):
            from . import thin_openshell_runner

            if thin_openshell_runner.enabled_for(spec.executor, dry_run=dry_run):
                result = thin_openshell_runner.run_lane(
                    spec, cancel_event=cancel_event, run_tmp_dir=run_tmp_dir,
                )
                if result is None:
                    result = LaunchResult(command, 1, "OpenShell OAuth route unavailable")
                if log_path is not None:
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    log_path.write_text(result.output, encoding="utf-8")
                    result = replace(result, log_path=str(log_path))
                if stream_output and result.output:
                    print(result.output, flush=True)
        if result is None:
            result = launch(
                command,
                action=action,
                dry_run=dry_run,
                log_path=log_path,
                stdin_text=stdin_text,
                env=child_env,
                stream_output=stream_output,
                heartbeat_path=heartbeat_path,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
                timeout_seconds=timeout,
                cwd=spec.wrapped_cwd,
                caller_run_id=caller_run_id,
                lease_authority=lease_authority,
                # #61/#86: even an unobserved (--no-observe) executor child must get
                # quiet-child / stall detection so it can't hang the parent silently.
                ephemeral_monitor=log_path is None,
                _codex_usage_observer=observer,
                _launch_deadline=usage_deadline,
                run_tmp_dir=run_tmp_dir,
                **({"cancel_event": cancel_event} if cancel_event is not None else {}),
            )
        if observer is not None:
            result = replace(result, jevdrill_usage=observer.receipt(),
                             jevdrill_protocol_diagnostics=observer.diagnostics())
        elif codex_usage_capture and not dry_run:
            result = replace(result, jevdrill_protocol_diagnostics={
                "capture": "disabled", "reason": "unsupported_path_or_probe"})
        if input_manifest is not None:
            result = replace(result, executor_input_manifest=input_manifest)
        if final_path is not None:
            final_message = ""
            if action == "review":
                from .panel_invoker import _read_seat_text
                final_message = _read_seat_text(final_path)
            else:
                try:
                    if not final_path.is_symlink():
                        final_message = final_path.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    pass
            result = replace(result, codex_final_message=final_message, codex_turn_completion={
                "source": "codex_output_last_message",
                "completed": bool(final_message.strip()),
                "path": str(final_path) if log_path else None,
                "sha256": hashlib.sha256(final_message.encode()).hexdigest() if final_message else None,
            })
    finally:
        # Clean from the RESOLVED command so the launch-time materialized codex
        # schema path (run-scoped or fallback) is removed here (#63), alongside any
        # build-time cleanup paths. Review-stage copies are cleaned by their EXACT
        # materialized paths (not inferred from an argv basename, which could match a
        # live `--cd`/`--add-dir` path — #177 CR-F2). Build-without-launch never reaches this.
        cleanup_evidence = _cleanup_paths(
            tuple(dict.fromkeys((
                *spec.cleanup_paths,
                *_schema_cleanup_paths(command),
                *staged_review_paths,
                *((final_dir,) if final_dir and log_path is None else ()),
            )))
        )
    if cleanup_evidence:
        result = replace(
            result,
            cleanup_evidence={
                **(result.cleanup_evidence or {}),
                "schema_cleanup": cleanup_evidence,
            },
        )
    return _result_with_spec(result, spec)


def _launch_claude_channel(spec: LaunchSpec, *, log_path: Path | None) -> LaunchResult:
    started_at = _utc_now()
    session_id = spec.claude_channel_session_id or "unknown"
    try:
        route_result = ChannelSidecarClient(
            base_url=spec.claude_sidecar_url or DEFAULT_CLAUDE_CHANNEL_SIDECAR_URL,
            session_id=session_id,
            bearer_token=os.environ.get(CLAUDE_CHANNEL_BEARER_TOKEN_ENV),
            timeout_seconds=float(spec.launch_timeout_seconds or 1800),
        ).send_and_wait(spec.prompt_bundle.render_context())
    except (ChannelSidecarClientError, ValueError) as exc:
        reason = exc.reason if isinstance(exc, ChannelSidecarClientError) else str(exc)
        route_result = ClaudeRouteResult(
            route="claude_channel",
            session_id=session_id,
            event_id="preflight",
            status="blocked",
            text=reason,
            warnings=(reason,),
            evidence_refs=({"kind": "claude_channel_preflight", "status": "blocked"},),
        )
    payload = route_result.to_json()
    output = route_result.text
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(output + ("\n" if output else ""), encoding="utf-8")
    return LaunchResult(
        command=spec.command,
        returncode=0 if route_result.status == "done" else 1,
        output=output,
        log_path=str(log_path) if log_path else None,
        terminal_path=str(log_path.parent / "terminal-summary.json") if log_path else None,
        started_at=started_at,
        finished_at=_utc_now(),
        selected_model=spec.selected_model,
        requested_effort=spec.requested_effort or spec.selected_effort,
        policy_effort=spec.policy_effort or spec.selected_effort,
        effective_effort=spec.effective_effort or _adapter_effective_effort(
            spec.executor, spec.selected_model, spec.selected_effort
        ),
        claude_route="claude_channel",
        claude_route_warnings=spec.claude_route_warnings,
        claude_route_result=payload,
    )


def _launch_claude_agent_view(
    spec: LaunchSpec,
    *,
    log_path: Path | None,
    heartbeat_path: Path | None = None,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    adapter: ClaudeAgentViewAdapter | None = None,
) -> LaunchResult:
    """Run one phase-loop action as a Claude Agent View background session.

    agent-harness#409: `claude --bg` returns as soon as the session starts, so the
    launch binds the session whose id `claude --bg` prints, waits for that exact
    session to reach a terminal state, and returns its final assistant message as the output the runner
    reduces. Only a `done` session with a readable final message is a successful
    launch; a running, blocked (needs input), failed or unbound session is not.
    There is no default deadline and no silence-based termination: the wait ends
    when the session does, or at `spec.launch_timeout_seconds` when an operator set
    one.
    """
    started_at = _utc_now()
    cwd = Path(spec.wrapped_cwd or os.getcwd())
    adapter = adapter if adapter is not None else ClaudeAgentViewAdapter()
    context_text = spec.prompt_bundle.render_context()
    # The rendered context can exceed the per-argument ARG_MAX, so, like the print
    # route's context-file delivery, the session is pointed at a file instead.
    context_path = _phase_loop_context_path(log_path, context_text)
    prompt = (
        _claude_context_prompt(context_path, spec.claude_execution_mode or "solo")
        if context_path is not None
        else context_text
    )
    # Launch-specific identity (agent-harness#1101 round 4): `claude --bg` prints only a
    # short id, so the session is proven ours by this per-launch nonce in its own first
    # user turn. Nothing without it is ever reduced.
    launch_nonce = str(uuid.uuid4())
    prompt = f"{prompt}\n\n{AGENT_VIEW_NONCE_PREFIX}{launch_nonce}"
    launch_options: dict[str, Any] = {
        "model": spec.selected_model,
        "effort": spec.selected_effort,
        "permission": _command_option(spec.command, "--permission-mode"),
        "disallowed_tools": _command_option(spec.command, "--disallowedTools"),
    }
    command = adapter.launch_command(prompt, cwd=cwd, **launch_options)
    if context_path is not None and not _path_within(Path(context_path).parent, cwd):
        # The route adds no permission grants (no --add-dir), so a context file the
        # session could only read through one is refused, not granted.
        lifecycle = AgentViewLifecycleResult(
            session_id="preflight",
            state="blocked",
            cwd=str(cwd),
            logs_ref=None,
            started_at=None,
            completed_at=_utc_now(),
            stop_result=None,
            blocker=BlockerSummary(
                "agent_view_context_outside_workspace",
                f"The run's context file {context_path} is outside the launch workspace {cwd}; the Agent View "
                "route adds no directory grants, so run with the phase-loop run directory inside the workspace.",
            ),
        )
    else:
        # `claude --bg` ignores --session-id (it manages the id itself), so the session is
        # bound by the id the launch prints plus the nonce, never by cwd.
        lifecycle = adapter.launch_background(
            prompt, cwd=cwd, bind_printed_id=True, launch_nonce=launch_nonce, **launch_options
        )
    timed_out = False
    if lifecycle.state in {"running", "unknown"} and lifecycle.blocker is None:
        started_monotonic = time.monotonic()

        def _heartbeat(session) -> None:
            if heartbeat_path is None:
                return
            write_run_heartbeat(
                heartbeat_path,
                run_heartbeat_summary(
                    log_path=log_path,
                    heartbeat_path=heartbeat_path,
                    pid=session.pid if session is not None else None,
                    started_monotonic=started_monotonic,
                    started_at=started_at,
                    quiet_warning_seconds=quiet_warning_seconds,
                    quiet_blocker_seconds=quiet_blocker_seconds,
                    command=command,
                    returncode=None,
                ),
            )

        lifecycle = adapter.wait_for_terminal(
            lifecycle.session_id,
            cwd=cwd,
            exclude=lifecycle.preexisting_session_ids,
            verified=lifecycle.binding_verified,
            nonce=launch_nonce,
            timeout_s=float(spec.launch_timeout_seconds) if spec.launch_timeout_seconds else None,
            on_poll=_heartbeat,
        )
        timed_out = lifecycle.blocker is not None and lifecycle.blocker.reason == "agent_view_launch_timeout"
        if timed_out and lifecycle.binding_verified:
            # Only a pinned, nonce-proven full id is ever stopped; an unproven candidate
            # is left running like the other early exits (its blocker says how to act).
            adapter.stop(lifecycle.session_id, cwd=cwd)
    final_text = ""
    blocker = lifecycle.blocker
    if lifecycle.state == "done" and blocker is None:
        proof = adapter.launch_proof(lifecycle.session_id, cwd=cwd, nonce=launch_nonce)
        # Belt and braces: never reduce a transcript that does not carry this nonce.
        if proof is None:
            blocker = BlockerSummary(
                "agent_view_transcript_missing",
                "Agent View session finished but its transcript could not be read to confirm this launch's nonce.",
            )
        elif proof is False:
            blocker = BlockerSummary(
                "agent_view_binding_unverifiable",
                "The finished session's transcript does not carry this launch's nonce, so it is not reported.",
            )
        else:
            final_text = adapter.final_text(lifecycle.session_id, cwd=cwd)
        if blocker is None and not final_text:
            blocker = BlockerSummary(
                "agent_view_transcript_missing",
                "Agent View session finished but its final assistant message could not be read from the session transcript.",
            )
    elif lifecycle.state == "blocked" and blocker is None:
        blocker = BlockerSummary(
            "agent_view_needs_input",
            f"Agent View session {lifecycle.session_id} is waiting for input; attach with `claude attach {lifecycle.session_id}`.",
        )
    # Success is exactly: the bound session is `done` and its final message was read.
    succeeded = lifecycle.state == "done" and blocker is None and bool(final_text)
    route_status = "done" if succeeded else (
        "blocked" if blocker is not None else _agent_view_route_status(lifecycle.state)
    )
    if route_status == "done" and not succeeded:
        route_status = "blocked"
    route_text = final_text if route_status == "done" else (
        blocker.summary if blocker is not None else _agent_view_route_text(lifecycle)
    )
    route_result = ClaudeRouteResult(
        route="claude_agent_view",
        session_id=lifecycle.session_id,
        event_id=f"agent-view:{lifecycle.session_id}",
        status=route_status,
        text=route_text,
        artifacts=({
            "kind": "claude_agent_view_lifecycle",
            **lifecycle.to_json(),
            **({"blocker_reason": blocker.reason} if blocker else {}),
        },),
        auth_posture=lifecycle.auth_posture,
        billing_posture=lifecycle.billing_posture,
        trust_state=workspace_trust_state(cwd),
        permission_state={"pending": 0},
        warnings=tuple([blocker.summary] if blocker else []),
        evidence_refs=tuple(_agent_view_evidence_refs(lifecycle)),
    )
    output = route_result.text
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(output + ("\n" if output else ""), encoding="utf-8")
    return LaunchResult(
        command=command,
        returncode=0 if route_status == "done" else 1,
        output=output,
        log_path=str(log_path) if log_path else None,
        heartbeat_path=str(heartbeat_path) if heartbeat_path else None,
        terminal_path=str(log_path.parent / "terminal-summary.json") if log_path else None,
        started_at=started_at,
        finished_at=_utc_now(),
        claude_route="claude_agent_view",
        claude_route_result=route_result.to_json(),
        timed_out=timed_out,
    )


def _path_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _agent_view_route_status(lifecycle_state: str) -> str:
    if lifecycle_state == "done":
        return "done"
    if lifecycle_state == "running":
        return "working"
    if lifecycle_state in {"blocked", "stopped", "failed"}:
        return "blocked"
    return "stale"


def _agent_view_route_text(lifecycle: AgentViewLifecycleResult) -> str:
    if lifecycle.blocker:
        return lifecycle.blocker.summary
    return f"agent view session {lifecycle.session_id} is {lifecycle.state}"


def _agent_view_evidence_refs(lifecycle: AgentViewLifecycleResult) -> list[dict[str, Any]]:
    refs = [{"kind": "claude_agent_view_lifecycle", "session_id": lifecycle.session_id}]
    if lifecycle.logs_ref:
        refs.append({"kind": "claude_agent_view_logs", "ref": lifecycle.logs_ref})
        refs.append({"kind": "claude_agent_view_attach", "ref": f"claude attach {lifecycle.session_id}"})
        refs.append({"kind": "claude_agent_view_stop", "ref": f"claude stop {lifecycle.session_id}"})
    return refs


def _command_option(command: list[str], option: str) -> str | None:
    try:
        index = command.index(option)
    except ValueError:
        return None
    if index + 1 >= len(command):
        return None
    return command[index + 1]


def _cleanup_paths(paths: tuple[str, ...]) -> dict[str, Any] | None:
    if not paths:
        return None
    removed: list[str] = []
    missing: list[str] = []
    errors: list[dict[str, str]] = []
    for raw_path in paths:
        path = Path(raw_path)
        try:
            if path.is_dir() and not path.is_symlink():
                # A materialized review-stage COPY (IF-0-SANDBOX-1) is a directory;
                # the codex schema / context temps are files. Handle both.
                shutil.rmtree(path)
                removed.append(str(path))
                if path.name.startswith(_REVIEW_STAGE_DIR_PREFIX):
                    from .sandbox_retention import release_scratch_dir

                    release_scratch_dir(path)
            elif path.exists() or path.is_symlink():
                path.unlink()
                removed.append(str(path))
            else:
                missing.append(str(path))
        except OSError as exc:
            errors.append({"path": str(path), "error": exc.__class__.__name__})
    return {"removed": removed, "missing": missing, "errors": errors}


def extract_executor_output_text(result: LaunchResult, spec: LaunchSpec) -> str:
    if spec.executor == "codex":
        if result.codex_turn_completion is not None:
            return result.codex_final_message or ""
        text = _extract_codex_stream_json_text(result.output)
        return text if text else result.output
    if spec.executor == "claude":
        stream_text = _extract_claude_stream_json_text(result.output)
        if stream_text:
            return _normalize_claude_output_text(stream_text)
        payload = _find_json_object(result.output)
        if not payload:
            return result.output
        text = payload.get("result")
        return _normalize_claude_output_text(text) if isinstance(text, str) else result.output
    if spec.executor == "gemini":
        text = _extract_gemini_output_text(result.output)
        return text if text else result.output
    if spec.executor == "opencode":
        text = _extract_opencode_output_text(result.output)
        return text if text else result.output
    if spec.executor == "pi":
        text = _extract_pi_output_text(result.output)
        return text if text else result.output
    return result.output


def _extract_gemini_output_text(raw: str) -> str:
    stream_text = _extract_gemini_stream_json_text(raw)
    if stream_text:
        return stream_text
    payload = _find_json_object_with_any_key(raw, ("response", "result"))
    if not payload:
        payload = _find_json_object(raw)
    if not payload:
        return raw
    text = payload.get("response")
    if isinstance(text, str):
        return text
    text = payload.get("result")
    return text if isinstance(text, str) else raw


def _extract_opencode_output_text(raw: str) -> str:
    stream_text = _extract_opencode_json_lines(raw)
    if stream_text:
        return stream_text
    payload = _find_json_object(raw)
    if not payload:
        return raw
    for key in ("response", "result", "content", "message"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            content = value.get("content")
            if isinstance(content, str):
                return content
    return raw


def _extract_pi_output_text(raw: str) -> str:
    payload = _find_json_object(raw)
    if not payload:
        return raw
    for key in ("automation", "response", "result", "content", "message"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            text = value.get("text") or value.get("content")
            if isinstance(text, str):
                return text
    return raw


def _launch_with_lease_supervisor(
    command: list[str],
    *,
    lease_authority: object,
    log_path: Path | None,
    stdin_text: str | None,
    cwd: str | Path | None,
    env: dict[str, str],
    stream_output: bool,
    heartbeat_path: Path | None,
    heartbeat_interval_seconds: int,
    quiet_warning_seconds: int,
    quiet_blocker_seconds: int,
    timeout_seconds: int | None,
    action: str,
    review_profile: object | None,
    _codex_usage_observer=None,
    _launch_deadline=None,
    cancel_event=None,
    run_tmp_dir: Path | None = None,
) -> LaunchResult:
    """Run an executor under a subreaping supervisor that retains a live lease."""
    lease_fd = int(getattr(lease_authority, "fileno")())
    generation = str(getattr(lease_authority, "generation", "unknown"))
    result = launch(
        command,
        action=action,
        _review_profile=review_profile,
        log_path=log_path,
        stdin_text=stdin_text,
        stream_output=stream_output,
        heartbeat_path=heartbeat_path,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        quiet_warning_seconds=quiet_warning_seconds,
        quiet_blocker_seconds=quiet_blocker_seconds,
        timeout_seconds=timeout_seconds,
        cwd=cwd,
        env=env,
        ephemeral_monitor=True,
        _supervisor_lease_fd=lease_fd,
        _codex_usage_observer=_codex_usage_observer,
        _launch_deadline=_launch_deadline,
        cancel_event=cancel_event,
        run_tmp_dir=run_tmp_dir,
    )
    return replace(
        result,
        supervisor_receipt={
            "generation": generation,
            "pass_fds": [lease_fd],
            "process_tree_empty": not (result.timed_out or result.interrupted or result.stalled),
            "receipt_binding": getattr(lease_authority, "identity", None),
            "terminal_status": "complete" if not result.failed else "blocked",
        },
    )


def _native_windows() -> bool:
    return os.name == "nt"


def _launch_windows_owned(command, *, log_path, stdin_text, stream_output,
                          heartbeat_path, heartbeat_interval_seconds,
                          quiet_warning_seconds, quiet_blocker_seconds,
                          timeout_seconds, cwd, env, lease_authority=None):
    import codecs
    from types import SimpleNamespace
    from .windows_process import run_leased, run_owned

    started_at = _utc_now()
    started = time.monotonic()
    last_heartbeat = 0.0
    process_pid = None
    heartbeat_summary = None
    cancel = threading.Event()
    salvage = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        heartbeat_path = heartbeat_path or heartbeat_path_for_log(log_path)
    log = log_path.open("w", encoding="utf-8") if log_path is not None else None
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    def output(chunk, final=False):
        rendered = decoder.decode(chunk, final=final)
        if log is not None:
            log.write(rendered)
            log.flush()
        if stream_output:
            print(rendered, end="", flush=True)
    def started_process(pid):
        nonlocal process_pid
        process_pid = pid
    def heartbeat(returncode=None):
        nonlocal last_heartbeat, heartbeat_summary, salvage
        if heartbeat_path is None or (returncode is None and time.monotonic() - last_heartbeat < heartbeat_interval_seconds):
            return
        heartbeat_summary = run_heartbeat_summary(
            log_path=log_path, heartbeat_path=heartbeat_path, pid=process_pid,
            started_monotonic=started, started_at=started_at,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            quiet_warning_seconds=quiet_warning_seconds,
            quiet_blocker_seconds=quiet_blocker_seconds,
            command=command, returncode=returncode,
        )
        write_run_heartbeat(heartbeat_path, heartbeat_summary)
        last_heartbeat = time.monotonic()
        if returncode is None and heartbeat_summary.get("stalled_suspect") and not cancel.is_set():
            salvage = _salvage_snapshot(command=command, cwd=cwd, log_path=log_path,
                heartbeat=heartbeat_summary, process=SimpleNamespace(pid=process_pid),
                process_group_id=None, reason="stalled")
            cancel.set()
    try:
        backend = run_leased if lease_authority is not None else run_owned
        custody = {"lease_authority": lease_authority} if lease_authority is not None else {}
        result = backend(command, **custody, stdin_text=stdin_text, cwd=cwd, env=env,
                           timeout_seconds=timeout_seconds, on_started=started_process,
                           on_output=output, on_tick=heartbeat, cancel=cancel)
        output(b"", final=True)
        if result.timed_out:
            salvage = _salvage_snapshot(command=command, cwd=cwd, log_path=log_path,
                heartbeat=heartbeat_summary, process=SimpleNamespace(pid=process_pid),
                process_group_id=None, reason="timeout")
        returncode = 124 if result.timed_out else (1 if result.output_limited or not result.quiescent else result.returncode)
        heartbeat(returncode)
        return LaunchResult(
            command=command, returncode=returncode, output=result.output,
            log_path=str(log_path) if log_path else None,
            heartbeat_path=str(heartbeat_path) if heartbeat_path else None,
            terminal_path=str(log_path.parent / "terminal-summary.json") if log_path else None,
            heartbeat_summary=heartbeat_summary, started_at=started_at, finished_at=_utc_now(),
            process_pid=process_pid, timed_out=result.timed_out, stalled=cancel.is_set(),
            supervisor_receipt={"receipt_binding": lease_authority.identity,
                                "generation": lease_authority.generation,
                                "quiescent": result.quiescent} if lease_authority is not None else None,
            cleanup_evidence={"reason": "timeout" if result.timed_out else "stalled" if cancel.is_set() else "complete",
                              **({"salvage_snapshot": salvage} if salvage is not None else {}),
                              "process_alive_after_cleanup": not result.quiescent,
                              "job_active_processes": 0 if result.quiescent else None},
        )
    except KeyboardInterrupt:
        return LaunchResult(command=command, returncode=130, interrupted=True,
                            cleanup_evidence={"reason": "interrupted", "process_alive_after_cleanup": None})
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return LaunchResult(command=command, returncode=1, available=False,
                            unavailable_reason="native_windows_supervision_unavailable",
                            output=f"Native Windows supervision failed: {type(error).__name__}.")
    finally:
        if log is not None:
            log.close()


class _CombinedCancelEvent:
    """Event-compatible wrapper waking when either an outer or caller cancel event fires."""

    def __init__(self, first: threading.Event, second: threading.Event) -> None:
        self._first = first
        self._second = second

    def is_set(self) -> bool:
        return self._first.is_set() or self._second.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        if self.is_set():
            return True
        if timeout is not None and timeout <= 0:
            return False
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.is_set():
                return True
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.is_set()
                slice_s = min(remaining, 0.05)
            else:
                slice_s = 0.05
            if self._first.wait(slice_s):
                return True
            if self._second.is_set():
                return True


def _review_login_wait_deadline_s(
    timeout_seconds: int | float | None,
    launch_deadline: float | None,
) -> float | None:
    """Resolve the effective remaining budget for ``panel_invoker._await_gemini_login``."""
    budget: float | None = None
    if timeout_seconds is not None and not isinstance(timeout_seconds, bool):
        value = float(timeout_seconds)
        if math.isfinite(value):
            budget = max(0.0, value)
    if launch_deadline is not None and not isinstance(launch_deadline, bool):
        deadline_val = float(launch_deadline)
        if math.isfinite(deadline_val):
            remaining = max(0.0, deadline_val - time.monotonic())
            budget = remaining if budget is None else min(budget, remaining)
    return budget


def launch(
    command: list[str],
    dry_run: bool = False,
    log_path: Path | None = None,
    stdin_text: str | None = None,
    stream_output: bool = False,
    heartbeat_path: Path | None = None,
    heartbeat_interval_seconds: int = 30,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    timeout_seconds: int | None = None,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    ephemeral_monitor: bool = False,
    caller_run_id: str | None = None,
    lease_authority: object | None = None,
    _supervisor_lease_fd: int | None = None,
    action: str = "execute",
    _review_profile: object | None = None,
    _codex_usage_observer=None,
    _launch_deadline=None,
    cancel_event: threading.Event | None = None,
    run_tmp_dir: Path | None = None,
) -> LaunchResult:
    if _native_windows() and action == "review" and not dry_run:
        # JEVHOST S3: review cannot qualify on native Windows (the isolated egress
        # network is Linux-only, and the Windows owned path cannot redact a seat).
        # Refused before any spawn, any usage logic and the ephemeral-monitor recursion.
        raise ValueError("live launch requested for unavailable executor: review_unsupported_on_windows")
    if not dry_run and action != "review":
        from .executable_dependency_startup import refuse_unwired_dependency_route
        refuse_unwired_dependency_route("direct executor")
    if action == "review" and _review_profile is None and not dry_run:
        from . import panel_invoker, sandbox_egress
        # agent-harness#1407 / agent-harness#1497: a Gemini review whose agy login is short
        # but not yet expired sleeps until it has expired, before anything is held, bounded
        # by the caller's timeout/deadline and cancellable via ``cancel_event`` or an outer
        # ``_BOARD_CANCEL`` context. When ``cancel_event`` is omitted, defer reading
        # ``_BOARD_CANCEL`` until after ``_await_gemini_login`` so required-dependency
        # short-login refusals raise ``ExecutableDependencyError`` without touching wait
        # state (``test_required_gemini_review_launch_refuses_short_login_without_waiting``).
        if cancel_event is not None and cancel_event.is_set():
            raise panel_invoker._ReviewOperationCancelled("review_operation_cancelled")
        login_deadline_s = _review_login_wait_deadline_s(timeout_seconds, _launch_deadline)
        await_kwargs: dict[str, object] = {}
        if login_deadline_s is not None:
            await_kwargs["deadline_s"] = login_deadline_s
        effective_cancel: threading.Event | _CombinedCancelEvent | None = None
        cancel_token = None
        if cancel_event is not None:
            outer_cancel = panel_invoker._BOARD_CANCEL.get()
            if outer_cancel is None or outer_cancel is cancel_event:
                effective_cancel = cancel_event
            else:
                effective_cancel = _CombinedCancelEvent(outer_cancel, cancel_event)
            if effective_cancel.is_set():
                raise panel_invoker._ReviewOperationCancelled("review_operation_cancelled")
            cancel_token = panel_invoker._BOARD_CANCEL.set(effective_cancel)
        try:
            panel_invoker._await_gemini_login(command, env or os.environ, **await_kwargs)
        finally:
            if cancel_token is not None:
                panel_invoker._BOARD_CANCEL.reset(cancel_token)
        post_cancel = effective_cancel if effective_cancel is not None else panel_invoker._BOARD_CANCEL.get()
        if post_cancel is not None and post_cancel.is_set():
            raise panel_invoker._ReviewOperationCancelled("review_operation_cancelled")
        with panel_invoker.teardown_failure_first(), contextlib.ExitStack() as stack:
            prefix = stack.enter_context(sandbox_egress.isolated_network(required=True, timeout_s=None))
            token = panel_invoker._EGRESS_LAUNCH_PREFIX.set(prefix)
            stack.callback(panel_invoker._EGRESS_LAUNCH_PREFIX.reset, token)
            owned_command, profile = stack.enter_context(panel_invoker._seat_command_profile(
                command, env=env or os.environ, cwd=cwd or os.getcwd(),
                readonly_paths=(cwd or os.getcwd(),),
            ))
            return launch(
                owned_command, action=action, _review_profile=profile, log_path=log_path,
                stdin_text=stdin_text, stream_output=stream_output, heartbeat_path=heartbeat_path,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds, quiet_blocker_seconds=quiet_blocker_seconds,
                timeout_seconds=None, cwd=cwd, env=env, ephemeral_monitor=True,
                caller_run_id=caller_run_id, lease_authority=lease_authority,
                _supervisor_lease_fd=_supervisor_lease_fd,
                # JEVHOST L4 [P2]: the deadline is forwarded; no usage observer runs on review.
                _codex_usage_observer=None, _launch_deadline=_launch_deadline,
                cancel_event=post_cancel,
            )
    # AUTOSEL (change #5): the CLI executor-child spawn path gets a scrubbed +
    # sentinel-stamped env — Claude Code's self-markers removed and PHASE_LOOP_CHILD=1
    # stamped — so a spawned child never mis-reads the host harness as its own run-from
    # context. This covers every ``launch_with_spec`` -> ``launch`` CLI child. The
    # claude channel route (HTTP, no CLI child), the agent-view route (``claude --bg``
    # through ``ClaudeAgentViewAdapter``, whose default runner is the provider launch
    # interface, so its scratch is decided there -- agent-harness#1147) and the
    # advisor-panel legs (their own ``_subscription_env`` surface) are separate spawn
    # surfaces and intentionally not routed through here; AUTOSEL never auto-picks
    # claude, so those routes don't need the run-from sentinel.
    # ``env`` is injectable for tests; None => derive from the live environment.
    from .run_scratch import active_run_tmp_dir, apply_run_tmp_env, run_tmp_dir_str

    effective_run_tmp = run_tmp_dir if run_tmp_dir is not None else active_run_tmp_dir()
    child_env = child_executor_env(env) if env is not None else child_executor_env()
    if effective_run_tmp is not None:
        apply_run_tmp_env(child_env, effective_run_tmp, include_claude=True)
    # The executor's scratch decision, stamped like every agent-CLI launch's (agent-harness#1147).
    child_env = child_scratch_env(child_env, CHILD_SCRATCH_RELOCATE)
    qualification_deadline = None
    if action != "review" and not dry_run and (lease_authority is None or _native_windows()):
        from .agy_integrity import trusted_command
        qualification_budget = _review_login_wait_deadline_s(timeout_seconds, _launch_deadline)
        qualification_deadline = (time.monotonic() + qualification_budget
                                  if qualification_budget is not None else None)
        command = trusted_command(
            command, child_env, cancel_event=cancel_event, deadline=qualification_deadline,
            lookup_only=lease_authority is not None or _supervisor_lease_fd is not None,
        )
    if caller_run_id:
        child_env["PHASE_LOOP_CALLER_RUN_ID"] = caller_run_id
    if sys.platform == "darwin" and lease_authority is not None and not dry_run:
        return LaunchResult(
            command=command,
            returncode=1,
            available=False,
            unavailable_reason="native_macos_leased_execution_requires_linux_worker",
            output="Run leased worktree execution on a Linux worker. Ordinary local macOS routing remains available.",
        )
    if _native_windows() and not dry_run:
        if ephemeral_monitor and log_path is None:
            with tempfile.TemporaryDirectory(
                prefix="phase-loop-monitor-",
                dir=run_tmp_dir_str(effective_run_tmp),
            ) as monitor:
                result = launch(command, log_path=Path(monitor) / "output.log", stdin_text=stdin_text,
                    stream_output=stream_output, heartbeat_interval_seconds=heartbeat_interval_seconds,
                    quiet_warning_seconds=quiet_warning_seconds, quiet_blocker_seconds=quiet_blocker_seconds,
                    timeout_seconds=timeout_seconds, cwd=cwd, env=env, caller_run_id=caller_run_id,
                    lease_authority=lease_authority, _supervisor_lease_fd=_supervisor_lease_fd,
                    action=action, _review_profile=_review_profile,
                    _codex_usage_observer=_codex_usage_observer, _launch_deadline=_launch_deadline,
                    cancel_event=cancel_event, run_tmp_dir=effective_run_tmp)
            return replace(result, log_path=None, heartbeat_path=None, terminal_path=None)
        if _supervisor_lease_fd is not None:
            return LaunchResult(
                command=command, returncode=1, available=False,
                unavailable_reason="Native Windows executor supervision requires qualified lease recovery and protected storage.",
            )
        change_snapshot = _worktree_change_snapshot(cwd)
        result = _launch_windows_owned(
            command, log_path=log_path, stdin_text=stdin_text,
            stream_output=stream_output, heartbeat_path=heartbeat_path,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            quiet_warning_seconds=quiet_warning_seconds, quiet_blocker_seconds=quiet_blocker_seconds,
            timeout_seconds=timeout_seconds, cwd=cwd, env=child_env, lease_authority=lease_authority,
        )
        return _with_changed_paths(result, change_snapshot, cwd)
    if lease_authority is not None and not dry_run:
        return _launch_with_lease_supervisor(
            command,
            lease_authority=lease_authority,
            log_path=log_path,
            stdin_text=stdin_text,
            cwd=cwd,
            env=child_env,
            stream_output=stream_output,
            heartbeat_path=heartbeat_path,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            quiet_warning_seconds=quiet_warning_seconds,
            quiet_blocker_seconds=quiet_blocker_seconds,
            timeout_seconds=timeout_seconds,
            action=action,
            review_profile=_review_profile,
            _codex_usage_observer=_codex_usage_observer,
            _launch_deadline=_launch_deadline,
            cancel_event=cancel_event,
            run_tmp_dir=effective_run_tmp,
        )
    # #61/#86: an UNOBSERVED (--no-observe) executor child would otherwise fall to
    # the bare `subprocess.run` branch below, which has no heartbeat, no quiet-child
    # / stall detection, and no timeout — so an idle planner/execute child hangs the
    # parent silently (the exact avatar-client ARTIFACTS / SCENARIO wedge). When a
    # caller opts into `ephemeral_monitor`, route the child through the SAME
    # streaming + heartbeat path used for observed runs against a throwaway log dir,
    # then discard the artifacts (nothing is persisted, honoring --no-observe). This
    # makes `result.stalled` / `result.timed_out` fire so the runner's existing
    # `_launch_contract_blocker` emits a structured stalled_child_observation blocker
    # instead of wedging. Wall-clock timeout stays opt-in (the "no short timeout on
    # CLI legs" rule); the quiet/CPU-idle detector is what catches the wedge.
    # An owned review seat's copied secrets never leave the launch: every line it returns,
    # streams or logs passes the seat's redaction while its profile is live (agent-harness#1282).
    if _review_profile is not None:
        from .panel_invoker import _redact_seat_credentials as redact_seat
    else:
        def redact_seat(text: str) -> str:
            return text
    ephemeral_run_dir: tempfile.TemporaryDirectory | None = None
    if log_path is None and (ephemeral_monitor or _supervisor_lease_fd is not None) and not dry_run:
        ephemeral_run_dir = tempfile.TemporaryDirectory(
            prefix="phase-loop-ephemeral-run-",
            dir=run_tmp_dir_str(effective_run_tmp),
        )
        log_path = Path(ephemeral_run_dir.name) / "output.log"
    if log_path is not None and heartbeat_path is None:
        heartbeat_path = heartbeat_path_for_log(log_path)
    if dry_run:
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("dry run: command not executed\n", encoding="utf-8")
        heartbeat_summary = None
        if heartbeat_path is not None:
            heartbeat_summary = run_heartbeat_summary(
                log_path=log_path,
                heartbeat_path=heartbeat_path,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
                command=command,
                returncode=None,
            )
            write_run_heartbeat(heartbeat_path, heartbeat_summary)
        return LaunchResult(
            command=command,
            returncode=None,
            dry_run=True,
            log_path=str(log_path) if log_path else None,
            heartbeat_path=str(heartbeat_path) if heartbeat_path else None,
            terminal_path=str(log_path.parent / "terminal-summary.json") if log_path else None,
            heartbeat_summary=heartbeat_summary,
            started_at=_utc_now(),
            finished_at=_utc_now(),
            changed_paths=(),
        )
    change_snapshot = _worktree_change_snapshot(cwd)
    if log_path is None:
        run_kwargs: dict[str, Any] = {
            "text": True,
            "capture_output": True,
            "check": False,
            "cwd": str(cwd) if cwd else None,
            "env": child_env,
        }
        if stdin_text is None:
            run_kwargs["stdin"] = subprocess.DEVNULL
        else:
            run_kwargs["input"] = stdin_text
        from . import panel_invoker
        input_value = run_kwargs.pop("input", None)
        run_kwargs.pop("check")
        run_kwargs.pop("capture_output")
        run_kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if input_value is not None:
            run_kwargs["stdin"] = subprocess.PIPE
        if action != "review" and command and Path(command[0]).name in {"agy", "gemini"}:
            run_kwargs.update(agy_lookup_only=True, agy_cancel_event=cancel_event,
                              agy_deadline=qualification_deadline)
        with panel_invoker.launch_owned(
            command, role=panel_invoker.SeatLaunchRole.EXECUTOR_TRUSTED,
            profile=panel_invoker.SeatProfile(env=child_env), **run_kwargs,
        ) as process:
            try:
                stdout, stderr = process.communicate(input_value)
            except BaseException:
                process.kill()
                process.wait()
                raise
            completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        return _with_changed_paths(
            LaunchResult(command=command, returncode=completed.returncode,
                         output=redact_seat(completed.stdout + completed.stderr)),
            change_snapshot,
            cwd,
        )

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        output_parts: list[str] = []
        line_queue = Queue()
        started_at = _utc_now()
        started_monotonic = time.monotonic()

        log = log_path.open("w", encoding="utf-8")
        sink_queue: SimpleQueue[Any] | None = None
        sink_thread: threading.Thread | None = None
        sink_close_on_exit = threading.Event()
        sink_stalled = False
        try:
            popen_kwargs: dict[str, Any] = {
                "text": _codex_usage_observer is None,
                "stdin": subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE if _codex_usage_observer is not None else subprocess.STDOUT,
                "start_new_session": True,
                "cwd": str(cwd) if cwd else None,
                "env": child_env,
            }
            popen_command = command
            exec_status_read: int | None = None
            exec_status_write: int | None = None
            if _supervisor_lease_fd is not None:
                exec_status_read, exec_status_write = _supervisor_status_pipe()
            try:
                if _launch_deadline is not None:
                    if time.monotonic() >= _launch_deadline:
                        if exec_status_read is not None:
                            os.close(exec_status_read)
                        return LaunchResult(command=command, returncode=124, timed_out=True,
                                            started_at=started_at, finished_at=_utc_now())
                    timeout_seconds = _launch_deadline - started_monotonic
                if exec_status_write is not None:
                    # The supervisor's argv does not name the provider: admit it first, and
                    # run the image the receipt measured.
                    from . import panel_invoker
                    if action != "review" and panel_invoker.require_grok_admission(command, child_env):
                        command = [panel_invoker._grok_binary_identity(command, child_env)[0], *command[1:]]
                    if action != "review" and Path(command[0]).name not in {"agy", "gemini"}:
                        popen_command = _lease_supervisor_command(
                            command, _supervisor_lease_fd, exec_status_write,
                        )
                    popen_kwargs.update(
                        close_fds=True,
                        pass_fds=(_supervisor_lease_fd, exec_status_write),
                    )
                from . import panel_invoker
                role = panel_invoker.SeatLaunchRole.EXECUTOR_TRUSTED
                profile = panel_invoker.SeatProfile(env=child_env)
                supervisor = None
                if exec_status_write is not None and popen_command is command:
                    supervisor = lambda owned, fds: _lease_supervisor_command(
                        owned, _supervisor_lease_fd, exec_status_write,
                        seat_fds=tuple(fd for fd in fds if fd not in
                                       (_supervisor_lease_fd, exec_status_write)),
                    )
                if action == "review":
                    role = panel_invoker.SeatLaunchRole.PROVIDER_REVIEW
                    profile = _review_profile
                    popen_kwargs.update(qualification_deadline_at=_launch_deadline,
                                        preflight_cancel=cancel_event)
                if (role is panel_invoker.SeatLaunchRole.EXECUTOR_TRUSTED and popen_command
                        and Path(popen_command[0]).name in {"agy", "gemini"}):
                    popen_kwargs.update(agy_lookup_only=True, agy_cancel_event=cancel_event,
                                        agy_deadline=qualification_deadline)
                process = panel_invoker.launch_owned(
                    popen_command, role=role, profile=profile, supervisor=supervisor, **popen_kwargs,
                )
            except BaseException:
                if exec_status_read is not None:
                    os.close(exec_status_read)
                raise
            finally:
                if exec_status_write is not None:
                    os.close(exec_status_write)
            executor_released = True
            if exec_status_read is not None:
                executor_released = _read_supervisor_status(process, exec_status_read, command)
            process_group_id = _process_group_id(process.pid)
            if (
                process_group_id is None
                and popen_kwargs.get("start_new_session")
                and isinstance(getattr(process, "pid", None), int)
                and hasattr(os, "getpgrp")
            ):
                # On macOS, getpgid() can return ESRCH for a fast-exiting unreaped leader
                # spawned with start_new_session=True; its owned PGID is process.pid.
                poll_fn = getattr(type(process), "poll", None)
                if getattr(poll_fn, "__module__", None) == "subprocess":
                    try:
                        if process.pid != os.getpgrp():
                            process_group_id = process.pid
                    except OSError:
                        pass
            assert process.stdout is not None
            if _codex_usage_observer is None and hasattr(process.stdout, "reconfigure"):
                # Output only: an undecodable byte must not kill the line reader and drop
                # every later line. The stdin codec stays strict.
                process.stdout.reconfigure(errors="replace")
            if stdin_text is not None and process.stdin is not None:
                process.stdin.write(stdin_text if _codex_usage_observer is None else stdin_text.encode())
                process.stdin.close()
            reader_stop = threading.Event()
            pipe_eof = threading.Event()
            stream_eofs = {"stdout": threading.Event(), "stderr": threading.Event()}
            streams_done = set()
            readers = []
            using_default_reader = _codex_usage_observer is None and _read_lines is _DEFAULT_READ_LINES
            if _codex_usage_observer is None:
                reader_args = (
                    (process.stdout, line_queue, reader_stop, pipe_eof)
                    if using_default_reader
                    else (process.stdout, line_queue)
                )
                readers.append(threading.Thread(target=_read_lines, args=reader_args, daemon=True))
            else:
                for name, pipe in (("stdout", process.stdout), ("stderr", process.stderr)):
                    readers.append(threading.Thread(target=_read_usage_lines,
                        args=(pipe, line_queue, name, reader_stop, stream_eofs[name]), daemon=True))
            for reader in readers:
                reader.start()

            def pipes_all_eof() -> bool:
                if _codex_usage_observer is not None:
                    return all(ev.is_set() for ev in stream_eofs.values())
                return pipe_eof.is_set() if using_default_reader else reader_eof

            def pipe_writers_all_closed() -> bool:
                if _codex_usage_observer is not None:
                    return all(
                        stream_eofs[name].is_set() or _pipe_writers_closed(pipe)
                        for name, pipe in (("stdout", process.stdout), ("stderr", process.stderr))
                    )
                if using_default_reader:
                    return pipe_eof.is_set() or _pipe_writers_closed(process.stdout)
                return reader_eof or _pipe_writers_closed(process.stdout)

            def _stream_stdout_fd() -> int | None:
                if print is not _BUILTIN_PRINT:
                    return None
                try:
                    fd = sys.stdout.fileno()
                    mode = os.fstat(fd).st_mode
                except (AttributeError, OSError, ValueError):
                    return None
                if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stat.S_ISCHR(mode):
                    return fd
                return None

            def _fd_ready_for_write(fd: int) -> bool:
                if hasattr(select, "poll"):
                    poller = select.poll()
                    poller.register(fd, select.POLLOUT)
                    events = poller.poll(0)
                    return bool(events)
                _, writable, _ = select.select([], [fd], [], 0.0)
                return bool(writable)

            def _stream_live_text(text: str, *, deadline: float | None = None) -> None:
                """Best-effort non-blocking live display on real pipes/sockets/ttys.
                Never calls sys.stdout.flush() (which can block on pre-buffered data),
                never delays process polling or log capture, uses poll() so fds >= 1024
                work cleanly, uses non-blocking lock acquisition and non-blocking
                os.write() so competing or concurrent writers cannot block or race on
                fd blocking mode, and retries on each subsequent record so live output
                resumes once backpressure clears. BrokenPipeError still propagates."""
                if not stream_output or not text:
                    return
                if deadline is not None and time.monotonic() >= deadline:
                    return
                stdout_fd = _stream_stdout_fd()
                if stdout_fd is None:
                    print(text, end="", flush=True)
                    return
                encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
                errors = getattr(sys.stdout, "errors", None) or "replace"
                raw = text.encode(encoding, errors=errors)
                if not raw:
                    return
                if getattr(_LIVE_STDOUT_ACTIVE, "held", False):
                    return
                restore_blocking = False
                try:
                    if not _LIVE_STDOUT_LOCK.acquire(blocking=False):
                        return
                    _LIVE_STDOUT_ACTIVE.held = True
                    if not _fd_ready_for_write(stdout_fd):
                        return
                    if hasattr(os, "get_blocking") and hasattr(os, "set_blocking"):
                        try:
                            if os.get_blocking(stdout_fd):
                                restore_blocking = True
                                os.set_blocking(stdout_fd, False)
                        except OSError:
                            restore_blocking = False
                    offset = 0
                    while offset < len(raw):
                        if deadline is not None and time.monotonic() >= deadline:
                            return
                        if offset > 0 and not _fd_ready_for_write(stdout_fd):
                            return
                        try:
                            written = os.write(stdout_fd, raw[offset : offset + _STREAM_CHUNK_BYTES])
                        except BlockingIOError:
                            return
                        if written <= 0:
                            return
                        offset += written
                finally:
                    try:
                        if restore_blocking:
                            try:
                                os.set_blocking(stdout_fd, True)
                            except OSError:
                                pass
                            except BaseException:
                                try:
                                    os.set_blocking(stdout_fd, True)
                                except OSError:
                                    pass
                                raise
                    finally:
                        try:
                            try:
                                _LIVE_STDOUT_LOCK.release()
                            except RuntimeError:
                                pass
                            except BaseException:
                                try:
                                    _LIVE_STDOUT_LOCK.release()
                                except RuntimeError:
                                    pass
                                raise
                        finally:
                            _LIVE_STDOUT_ACTIVE.held = False

            def _sink_worker() -> None:
                assert sink_queue is not None
                try:
                    while True:
                        item = sink_queue.get()
                        if item is None:
                            return
                        text, call_print, done, err_box = item
                        try:
                            log.write(text)
                            log.flush()
                            if call_print:
                                print(text, end="", flush=True)
                        except BaseException as exc:
                            err_box.append(exc)
                        finally:
                            done.set()
                finally:
                    if sink_close_on_exit.is_set():
                        try:
                            log.close()
                        except OSError:
                            pass

            def _write_sinks(text: str, deadline: float | None) -> bool:
                nonlocal sink_queue, sink_thread, sink_stalled
                if deadline is None:
                    log.write(text)
                    log.flush()
                    _stream_live_text(text)
                    return True
                if sink_stalled:
                    return False
                wait_left = deadline - time.monotonic()
                if wait_left <= 0:
                    return False
                # Never run stock print() against a real OS pipe/socket/tty on a daemon
                # thread (which would hold sys.stdout's BufferedWriter lock across a full
                # pipe write and abort subsequent writes or interpreter shutdown).
                call_print_in_worker = stream_output and print is not _BUILTIN_PRINT
                if sink_thread is None:
                    sink_queue = SimpleQueue()
                    sink_thread = threading.Thread(target=_sink_worker, daemon=True)
                    sink_thread.start()
                assert sink_queue is not None
                done = threading.Event()
                err_box: list[BaseException] = []
                try:
                    sink_queue.put((text, call_print_in_worker, done, err_box))
                    finished = done.wait(timeout=wait_left)
                except BaseException:
                    if not done.is_set():
                        sink_stalled = True
                    raise
                if not finished:
                    sink_stalled = True
                    return False
                if err_box:
                    raise err_box[0]
                if stream_output and not call_print_in_worker:
                    _stream_live_text(text, deadline=deadline)
                return True

            def consume(record, *, deadline: float | None = None) -> bool:
                if _codex_usage_observer is None:
                    rendered = record
                else:
                    name, kind, rendered = record
                # JEVHOST S3: a live review profile's redaction runs per line before
                # every sink -- the usage observer, output_parts, the log and the stream
                # (agent-harness#1282).
                if rendered:
                    rendered = redact_seat(rendered)
                    if deadline is not None and (sink_stalled or deadline - time.monotonic() <= 0):
                        return False
                    if not _write_sinks(rendered, deadline):
                        return False
                    output_parts.append(rendered)
                if _codex_usage_observer is not None:
                    if kind == "eof":
                        streams_done.add(name)
                    elif kind == "error":
                        _codex_usage_observer.invalidate("reader_failure")
                    elif name == "stdout" and rendered:
                        _codex_usage_observer.observe(rendered)
                return True
            def post_exit_deadline() -> float:
                now_ts = time.monotonic()
                bound = now_ts + 1.0
                if (not timed_out and not stalled and not interrupted
                        and action != "review" and timeout_seconds is not None):
                    bound = min(bound, started_monotonic + timeout_seconds)
                    # When all pipe writers have already closed or records are already queued
                    # after a normal exit, give a strictly bounded 0.1 s flush floor so queued
                    # output is kept without ever overrunning the clock on slow stream writes.
                    if pipe_writers_all_closed() or line_queue.qsize() > 0:
                        bound = max(bound, now_ts + 0.1)
                return bound

            def drain(*, deadline_override: float | None = None):
                deadline = post_exit_deadline() if deadline_override is None else deadline_override
                try:
                    while streams_done != {"stdout", "stderr"} and not sink_stalled:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        try:
                            record = line_queue.get(timeout=min(0.05, max(0.001, remaining)))
                        except Empty:
                            continue
                        if not consume(record, deadline=deadline):
                            break
                finally:
                    if streams_done != {"stdout", "stderr"} or sink_stalled:
                        _codex_usage_observer.invalidate("incomplete_drain")

            def drain_plain(*, deadline_override: float | None = None):
                nonlocal reader_eof
                drain_deadline = (
                    post_exit_deadline() if deadline_override is None else deadline_override
                )
                while not reader_eof and not sink_stalled:
                    remaining = drain_deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        line = line_queue.get(timeout=remaining)
                    except Empty:
                        break
                    if line is None:
                        reader_eof = True
                    elif not consume(line, deadline=drain_deadline):
                        break
            last_heartbeat = 0.0
            timed_out = False
            interrupted = False
            stalled = False
            drain_incomplete = False
            leader_unreaped = False
            cleaned_up_group = False
            cleanup_evidence: dict[str, Any] | None = None
            last_heartbeat_summary: dict[str, Any] | None = None
            reader_eof = False
            def cleanup_own_group_or_process(reason: str) -> dict[str, Any]:
                nonlocal leader_unreaped, cleaned_up_group, interrupted
                own_pgrp = False
                if process_group_id is not None and hasattr(os, "killpg"):
                    try:
                        own_pgrp = process_group_id != os.getpgrp()
                    except OSError:
                        own_pgrp = False
                if own_pgrp and getattr(process, "returncode", None) is None:
                    # Preserve graceful shutdown budgets for live executors:
                    # - Unleased live executors keep the existing 2.0 s SIGTERM grace before
                    #   SIGKILL (matching _cleanup_process_group).
                    # - Leased launches run under lease_supervisor, which forwards SIGTERM,
                    #   waits 1.0 s before SIGKILLing the executor, then waits up to
                    #   _DESCENDANT_REAP_GRACE_SECONDS (5.0 s) + _DESCENDANT_KILL_GRACE_SECONDS
                    #   (1.0 s) to kill and reap session-detached adopted descendants.
                    supervised = _supervisor_lease_fd is not None
                    term_grace_s = (
                        LeaseSupervisor._DESCENDANT_REAP_GRACE_SECONDS
                        + LeaseSupervisor._DESCENDANT_KILL_GRACE_SECONDS
                        + 2.0
                        if supervised else 2.0
                    )
                    evidence = _cleanup_descendant_process_group(
                        process.pid,
                        process_group_id,
                        reason=reason,
                        pipes_closed=pipe_writers_all_closed,
                        include_leader=True,
                        leader_exited=lambda: _waitid_nowait(process.pid) is True,
                        term_grace_s=term_grace_s,
                        kill_grace_s=2.0,
                        preserve_grace_on_interrupt=supervised,
                    )
                    leader_unreaped = False
                    cleaned_up_group = True
                    if evidence is not None:
                        if evidence.get("interrupted"):
                            interrupted = True
                        return evidence
                leader_unreaped = False
                cleaned_up_group = True
                return _cleanup_process_group(process, process_group_id, reason=reason)

            exited_now = False
            loop_completed = False
            writers_closed_before_drain = False
            try:
                while True:
                    try:
                        wait_s = 0.05 if _codex_usage_observer is not None else 1.0
                        if action != "review" and timeout_seconds is not None:
                            remaining_launch = started_monotonic + timeout_seconds - time.monotonic()
                            wait_s = min(wait_s, 0.05, max(0.005, remaining_launch))
                        try:
                            line = line_queue.get(timeout=wait_s)
                            if line is None and _codex_usage_observer is None:
                                reader_eof = True
                        except Empty:
                            line = None
                        if line:
                            exited_now, unreaped_now = _child_exited_no_reap(process)
                            if exited_now:
                                leader_unreaped = unreaped_now
                                writers_closed_before_drain = pipe_writers_all_closed()
                                drain_deadline = post_exit_deadline()
                                consumed_ok = consume(line, deadline=drain_deadline)
                                if _codex_usage_observer is not None:
                                    if consumed_ok:
                                        drain(deadline_override=drain_deadline)
                                    else:
                                        _codex_usage_observer.invalidate("incomplete_drain")
                                    drain_incomplete = (
                                        streams_done != {"stdout", "stderr"}
                                        or sink_stalled
                                        or not consumed_ok
                                    )
                                    break
                                if consumed_ok:
                                    drain_plain(deadline_override=drain_deadline)
                                drain_incomplete = (
                                    (not reader_eof) or sink_stalled or not consumed_ok
                                )
                                break
                            consume(line)
                        now = time.monotonic()
                        if heartbeat_path is not None and now - last_heartbeat >= heartbeat_interval_seconds:
                            heartbeat = run_heartbeat_summary(
                                log_path=log_path,
                                heartbeat_path=heartbeat_path,
                                pid=process.pid,
                                started_monotonic=started_monotonic,
                                started_at=started_at,
                                heartbeat_interval_seconds=heartbeat_interval_seconds,
                                quiet_warning_seconds=quiet_warning_seconds,
                                quiet_blocker_seconds=quiet_blocker_seconds,
                                command=command,
                                returncode=getattr(process, "returncode", None),
                                process_group_id=process_group_id,
                            )
                            last_heartbeat_summary = heartbeat
                            write_run_heartbeat(heartbeat_path, heartbeat)
                            if stream_output and heartbeat.get("quiet_level") != "active":
                                _stream_live_text(
                                    " ".join((
                                        "heartbeat:",
                                        f"pid={heartbeat.get('pid')}",
                                        f"elapsed={heartbeat.get('elapsed_seconds')}s",
                                        f"quiet={heartbeat.get('seconds_since_log_update')}s",
                                        f"level={heartbeat.get('quiet_level')}",
                                    )) + "\n"
                                )
                            last_heartbeat = now
                            if action != "review" and heartbeat.get("stalled_suspect") and not _child_exited_no_reap(process)[0]:
                                stalled = True
                                salvage = _salvage_snapshot(
                                    command=command,
                                    cwd=cwd,
                                    log_path=log_path,
                                    heartbeat=heartbeat,
                                    process=process,
                                    process_group_id=process_group_id,
                                    reason="stalled",
                                )
                                cleanup_evidence = cleanup_own_group_or_process("stalled")
                                cleanup_evidence["salvage_snapshot"] = salvage
                                if (
                                    cleanup_evidence.get("process_alive_after_cleanup") is True
                                    and not _child_exited_no_reap(process)[0]
                                ):
                                    drain_incomplete = not pipes_all_eof()
                                    break
                        if action != "review" and timeout_seconds is not None and now - started_monotonic >= timeout_seconds and not _child_exited_no_reap(process)[0]:
                            timed_out = True
                            salvage = _salvage_snapshot(
                                command=command,
                                cwd=cwd,
                                log_path=log_path,
                                heartbeat=last_heartbeat_summary,
                                process=process,
                                process_group_id=process_group_id,
                                reason="timeout",
                            )
                            cleanup_evidence = cleanup_own_group_or_process("timeout")
                            cleanup_evidence["salvage_snapshot"] = salvage
                            if (
                                cleanup_evidence.get("process_alive_after_cleanup") is True
                                and not _child_exited_no_reap(process)[0]
                            ):
                                drain_incomplete = not pipes_all_eof()
                                break
                        exited_now, unreaped_now = _child_exited_no_reap(process)
                        if exited_now:
                            leader_unreaped = unreaped_now
                            writers_closed_before_drain = pipe_writers_all_closed()
                            if _codex_usage_observer is not None:
                                drain()
                                drain_incomplete = streams_done != {"stdout", "stderr"} or sink_stalled
                                break
                            # The child has exited, but its last lines may still be in the
                            # pipe or the reader. Collect until the reader's EOF sentinel,
                            # bounded by the launch's own deadline (and at most 1 s): the
                            # budget is checked before each dequeue and sink write
                            # (agent-harness#2129).
                            drain_plain()
                            drain_incomplete = (not reader_eof) or sink_stalled
                            break
                    except KeyboardInterrupt:
                        interrupted = True
                        cleanup_evidence = cleanup_own_group_or_process("interrupt")
                        try:
                            if _codex_usage_observer is not None:
                                drain()
                                drain_incomplete = streams_done != {"stdout", "stderr"} or sink_stalled
                            else:
                                drain_plain()
                                drain_incomplete = (not reader_eof) or sink_stalled
                        except KeyboardInterrupt:
                            drain_incomplete = True
                            if _codex_usage_observer is not None:
                                _codex_usage_observer.invalidate("incomplete_drain")
                        break
                descendant_cleanup = None
                if (
                    drain_incomplete
                    and not pipe_writers_all_closed()
                    and not cleaned_up_group
                    and leader_unreaped
                    and getattr(process, "returncode", None) is None
                ):
                    descendant_cleanup = _cleanup_descendant_process_group(
                        process.pid, process_group_id, reason="post_exit_pipe_open",
                        pipes_closed=pipe_writers_all_closed,
                    )
                    if descendant_cleanup is not None:
                        if descendant_cleanup.get("interrupted"):
                            interrupted = True
                        if cleanup_evidence is None:
                            cleanup_evidence = descendant_cleanup
                        else:
                            cleanup_evidence["post_exit_descendant_cleanup"] = descendant_cleanup
                if (
                    drain_incomplete
                    and not interrupted
                    and not sink_stalled
                    and (
                        descendant_cleanup is not None
                        or (not writers_closed_before_drain and pipe_writers_all_closed())
                    )
                ):
                    # Closing the inherited pipe writer (either via descendant cleanup or
                    # naturally at the drain boundary) lets the reader enqueue any final
                    # partial/unterminated line; collect it within a brief bounded window
                    # while keeping drain_incomplete=True.
                    final_deadline = time.monotonic() + 0.1
                    try:
                        if _codex_usage_observer is not None:
                            drain(deadline_override=final_deadline)
                        else:
                            drain_plain(deadline_override=final_deadline)
                    except KeyboardInterrupt:
                        interrupted = True
                loop_completed = True
            finally:
                # If an unexpected error (e.g., BrokenPipeError in consume()) or an early
                # interrupt unwinds before post-exit handling completes, clean up the owned
                # process group before reaping the leader so neither live children nor
                # post-exit descendants survive the exception, even if Ctrl-C arrives during
                # unwind.
                unwind_cleanup: dict[str, Any] | None = None
                while True:
                    try:
                        if (
                            not loop_completed
                            and not cleaned_up_group
                            and getattr(process, "returncode", None) is None
                        ):
                            if exited_now:
                                if leader_unreaped:
                                    unwind_cleanup = _cleanup_descendant_process_group(
                                        process.pid,
                                        process_group_id,
                                        reason="interrupt" if interrupted else "error",
                                        pipes_closed=pipe_writers_all_closed,
                                    )
                                    cleaned_up_group = True
                            else:
                                waited_exited = _waitid_nowait(process.pid) is True
                                if not waited_exited:
                                    unwind_cleanup = cleanup_own_group_or_process(
                                        "interrupt" if interrupted else "error"
                                    )
                                else:
                                    unwind_cleanup = _cleanup_descendant_process_group(
                                        process.pid,
                                        process_group_id,
                                        reason="interrupt" if interrupted else "error",
                                        pipes_closed=pipe_writers_all_closed,
                                    )
                                    cleaned_up_group = True
                            if unwind_cleanup is not None and cleanup_evidence is None:
                                cleanup_evidence = unwind_cleanup
                        alive_after_cleanup = (
                            (
                                cleanup_evidence is not None
                                and cleanup_evidence.get("process_alive_after_cleanup") is True
                            )
                            or (
                                unwind_cleanup is not None
                                and unwind_cleanup.get("process_alive_after_cleanup") is True
                            )
                        )
                        if alive_after_cleanup:
                            try:
                                returncode = process.wait(timeout=2.0)
                            except subprocess.TimeoutExpired:
                                target_evidence = (
                                    unwind_cleanup
                                    if unwind_cleanup is not None
                                    and unwind_cleanup.get("process_alive_after_cleanup") is True
                                    else cleanup_evidence
                                )
                                if target_evidence is not None:
                                    target_evidence["leader_unreaped_after_cleanup_failure"] = True
                                returncode = 124 if timed_out else (130 if interrupted else 1)
                        else:
                            returncode = process.wait()
                        break
                    except KeyboardInterrupt:
                        interrupted = True
                        loop_completed = False
                reader_stop.set()
                for reader in readers:
                    try:
                        reader.join(timeout=1)
                    except KeyboardInterrupt:
                        interrupted = True
                if not any(reader.is_alive() for reader in readers):
                    try:
                        process.stdout.close()
                        if _codex_usage_observer is not None and process.stderr is not None:
                            process.stderr.close()
                    except OSError:
                        pass
            if not executor_released and returncode != 0 and not (timed_out or interrupted or stalled):
                # The supervisor died before releasing the executor, so the
                # executor never ran (see lease_supervisor's handshake); that is a
                # failed launch, never an executor exit status.
                raise subprocess.SubprocessError("Exception occurred in preexec_fn.")
        finally:
            if sink_thread is not None:
                assert sink_queue is not None
                sink_close_on_exit.set()
                sink_queue.put(None)
                if not sink_stalled:
                    try:
                        sink_thread.join(timeout=1.0)
                    except KeyboardInterrupt:
                        pass
            if sink_thread is None or not sink_thread.is_alive():
                try:
                    log.close()
                except OSError:
                    pass
        heartbeat_summary = None
        if heartbeat_path is not None:
            heartbeat_summary = run_heartbeat_summary(
                log_path=log_path,
                heartbeat_path=heartbeat_path,
                pid=process.pid,
                started_monotonic=started_monotonic,
                started_at=started_at,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
                command=command,
                returncode=returncode,
                process_group_id=process_group_id,
            )
            write_run_heartbeat(heartbeat_path, heartbeat_summary)
        # For an ephemeral (unobserved) run the log dir is discarded, so the persisted
        # paths must NOT be surfaced (they'd dangle). The liveness verdict
        # (stalled/timed_out/interrupted + cleanup_evidence) and captured output are what
        # the runner consumes; those survive the temp-dir teardown.
        result = LaunchResult(
            command=command,
            returncode=returncode,
            output="".join(output_parts),
            log_path=None if ephemeral_run_dir is not None else str(log_path),
            heartbeat_path=None if ephemeral_run_dir is not None else (str(heartbeat_path) if heartbeat_path else None),
            terminal_path=None if ephemeral_run_dir is not None else str(log_path.parent / "terminal-summary.json"),
            heartbeat_summary=heartbeat_summary,
            process_pid=process.pid,
            process_group_id=process_group_id,
            started_at=started_at,
            finished_at=_utc_now(),
            timed_out=timed_out,
            interrupted=interrupted,
            stalled=stalled,
            drain_incomplete=drain_incomplete,
            cleanup_evidence=cleanup_evidence,
        )
        return _with_changed_paths(result, change_snapshot, cwd)
    finally:
        if ephemeral_run_dir is not None:
            ephemeral_run_dir.cleanup()


def _stub_command(request: LaunchRequest, reason: str) -> list[str]:
    phase = request.phase or "UNKNOWN"
    return [
        request.executor,
        "--phase-loop-stub",
        request.action,
        phase,
        request.prompt_bundle.workflow_command,
        reason,
    ]


def _claude_uses_context_file(prompt_bundle: PromptBundle) -> bool:
    return prompt_bundle.injection_mode == "inline" and prompt_bundle.fallback_mode == "context_file" and bool(prompt_bundle.expected_skill_pack)


def _claude_permission_mode(action: str, bypass_approvals: bool) -> str:
    if bypass_approvals:
        return "bypassPermissions"
    if action == "review":
        return "plan"
    if action in {"execute", "repair"}:
        return "bypassPermissions"
    return "acceptEdits"


def _parse_json_object(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = _loads_strict(raw)
    except (UnicodeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _looks_like_help_surface(text: str) -> bool:
    lowered = text.lower()
    return "usage:" in lowered or "options:" in lowered or "--help" in lowered


def _find_json_object(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    decoder = json.JSONDecoder()
    for index, char in enumerate(raw):
        if char != "{":
            continue
        try:
            data, _end = decoder.raw_decode(raw[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _find_json_object_with_any_key(raw: str | None, keys: tuple[str, ...]) -> dict[str, Any] | None:
    if not raw:
        return None
    decoder = json.JSONDecoder()
    for index, char in enumerate(raw):
        if char != "{":
            continue
        try:
            data, _end = decoder.raw_decode(raw[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and any(key in data for key in keys):
            return data
    return None


def _extract_codex_stream_json_text(raw: str) -> str:
    agent_messages: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        payload = _parse_json_object(line)
        if not payload:
            continue
        item = payload.get("item")
        if isinstance(item, dict) and item.get("type") == "agent_message":
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                agent_messages.append(text.strip())
            continue
        if payload.get("type") in {"agent_message", "message"}:
            text = payload.get("text") or payload.get("content")
            if isinstance(text, str) and text.strip():
                agent_messages.append(text.strip())
    return "\n\n".join(agent_messages).strip()


def _extract_gemini_stream_json_text(raw: str) -> str:
    assistant_chunks: list[str] = []
    assistant_messages: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        payload = _parse_json_object(line)
        if not payload or payload.get("type") != "message" or payload.get("role") != "assistant":
            continue
        content = payload.get("content")
        if not isinstance(content, str):
            continue
        if payload.get("delta"):
            assistant_chunks.append(content)
        else:
            assistant_messages.append(content)
    if assistant_chunks:
        return "".join(assistant_chunks).strip()
    if assistant_messages:
        return assistant_messages[-1].strip()
    return ""


def _extract_claude_stream_json_text(raw: str) -> str:
    result_text = ""
    assistant_chunks: list[str] = []
    assistant_messages: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        payload = _parse_json_object(line)
        if not payload:
            continue
        if payload.get("type") == "result":
            text = payload.get("result")
            if isinstance(text, str):
                result_text = text.strip()
            continue
        if payload.get("type") != "assistant":
            continue
        message = payload.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                assistant_messages.append(content)
            elif isinstance(content, list):
                message_text = "".join(
                    item.get("text", "") for item in content if isinstance(item, dict) and isinstance(item.get("text"), str)
                )
                if message_text:
                    assistant_messages.append(message_text)
        content = payload.get("content")
        if isinstance(content, str):
            if payload.get("delta"):
                assistant_chunks.append(content)
            else:
                assistant_messages.append(content)
    if result_text:
        return result_text
    if assistant_chunks:
        return "".join(assistant_chunks).strip()
    if assistant_messages:
        return assistant_messages[-1].strip()
    return ""


def _extract_opencode_json_lines(raw: str) -> str:
    assistant_chunks: list[str] = []
    assistant_messages: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        payload = _parse_json_object(line)
        if not payload:
            continue
        content = payload.get("content")
        if isinstance(content, str) and payload.get("role") == "assistant":
            if payload.get("delta"):
                assistant_chunks.append(content)
            else:
                assistant_messages.append(content)
            continue
        message = payload.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                assistant_messages.append(content)
    if assistant_chunks:
        return "".join(assistant_chunks).strip()
    if assistant_messages:
        return assistant_messages[-1].strip()
    return ""


def _materialize_codex_schema(schema: dict[str, Any], log_path: Path | None) -> str:
    """Write the Codex closeout schema at LAUNCH time (#63).

    Mirrors `_phase_loop_context_path`: when a run-scoped `log_path` exists, write
    next to the run log (NOT global /tmp) so a SIGKILL leak stays inside the
    reclaimed run/worktree dir. Without a log dir, fall back to a temp file — but
    that path is only reached inside `launch_with_spec`'s try/finally, which cleans
    it, so build-without-launch never creates anything.
    """

    if log_path is not None:
        target = log_path.parent / "codex-output-schema.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(schema, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
        return str(target)
    return str(_write_temp_schema(schema))


def _drop_arg_pair(command: list[str], flag: str) -> list[str]:
    resolved: list[str] = []
    skip = False
    for part in command:
        if skip:
            skip = False
            continue
        if part == flag:
            skip = True
            continue
        resolved.append(part)
    return resolved


def _reject_staged_symlink_escapes(staged: Path) -> None:
    """Refuse a staged copy holding any symlink chain that leaves the copy.

    The pre-copy checks inspect the SOURCE tree, so a link retargeted between the
    check and the copy (or a chain whose members were checked one at a time) can
    still land in the copy pointing outside it. The plan requires rejecting
    symlink chains that resolve outside the STAGED tree, so this sweeps the copy
    itself: every link must be relative and must resolve (following every hop
    that exists) inside the staged root. Whether a link may dangle is decided by
    the source-side checks above; here a link whose target is absent from the
    copy resolves lexically and passes only if that lexical target is inside
    the root.
    """
    staged_root = staged.resolve(strict=True)
    for dirpath, dirnames, filenames in os.walk(staged, followlinks=False):
        for name in (*dirnames, *filenames):
            candidate = Path(dirpath) / name
            if not candidate.is_symlink():
                continue
            if Path(os.readlink(candidate)).is_absolute():
                raise ValueError(
                    f"review staging refuses absolute symlink in staged copy: {candidate}"
                )
            try:
                candidate.resolve(strict=False).relative_to(staged_root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError(
                    f"review staging refuses symlink escaping staged copy: {candidate}"
                ) from exc


def _stage_review_tree(repo: Path, log_path: Path | None) -> Path:
    """Materialize a gitignore-aware COPY of the review tree (IF-0-SANDBOX-1).

    The agy review leg honors no read-only CLI lever, so it is sandboxed by being
    pointed at this throwaway copy instead of the live worktree — a write can only
    ever hit the copy. The copy reproduces the WORKING-TREE state a reviewer sees
    (tracked files at their working-tree content, plus untracked-but-not-ignored
    files) while excluding ignored build artifacts (node_modules/target/…) and
    `.git`, so it is cheap and captures uncommitted changes. Falls back to a plain
    recursive copy for a non-git tree.

    The copy roots under the run dir when a ``log_path`` exists (reclaimed with the
    run/worktree on SIGKILL) and under the sandbox staging root otherwise (never a
    RAM-backed temp dir while a disk one is usable, agent-harness#1147); either way it
    is removed in ``launch_with_spec``'s ``finally`` (detected by the
    ``_REVIEW_STAGE_DIR_PREFIX`` dir name). Only reached inside that try/finally.
    """
    if log_path is not None:
        parent = log_path.parent
    else:
        from .sandbox_policy import staging_root

        parent = staging_root()
    parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=_REVIEW_STAGE_DIR_PREFIX, dir=str(parent)))
    # The copy lives on persistent disk (agent-harness#1147): record its owner, so the
    # crash-residue sweep removes it only once this process is provably gone.
    from .sandbox_retention import claim_scratch_dir

    claim_scratch_dir(staged)
    # Self-clean on any copy failure: the mkdtemp dir is already on disk, so a partial
    # (or complete) tree snapshot would otherwise leak if copying raises — the caller
    # only records paths for cleanup that this function successfully RETURNS (#177 CR-F3).
    try:
        review_root = repo.resolve(strict=True)
        if not review_root.is_dir():
            raise ValueError(f"review root is not a directory: {repo}")
        rel_paths = _git_review_tree_paths(repo)
        if rel_paths is None:
            # Not a git tree (or git unavailable): copy the whole tree minus VCS metadata.
            # This fallback can copy the full tree, so inspect exactly that input
            # set.  Git-backed stages below inspect only selected paths; ignored
            # local caches such as .venv must never influence their availability.
            for candidate in repo.rglob("*"):
                if not candidate.is_symlink():
                    continue
                if Path(os.readlink(candidate)).is_absolute():
                    raise ValueError(
                        f"review staging refuses absolute symlink: {candidate}"
                    )
                try:
                    candidate.resolve(strict=True).relative_to(review_root)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise ValueError(
                        f"review staging refuses symlink escaping source tree: {candidate}"
                    ) from exc
            shutil.copytree(
                repo,
                staged,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(".git"),
                symlinks=True,
            )
            _reject_staged_symlink_escapes(staged)
            return staged
        for rel in rel_paths:
            src = repo / rel
            # ``git ls-files`` can list a path that no longer exists on disk (e.g. a
            # tracked file deleted-but-unstaged); skip it rather than fail the leg.
            if not src.exists() and not src.is_symlink():
                continue
            if src.is_symlink() and Path(os.readlink(src)).is_absolute():
                raise ValueError(f"review staging refuses absolute symlink: {src}")
            try:
                src.resolve(strict=True).relative_to(review_root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError(
                    f"review staging refuses path escaping source tree: {src}"
                ) from exc
            dest = staged / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if src.is_symlink() or src.is_file():
                shutil.copy2(src, dest, follow_symlinks=False)
        _reject_staged_symlink_escapes(staged)
        return staged
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        from .sandbox_retention import release_scratch_dir

        release_scratch_dir(staged)
        raise


def _git_review_tree_paths(repo: Path) -> list[str] | None:
    """Working-tree-relative paths a reviewer should see: tracked + untracked but
    not ignored. ``None`` when ``repo`` is not a git checkout or git is unavailable
    (the caller falls back to a full copy)."""
    try:
        tracked = host_git(
            repo, "ls-files", "-z",
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.returncode != 0:
            return None
        untracked = host_git(
            repo, "ls-files", "-z", "--others", "--exclude-standard",
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, ValueError):
        return None
    paths = [p for p in tracked.stdout.split("\0") if p]
    if untracked.returncode == 0:
        paths.extend(p for p in untracked.stdout.split("\0") if p)
    # De-dupe while preserving order (a path can appear once; belt-and-suspenders).
    return list(dict.fromkeys(paths))


def _resolve_review_stage(
    command: list[str],
    prefix: str,
    log_path: Path | None,
    *,
    dry_run: bool = False,
    materialized: list[str] | None = None,
) -> list[str]:
    """Substitute a review-leg stage placeholder (``prefix`` + live repo path) with a
    materialized staged copy of the reviewed tree (IF-0-SANDBOX-1). No-op when the
    placeholder is absent (non-review actions keep the live path). Used for both the
    agy ``--add-dir`` and codex ``--cd`` placeholders.

    When a copy is materialized, its exact path is appended to ``materialized`` so the
    caller cleans precisely what THIS launch created — never inferring ownership from an
    argv basename, which could match a live path (#177 CR-F2).

    On ``dry_run`` nothing is launched, so no copy is materialized — the placeholder
    resolves to the live repo path for a deterministic, side-effect-free command render
    (the write-capable leg never runs, so there is nothing to sandbox)."""
    resolved = list(command)
    for index, part in enumerate(resolved):
        if isinstance(part, str) and part.startswith(prefix):
            live_repo = Path(part[len(prefix):])
            if dry_run:
                resolved[index] = str(live_repo)
            else:
                staged = str(_stage_review_tree(live_repo, log_path))
                resolved[index] = staged
                if materialized is not None:
                    materialized.append(staged)
            break
    return resolved


def _resolve_command_context(
    spec: LaunchSpec, log_path: Path | None, *, dry_run: bool = False
) -> tuple[list[str], tuple[str, ...]]:
    """Resolve launch-time placeholders in ``spec.command`` and return
    ``(resolved_command, materialized_stage_paths)``. ``materialized_stage_paths`` are
    the exact review-stage copies created for this launch (empty unless a review leg
    staged a copy); the caller removes them in its ``finally``.

    If resolution raises AFTER a stage copy was materialized (e.g. a later
    output-schema materialization fails), the partial/complete copies are cleaned here
    before re-raising, since resolution runs before the caller's cleanup ``try/finally``
    (#177 CR-F3)."""
    materialized: list[str] = []
    try:
        command = _resolve_command_context_inner(
            spec, log_path, dry_run=dry_run, materialized=materialized
        )
    except BaseException:
        _cleanup_paths(tuple(materialized))
        raise
    return command, tuple(materialized)


def _resolve_command_context_inner(
    spec: LaunchSpec,
    log_path: Path | None,
    *,
    dry_run: bool = False,
    materialized: list[str],
) -> list[str]:
    if spec.executor == "codex":
        # IF-0-SANDBOX-1 (agent-harness#177): a read-only `review` leg carries the repo
        # behind the codex stage placeholder in `--cd` — materialize a gitignore-aware
        # COPY and point codex at it so it can never mutate the reviewed tree. Non-review
        # actions keep the live `--cd <repo>` unchanged. Resolve staging FIRST, then the
        # (independent) output-schema placeholder.
        command = _resolve_review_stage(
            spec.command, CODEX_REVIEW_STAGE_PREFIX, log_path, dry_run=dry_run, materialized=materialized
        )
        if CODEX_OUTPUT_SCHEMA_PLACEHOLDER in " ".join(command):
            if spec.codex_output_schema is None:
                # Inconsistent (placeholder without a schema): never hand codex a
                # literal placeholder — drop the --output-schema pair.
                return _drop_arg_pair(command, "--output-schema")
            schema_path = _materialize_codex_schema(spec.codex_output_schema, log_path)
            return [part.replace(CODEX_OUTPUT_SCHEMA_PLACEHOLDER, schema_path) for part in command]
        return command
    if spec.executor == "claude" and any(
        placeholder in " ".join(spec.command)
        for placeholder in (
            CLAUDE_CONTEXT_PLACEHOLDER,
            CLAUDE_PLUGIN_DIR_PLACEHOLDER,
            CLAUDE_SETTINGS_PLACEHOLDER,
            CLAUDE_AGENTS_PLACEHOLDER,
            CLAUDE_MCP_CONFIG_PLACEHOLDER,
        )
    ):
        context_path = _phase_loop_context_path(log_path, spec.prompt_bundle.render_context())
        if context_path is None:
            return spec.command
        bundle_paths = _claude_bundle_paths(spec, log_path)
        if bundle_paths is None:
            return spec.command
        resolved: list[str] = []
        for part in spec.command:
            resolved.append(
                part.replace(
                    CLAUDE_CONTEXT_PLACEHOLDER,
                    _claude_context_prompt(context_path, spec.claude_execution_mode or "solo"),
                )
                .replace(CLAUDE_PLUGIN_DIR_PLACEHOLDER, bundle_paths["plugin_dir"])
                .replace(CLAUDE_SETTINGS_PLACEHOLDER, bundle_paths["settings_path"])
                .replace(CLAUDE_AGENTS_PLACEHOLDER, bundle_paths["agents_json"])
                .replace(CLAUDE_MCP_CONFIG_PLACEHOLDER, bundle_paths["mcp_config_path"])
            )
        return resolved
    if spec.executor == "gemini" and GEMINI_CONTEXT_PLACEHOLDER in " ".join(spec.command):
        # IF-0-SANDBOX-1: a `review` action carries the repo behind the stage
        # placeholder — materialize a gitignore-aware COPY and point --add-dir at it
        # so the write-capable agy leg can never mutate the reviewed tree. Non-review
        # actions keep the live repo path unchanged.
        staged_command = _resolve_review_stage(
            spec.command, GEMINI_REVIEW_STAGE_PREFIX, log_path, dry_run=dry_run, materialized=materialized
        )
        repo_path = _command_repo_path(staged_command, "--add-dir")
        if repo_path is None:
            return staged_command
        context_path = _gemini_workspace_context_path(repo_path, log_path, spec.prompt_bundle.render_context())
        if context_path is None:
            return staged_command
        _copy_skill_references(spec, context_path)
        command = [part.replace(GEMINI_CONTEXT_PLACEHOLDER, context_path) for part in staged_command]
        mirror_root = str(Path(context_path).parent)
        if mirror_root != str(repo_path) and mirror_root not in command:
            # agy --add-dir is repeatable (one dir each), so add the context mirror dir
            # as its own flag immediately before the positional `-p` prompt (always
            # present in a built gemini/agy command) rather than comma-appending.
            insert_at = command.index("-p")
            command[insert_at:insert_at] = ["--add-dir", mirror_root]
        return command
    if spec.executor == "grok" and GROK_CONTEXT_PLACEHOLDER in " ".join(spec.command):
        # GROKEXEC: materialize the run-local context.md and substitute the pointer,
        # mirroring opencode/pi. grok reads the absolute path under `--cwd` (no
        # gemini-style --add-dir mirror dir). Without this branch the placeholder is
        # never replaced and grok is told to read a literal `__PHASE_LOOP_CONTEXT_FILE__`.
        context_path = _phase_loop_context_path(log_path, spec.prompt_bundle.render_context())
        if context_path is None:
            return spec.command
        _copy_skill_references(spec, context_path)
        return [part.replace(GROK_CONTEXT_PLACEHOLDER, context_path) for part in spec.command]
    if spec.executor == "opencode" and OPENCODE_CONTEXT_PLACEHOLDER in " ".join(spec.command):
        context_path = _phase_loop_context_path(log_path, spec.prompt_bundle.render_context())
        if context_path is None:
            return spec.command
        _copy_skill_references(spec, context_path)
        return [part.replace(OPENCODE_CONTEXT_PLACEHOLDER, context_path) for part in spec.command]
    if spec.executor == "pi" and PI_CONTEXT_PLACEHOLDER in " ".join(spec.command):
        context_path = _phase_loop_context_path(log_path, spec.prompt_bundle.render_context())
        if context_path is None:
            return spec.command
        return [part.replace(PI_CONTEXT_PLACEHOLDER, context_path) for part in spec.command]
    if spec.executor == "command" and COMMAND_CONTEXT_PLACEHOLDER in " ".join(spec.command):
        context_path = _phase_loop_context_path(log_path, spec.prompt_bundle.render_context())
        if context_path is None:
            return spec.command
        _copy_skill_references(spec, context_path)
        return [part.replace(COMMAND_CONTEXT_PLACEHOLDER, context_path) for part in spec.command]
    return spec.command


def _command_repo_path(command: list[str], flag: str) -> Path | None:
    try:
        include_idx = command.index(flag) + 1
    except ValueError:
        return None
    raw = command[include_idx].split(",", 1)[0].strip()
    return Path(raw) if raw else None


def _copy_skill_references(spec: LaunchSpec, context_path: str) -> None:
    """Copy the pack skills' linked references/ beside a context-file launch's context.md.

    agent-harness#1358: `_skill_bodies` inlines only SKILL.md and tells the adapter
    these copies sit under `skills/<skill>/references/` next to the context file.
    """
    materialize_skill_references(
        context_dir=Path(context_path).parent,
        prompt_bundle=spec.prompt_bundle,
    )


def _gemini_workspace_context_path(repo: Path, log_path: Path | None, context_text: str) -> str | None:
    if log_path is None:
        return None
    run_slug = log_path.parent.name
    target = Path.home() / ".gemini" / "tmp" / repo.name / "phase-loop" / run_slug / "context.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(context_text.rstrip() + "\n", encoding="utf-8")
    return str(target)


def _phase_loop_context_path(log_path: Path | None, context_text: str) -> str | None:
    if log_path is None:
        return None
    target = log_path.parent / "context.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(context_text.rstrip() + "\n", encoding="utf-8")
    return str(target)


def _claude_bundle_paths(spec: LaunchSpec, log_path: Path | None) -> dict[str, str] | None:
    if log_path is None or spec.wrapped_cwd is None:
        return None
    run_root = log_path.parent
    inventory = materialize_claude_plugin_bundle(
        repo=Path(spec.wrapped_cwd),
        run_root=run_root,
        prompt_bundle=spec.prompt_bundle,
    )
    if not inventory:
        return None
    agents_path = Path(str(inventory["agents_path"]))
    agents_json = json.dumps(_loads_strict(agents_path.read_text(encoding="utf-8")), separators=(",", ":"), allow_nan=False)
    return {
        "plugin_dir": str(inventory["plugin_dir"]),
        "settings_path": str(inventory["settings_path"]),
        "agents_json": agents_json,
        "mcp_config_path": str(inventory["mcp_config_path"]),
    }


def _claude_context_prompt(context_path: str, execution_mode: str = "solo") -> str:
    if execution_mode == "solo":
        collaboration_guidance = (
            "ignore any embedded workflow step that asks for delegation, teams, advisor review, "
            "user questions, worktree entry, plan-mode approval, or slash-command reentry such as "
            "`/clear`, `/claude-plan-phase`, or `/claude-execute-phase`. Work solo inside the provided workspace."
        )
    else:
        collaboration_guidance = (
            f"the selected Claude execution mode is `{execution_mode}`. Native subagents, task lists, "
            "teammate messaging, and team/worktree coordination may be used only within the command-line "
            "tool allowlist and the generated TEAMGOV/task-ledger artifacts. Cross-harness delegation must "
            "still be reduced into the typed phase-loop delegation request contract."
        )
    return (
        f"Read the workflow command at the top of `{context_path}` first, then follow that file exactly. "
        f"This is a non-interactive phase-loop adapter launch: {collaboration_guidance} "
        "Write only repo-local phase artifacts or phase-owned files, never "
        "`~/.claude/**` reflection/handoff files or `.phase-loop/` or legacy `.codex/phase-loop/` runner artifacts. Run the applicable checks "
        "and finish by printing exactly one shared automation closeout that uses these keys: "
        "`status`, `next_skill`, `next_command`, `human_required`, `blocker_class`, `blocker_summary`, "
        "`required_human_inputs`, and `verification_status`."
    )


def _normalize_claude_output_text(text: str) -> str:
    if not text or _has_canonical_shared_automation_fields(text):
        return text
    legacy_fields = _legacy_claude_automation_fields(text)
    if not legacy_fields or not _should_normalize_legacy_claude_closeout(legacy_fields):
        return text
    normalized = _legacy_claude_shared_automation_lines(legacy_fields)
    if not normalized:
        return text
    return "Normalized shared automation closeout:\n" + "\n".join(normalized) + "\n\nOriginal child output:\n" + text.rstrip() + "\n"


def _has_canonical_shared_automation_fields(text: str) -> bool:
    text = _last_automation_scope(text)
    required = (
        "status",
        "next_skill",
        "next_command",
        "human_required",
        "blocker_class",
        "blocker_summary",
        "verification_status",
    )
    if not all(re.search(rf"^\s*{re.escape(key)}:\s*.+$", text, re.MULTILINE) for key in required):
        return False
    status_match = re.search(r"^\s*status:\s*(.+?)\s*$", text, re.MULTILINE)
    verification_match = re.search(r"^\s*verification_status:\s*(.+?)\s*$", text, re.MULTILINE)
    if status_match is None or verification_match is None:
        return False
    status = status_match.group(1).strip().strip("'\"").lower()
    verification_status = verification_match.group(1).strip().strip("'\"").lower()
    if status == "executed" and verification_status == "passed" and re.search(
        r"^\s*(?:next_skill|next_command):\s*.*phase-loop.*$", text, re.MULTILINE
    ):
        return False
    return status in {"unplanned", "planned", "executing", "executed", "awaiting_phase_closeout", "complete", "blocked", "unknown"} and verification_status in {"not_run", "passed", "failed", "blocked"}


def _legacy_claude_automation_fields(text: str) -> dict[str, str]:
    text = _last_automation_scope(text)
    fields: dict[str, str] = {}
    for key in ("status", "skill", "next_skill", "phase", "phase_id", "next_phase", "next_command", "verification_status"):
        match = re.search(rf"^\s*{re.escape(key)}:\s*(.+?)\s*$", text, re.MULTILINE)
        if match:
            fields[key] = match.group(1).strip().strip("'\"")
    return fields


def _last_automation_scope(text: str) -> str:
    matches = list(re.finditer(r"(?m)^(?P<indent>[ \t]*)automation:\s*$", text))
    if not matches:
        return text
    match = matches[-1]
    base_indent = len(match.group("indent"))
    selected: list[str] = []
    for index, line in enumerate(text[match.start() :].splitlines()):
        if index == 0 or not line.strip():
            selected.append(line)
            continue
        indent = len(line) - len(line.lstrip())
        if indent > base_indent:
            selected.append(line)
            continue
        break
    return "\n".join(selected)


def _should_normalize_legacy_claude_closeout(fields: dict[str, str]) -> bool:
    if fields.get("skill") or fields.get("next_phase"):
        return True
    raw_status = fields.get("status", "").strip().lower()
    if raw_status in {"planned", "executed", "complete"}:
        return bool(fields.get("verification_status") or fields.get("next_command"))
    if raw_status in {
        "success",
        "ok",
        "pass",
        "passed",
        "done",
        "completed",
        "cleared",
        "ready_for_closeout",
        "repaired",
        "error",
        "failure",
        "fail",
    }:
        return bool(fields.get("verification_status") or fields.get("next_command"))
    if raw_status.endswith("_complete"):
        return bool(fields.get("verification_status") or fields.get("next_command"))
    return False


def _legacy_claude_shared_automation_lines(fields: dict[str, str]) -> list[str]:
    skill = fields.get("skill", "").strip() or fields.get("next_skill", "").strip()
    next_phase = fields.get("next_phase", "").strip()
    next_command = fields.get("next_command", "none").strip() or "none"
    verification_status = _canonical_verification_status(fields.get("verification_status", "not_run"))
    status = _canonical_phase_status(
        raw_status=fields.get("status", ""),
        skill=skill,
        next_phase=next_phase,
        next_command=next_command,
        verification_status=verification_status,
    )
    next_skill = _legacy_next_skill(next_command)

    blocker_summary = "none"
    blocker_class = "none"
    if status == "blocked":
        blocker_class = "repeated_verification_failure"
        blocker_summary = _legacy_blocker_summary(next_phase) or (
            "Legacy Claude closeout reported a blocked outcome without the shared blocker metadata."
        )

    return [
        "automation:",
        f"  status: {status}",
        f"  next_skill: {next_skill}",
        f"  next_command: {next_command}",
        "  human_required: false",
        f"  blocker_class: {blocker_class}",
        f"  blocker_summary: {blocker_summary}",
        "  required_human_inputs: []",
        f"  verification_status: {verification_status}",
    ]


def _legacy_next_skill(next_command: str) -> str:
    if next_command == "none":
        return "none"
    if next_command.startswith("/"):
        return next_command[1:].split()[0]
    return next_command.split()[0] if next_command.strip() else "none"


def _legacy_blocker_summary(next_phase: str) -> str:
    blocked_marker = " - blocked:"
    if blocked_marker not in next_phase.lower():
        return ""
    prefix, _sep, suffix = next_phase.partition(" - ")
    details = suffix.split(":", 1)[1].strip() if ":" in suffix else suffix.strip()
    if prefix and details:
        return f"{prefix.strip()} blocked: {details}"
    return details


def _canonical_verification_status(raw_status: str) -> str:
    lowered = raw_status.strip().lower()
    first_token = re.split(r"[\s:;,\-—–]+", lowered, maxsplit=1)[0] if lowered else ""
    if lowered in {"passed", "not_run", "failed", "blocked"}:
        return lowered
    if first_token in {"passed", "success", "ok", "pass"}:
        return "passed"
    if first_token in {"partial", "limited", "skipped"}:
        return "passed"
    if lowered.startswith("plan-only") or first_token in {"plan", "evidence_checked", "evidence-checked"}:
        return "passed"
    if first_token in {"not_run", "not-run", "notrun"}:
        return "not_run"
    if first_token in {"failed", "error", "failure", "fail"}:
        return "failed"
    if first_token == "blocked":
        return "blocked"
    if lowered in {"success", "ok", "pass"}:
        return "passed"
    if lowered in {"error", "failure", "fail"}:
        return "failed"
    return "not_run"


def _canonical_phase_status(
    *,
    raw_status: str,
    skill: str,
    next_phase: str,
    next_command: str,
    verification_status: str,
) -> str:
    lowered = raw_status.strip().lower()
    next_phase_lower = next_phase.lower()
    next_command_lower = next_command.lower()

    if lowered in {"unplanned", "planned", "executing", "executed", "awaiting_phase_closeout", "complete", "blocked", "unknown"}:
        if lowered == "complete" and verification_status == "passed" and _looks_like_phase_plan_next_command(next_command_lower):
            return "planned"
        if lowered == "executed" and verification_status == "passed" and (
            skill.endswith("phase-loop") or "phase-loop" in next_command_lower
        ):
            return "complete"
        return lowered
    if lowered in {"error", "failure", "fail"}:
        return "blocked"
    if "blocked" in next_phase_lower:
        return "blocked"
    if lowered in {"cleared", "ready_for_closeout"}:
        return "complete" if verification_status == "passed" else "blocked"
    if lowered in {"success", "ok", "pass", "passed", "done", "completed"}:
        if lowered != "completed" and skill.endswith("execute-phase") and _looks_like_phase_plan_next_command(next_command_lower):
            return "planned"
        if verification_status != "passed":
            return "blocked"
        if (
            "execution ready" in next_phase_lower
            or skill.endswith("plan-phase")
            or (
                lowered != "completed"
                and skill.endswith("execute-phase")
                and _looks_like_phase_plan_next_command(next_command_lower)
            )
        ):
            return "planned"
        if (
            "roadmap complete" in next_phase_lower
            or "planning ready" in next_phase_lower
            or skill.endswith("phase-roadmap-builder")
            or skill.endswith("phase-loop")
            or "phase-roadmap-builder" in next_command_lower
            or "phase-loop" in next_command_lower
            or next_command_lower == "none"
            or skill.endswith("execute-phase")
        ):
            return "complete"
        return "executed"
    if lowered.endswith("_complete"):
        return "complete" if verification_status == "passed" else "blocked"
    if lowered == "repaired":
        if verification_status != "passed":
            return "blocked"
        if next_command_lower == "none" or "roadmap complete" in next_phase_lower:
            return "complete"
        return "executed"
    if skill.endswith("plan-phase"):
        return "planned" if verification_status == "passed" else "blocked"
    if skill.endswith("execute-phase"):
        if verification_status == "passed" and (
            "roadmap complete" in next_phase_lower
            or "planning ready" in next_phase_lower
            or next_command_lower == "none"
        ):
            return "complete"
        return "executed" if verification_status == "passed" else "blocked"
    return "executed" if verification_status == "passed" else "blocked"


def _looks_like_phase_plan_next_command(next_command_lower: str) -> bool:
    return "phase-plan" in next_command_lower and "execute-phase" in next_command_lower


def _result_with_spec(result: LaunchResult, spec: LaunchSpec) -> LaunchResult:
    return LaunchResult(
        command=result.command,
        returncode=result.returncode,
        output=result.output,
        dry_run=result.dry_run,
        log_path=result.log_path,
        heartbeat_path=result.heartbeat_path,
        terminal_path=result.terminal_path,
        heartbeat_summary=result.heartbeat_summary,
        executor=spec.executor,
        injection_mode=spec.delivery_mode,
        context_sha256=spec.injection_metadata.context_sha256,
        expected_skill_pack=spec.injection_metadata.expected_skill_pack,
        available=spec.available and result.available,
        dry_run_only=spec.dry_run_only,
        unavailable_reason=result.unavailable_reason or spec.reason,
        live_proof_gate=spec.live_proof_gate,
        promotion_status=spec.promotion_status,
        promotion_requirements=spec.promotion_requirements,
        auth_preflight_mode=spec.auth_preflight_mode,
        auth_preflight_probes=spec.auth_preflight_probes,
        timeout_posture=spec.timeout_posture,
        output_capture_format=spec.output_capture_format,
        terminal_summary_artifact=spec.terminal_summary_artifact,
        permission_posture=spec.permission_posture,
        selected_agent=spec.selected_agent,
        selected_model=spec.selected_model,
        requested_effort=spec.requested_effort or spec.selected_effort,
        policy_effort=spec.policy_effort or spec.selected_effort,
        effective_effort=(
            spec.effective_effort
            if spec.effective_effort is not None
            or (not spec.available and spec.unavailable_blocker_class is not None)
            else _adapter_effective_effort(
                spec.executor, spec.selected_model, spec.selected_effort
            )
        ),
        selected_variant=spec.selected_variant,
        process_pid=result.process_pid,
        process_group_id=result.process_group_id,
        started_at=result.started_at,
        finished_at=result.finished_at,
        timed_out=result.timed_out,
        interrupted=result.interrupted,
        stalled=result.stalled,
        drain_incomplete=result.drain_incomplete,
        claude_route=spec.claude_route,
        claude_route_warnings=spec.claude_route_warnings,
        claude_route_result=result.claude_route_result,
        cleanup_evidence=result.cleanup_evidence,
        supervisor_receipt=result.supervisor_receipt,
        changed_paths=result.changed_paths,
        codex_turn_completion=result.codex_turn_completion,
        codex_final_message=result.codex_final_message,
        jevdrill_execution_run=result.jevdrill_execution_run,
        jevdrill_usage=result.jevdrill_usage,
        executor_input_manifest=result.executor_input_manifest,
        jevdrill_protocol_diagnostics=result.jevdrill_protocol_diagnostics,
        failure_category=result.failure_category,
        retry_after_seconds=result.retry_after_seconds,
    )


def _worktree_change_snapshot(
    cwd: str | Path | None,
) -> tuple[str, str, str, str, tuple[str, ...]] | None:
    if cwd is None:
        return None
    if _native_windows():
        # host_git's trusted-helper resolution is POSIX-only (no PATHEXT, uid and mode
        # bits). Changed paths stay unknown on native Windows, which _with_changed_paths
        # already treats as no claim.
        return None
    root = Path(cwd)
    if not root.is_dir():
        return None
    from .review_stage import host_git
    status = host_git(root, "status", "--porcelain=v1", "--untracked-files=all", "-z",
        capture_output=True,
        check=False,
    )
    head = host_git(root, "rev-parse", "HEAD",
        capture_output=True,
        check=False,
    )
    index_diff = host_git(root, "diff", "--cached", "--binary", "--full-index",
        capture_output=True,
        check=False,
    )
    worktree_diff = host_git(root, "diff", "--binary", "--full-index",
        capture_output=True,
        check=False,
    )
    untracked = host_git(root, "ls-files", "--others", "--exclude-standard", "-z",
        capture_output=True,
        check=False,
    )
    if any(command.returncode != 0 for command in (status, head, index_diff, worktree_diff, untracked)):
        return None

    paths: set[str] = set()
    records = status.stdout.split(b"\0")
    index = 0
    while index < len(records) - 1:
        record = records[index]
        index += 1
        if len(record) < 4 or record[2:3] != b" ":
            return None
        status_code = record[:2]
        paths.add(os.fsdecode(record[3:]))
        if b"R" in status_code or b"C" in status_code:
            if index >= len(records) - 1:
                return None
            paths.add(os.fsdecode(records[index]))
            index += 1

    untracked_digest = hashlib.sha256()
    for raw_path in (path for path in untracked.stdout.split(b"\0") if path):
        path = root / os.fsdecode(raw_path)
        untracked_digest.update(raw_path)
        try:
            if path.is_symlink():
                untracked_digest.update(b"symlink\0")
                untracked_digest.update(os.fsencode(os.readlink(path)))
            elif path.is_file():
                untracked_digest.update(b"file\0")
                untracked_digest.update(path.read_bytes())
            else:
                untracked_digest.update(f"special:{path.lstat().st_mode}".encode("ascii"))
        except OSError:
            return None

    return (
        os.fsdecode(head.stdout).strip(),
        hashlib.sha256(index_diff.stdout).hexdigest(),
        hashlib.sha256(worktree_diff.stdout).hexdigest(),
        untracked_digest.hexdigest(),
        tuple(sorted(paths)),
    )


def _with_changed_paths(
    result: LaunchResult,
    before: tuple[str, str, str, str, tuple[str, ...]] | None,
    cwd: str | Path | None,
) -> LaunchResult:
    after = _worktree_change_snapshot(cwd)
    if before is None or after is None:
        return result
    before_head, _before_index, _before_worktree, _before_untracked, before_paths = before
    after_head, _after_index, _after_worktree, _after_untracked, after_paths = after
    if before == after:
        return replace(result, changed_paths=())
    paths = set(before_paths) | set(after_paths)
    if before_head != after_head:
        from .review_stage import host_git
        committed = host_git(
            Path(cwd), "diff", "--name-only", f"{before_head}..{after_head}",
            capture_output=True,
            text=True,
            check=False,
        )
        if committed.returncode == 0:
            paths.update(path for path in committed.stdout.splitlines() if path)
    return replace(result, changed_paths=tuple(sorted(paths)))


class _JsonPairs(list):
    pass


def _unique_object(value):
    if not isinstance(value, _JsonPairs):
        raise ValueError("Expected object")
    result = {}
    for key, item in value:
        if key in result:
            raise ValueError("Duplicate authoritative key")
        result[key] = item
    return result


class _CodexUsageCollector:
    METHOD = "codex_exec_jsonl_0_159_2_v2"
    MAX_RECORD = 1024 * 1024
    METRICS = {"input_tokens": "input_tokens", "output_tokens": "output_tokens",
               "cached_input_tokens": "cached_input_tokens", "reasoning_tokens": "reasoning_output_tokens"}
    EVENTS = {"thread.started", "turn.started", "turn.completed", "turn.failed", "error",
              "item.started", "item.updated", "item.completed"}
    ITEMS = {"agent_message", "reasoning", "command_execution", "file_change", "mcp_tool_call",
             "web_search", "todo_list", "error", "collab_tool_call"}

    def __init__(self):
        self.invalid = False
        self.stage = 0
        self.snapshot = None
        self.failure_reason = None
        self.event_counts = {}
        self.item_counts = {}

    def invalidate(self, reason):
        if not self.invalid:
            self.failure_reason = reason
        self.invalid = True

    def diagnostics(self):
        reason = self.failure_reason if self.invalid else (
            "incomplete_terminal" if self.stage != 3 or not self.snapshot else
            "zero_default" if not any(self.snapshot.values()) else None)
        return {"capture": "enabled", "reason": reason, "usage_valid": self.receipt() is not None,
                "stage": self.stage, "count_scope": "through_first_rejection",
                "event_counts": dict(self.event_counts), "item_counts": dict(self.item_counts)}

    @staticmethod
    def _count(counts, value, allowed):
        category = value if type(value) is str and value in allowed else "unknown"
        counts[category] = min(2**53-1, counts.get(category, 0) + 1)

    def observe(self, line):
        if self.invalid or not line.strip():
            return
        reason = "malformed_record"
        try:
            if len(line.encode()) > self.MAX_RECORD:
                reason = "oversized_record"
                raise ValueError("Oversized record")
            def reject_constant(_):
                raise ValueError("Non-finite number")
            def finite_float(raw):
                import math
                number = float(raw)
                if not math.isfinite(number):
                    raise ValueError("Non-finite number")
                return number
            _check_json_depth(line)
            event = _unique_object(json.loads(line, object_pairs_hook=_JsonPairs,
                parse_constant=reject_constant, parse_float=finite_float))
            kind = event.get("type")
            self._count(self.event_counts, kind, self.EVENTS)
            reason = "unsupported_event_sequence"
            if kind == "thread.started" and self.stage == 0:
                reason = "invalid_thread_identity"
                if set(event) != {"type", "thread_id"} or not isinstance(event["thread_id"], str) or not event["thread_id"]:
                    raise ValueError("Thread identity missing")
                self.stage = 1
            elif kind == "turn.started" and self.stage == 1 and set(event) == {"type"}:
                self.stage = 2
            elif kind == "turn.completed" and self.stage == 2 and set(event) == {"type", "usage"}:
                reason = "unclassifiable_usage"
                usage = _unique_object(event["usage"])
                if not usage or not set(usage) <= {*self.METRICS.values(), "cache_write_input_tokens"}:
                    raise ValueError("Unclassifiable usage")
                if any(type(v) is not int or not 0 <= v <= 2**53-1 for v in usage.values()):
                    reason = "invalid_counter"
                    raise ValueError("Invalid counter")
                for subset, parent in (("cached_input_tokens", "input_tokens"), ("reasoning_output_tokens", "output_tokens")):
                    if subset in usage and (parent not in usage or usage[subset] > usage[parent]):
                        reason = "invalid_subset"
                        raise ValueError("Invalid subset")
                self.snapshot = usage
                self.stage = 3
            elif kind in {"item.started", "item.updated", "item.completed"}:
                reason = "invalid_item"
                if set(event) != {"type", "item"} or not isinstance(event["item"], _JsonPairs):
                    raise ValueError("Invalid item")
                types = [v for k, v in event["item"] if k == "type"]
                self._count(self.item_counts, types[0] if len(types) == 1 else None, self.ITEMS)
                reason = "ambiguous_item_or_collaboration"
                if len(types) != 1 or types[0] not in {"agent_message", "reasoning", "command_execution",
                        "file_change", "mcp_tool_call", "web_search", "todo_list", "error"}:
                    raise ValueError("Ambiguous item or collaboration")
                if types[0] == "error":
                    reason = "ambiguous_error_attribution"
                    messages = [v for k, v in event["item"] if k == "message"]
                    if len(messages) == 1 and isinstance(messages[0], str):
                        if messages[0].startswith("model rerouted: "):
                            reason = "model_rerouted"
                        elif messages[0].startswith("in-process app-server event stream lagged; dropped "):
                            reason = "announced_event_loss"
                    if len(messages) != 1 or not isinstance(messages[0], str) or messages[0].startswith((
                            "model rerouted: ", "in-process app-server event stream lagged; dropped ")):
                        raise ValueError("Ambiguous attribution or dropped events")
                if self.stage == 1 and kind == "item.completed" and types[0] == "error":
                    reason = "invalid_startup_warning"
                    warning = _unique_object(event["item"])
                    if (set(warning) != {"id", "type", "message"}
                            or any(not isinstance(warning[key], str) or not warning[key]
                                   for key in ("id", "message"))):
                        raise ValueError("Invalid startup warning")
                elif self.stage != 2:
                    reason = "unsupported_event_sequence"
                    raise ValueError("Item outside active turn")
            else:
                # Fatal, failed and serialization-substitute events cannot prove usage.
                raise ValueError("Unsupported event sequence")
        except (ValueError, TypeError, OverflowError, RecursionError):
            self.invalidate(reason)

    def receipt(self):
        if self.invalid or self.stage != 3 or not self.snapshot or not any(self.snapshot.values()):
            return None
        measurements = []
        for metric, key in self.METRICS.items():
            parent = "input_tokens" if metric == "cached_input_tokens" else "output_tokens" if metric == "reasoning_tokens" else None
            measurements.append({"metric_id": metric, "metric_version": "1", "source": "host",
                "method": self.METHOD, "scope": "run", "counting_semantics": "subset" if parent else "disjoint",
                "parent_metric_id": parent, "measurement_value": {"kind": "known", "unit": "tokens", "value": self.snapshot[key]}
                if key in self.snapshot else {"kind": "unknown", "reason": "not_reported"}})
        return {"kind": "usage", "measurements": measurements}


def _codex_usage_version(executable, env, cwd, timeout):
    # JEVHOST S2 [B4]: an owned launch, through the same seam and role as the executor
    # start, and only after ``dependency.validate_command`` admitted ``executable``.
    # Files avoid a wrapper descendant holding a PIPE open after the probe exits.
    from . import panel_invoker

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = panel_invoker.launch_owned(
                [executable, "--version"], role=panel_invoker.SeatLaunchRole.EXECUTOR_TRUSTED,
                profile=panel_invoker.SeatProfile(env=env), stdin=subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=True, env=env, cwd=cwd)
        except OSError:
            return False
        try:
            process.wait(timeout=timeout)
            out.seek(0)
            return process.returncode == 0 and out.read(128).strip() == b"codex-cli 0.159.2"
        except subprocess.TimeoutExpired:
            return False
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait(timeout=1)


def _read_proc_stat_fields(path: Path) -> list[str] | None:
    try:
        stat_text = path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    rparen = stat_text.rfind(")")
    if rparen < 0:
        return None
    fields = stat_text[rparen + 2:].split()
    return fields if len(fields) >= 3 else None


def _waitid_nowait_darwin(pid: int) -> bool | None:
    """Non-reaping ``waitid(P_PID, pid, &siginfo, WEXITED|WNOHANG|WNOWAIT)`` via libc
    for macOS Python 3.12 where ``os.waitid`` is not exposed in stdlib."""
    import ctypes

    try:
        libc = ctypes.CDLL(None)
        waitid = libc.waitid
    except (OSError, AttributeError):
        return None
    waitid.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
    waitid.restype = ctypes.c_int
    siginfo = ctypes.create_string_buffer(256)
    # Darwin sys/wait.h: P_PID=1, WNOHANG=0x01, WEXITED=0x04, WNOWAIT=0x20.
    if waitid(1, pid, siginfo, 0x01 | 0x04 | 0x20) != 0:
        return None
    si_signo = ctypes.c_int.from_buffer(siginfo).value
    return si_signo != 0


def _proc_pid_is_live(proc_root: Path, pid_str: str) -> bool | None:
    """Return True if ``pid_str`` has any live (non-zombie/non-dead) main or worker
    thread under ``proc_root``, False if all threads are dead/zombie, or None if
    unreadable."""
    fields = _read_proc_stat_fields(proc_root / pid_str / "stat")
    if fields is None:
        return None
    if fields[0] not in {"Z", "X", "x"}:
        return True
    # A multi-threaded process whose main thread called pthread_exit() reports state "Z"
    # at /proc/<pid>/stat while worker threads stay alive under task/.
    task_dir = proc_root / pid_str / "task"
    try:
        task_entries = list(os.scandir(task_dir))
    except OSError:
        return False
    for task in task_entries:
        if not task.name.isdigit():
            continue
        task_fields = _read_proc_stat_fields(task_dir / task.name / "stat")
        if task_fields is not None and task_fields[0] not in {"Z", "X", "x"}:
            return True
    return False


def _waitid_nowait(pid: int) -> bool | None:
    """Return True if child ``pid`` has exited without reaping it, False if still live,
    or None if non-reaping inspection is unavailable."""
    if hasattr(os, "waitid") and hasattr(os, "WNOWAIT"):
        try:
            info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return None
        except OSError:
            pass
        else:
            return info is not None
    if sys.platform == "darwin":
        return _waitid_nowait_darwin(pid)
    if sys.platform.startswith("linux"):
        live = _proc_pid_is_live(Path("/proc"), str(pid))
        if live is not None:
            return not live
    return None


def _child_exited_no_reap(process: Any) -> tuple[bool, bool]:
    """Return ``(exited, leader_unreaped)`` without reaping whenever non-reaping
    inspection is available, keeping the child's PID/PGID pinned through cleanup."""
    if getattr(process, "returncode", None) is not None:
        return True, False
    poll_fn = getattr(type(process), "poll", None)
    if (
        getattr(poll_fn, "__module__", None) == "subprocess"
        and isinstance(getattr(process, "pid", None), int)
    ):
        waited = _waitid_nowait(process.pid)
        if waited is not None:
            return waited, waited
    return process.poll() is not None, False


def _make_fd_poller(fd: int):
    if hasattr(select, "poll"):
        poller = select.poll()
        poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        return poller
    return None


def _fd_ready(fd: int, poller, timeout_s: float = 0.05) -> bool:
    if poller is not None:
        return bool(poller.poll(int(timeout_s * 1000)))
    return bool(select.select([fd], [], [], timeout_s)[0])


def _pipe_writers_closed(pipe) -> bool:
    """Return True when the pipe's write end has closed (``POLLHUP``), independent of
    whether the reader thread has finished draining buffered bytes."""
    if pipe is None or not hasattr(select, "poll") or not hasattr(pipe, "fileno"):
        return False
    try:
        fd = pipe.fileno()
        poller = select.poll()
        poller.register(fd, select.POLLHUP)
        events = poller.poll(0)
    except (OSError, ValueError):
        return False
    return any(bool(ev & select.POLLHUP) for _, ev in events)


_DARWIN_CTL_KERN = 1
_DARWIN_KERN_PROC = 14
_DARWIN_KERN_PROC_PGRP = 2
_DARWIN_KINFO_PROC_SIZE = 648
_DARWIN_KINFO_P_STAT_OFFSET = 36
_DARWIN_KINFO_P_PID_OFFSET = 40
_DARWIN_SZOMB = 5


def _live_pgid_members_exist_darwin(pgid: int, *, leader_pid: int | None) -> bool | None:
    """Enumerate all members of ``pgid`` on 64-bit Darwin via ``sysctl(KERN_PROC_PGRP)``
    (Consiliency/agent-harness#2392). Returns ``True`` if any non-zombie member
    (excluding ``leader_pid``) exists, ``False`` on a complete scan with no live members,
    or ``None`` if inspection is unavailable or cannot confirm completeness."""
    import ctypes

    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        sysctl = libc.sysctl
    except (OSError, AttributeError):
        return None
    sysctl.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p,
        ctypes.c_size_t,
    ]
    sysctl.restype = ctypes.c_int

    mib = (ctypes.c_int * 4)(
        _DARWIN_CTL_KERN,
        _DARWIN_KERN_PROC,
        _DARWIN_KERN_PROC_PGRP,
        pgid,
    )
    buf_len = 0
    for _ in range(4):
        needed = ctypes.c_size_t(0)
        ctypes.set_errno(0)
        if sysctl(mib, 4, None, ctypes.byref(needed), None, 0) != 0:
            return None
        needed_aligned = (
            (needed.value + _DARWIN_KINFO_PROC_SIZE - 1) // _DARWIN_KINFO_PROC_SIZE
        ) * _DARWIN_KINFO_PROC_SIZE
        candidate_len = max(
            needed_aligned + 8 * _DARWIN_KINFO_PROC_SIZE,
            16 * _DARWIN_KINFO_PROC_SIZE,
        )
        buf_len = max(buf_len * 2, candidate_len) if buf_len else candidate_len
        buf = ctypes.create_string_buffer(buf_len)
        out_len = ctypes.c_size_t(buf_len)
        ctypes.set_errno(0)
        rc = sysctl(mib, 4, buf, ctypes.byref(out_len), None, 0)
        err = ctypes.get_errno()
        if rc != 0:
            if err == errno.ENOMEM:
                continue
            return None
        if out_len.value >= buf_len:
            continue
        if out_len.value % _DARWIN_KINFO_PROC_SIZE != 0:
            return None
        for offset in range(0, out_len.value, _DARWIN_KINFO_PROC_SIZE):
            pid = ctypes.c_int32.from_buffer(buf, offset + _DARWIN_KINFO_P_PID_OFFSET).value
            p_stat = ctypes.c_uint8.from_buffer(buf, offset + _DARWIN_KINFO_P_STAT_OFFSET).value
            if leader_pid is not None and pid == leader_pid:
                continue
            if p_stat != _DARWIN_SZOMB:
                return True
        return False
    return None


def _live_pgid_members_exist(pgid: int, *, leader_pid: int | None) -> bool | None:
    """Return whether any live (non-zombie/non-dead) process or thread (optionally
    excluding ``leader_pid``) belongs to ``pgid``, or ``None`` when host inspection
    is unavailable."""
    if sys.platform == "darwin":
        return _live_pgid_members_exist_darwin(pgid, leader_pid=leader_pid)
    if not sys.platform.startswith("linux"):
        return None
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return None
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return None

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if leader_pid is not None and pid == leader_pid:
            continue
        fields = _read_proc_stat_fields(proc_root / entry.name / "stat")
        if fields is None:
            continue
        state = fields[0]
        try:
            proc_pgid = int(fields[2])
        except ValueError:
            continue
        if proc_pgid != pgid:
            continue
        if _proc_pid_is_live(proc_root, entry.name) is True:
            return True
    return False


def _read_usage_lines(pipe, line_queue, name, stop, eof_event=None):
    pending = b""
    def emit(raw):
        try:
            rendered = raw.decode("utf-8")
        except UnicodeError:
            line_queue.put((name, "error", None))
            rendered = raw.decode("utf-8", errors="replace")
        line_queue.put((name, "data", rendered))
    try:
        fd = pipe.fileno()
        os.set_blocking(fd, False)
        poller = _make_fd_poller(fd)
        while not stop.is_set():
            if not _fd_ready(fd, poller, 0.05):
                continue
            try:
                raw = os.read(fd, 65536)
            except BlockingIOError:
                continue
            if not raw:
                if pending:
                    emit(pending)
                if eof_event is not None:
                    eof_event.set()
                line_queue.put((name, "eof", None))
                return
            pending += raw
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                emit(line + b"\n")
            if len(pending) > _CodexUsageCollector.MAX_RECORD:
                line_queue.put((name, "error", None))
                emit(pending)
                pending = b""
    except (OSError, ValueError):
        line_queue.put((name, "error", None))


def _read_lines(
    stdout,
    line_queue: Queue[str | None],
    stop: threading.Event | None = None,
    eof_event: threading.Event | None = None,
) -> None:
    if stop is not None and sys.platform != "win32" and hasattr(stdout, "fileno"):
        encoding = getattr(stdout, "encoding", None) or "utf-8"
        decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        fragments: list[str] = []
        trailing_cr = False
        eof_reached = False

        def feed(chunk: str, *, final: bool = False) -> None:
            nonlocal trailing_cr
            if trailing_cr:
                if chunk.startswith("\n"):
                    line_queue.put("".join(fragments) + "\n")
                    fragments.clear()
                    chunk = chunk[1:]
                    trailing_cr = False
                elif chunk or final:
                    line_queue.put("".join(fragments) + "\n")
                    fragments.clear()
                    trailing_cr = False
            if chunk:
                chunk = chunk.replace("\r\n", "\n")
                if not final and chunk.endswith("\r"):
                    trailing_cr = True
                    body = chunk[:-1]
                else:
                    body = chunk
                body = body.replace("\r", "\n")
                if "\n" in body:
                    parts = body.split("\n")
                    fragments.append(parts[0])
                    line_queue.put("".join(fragments) + "\n")
                    fragments.clear()
                    for mid in parts[1:-1]:
                        line_queue.put(mid + "\n")
                    if parts[-1]:
                        fragments.append(parts[-1])
                elif body:
                    fragments.append(body)
            if final:
                if trailing_cr:
                    line_queue.put("".join(fragments) + "\n")
                    fragments.clear()
                    trailing_cr = False
                elif fragments:
                    line_queue.put("".join(fragments))
                    fragments.clear()

        try:
            fd = stdout.fileno()
            os.set_blocking(fd, False)
            poller = _make_fd_poller(fd)
            while not stop.is_set():
                if not _fd_ready(fd, poller, 0.05):
                    continue
                try:
                    raw = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if not raw:
                    eof_reached = True
                    break
                feed(decoder.decode(raw))
            if eof_reached:
                feed(decoder.decode(b"", final=True), final=True)
        except (OSError, ValueError):
            eof_reached = False
        finally:
            if eof_reached:
                if eof_event is not None:
                    eof_event.set()
                line_queue.put(None)
        return
    try:
        for line in stdout:
            line_queue.put(line)
        if eof_event is not None:
            eof_event.set()
    finally:
        line_queue.put(None)


_DEFAULT_READ_LINES = _read_lines


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _process_group_id(pid: int) -> int | None:
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def _salvage_snapshot(
    *,
    command: list[str],
    cwd: str | Path | None,
    log_path: Path | None,
    heartbeat: dict[str, Any] | None,
    process: subprocess.Popen,
    process_group_id: int | None,
    reason: str,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "reason": reason,
        "captured_at": _utc_now(),
        "process_pid": process.pid,
        "process_group_id": process_group_id,
        "command": metadata_command(command),
    }
    if cwd is not None:
        snapshot["cwd"] = str(cwd)
    if log_path is not None:
        snapshot["log_path"] = str(log_path)
        try:
            stat = log_path.stat()
        except OSError:
            snapshot["log_exists"] = False
        else:
            snapshot.update(
                {
                    "log_exists": True,
                    "log_size": stat.st_size,
                    "log_mtime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
                }
            )
    if heartbeat:
        heartbeat_fields = (
            "heartbeat_path",
            "heartbeat_status",
            "quiet_level",
            "liveness_class",
            "stalled_suspect",
            "cpu_percent",
            "elapsed_seconds",
            "seconds_since_log_update",
            "last_log_excerpt",
            "last_log_excerpt_hash",
        )
        snapshot["heartbeat"] = {key: heartbeat[key] for key in heartbeat_fields if key in heartbeat}
    return snapshot


def _cleanup_process_group(process: subprocess.Popen, process_group_id: int | None, *, reason: str) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "reason": reason,
        "requested_at": _utc_now(),
        "process_pid": process.pid,
        "process_group_id": process_group_id,
        "cleanup_scope": "process_group" if process_group_id is not None else "process_only",
        "signals_sent": [],
    }
    if process.poll() is not None:
        evidence["result"] = "already_exited"
        evidence["final_returncode"] = process.returncode
        evidence["process_alive_after_cleanup"] = False
        return evidence
    if process_group_id is not None:
        try:
            os.killpg(process_group_id, signal.SIGTERM)
            evidence["signals_sent"].append("SIGTERM")
        except OSError:
            evidence["result"] = "already_exited"
            evidence["final_returncode"] = process.poll()
            evidence["process_alive_after_cleanup"] = process.poll() is None
            return evidence
    else:
        process.terminate()
        evidence["signals_sent"].append("SIGTERM")
    try:
        final_returncode = process.wait(timeout=2)
        evidence["result"] = "terminated"
        evidence["final_returncode"] = final_returncode
        evidence["process_alive_after_cleanup"] = False
        return evidence
    except subprocess.TimeoutExpired:
        pass
    if process_group_id is not None:
        try:
            os.killpg(process_group_id, signal.SIGKILL)
        except OSError:
            evidence["result"] = "already_exited"
            evidence["final_returncode"] = process.poll()
            evidence["process_alive_after_cleanup"] = process.poll() is None
            return evidence
    else:
        process.kill()
    evidence["signals_sent"].append("SIGKILL")
    try:
        final_returncode = process.wait(timeout=2)
        evidence["result"] = "killed"
        evidence["final_returncode"] = final_returncode
        evidence["process_alive_after_cleanup"] = False
    except subprocess.TimeoutExpired:
        evidence["result"] = "cleanup_failed"
        evidence["final_returncode"] = process.poll()
        evidence["process_alive_after_cleanup"] = process.poll() is None
    return evidence


def _cleanup_descendant_process_group(
    process_pid: int,
    process_group_id: int | None,
    *,
    reason: str,
    pipes_closed: Callable[[], bool],
    include_leader: bool = False,
    leader_exited: Callable[[], bool] | None = None,
    term_grace_s: float = 0.25,
    kill_grace_s: float = 0.25,
    preserve_grace_on_interrupt: bool = False,
) -> dict[str, Any] | None:
    """Terminate surviving members in a child's own process group (agent-harness#2129).
    Caller keeps the leader unreaped until signaling finishes so the PGID cannot be
    recycled. Tracks non-zombie PGID tasks via ``/proc`` (falling back to leader exit +
    ``pipes_closed`` off Linux) so neither unreaped zombies nor a SIGTERM-ignoring
    process that closes its pipes can fool termination detection."""
    if process_group_id is None or not hasattr(os, "killpg"):
        return None
    try:
        if process_group_id == os.getpgrp():
            return None
    except OSError:
        return None
    evidence: dict[str, Any] = {
        "reason": reason,
        "requested_at": _utc_now(),
        "process_pid": process_pid,
        "process_group_id": process_group_id,
        "cleanup_scope": "process_group",
        "signals_sent": [],
        "drain_incomplete": not include_leader,
    }

    def has_live_descendants(*, after_sigkill: bool = False) -> bool:
        if include_leader and leader_exited is not None and not leader_exited():
            return True
        live = _live_pgid_members_exist(
            process_group_id,
            leader_pid=None if include_leader else process_pid,
        )
        if live is not None:
            return live
        # When host enumeration is unavailable, pipe closure alone cannot prove that a
        # SIGTERM-ignoring same-group descendant is gone. Check killpg(0) for whole-group
        # disappearance; on Darwin stay fail-closed until ESRCH or a complete scan proves
        # absence, because killpg(0) == 0 or EPERM cannot rule out an un-signalable survivor.
        try:
            os.killpg(process_group_id, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        if sys.platform == "darwin":
            return True
        if not after_sigkill:
            return True
        return not pipes_closed()

    def _try_send_signal(sig: int) -> str | None:
        try:
            os.killpg(process_group_id, sig)
            return None
        except ProcessLookupError:
            return "absent"
        except PermissionError:
            if sys.platform == "darwin":
                leader_ok = (not include_leader) or (
                    leader_exited is not None and leader_exited()
                )
                if leader_ok:
                    live = _live_pgid_members_exist(
                        process_group_id,
                        leader_pid=None if include_leader else process_pid,
                    )
                    if live is False:
                        return "absent"
            return "error"
        except OSError:
            return "error"

    # Keep both SIGTERM and SIGKILL dispatch, classification, transitions, and grace loops
    # inside one KeyboardInterrupt-protected inner loop so Ctrl-C at any point (including
    # the Darwin EPERM probe or the TERM->KILL handoff) never escapes cleanup
    # (Consiliency/agent-harness#2392). Require two consecutive empty scans so a descendant
    # forked during SIGTERM handling cannot slip past as terminated.
    stage = "term_send"
    deadline: float | None = None
    empty_scans = 0
    kill_deadline: float | None = None
    kill_empty_scans = 0
    while True:
        try:
            while True:
                if stage == "term_send":
                    term_err = _try_send_signal(signal.SIGTERM)
                    if term_err == "absent":
                        if include_leader:
                            evidence["result"] = "already_exited"
                            evidence["process_alive_after_cleanup"] = False
                            return evidence
                        return None
                    if term_err == "error":
                        stage = "kill_send"
                    else:
                        if "SIGTERM" not in evidence["signals_sent"]:
                            evidence["signals_sent"].append("SIGTERM")
                        stage = "term_grace"
                if stage == "term_grace":
                    if deadline is None:
                        deadline = time.monotonic() + term_grace_s
                    if not has_live_descendants(after_sigkill=False):
                        empty_scans += 1
                        if empty_scans >= 2:
                            evidence["result"] = "terminated"
                            evidence["process_alive_after_cleanup"] = False
                            return evidence
                    else:
                        empty_scans = 0
                    if time.monotonic() >= deadline:
                        stage = "kill_send"
                    else:
                        time.sleep(0.01)
                        continue
                if stage == "kill_send":
                    kill_err = _try_send_signal(signal.SIGKILL)
                    if kill_err == "absent":
                        evidence["result"] = (
                            "terminated" if evidence["signals_sent"] else "already_exited"
                        )
                        evidence["process_alive_after_cleanup"] = False
                        return evidence
                    if kill_err == "error":
                        evidence["result"] = "cleanup_failed"
                        evidence["process_alive_after_cleanup"] = True
                        return evidence
                    if "SIGKILL" not in evidence["signals_sent"]:
                        evidence["signals_sent"].append("SIGKILL")
                    stage = "kill_grace"
                if kill_deadline is None:
                    kill_deadline = time.monotonic() + kill_grace_s
                if not has_live_descendants(after_sigkill=True):
                    kill_empty_scans += 1
                    if kill_empty_scans >= 2:
                        evidence["result"] = "killed"
                        evidence["process_alive_after_cleanup"] = False
                        return evidence
                else:
                    kill_empty_scans = 0
                if time.monotonic() >= kill_deadline:
                    evidence["result"] = "cleanup_failed"
                    evidence["process_alive_after_cleanup"] = True
                    return evidence
                time.sleep(0.01)
        except KeyboardInterrupt:
            evidence["interrupted"] = True
            if stage == "term_grace" and not preserve_grace_on_interrupt:
                stage = "kill_send"


def _opencode_agent(action: str) -> str:
    if action in {"roadmap", "plan", "review"}:
        return "build"
    return "build"


def _opencode_model(model: str) -> str:
    if "/" in model:
        return model
    normalized = model.strip().lower()
    if normalized.startswith("gpt-"):
        return f"openai/{model}"
    if normalized.startswith("claude-") or normalized == "sonnet":
        return f"anthropic/{model}"
    if normalized.startswith("gemini-"):
        return f"google/{model}"
    return model


def _opencode_variant(action: str, effort: str) -> str | None:
    if action == "review":
        return None
    if effort in {"xhigh", "max"}:
        return "max"
    if effort == "high":
        return "high"
    if effort == "low":
        return "minimal"
    return None
