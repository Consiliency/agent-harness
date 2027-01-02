from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import inspect
import json
import math
import os
import uuid
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, NamedTuple, Sequence

if TYPE_CHECKING:
    from .thin_openshell_runner import OfflinePiPlanTarget, PiPlanRun

_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _check_json_depth(raw: str, *, max_depth: int = _MAX_JSON_DEPTH) -> None:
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
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting depth exceeds {max_depth}")
        elif ch in "}]" and depth > 0:
            depth -= 1


def _loads_strict_json(raw: bytes | bytearray | str) -> Any:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


class _DispatchOutcome(NamedTuple):
    """Result of dispatching one phase's iteration in ``run_loop``'s main loop.

    ``control`` is the loop control signal the caller re-applies (``"break"`` /
    ``"continue"`` exit the while loop; ``"fall"`` proceeds to the per-iteration
    full_phase/phase tail). ``status_after_closeout`` is the reduced terminal
    status, populated only on the ``"fall"`` path (the only path the tail reads).
    Mutated loop state (``current``/``snapshot``/``selection`` etc.) propagates
    through ``nonlocal`` rather than this tuple.
    """

    control: str
    status_after_closeout: str | None


class _DispatchPrep(NamedTuple):
    """Per-phase launch state crossing the prepare→launch→finalize seam.

    Carries the prepare-local values that ``_finalize_phase_launch`` reads (loop
    state like ``current``/``snapshot``/``selection`` crosses via ``nonlocal``
    instead). Making this an explicit payload is what lets the concurrent
    scheduler prepare every ready phase, launch them as a wave, then finalize
    each — the serial path just does it one phase at a time.
    """

    artifacts: dict
    dispatch_decision: object
    execution_policy: object
    execution_source_bundle_context: object
    failed_launch_closeout_override: dict | None
    launch_action: str
    plan: object
    pre_launch_dirty_paths: object
    own_earlier_files: object
    repair_loop_pivot: object
    request: object
    rotation_policy_pin: object
    rotation_preferred_executor: object
    selection: object
    spec: object
    # AUTOSEL provenance string for a genuine layer-2/3 auto-pick (grok CR #4), so
    # the "why was X the default?" evidence lands in the persisted launch event, not
    # only on stderr (which detached/CI runs may not capture). None otherwise.
    autosel_provenance: object = None
    run_scratch: object = None
    # agent-harness#2051: the serialized scheduler's ready-wave decision, planned and
    # governed-checked before launch construction (``_plan_ready_lane_wave``).
    serialized_lane_wave: object = None
    governed_plan_sha256: str | None = None
    # The write limits that hold when a planning launch starts.
    planning_source_bundle: object = None
    # Set when this planning launch replaces a plan whose source bundle cannot be used.
    replan_note: str | None = None

from .agent_view_cleanup import stop_verified_session as stop_verified_agent_view_session
from .broker import validate_delegation_request
from .baml_modular import BamlValidationError, BamlWorkerError
from .capability_registry import (
    default_executor_for_work_unit,
    describe_dispatch_decision,
    merge_dispatch_hints,
    resolve_dispatch_decision,
)
from .default_executor_resolver import DefaultResolutionContext, resolve_default_executor
from .closeout_evidence_audit import audit_closeout_evidence
from .closeout import build_phase_loop_closeout, phase_loop_closeout_diagnostic
from .closeout_validators import resolve_review_mode
from .consiliency_gates import scan_consiliency_gates
from .docs_freshness import scan_docs_freshness
from .roadmap_authority import active_authorized_roadmap
from .closeout_validation import validate_produced_gates
from .discovery import (
    PLAN_RE,
    _path_for_a_message,
    _phase_manifest_disabled,
    _phase_manifest_entries,
    _read_phase_source_bundle,
    _resolve_bundle_path,
    dispatch_hints_for_action,
    execution_policy_dispatch_hints,
    execution_policy_for_action,
    find_plan_artifact,
    reconcile_against_git_reality,
    select_ready_phase_wave,
    validate_concurrent_phase_ownership,
    load_execution_phase_source_bundle,
    load_phase_source_bundle,
    parse_automation_status,
    parse_closeout_payload_doc,
    parse_dispatch_hints_doc,
    parse_execution_policy,
    parse_pipeline_plan_metadata,
    plan_metadata,
    parse_plan_ownership,
    parse_roadmap_phases,
    pipeline_execution_blocker,
    pipeline_execution_plan_diagnostic,
    phase_source_bundle_diagnostic,
    plan_artifact_diagnostic,
    previous_phase_owned_dirty_paths,
    resolve_python_pin,
    resolve_suite_command_doc,
    roadmap_closeout_evidence_audit_enabled,
    validate_plan_verification_commands_for_intake,
    verification_commands_from_plan,
)
from .dispatch_lock import DispatchLock, DispatchLockContention
from .pi_plan_publication import PendingPublication, PendingPublicationAtAdmission, require_settled
from .events import append_event, append_payload, event_path, read_events
from .fleet_metrics import record_phase_fleet_metrics
from .evidence_audit import run_tier3_runner_audit
from .evidence_audit_config import EvidenceAuditConfigError, load_evidence_audit_config
from .events import append_work_unit_event, read_work_unit_events
from .fab_provenance import atomic_write_text_durable, fsync_run_store_durable
from .git_ops import (
    GitStatusEntry, both_sides, escaped_path_name, expand_dir_dirty_paths, live_path_names,
    _matches_any, pipeline_authorized_write_patterns, pipeline_write_boundary_diagnostic, read_git_status, shown_paths,
)
from .git_topology import collect_git_topology, resolve_closeout_push_target
from .handoff import PUSH_FAILED_BLOCKER_CLASS, PUSH_FAILED_REASON, tui_handoff_path, write_tui_handoff
from . import launcher as _launcher_module
from .launcher import (
    EXECUTOR_CLI_MISSING,
    LaunchResult,
    build_launch_request,
    build_launch_spec,
    extract_executor_output_text,
    launch_with_spec,
    run_auth_preflight,
)
from .lane_scheduler import select_ready_lane_wave, worktree_assignments_for_wave
from .maintenance import MaintenanceOptions, active_loop, active_loop_blocker, run_maintenance
from .closeout_classifier import classify_unowned_path
from . import generated_outputs
from .verification_evidence import observe_stages as observe_verification_stages
from .models import (
    CLOSEOUT_EXCEPTIONS_METADATA_KEY,
    CLOSEOUT_MODES,
    CloseoutException,
    CommandAdapterConfig,
    DelegationBudget,
    DelegationDecision,
    DelegationRequest,
    DispatchDecision,
    DispatchHints,
    EXECUTORS,
    HarnessLaneAssignment,
    LoopEvent,
    PHASE_SCHEDULER_MODES,
    PHASE_STATUSES,
    ParentChildRunMetadata,
    PRODUCT_LOOP_ACTIONS,
    STICKY_BLOCKER_CLASSES,
    StateSnapshot,
    VISUAL_EVIDENCE_OPT_OUT_REASONS,
    derive_visual_observation_or_error,
    resolve_visual_evidence_artifact,
    visual_evidence_terminal_fields,
    WorkUnitCloseout,
    WorkUnitEventMetadata,
    WorkUnitIdentity,
    WorkUnitState,
    require_literal,
    metadata_command,
    utc_now,
    PhaseSourceBundle,
    PipelineMetadataDiagnostic,
)
from .observability import (
    apply_child_terminal_summary_overlay,
    apply_run_tmp_cleanup_summary,
    append_work_unit_metric,
    build_terminal_summary,
    build_work_unit_metric,
    merge_launch_metadata,
    read_launch_metadata,
    operator_halt_metadata,
    phase_loop_metrics_path,
    read_work_unit_metrics,
    run_artifacts,
    run_heartbeat_summary,
    stop_requested,
    summarize_work_unit_metrics,
    write_run_heartbeat,
    write_terminal_summary,
)
from .pipeline_adapter.flag import (
    concurrent_real_exec_integration_enabled,
    trust_executor_evidence_enabled,
)
from .phase_worktree_executor import (
    create_phase_worktree,
    current_branch,
    reclaim_phase_worktree,
    resolve_base_sha,
    teardown_phase_worktree,
    transfer_phase_worktree_dirty,
)
from .plan_ir import _roadmap_phase_dependencies, iter_waves
from .pipeline_adapter.sibling_matcher import validate_phase_owned_evidence
from .profiles import (
    apply_model_class_escalation,
    claude_model_executor_flip_target,
    resolve_execution_policy,
    resolve_model_selection_from_policy,
    resolve_profile,
    resolve_profile_for_executor,
    shipped_model_policy_rule,
)
from .prompts import build_prompt
from .provenance import event_provenance, snapshot_provenance, work_unit_provenance
from .governed_review import (
    RUN_MODES,
    AuthorVendors,
    GovernedExecutorRefused,
    GovernedLaunchSpecContractError,
    active_run_mode,
    author_vendor_for_executor,  # noqa: F401 -- kept importable from runner
    author_vendors_for_dispatch_events,
    checked_run_mode,
    governed_executor_refusal,
    governed_hold,
    launched_model_policy,
    require_executor_allowed,
    run_mode_scope,
)
from .governed_premerge import (
    DEFAULT_MAX_REVIEW_ROUNDS,
    FabPromotionCheck,
    fab_equivalent,
    next_escalation,
    run_governed_premerge_loop,
)
from .governed_bundle import render_governed_bundle, staged_index_diff
from .review_rounds import (
    CloseoutReview,
    PlanReview,
    ReviewHold,
    approved_plan_sha256,
    plan_sha256,
    review_round_scope,
    run_review_round,
)
from .panel_invoker import available_panel_legs, invoke_board as _PRODUCTION_INVOKE_BOARD
from .reconcile import (
    DIAGNOSTIC_EVENT_ACTIONS,
    pending_run_scratch_for_phase,
    reconcile,
    _event_only_repeats_status,
    _event_refused_before_launch,
    trusted_work_unit_state_for_phase,
)
from .run_scratch import (
    RunScratchHandle,
    active_run_tmp_dir,
    allocate_ephemeral_run_tmp,
    allocate_observed_run_tmp,
    apply_run_tmp_env,
    cleanup_run_tmp,
    keep_run_tmp_from_env,
    run_tmp_context,
)
from .credential_redaction import redact_text
from .redaction import apply_diagnostics_redaction
from .review_summary import summarize_run
from .route_log import with_route_log
from .release_guard import (
    OperatorApprovalError,
    ReleaseDispatchBlocker,
    is_release_dispatch_plan,
    operator_approval_from,
    release_dispatch_blocker,
)
from .runtime_paths import (
    mkdir_non_group_writable,
    normalize_roadmap_path,
    phase_loop_dir,
    roadmap_paths_match,
    work_unit_roadmap_matches,
)
from .harness_env_signatures import child_executor_env as _child_executor_env
from .discovery import (
    _is_windows_repo_path,
    is_windows_drive_relative_or_root_only,
    normalize_roadmap_ref,
    parse_frontmatter,
    roadmap_repo_relative_path,
)
from .state import (
    load_state,
    load_work_unit_state,
    preserve_same_roadmap_work_units,
    state_path,
    write_state,
    write_work_unit_state,
)
from .state_degradation import record_degradation
from . import legible_evidence
from . import verification_evidence as legible_verification_evidence
from .verification_evidence import (
    ARTIFACT_NAME as VERIFICATION_ARTIFACT_NAME,
    LOG_NAME as VERIFICATION_LOG_NAME,
    detect_changed_dependency_manifests,
    resolve_install_command,
    run_verification,
    validate_verification_artifact,
    validate_verification_artifact_for_plan,
)
from .worker_pool import (
    PhaseWorkerJob,
    read_worker_summary,
    run_phase_worker_pool,
    worker_summary_path,
    write_worker_summary,
)
from .host_integration import (
    build_host_request,
    notify_acceptance,
    pin_executor,
    preflight_host_executor,
    prepare_host_request,
)
from .jevdrill_adapter import launch_jevdrill

try:  # Optional in the adapter runtime; tests and normal installs provide it.
    import yaml
except Exception:  # pragma: no cover - exercised only in stripped runtimes
    yaml = None


def discover_jevdrill_work_units(adapter, inputs, *, plan_objective):
    """Discover guidance, then consume an ordinary host-produced lane plan."""
    from uuid import UUID, uuid5
    from .plan_ir import parse_phase_plan_ir
    from .jevdrill_adapter import JevDrillUnavailable

    result = adapter.discover_objective(inputs)
    plan = plan_objective(result)
    ir = parse_phase_plan_ir(plan)
    if ir.diagnostics or not ir.lanes:
        raise JevDrillUnavailable("Host planning did not produce valid task lanes")
    details = result["details"]
    ref = {key: details[key] for key in ("discovery_id", "work_objective_id", "trace_digest")}
    tasks = tuple({"task_id": str(uuid5(UUID(inputs["work_objective_id"]), lane.lane_id)),
                   "assignment": HarnessLaneAssignment(phase=inputs["work_objective_id"],
                        lane_id=lane.lane_id, work_unit_kind="lane_execute", owned_files=lane.owned_files),
                   "discovery_ref": ref.copy()} for lane in ir.lanes)
    return result, tasks


def child_executor_env(*, caller_run_id: str | None = None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build a child environment while preserving the coordinator identity."""
    result = _child_executor_env(base)
    if caller_run_id:
        result["PHASE_LOOP_CALLER_RUN_ID"] = caller_run_id
    return result


# Issue #83: stable prefix of the post-switch roadmap-orphan blocker summary (the
# fail-safe when --allow-branchgov switches over a genuine orphan). Distinct from
# the pre-switch preflight refusal (REFUSE_ROADMAP_ORPHAN_PREFIX in branch_ops).
ROADMAP_ORPHAN_AFTER_SWITCH_PREFIX = "Roadmap missing after branch-governance switch:"


class RotationState:
    def __init__(self, executors: tuple[str, ...], *, mode: str = "phase", on_policy_pin: str = "skip") -> None:
        if mode not in {"phase", "work_unit"}:
            raise ValueError(f"invalid rotation mode: {mode}")
        if on_policy_pin not in {"skip", "fallback-next"}:
            raise ValueError(f"invalid rotation policy-pin behavior: {on_policy_pin}")
        if not executors:
            raise ValueError("rotation executor list must not be empty")
        self.executors = executors
        self.mode = mode
        self.on_policy_pin = on_policy_pin
        self.cursor = 0

    @classmethod
    def from_csv(cls, value: str | None, *, mode: str = "phase", on_policy_pin: str = "skip") -> "RotationState | None":
        if value is None:
            return None
        seen: list[str] = []
        for item in value.split(","):
            executor = item.strip()
            if not executor:
                continue
            require_literal(executor, EXECUTORS, "rotation executor")
            if executor not in seen:
                seen.append(executor)
        return cls(tuple(seen), mode=mode, on_policy_pin=on_policy_pin)

    def current(self) -> str:
        return self.executors[self.cursor % len(self.executors)]

    def consume_policy_pin(self) -> None:
        if self.on_policy_pin == "skip":
            self.advance()

    def advance(self, selected_executor: str | None = None) -> None:
        if selected_executor in self.executors:
            self.cursor = (self.executors.index(str(selected_executor)) + 1) % len(self.executors)
        else:
            self.cursor = (self.cursor + 1) % len(self.executors)


_MISSING = object()


def _delegated_child_produced_if_gates(child_automation: dict[str, object]) -> object:
    """agent-harness#245 produced-gates parity: recover the delegated child's
    ``produced_if_gates`` list the same way ``_ratification_audit_payload`` does
    — prefer the raw ``native_closeout_payload`` (the BAML-validated
    ``EmitPhaseCloseout`` doc, where ``produced_if_gates`` is a REQUIRED list
    field, always present even when empty), then fall back to the flattened
    top-level key ``_parse_native_closeout_status`` copies onto
    ``child_automation`` itself. Returns the sentinel ``_MISSING`` (not
    ``None``) when neither is present, so callers can tell "no key at all"
    (a genuine legacy/plain-text automation block with no native closeout —
    the documented NATIVE-compat graceful fallback) apart from "key present
    but empty list" (a real closeout that produced zero gates, which must
    still reach ``validate_produced_gates`` for evaluation).
    """
    payload = child_automation.get("native_closeout_payload")
    if isinstance(payload, dict) and "produced_if_gates" in payload:
        return payload.get("produced_if_gates")
    if "produced_if_gates" in child_automation:
        return child_automation.get("produced_if_gates")
    return _MISSING


def _delegated_child_visual_evidence_fields(child_automation: dict[str, object]) -> dict[str, object]:
    """agent-harness#91 round-2 (codex Finding 1): recover the delegated
    child's visual-evidence signal the SAME way
    ``_delegated_child_produced_if_gates`` recovers ``produced_if_gates`` --
    prefer the raw ``native_closeout_payload`` (the BAML-validated
    ``EmitPhaseCloseout`` doc, which carries either the nested
    ``visual_evidence_observed`` mapping or the flat
    ``visual_evidence_non_black_pixels``/``visual_evidence_pixel_min``/
    ``visual_evidence_pixel_max`` encoding), then fall back to whatever
    flattened top-level keys ``_parse_native_closeout_status`` copied onto
    ``child_automation`` itself. Without this, the authoritative visual gate
    (``_visual_evidence_closeout_outcome`` -> ``visual_evidence_terminal_fields``)
    reads only the terse ``_delegated_child_closeout_result`` dict, finds no
    visual fields at all, and false-blocks a delegated phase that attached
    VALID evidence or a typed opt-out -- the exact #245 ``produced_if_gates``
    drop class, for visual evidence instead of gates. Returns only the keys
    ``visual_evidence_terminal_fields`` can actually populate (``{}`` when
    the child carries no visual-evidence signal at all -- a genuine
    legacy/plain-text closeout, or a non-visual phase), so callers never
    clobber with placeholder ``None``s.
    """
    payload = child_automation.get("native_closeout_payload")
    if isinstance(payload, dict):
        fields = visual_evidence_terminal_fields(payload)
        if fields:
            return fields
    return visual_evidence_terminal_fields(child_automation)


def _delegated_child_closeout_result(
    *,
    decision: DelegationDecision,
    terminal_summary: dict[str, object] | None = None,
    child_automation: dict[str, object] | None = None,
    dry_run: bool = False,
    launch_failed: bool = False,
) -> dict[str, object]:
    result: dict[str, object] = {
        "delegation_status": decision.status,
        "selected_executor": decision.selected_executor,
        "dry_run": dry_run,
    }
    if not decision.approved:
        result["status"] = "denied"
        result["reason_code"] = decision.reason_code
        result["summary"] = decision.summary
        return result
    if isinstance(child_automation, dict) and child_automation:
        result["status"] = child_automation.get("automation_status") or ("planned" if dry_run else "unknown")
        result["verification_status"] = child_automation.get("automation_verification_status")
        result["human_required"] = child_automation.get("automation_human_required")
        result["blocker_class"] = child_automation.get("automation_blocker_class")
        result["blocker_summary"] = child_automation.get("automation_blocker_summary")
        result["next_command"] = child_automation.get("automation_next_command")
        # agent-harness#245 produced-gates parity: carry the child's own
        # produced_if_gates declaration through so the delegated-completion
        # recheck (_closeout_gate_recheck -> validate_produced_gates, called
        # from the "delegated" branch below) evaluates the REAL gate list
        # instead of silently degrading to the missing-key NATIVE-compat
        # warn-pass. Only add the key when the child actually supplied one —
        # a genuine legacy/plain-text child closeout has no native payload
        # and no flattened key here either, so it keeps the documented
        # graceful fallback for that case.
        produced_if_gates = _delegated_child_produced_if_gates(child_automation)
        if produced_if_gates is not _MISSING:
            result["produced_if_gates"] = produced_if_gates
        # agent-harness#91 round-2 (codex Finding 1): propagate the visual-evidence
        # fields the same way, so the authoritative visual gate
        # (_visual_evidence_closeout_outcome, reached via _closeout_gate_recheck for
        # the delegated child's own completion) sees the REAL evidence/opt-out
        # instead of degrading to "no evidence attached" for every delegated phase.
        result.update(_delegated_child_visual_evidence_fields(child_automation))
        return {key: value for key, value in result.items() if value is not None}
    if terminal_summary:
        result["status"] = terminal_summary.get("terminal_status")
        result["verification_status"] = terminal_summary.get("verification_status")
        terminal_blocker = terminal_summary.get("terminal_blocker")
        if isinstance(terminal_blocker, dict):
            if terminal_blocker.get("blocker_class") is not None:
                result["blocker_class"] = terminal_blocker.get("blocker_class")
            if terminal_blocker.get("blocker_summary") is not None:
                result["blocker_summary"] = terminal_blocker.get("blocker_summary")
            if terminal_blocker.get("human_required") is not None:
                result["human_required"] = terminal_blocker.get("human_required")
    if launch_failed and not result.get("status"):
        result["status"] = "failed"
    return {key: value for key, value in result.items() if value is not None}


def _delegated_child_status_and_blocker(closeout: dict[str, object]) -> tuple[str, dict[str, object] | None]:
    raw_status = closeout.get("status")
    status = _phase_status_literal(raw_status)
    if status in {"planned", "executed", "complete", "awaiting_phase_closeout"}:
        return status, None
    blocker = {
        "human_required": str(closeout.get("human_required", "")).lower() == "true",
        "blocker_class": _optional_automation_literal(closeout.get("blocker_class")) or "repeated_verification_failure",
        "blocker_summary": _optional_automation_literal(closeout.get("blocker_summary"))
        or f"Delegated child returned non-terminal status: {raw_status!r}.",
        "required_human_inputs": (),
        "access_attempts": (),
    }
    return "blocked", blocker


def _current_branch(repo: Path) -> str:
    try:
        branch = subprocess.check_output(
            ["git", "-C", str(repo), "branch", "--show-current"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        branch = ""
    return branch or "detached"


def _current_head(repo: Path) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None


def _repo_relative(repo: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo.resolve()))
    except ValueError:
        return str(path)


def _pipeline_branchgov_active(repo: Path) -> bool:
    from .pipeline_adapter.flag import branchgov_enabled
    from .pipeline_adapter.markers import detect_pipeline_mode

    return detect_pipeline_mode(repo) and branchgov_enabled()


def _roadmap_version(roadmap: Path) -> str:
    match = re.fullmatch(r"phase-plans-(v\d+(?:[._]\d+)*)(?:[-.].*)?\.md", roadmap.name)
    if match:
        return match.group(1)
    match = re.fullmatch(r"phase-plans-(v[\w.-]+)\.md", roadmap.name)
    return match.group(1) if match else roadmap.stem


def _default_branch(repo: Path) -> str:
    remote_head = _git_output_or_empty(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if remote_head.startswith("origin/"):
        return remote_head.removeprefix("origin/")
    # Authoritative fallback: ask the remote for its HEAD when origin/HEAD is unset.
    # The previous fallback used @{upstream}, which returns the CURRENT branch's
    # tracking ref — wrong (e.g. on a pipeline branch, returned that branch as
    # "default") and would cause BranchGov to refuse commits there.
    ls_remote = _git_output_or_empty(repo, "ls-remote", "--symref", "origin", "HEAD")
    for line in ls_remote.splitlines():
        if line.startswith("ref: refs/heads/"):
            ref = line.split("\t", 1)[0].removeprefix("ref: refs/heads/").strip()
            if ref:
                return ref
    return "main"


def _git_output_or_empty(repo: Path, *args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return ""


def _pipeline_branch_blocker_from_error(exc: Exception) -> dict[str, object]:
    blocker_class = getattr(exc, "blocker_class", None) or "contract_bug"
    blocker_summary = getattr(exc, "blocker_summary", None) or str(exc)
    return {
        "human_required": False,
        "blocker_class": blocker_class,
        "blocker_summary": str(blocker_summary),
        "required_human_inputs": (),
        "access_attempts": (),
    }


def _ensure_pipeline_branch_before_dispatch(
    repo: Path,
    roadmap: Path,
    *,
    base_ref: str | None = None,
    base_already_fetched: bool = False,
):
    """Returns (blocker_or_None, BranchDecision_or_None). #44: the BranchDecision
    surfaces a silent switch to the convention branch so the caller can emit a
    coordinator.branch_switched event on divergence. #83: the caller resolves +
    fetches the shared base once and passes it through so this and the orphan
    preflight evaluate the SAME fetched base (no double git work)."""
    if not _pipeline_branchgov_active(repo):
        return None, None
    from .pipeline_adapter.branch_ops import ensure_pipeline_branch

    roadmap_version = _roadmap_version(roadmap)
    if base_ref is None:
        base_ref = _branchgov_base_ref(repo, roadmap_version)
    try:
        decision = ensure_pipeline_branch(
            repo,
            roadmap_version,
            _default_branch(repo),
            base_ref=base_ref,
            base_already_fetched=base_already_fetched,
        )
    except Exception as exc:
        return _pipeline_branch_blocker_from_error(exc), None
    return None, decision


def _branchgov_base_ref(repo: Path, roadmap_version: str) -> str | None:
    """Base ref the convention-branch switch would cut from (pre-resolution).
    Mirrors the `ensure_pipeline_branch` call so the orphan preflight predicts the
    SAME switch; `None` means fall back to `origin/<default>`."""
    return os.environ.get("PHASE_LOOP_BASE_REF") or _current_pipeline_branch_upstream(repo, roadmap_version)


def _branchgov_resolve_and_fetch_base(repo: Path, roadmap: Path) -> str:
    """Issue #83: resolve the base ref the branchgov switch would cut from, fetch
    it ONCE, and return the resolved ref so both the orphan preflight and
    `ensure_pipeline_branch` evaluate the same FETCHED base (the false-positive
    fix + no duplicated fetch). Fetch failure is swallowed (matching
    `_fetch_base_ref`) so update-ref-only fixtures and offline runs still work."""
    from .pipeline_adapter.branch_ops import _fetch_base_ref

    default_branch = _default_branch(repo)
    base_ref = _branchgov_base_ref(repo, _roadmap_version(roadmap)) or f"origin/{default_branch}"
    _fetch_base_ref(repo, base_ref, default_branch)
    return base_ref


def _branchgov_orphan_blocker_before_dispatch(
    repo: Path,
    roadmap: Path,
    *,
    base_ref: str | None = None,
    base_already_fetched: bool = False,
) -> dict[str, object] | None:
    """Issue #83: consult the orphan preflight BEFORE the convention-branch
    switch. Returns a clean `branch_sync_conflict` blocker (human_required True)
    when the switch would orphan a locally-committed roadmap, or None when the
    run is safe/governed or the operator opted in via `--allow-branchgov`
    (explicit PHASE_LOOP_BRANCHGOV_ENABLE=true). The opt-in lets the existing
    switch + `coordinator.branch_switched` event proceed unchanged (#44).

    The caller passes the shared resolved+fetched base so the predicate evaluates
    the same FETCHED base as the switch (no stale false-positive, no double work)."""
    if not _pipeline_branchgov_active(repo):
        return None
    from .pipeline_adapter.branch_ops import roadmap_orphaned_by_branchgov
    from .pipeline_adapter.flag import branchgov_override_explicit

    if branchgov_override_explicit() and active_authorized_roadmap(repo) is None:
        return None

    roadmap_version = _roadmap_version(roadmap)
    summary = roadmap_orphaned_by_branchgov(
        repo,
        roadmap,
        roadmap_version,
        _default_branch(repo),
        base_ref=base_ref if base_ref is not None else _branchgov_base_ref(repo, roadmap_version),
        base_already_fetched=base_already_fetched,
    )
    if summary is None:
        return None
    return _branchgov_orphan_blocker(summary)


def _claude_team_block_remediation(spec, phase: str) -> str | None:
    """#153: when a claude `subagent`/`agent_team` launch is blocked by a TEAMGOV
    team-policy denial, return actionable remediation naming the phase and the two
    escape hatches (`--claude-execution-mode solo` or plan-the-phase-first), instead
    of surfacing the bare policy sentence as the operator's only guidance.

    Derived entirely from fields already on the LaunchSpec (no new LaunchSpec field,
    so every non-team golden case stays byte-identical). Returns ``None`` for any
    non-team-mode or non-policy block so route/auth blockers keep their own guidance.
    An authoring action never reaches here — `build_claude_launch_spec` auto-degrades
    it to solo — so this covers the residual `execute`/`repair`/`review` team blocks
    (plan not team-safe, or non-disjoint write ownership)."""
    if getattr(spec, "executor", None) != "claude":
        return None
    mode = getattr(spec, "claude_execution_mode", None)
    if mode not in {"subagent", "agent_team"}:
        return None
    reason = getattr(spec, "reason", None) or ""
    # Only enrich genuine team-policy denials (all emitted by _claude_team_policy_error
    # as "Claude <mode> mode ..."), not orthogonal route/channel prerequisites.
    if "mode is denied" not in reason and "requires disjoint write ownership" not in reason:
        return None
    return (
        f"Claude `{mode}` mode was blocked for phase `{phase}`: {reason} "
        f"Re-run this phase with `--claude-execution-mode solo` (team semantics add "
        f"nothing for a single-owner sub-step), or plan the phase first so it declares "
        f"team-safe disjoint write lanes."
    )


def _branchgov_orphan_blocker(summary: str) -> dict[str, object]:
    return {
        "human_required": True,
        "blocker_class": "branch_sync_conflict",
        "blocker_summary": summary,
        "required_human_inputs": (),
        "access_attempts": (),
    }


def _emit_branchgov_blocked_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    action: str,
    selection,
    blocker: dict[str, object],
    provenance: dict[str, object],
    next_action: str,
    preflight: str | None = None,
) -> None:
    """Emit a `blocked` pipeline-branch-governance closeout. Factored from the
    three near-identical branchgov blocked emissions (orphan preflight, the
    ensure_pipeline_branch blocker, and the #83 post-switch orphan guard).

    Takes a pre-captured `provenance` (#83 / Landmine B): after a branchgov switch
    the roadmap file may be gone, so `event_provenance(roadmap, phase)` would
    itself crash `FileNotFoundError` on emission. The caller captures provenance
    BEFORE the switch (roadmap still present) and threads it through here."""
    governance: dict[str, object] = {
        "status": "blocked",
        "roadmap_version": _roadmap_version(roadmap),
        "default_branch": _default_branch(repo),
    }
    if preflight is not None:
        governance["preflight"] = preflight
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action=action,
            status="blocked",
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            blocker=blocker,
            metadata={
                "pipeline_branch_governance": governance,
                "terminal_summary": build_terminal_summary(
                    terminal_status="blocked",
                    terminal_blocker=blocker,
                    verification_status="blocked",
                    next_action=next_action,
                ),
            },
            **provenance,
        ),
    )


def _branchgov_roadmap_missing_after_switch(
    repo: Path, roadmap: Path, *, restore_branch: str | None = None
) -> dict[str, object] | None:
    """Issue #83 post-switch guard: after a branchgov switch (e.g. via the
    `--allow-branchgov` override on a genuine orphan), the roadmap file may no
    longer exist on the convention branch. Return a clean `branch_sync_conflict`
    blocker instead of letting the downstream roadmap read crash
    `FileNotFoundError` (the original #83 failure, reachable via the documented
    escape hatch).

    Restore the working tree to ``restore_branch`` (the operator's original
    branch) so the roadmap reappears: the run fails cleanly AND we don't strand
    the operator on a roadmap-less convention branch (and the downstream summary
    reconcile can still read the roadmap). If the restore itself fails we STILL
    return a clean blocker (never crash) and say so in the summary — the roadmap
    stays gone, so the downstream reconcile would otherwise re-raise the exact
    FileNotFoundError this guard exists to prevent."""
    if Path(roadmap).is_file():
        return None
    restored = False
    if restore_branch:
        from .pipeline_adapter.branch_ops import _git as _branch_git

        restored = _branch_git(repo, "checkout", restore_branch).returncode == 0
    if restored:
        tail = (
            "the working tree has been restored to the original branch. Push the roadmap to "
            "the base and re-run, or run without --allow-branchgov so the preflight refuses "
            "before switching."
        )
    else:
        tail = (
            f"the working tree could NOT be restored to '{restore_branch}' — check out that "
            "branch (or one carrying the roadmap) before re-running. Push the roadmap to the "
            "base, or run without --allow-branchgov so the preflight refuses before switching."
        )
    return _branchgov_orphan_blocker(
        f"{ROADMAP_ORPHAN_AFTER_SWITCH_PREFIX} {roadmap}. The branch-governance switch to the "
        f"convention branch removed the roadmap from the working tree (it was not on the "
        f"pipeline-branch base); {tail}"
    )


def _current_pipeline_branch_upstream(repo: Path, roadmap_version: str) -> str | None:
    current = _git_output_or_empty(repo, "branch", "--show-current")
    if current != f"consiliency/pipeline/{roadmap_version}":
        return None
    upstream = _git_output_or_empty(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    return upstream or None


def _refuse_pipeline_default_branch_commit(repo: Path) -> dict[str, object] | None:
    if not _pipeline_branchgov_active(repo):
        return None
    from .pipeline_adapter.branch_ops import refuse_default_branch_commit

    try:
        refuse_default_branch_commit(repo, _default_branch(repo))
    except Exception as exc:
        return _pipeline_branch_blocker_from_error(exc)
    return None


def _emit_ratification_if_reached(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    plan: Path | None,
    child_automation: dict[str, object],
) -> dict[str, object] | None:
    if plan is None or not _pipeline_branchgov_active(repo):
        return None
    terminal_status = _child_terminal_status(child_automation)
    if terminal_status is None:
        return None
    metadata = plan_metadata(plan)
    ratification_gate = metadata.get("ratification_gate") or "complete"
    if terminal_status != ratification_gate:
        return None
    try:
        from .pipeline_adapter.merge_policy import parse as parse_merge_policy
        from .pipeline_adapter.ratification import emit_ratification_passed

        merge_policy = parse_merge_policy(metadata)
        emit_ratification_passed(
            repo,
            _roadmap_version(roadmap),
            phase,
            ratification_gate,
            merge_policy,
            _ratification_audit_payload(child_automation),
            roadmap_path=roadmap,
        )
    except Exception as exc:
        return {
            "human_required": False,
            "blocker_class": getattr(exc, "blocker_class", None) or "contract_bug",
            "blocker_summary": f"Ratification event emission failed: {exc}",
            "required_human_inputs": (),
            "access_attempts": (),
        }
    return None


def _child_terminal_status(child_automation: dict[str, object]) -> str | None:
    payload = child_automation.get("native_closeout_payload")
    if isinstance(payload, dict):
        terminal_status = payload.get("terminal_status")
        if isinstance(terminal_status, str):
            return terminal_status
    status = child_automation.get("automation_status")
    return status if isinstance(status, str) else None


def _ratification_audit_payload(child_automation: dict[str, object]) -> dict[str, object]:
    payload = child_automation.get("native_closeout_payload")
    if isinstance(payload, dict):
        return {
            "terminal_status": payload.get("terminal_status"),
            "verification_status": payload.get("verification_status"),
            "dirty_paths": payload.get("dirty_paths") if isinstance(payload.get("dirty_paths"), list) else [],
            "produced_if_gates": (
                payload.get("produced_if_gates") if isinstance(payload.get("produced_if_gates"), list) else []
            ),
            "source": child_automation.get("native_closeout_source"),
        }
    return {
        "terminal_status": child_automation.get("automation_status"),
        "verification_status": child_automation.get("automation_verification_status"),
        "dirty_paths": child_automation.get("dirty_paths") if isinstance(child_automation.get("dirty_paths"), list) else [],
        "produced_if_gates": (
            child_automation.get("produced_if_gates")
            if isinstance(child_automation.get("produced_if_gates"), list)
            else []
        ),
        "source": "automation",
    }


def is_plan_doc_current(repo: Path, phase: str, plan: Path, roadmap: Path, *, recent_commit_window: int = 50) -> bool:
    current_plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    if current_plan is None or current_plan.resolve() != plan.resolve():
        return False
    metadata = plan_metadata(plan)
    if metadata.get("last_generated", "").strip():
        return True
    # When the plan's frontmatter `phase:` matches the queried phase,
    # the plan IS the active artifact even without last_generated metadata
    # or recent git activity. Fixes regenesis DEF-2: the planner used to
    # re-dispatch when both heuristics failed even though the plan was
    # demonstrably the right one for this phase.
    if str(metadata.get("phase", "")).strip().upper() == phase.upper():
        return True
    rel_plan = _repo_relative(repo, plan)
    try:
        output = subprocess.check_output(
            ["git", "-C", str(repo), "log", "--name-only", "-n", str(recent_commit_window), "--", rel_plan],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return False
    return rel_plan in {line.strip() for line in output.splitlines()}


def is_sibling_phase_plan_doc(path: str, roadmap: Path, current_phase: str) -> bool:
    rel = PurePosixPath(path)
    if rel.is_absolute() or ".." in rel.parts or len(rel.parts) != 2 or rel.parts[0] != "plans":
        return False

    # Use the roadmap's known version-segment as ground truth, then derive
    # the alias as whatever follows. Avoids the regex-greedy ambiguity
    # (e.g. phase-plan-v32-VISUALPARITY-SL-1.md naively parses as
    # v32 + VISUALPARITY-SL-1 vs v32-VISUALPARITY + SL-1; only the
    # roadmap's known version disambiguates).
    roadmap_match = re.fullmatch(r"phase-plans-(v[\w.-]+)\.md", roadmap.name)
    if not roadmap_match:
        return False
    expected_prefix = f"phase-plan-{roadmap_match.group(1)}-"
    if not rel.name.startswith(expected_prefix) or not rel.name.endswith(".md"):
        return False
    alias = rel.name[len(expected_prefix):-len(".md")].upper()
    if not alias or alias == current_phase.upper():
        return False
    return alias in {phase.upper() for phase in parse_roadmap_phases(roadmap)}


def _latest_phase_event_status(repo: Path, phase: str) -> str | None:
    for event in reversed(read_events(repo)):
        if event.get("action") in DIAGNOSTIC_EVENT_ACTIONS:
            continue
        if str(event.get("phase", "")).upper() == phase.upper():
            status = event.get("status")
            return str(status) if status is not None else None
    return None


def set_phase_status(
    repo: Path,
    roadmap: Path,
    phase: str,
    classifications: dict[str, str],
    next_status: str,
    *,
    reason: str,
    trigger: str,
    selection,
    action: str,
    metadata: dict[str, object] | None = None,
) -> str:
    if next_status not in PHASE_STATUSES:
        raise ValueError(f"invalid phase status: {next_status}")
    reason = reason.strip()
    trigger = trigger.strip()
    if not reason:
        raise ValueError("phase status transition reason is required")
    if not trigger:
        raise ValueError("phase status transition trigger is required")
    previous = classifications.get(phase, "unplanned")
    classifications[phase] = next_status
    if previous == next_status:
        return next_status
    transition = {
        "from": previous,
        "to": next_status,
        "reason": reason,
        "trigger": trigger,
    }
    event_metadata = {"state_transition": transition}
    if metadata:
        event_metadata.update(metadata)
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action="state_transition",
            status=next_status,
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            metadata={**event_metadata, "trigger_action": action},
            **event_provenance(roadmap, phase),
        ),
    )
    return next_status


def _pipeline_boundary_blocker(
    repo: Path,
    roadmap: Path,
    plan: Path | None,
    bundle,
    dirty_paths: list[str] | tuple[str, ...],
    *,
    phase: str,
    changed_before: set[str] | frozenset[str] = frozenset(),
    why_a_person: str = "The file was already changed before this launch",
    in_commit: str = "",
) -> dict[str, object] | None:
    """``changed_before``: files that were already changed before the launch, and not by the phase. They
    may be a person's work, so they are judged first, and no repair is asked to undo them.

    Without a plan nothing owns a file, so every protected one is refused. A caller whose plan may be out of
    date, for example because of the changed file itself, gives the plan of the phase's last launch.

    ``in_commit``: the files are those of this commit, which exists already."""
    if bundle is None:
        return None
    for_person = tuple(path for path in dirty_paths if path in changed_before)
    for paths in (for_person, tuple(dirty_paths)):
        diagnostic = pipeline_write_boundary_diagnostic(
            repo,
            paths,
            plan_ownership=parse_plan_ownership(repo, roadmap, plan),
            bundle=bundle,
        )
        if diagnostic is not None:
            break
    else:
        return None
    by_person = paths is for_person
    again = f"run `{_reopen_with_new_limits(repo, roadmap, phase)}` and then the phase"
    source_bundle, record_it = "the source bundle", ""
    if _names_the_source_bundle(repo, plan, bundle):
        source_bundle = f"the plan's source bundle {_path_for_a_message(repo, bundle.path)}"
        record_it = ", record the bundle's new SHA-256 in the plan as `source_bundle_sha256`"
    what_to_do = (
        f"The file is in commit {in_commit[:12]}, but it was not among the files that the runner staged, so a Git "
        "hook or somebody else added it. The runner does not push this branch until a person has decided. Keep the "
        f"commit, and make {source_bundle} again, because it records the file's hash{record_it}. Or take the change "
        f"out of the branch, for example with `git revert`. Then {again}."
        if in_commit else
        f"{why_a_person}, so a person must decide. Commit it, stash it or undo it. "
        f"After a commit, make {source_bundle} again, because it records the file's hash{record_it}. Then {again}."
        if by_person else
        "Undo this change. Only a person may allow it: list the file in the plan's owned files and in "
        f"`delegated_write_policy.owned_files` of {source_bundle}{record_it}, commit, {again}."
    )
    return {
        "human_required": diagnostic.human_required or by_person,
        "blocker_class": diagnostic.blocker_class,
        "blocker_summary": (
            f"Pipeline write-boundary validation failed: {diagnostic.kind} ({diagnostic.path}). {what_to_do}"
        ),
        "required_human_inputs": (f"Decide about the change in {diagnostic.path}",) if by_person else (),
        "access_attempts": (),
        "diagnostic": diagnostic.to_json(),
    }


def _names_a_source_bundle(plan: Path | None) -> bool:
    return plan is not None and bool(plan_metadata(plan).get("source_bundle"))


def _names_the_source_bundle(repo: Path, plan: Path | None, bundle: PhaseSourceBundle) -> bool:
    return _names_a_source_bundle(plan) and _resolve_bundle_path(repo, bundle.path) == _resolve_bundle_path(
        repo, plan_metadata(plan)["source_bundle"])


def _what_refuses_the_file(repo: Path, roadmap: Path, plan: Path, bundle: PhaseSourceBundle, path: str) -> str:
    """Only what does not allow the file: the plan, the bundle that was compared, or both."""
    name, why = _path_for_a_message(repo, str(plan)), ""
    if not parse_plan_ownership(repo, roadmap, plan).matches(path):
        why = f" It is not in the owned files of {name}."
    if not _matches_any(path, pipeline_authorized_write_patterns(bundle)):
        named = f", which {name} names," if _names_the_source_bundle(repo, plan, bundle) else ""
        try:
            same = hashlib.sha256(_resolve_bundle_path(repo, bundle.path).read_bytes()).hexdigest() == bundle.sha256
        except OSError:
            same = False
        then = "does not allow it." if same else "did not allow it when the phase started, and that counts."
        why += f" The source bundle {_path_for_a_message(repo, bundle.path)}{named} {then}"
    return why


def _reopen_with_new_limits(repo: Path, roadmap: Path, phase: str) -> str:
    """The command after which the phase takes its write limits from the bundle of the next run."""
    roadmap_arg = shlex.quote(roadmap_repo_relative_path(repo, roadmap))
    return f"phase-loop reopen --roadmap {roadmap_arg} --phase {phase} --reason \"<why>\""


def _ends_the_limits(event: dict[str, object]) -> bool:
    """The phase was reopened or completed. What only the executor reports does not complete it, and
    neither does the step to ``complete`` that is written down before the runner checks that report."""
    return event.get("action") == "phase_reopen" or (
        event.get("status") == "complete" and event.get("action") not in {"executor.closeout", "state_transition"})


def _bundle_of_the_execution(repo: Path, roadmap: Path, phase: str) -> tuple[PhaseSourceBundle | None, str]:
    """The source bundle that the phase's newest execution was checked with, or a repair of a phase without
    one, as recorded then. Without one, why: ``broken`` if there is a record that says nothing, ``lost`` if
    nobody can tell whether there was one, ``refused`` if the start was refused for its bundle. A ``reopen``
    ends it, and so does the completion of the phase: the next execution brings a bundle of its own."""
    problem = ""
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        if _ends_the_limits(event):
            break
        metadata = event.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        if "pipeline_execution_preflight" in metadata:
            problem = "refused"
        record = metadata.get("pipeline_source_bundle")
        if record is None:
            launch, request = metadata.get("launch"), metadata.get("launch_request")
            if (
                not isinstance(launch, dict) or launch.get("dry_run")
                or not isinstance(request, dict) or request.get("action") != "execute"
            ):
                continue
            # Earlier releases kept the record only next to the log of the launch.
            artifacts = metadata.get("artifacts")
            saved = read_launch_metadata(artifacts.get("metadata") if isinstance(artifacts, dict) else None)
            if saved is None:
                return None, "lost"
            record = saved.get("pipeline_source_bundle")
            if record is None:
                return None, ""
        try:
            return PhaseSourceBundle.from_json(record), ""
        except (AttributeError, KeyError, TypeError, ValueError):
            return None, "broken"
    return None, problem


def _present_write_limits(
    repo: Path, roadmap: Path, phase: str, plan: Path | None, *,
    source_bundle_path: str | Path | None, pipeline_mode: str | None,
) -> PhaseSourceBundle | None:
    """The write limits of the bundle that the run is given or, if that gives none for the phase, of the
    one that the plan names."""
    given = load_phase_source_bundle(
        repo, source_bundle_path, phase=phase, roadmap=roadmap, pipeline_mode=pipeline_mode, limits_only=True)
    if given is not None or plan is None:
        return given
    return load_execution_phase_source_bundle(repo, plan, phase=phase, roadmap=roadmap, limits_only=True)


def _write_limits_of_a_started_phase(
    repo: Path, roadmap: Path, phase: str, plan: Path | None, *,
    source_bundle_path: str | Path | None, pipeline_mode: str | None, waiting: bool = False,
) -> tuple[PhaseSourceBundle | None, str]:
    """The write limits for finishing or repairing a phase, or why they are unknown: those of
    its own execution, whatever this run is given and whatever is in the file by now.
    ``waiting``: there are files to commit now."""
    recorded, problem = _bundle_of_the_execution(repo, roadmap, phase)
    if recorded is not None:
        return recorded, ""
    launch_plan = plan or _latest_launch_plan_path(repo, roadmap, phase)
    # An old plan matters only for files that its launch left to commit. Else the phase is planned again.
    plan_names_one = _names_a_source_bundle(launch_plan) and (
        plan is not None or waiting or _finishable_report(repo, roadmap, phase, launch_plan, None) is not None
    )
    if problem == "broken" or (problem == "lost" and (source_bundle_path or plan_names_one)):
        return None, problem
    given = _present_write_limits(
        repo, roadmap, phase, launch_plan, source_bundle_path=source_bundle_path, pipeline_mode=pipeline_mode)
    if given is None and plan_names_one:
        return None, "plan"
    if problem == "refused" and given is None and source_bundle_path:
        return None, problem
    return given, ""


def _write_limits_of_the_planning(repo: Path, roadmap: Path, phase: str) -> tuple[PhaseSourceBundle | None, str]:
    """The write limits that held when the phase's newest planning started, as recorded then. The planner
    may have changed the bundle or the plan that names it."""
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        if _ends_the_limits(event):
            break
        metadata = event.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        request = metadata.get("launch_request")
        if not isinstance(request, dict) or request.get("action") != "plan":
            continue
        record = metadata.get("planning_source_bundle")
        try:
            return (None if record is None else PhaseSourceBundle.from_json(record)), ""
        except (AttributeError, KeyError, TypeError, ValueError):
            return None, "broken"
    return None, ""


def _unknown_limits_stop(
    repo: Path, roadmap: Path, phase: str, plan: Path | None, problem: str, pipeline_mode: str | None
) -> tuple[dict[str, object], str]:
    """The blocker for write limits that nobody can tell, and the ways on."""
    ways_on = ""
    if problem == "plan":
        plan = plan or _latest_launch_plan_path(repo, roadmap, phase)
        diagnostic = pipeline_execution_plan_diagnostic(
            repo, plan, phase=phase, roadmap=roadmap, pipeline_mode=pipeline_mode)
        summary = (
            f"The plan of {phase} names the source bundle {_path_for_a_message(repo, plan_metadata(plan)['source_bundle'])}, "
            f"which cannot be used: {diagnostic.kind}. So the write limits of {phase} are unknown."
        )
        ways_on = _after_a_plan_bundle_stop(repo, roadmap, phase, plan, diagnostic)
    elif problem == "refused":
        summary = (
            f"The start of {phase} was refused for its source bundle, and the bundle of this run does not "
            f"fit {phase} either, so its write limits are unknown. Give the run the source bundle of {phase}."
        )
    else:
        summary = (
            f"The record of the source bundle that {phase} was executed with cannot be read, so its write "
            f"limits are unknown. Run `{_reopen_with_new_limits(repo, roadmap, phase)}` and then the phase "
            "with its source bundle."
        )
    return {
        "human_required": False, "blocker_class": "contract_bug", "blocker_summary": summary,
        "required_human_inputs": (), "access_attempts": (),
    }, ways_on


def _plans_in_the_folder(repo: Path, roadmap: Path, phase: str) -> list[Path]:
    """The phase's plans for this roadmap, also if they were made for an older text of it. The manifest may
    know plans with other names; the ones that it calls ``orphaned`` are given up."""
    found, wanted = set(), roadmap_repo_relative_path(repo, roadmap)
    for path in (repo / "plans").glob("phase-plan-v*-*.md"):
        metadata, match = plan_metadata(path), PLAN_RE.search(path.name)
        named = metadata.get("roadmap")
        if (metadata.get("phase") or (match.group(2) if match else "")).upper() == phase.upper() and (
            not named or normalize_roadmap_ref(named) == wanted
        ):
            found.add(path)
    for entry in () if _phase_manifest_disabled() else _phase_manifest_entries(repo):
        if (
            str(entry.phase_alias or "").upper() == phase.upper() and entry.roadmap_ref and entry.status != "orphaned"
            and normalize_roadmap_ref(entry.roadmap_ref.file) == wanted
        ):
            found.add(repo / entry.file)
    return sorted(found)


def _refuse_a_commit_outside_the_limits(
    repo: Path, roadmap: Path, phase: str, tree: str, *,
    plan_step: bool, source_bundle_path: str | Path | None, pipeline_mode: str | None,
    base: str = "HEAD", in_commit: str = "",
) -> tuple[dict[str, object], str] | None:
    """Every commit of a phase passes here: the files that ``tree`` changes, held to the write limits of
    the phase. Returns the blocker and the ways on. Raises if Git cannot tell the files.

    A plan step may always write its own plan, also if the bundle protects it, but not the roadmap.

    ``in_commit``: ``tree`` is this commit, which was made on ``base``. The blocker then has the files that
    a person must decide about as ``refused_files``."""
    listed = subprocess.run(
        ["git", "-C", str(repo), "diff-tree", "-r", "--no-renames", "--name-only", "-z", base, tree],
        capture_output=True, check=True,
    ).stdout
    paths = {os.fsdecode(name) for name in listed.split(b"\0") if name}
    current = find_plan_artifact(repo, phase, roadmap=roadmap)
    plans = [current or _latest_launch_plan_path(repo, roadmap, phase)]
    if plan_step and current is None:
        # The roadmap may have changed since the step wrote its plan, and no launch names that plan.
        # If there are several, all of them must allow the files.
        plans = _plans_in_the_folder(repo, roadmap, phase) or plans
    limits = [(plan, *_write_limits_of_a_started_phase(
        repo, roadmap, phase, plan, waiting=True,
        source_bundle_path=source_bundle_path, pipeline_mode=pipeline_mode)) for plan in plans]
    if plan_step:
        for plan in plans:
            paths -= set(parse_plan_ownership(repo, roadmap, plan).control_paths) - {
                roadmap_repo_relative_path(repo, roadmap)}
        planned_with = _write_limits_of_the_planning(repo, roadmap, phase)
        limits += [(plan, *planned_with) for plan in plans]
    if not paths:
        return None
    for plan, _bundle, problem in limits:
        if problem:
            stop = _unknown_limits_stop(repo, roadmap, phase, plan, problem, pipeline_mode)
            if not in_commit:
                return stop
            files = sorted(paths)
            more = f" and {len(files) - 5} more" if len(files) > 5 else ""
            return {**_look_at_the_commit(repo, roadmap, phase, (
                f"{stop[0]['blocker_summary']} Nobody can tell whether commit {in_commit[:12]} may have these files: "
                f"{shown_paths(files[:5])}{more}.")), "refused_files": files}, ""
    for plan, bundle, _problem in limits:
        blocker = _pipeline_boundary_blocker(
            repo, roadmap, plan, bundle, sorted(paths), phase=phase,
            changed_before=paths if in_commit else paths - _own_earlier_files(repo, roadmap, phase),
            in_commit=in_commit, why_a_person="Nothing shows that the phase itself left the file like this",
        )
        if blocker and in_commit:
            blocker["refused_files"] = [path for path in sorted(paths) if any(
                _pipeline_boundary_blocker(repo, roadmap, plan, bundle, [path], phase=phase)
                for plan, bundle, _problem in limits)]
        if blocker is not None:
            if len(plans) > 1:
                blocker["blocker_summary"] = (
                    f"{blocker['blocker_summary']} {phase} has {len(plans)} plans for this roadmap, and all of them "
                    "must allow the file." + _what_refuses_the_file(
                        repo, roadmap, plan, bundle, blocker["diagnostic"]["path"]))
            return blocker, ""
    return None


def _look_at_the_commit(repo: Path, roadmap: Path, phase: str, why: str) -> dict[str, object]:
    return {
        "human_required": True, "blocker_class": "dirty_worktree_conflict",
        "blocker_summary": (
            f"{why} The runner does not push this branch. Look at the commit, then run "
            f"`{_reopen_with_new_limits(repo, roadmap, phase)}`."
        ),
        "required_human_inputs": ("Look at the files of the last commit, then reopen the phase.",),
        "access_attempts": (),
    }


#: Why a push waits: the branch has a commit that a person must decide about.
COMMIT_HELD_BACK_REASON = "commit_waits_for_a_person"


def _files_added_to_the_commit(
    repo: Path, roadmap: Path, phase: str, base: str, checked_tree: str, **options,
) -> tuple[dict[str, object], dict[str, object]] | None:
    """The blocker and the closeout's record of the commit, if the commit made on ``base`` is not the checked
    tree, because a Git hook or somebody else added files that the write limits do not allow. The same if
    nobody can tell."""
    commit = _git_output_or_empty(repo, "rev-parse", "HEAD")
    try:
        if _git_output(repo, "rev-parse", f"{commit}^{{tree}}") == checked_tree:
            return None
        stop = _refuse_a_commit_outside_the_limits(
            repo, roadmap, phase, commit, base=base, in_commit=commit, **options)
    except (OSError, subprocess.SubprocessError):
        return _look_at_the_commit(repo, roadmap, phase, (
            f"Git cannot tell which files the last commit of phase {phase} changed, so nobody knows whether a hook "
            "added files that the write limits of its source bundle do not allow.")), {"commit_held_back": commit or base}
    if stop is None:
        return None
    files = stop[0].pop("refused_files")
    return stop[0], {"commit_held_back": commit, "files_before": {path: _file_in(repo, base, path) for path in files}}


def _file_in(repo: Path, commit: str, path: str) -> str | None:
    """Mode and hash of a file. Empty if ``commit`` does not have it, ``None`` if Git cannot tell."""
    result = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-z", "--full-tree", commit, "--", path], capture_output=True)
    return os.fsdecode(result.stdout) if result.returncode == 0 else None


#: Diagnostic-only (``reconcile.DIAGNOSTIC_EVENT_ACTIONS``): a person decided about a held commit whose phase
#: cannot be reopened any more, because the roadmap has changed. It changes no phase.
HELD_COMMIT_RELEASED_ACTION = "held_commit_released"


def held_commits(repo: Path, roadmap: Path | None = None, phase: str = "") -> list[dict[str, object]]:
    """The closeouts whose commit waits for a person (``_files_added_to_the_commit``), of one phase or of all.
    The roadmap that is written down with the commit counts, also if its file is gone."""
    held: list[dict[str, object]] = []

    def belongs(event: dict[str, object], where: object, its_roadmap: object, its_phase: object) -> bool:
        return str(event["phase"]).upper() == str(its_phase).upper() and roadmap_paths_match(
            event.get("repo"), event.get("roadmap"), Path(str(where)), Path(str(its_roadmap)))[0]

    for event in read_events(repo):
        metadata = event.get("metadata")
        closeout = metadata.get("closeout") if isinstance(metadata, dict) else None
        if event.get("action") in {"phase_reopen", "manual_recovery", "manual_repair", HELD_COMMIT_RELEASED_ACTION}:
            held = [other for other in held
                    if not belongs(other, event.get("repo"), event.get("roadmap"), event.get("phase"))]
        elif isinstance(closeout, dict) and closeout.get("commit_held_back"):
            held.append({**event, "closeout": closeout})
    return held if roadmap is None else [event for event in held if belongs(event, repo, roadmap, phase)]


def release_held_commits(repo: Path, roadmap: Path, phase: str, reason: str) -> None:
    append_payload(repo, {
        "timestamp": utc_now(), "repo": str(repo), "roadmap": str(roadmap), "phase": phase, "schema_version": 2,
        "action": HELD_COMMIT_RELEASED_ACTION, "metadata": {HELD_COMMIT_RELEASED_ACTION: {"reason": reason}},
    }, roadmap=None)


def _commits_held_back(repo: Path, source: str, remote: object, push_ref: object) -> list[dict[str, str]]:
    """The commits of ``held_commits`` that a push of ``source`` would publish. A rebase, an amended message or
    a squash gives a commit another hash. So its files count too: each must be as it was before the commit, or
    as the remote branch has it."""
    there = f"refs/remotes/{remote}/{str(push_ref).removeprefix('refs/heads/')}"

    def published(commit: str, files: dict[str, str | None]) -> bool:
        if _commit_in_head(repo, commit, source) is not None:
            return True
        return any(
            now is None or now not in (before, _file_in(repo, there, path))
            for path, before in files.items() for now in [_file_in(repo, source, path)])

    found = []
    for event in held_commits(repo):
        closeout, where = event["closeout"], (Path(str(event["repo"])), Path(str(event["roadmap"])))
        commit, phase = str(closeout["commit_held_back"]), str(event["phase"])
        if published(commit, closeout.get("files_before") or {}):
            found.append({"commit": commit, "phase": phase, "roadmap": roadmap_repo_relative_path(*where),
                          "command": _reopen_with_new_limits(*where, phase)})
    return found


def _stale_pipeline_plan_candidate(repo: Path, roadmap: Path, phase: str):
    for candidate in sorted((repo / "plans").glob("phase-plan-v*-*.md")):
        match = PLAN_RE.search(candidate.name)
        if not match or match.group(2).lower() != phase.lower():
            continue
        plan_roadmap = plan_metadata(candidate).get("roadmap")
        if plan_roadmap and normalize_roadmap_ref(plan_roadmap) != roadmap_repo_relative_path(repo, roadmap):
            continue  # the plan of another roadmap, with a bundle of its own
        diagnostic = pipeline_execution_plan_diagnostic(repo, candidate, phase=phase, roadmap=roadmap)
        if diagnostic is None and plan_artifact_diagnostic(repo, candidate, roadmap, phase) == "mismatched_roadmap_sha256":
            metadata = parse_pipeline_plan_metadata(candidate)
            if metadata.required:
                diagnostic = PipelineMetadataDiagnostic(
                    kind="mismatched_roadmap_sha256",
                    message="The plan was made for another version of the selected roadmap, but its Pipeline source bundle fits",
                    metadata=metadata,
                )
        if diagnostic is not None:
            return candidate, diagnostic
    return None


def _other_roadmap_only(diagnostic):
    """For a launch that continues a phase: a repair, or a work unit with a bundle given to the run.
    The phase's own work may have changed protected files by then, so only a bundle made for
    another roadmap stops it."""
    return diagnostic if diagnostic is not None and diagnostic.kind == "mismatched_roadmap_sha256" else None


def status_snapshot(repo: Path, roadmap: Path, pipeline_mode: str = "standalone", *, read_only: bool = True) -> StateSnapshot:
    require_literal(pipeline_mode, ("standalone", "pipeline_optional", "pipeline_required"), "pipeline mode")
    # #62: status_snapshot is a read path — reconcile in read-only mode by
    # construction so a `phase-loop status` invocation can never dirty
    # plans/manifest.json. Write-intent callers use reconcile() directly.
    snapshot = reconcile(repo, roadmap, read_only=read_only)
    recent_metrics = read_work_unit_metrics(repo, limit=50)
    return StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phases=snapshot.phases,
        current_phase=snapshot.current_phase,
        last_action="status",
        human_required=snapshot.human_required,
        blocker_class=snapshot.blocker_class,
        blocker_summary=snapshot.blocker_summary,
        required_human_inputs=snapshot.required_human_inputs,
        access_attempts=snapshot.access_attempts,
        dirty_paths=snapshot.dirty_paths,
        phase_owned_dirty_paths=snapshot.phase_owned_dirty_paths,
        previous_phase_owned_paths=snapshot.previous_phase_owned_paths,
        unowned_dirty_paths=snapshot.unowned_dirty_paths,
        pre_existing_dirty_paths=snapshot.pre_existing_dirty_paths,
        phase_owned_dirty=snapshot.phase_owned_dirty,
        terminal_summary=snapshot.terminal_summary,
        latest_metric=recent_metrics[-1] if recent_metrics else None,
        metrics_summary=summarize_work_unit_metrics(recent_metrics),
        closeout_terminal_status=snapshot.closeout_terminal_status,
        closeout_summary=snapshot.closeout_summary,
        work_units=snapshot.work_units,
        latest_work_unit=snapshot.latest_work_unit,
        pipeline_mode=pipeline_mode,
        ledger_warnings=snapshot.ledger_warnings,
        ledger_duplicates_skipped=snapshot.ledger_duplicates_skipped,
        **snapshot_provenance(roadmap),
    )


def _dirty_evidence_from_metadata(metadata: object) -> dict[str, object] | None:
    if not isinstance(metadata, dict):
        return None
    for key in ("terminal_summary", "completion_dirty_worktree", "plan_dirty_worktree", "incomplete_execute_dirty_worktree"):
        value = metadata.get(key)
        if not isinstance(value, dict):
            continue
        if not any(field in value for field in ("phase_owned_dirty_paths", "previous_phase_owned_paths")):
            continue
        return {
            "source": key,
            "dirty_paths": list(value.get("dirty_paths", ())),
            "phase_owned_dirty_paths": list(value.get("phase_owned_dirty_paths", ())),
            "previous_phase_owned_paths": list(value.get("previous_phase_owned_paths", ())),
            "phase_owned_dirty": bool(value.get("phase_owned_dirty", False)),
        }
    return None


# A phase only loses its cross-phase dirty-path lien when it has been dropped
# from the active plan: status `unplanned` (the roadmap was edited so the phase
# no longer exists as a unit) or absent from the roadmap entirely. That stale
# lien — with no owner left to recover — was the issue #1 dead-end.
#
# Every OTHER status keeps its lien (the gate still fires). Do NOT add `unknown`
# or `complete` here: `reconcile` reclassifies a still-dirty `executing` phase to
# `unknown` (reconcile.py: `phases[phase] = "unknown" if _dirty(repo) else
# "executing"`), and the gate only runs on a dirty tree — so `unknown` is exactly
# the disguise the canonical in-flight hazard wears when the gate fires. A
# `complete` phase can also legitimately hold preserved-but-uncommitted owned
# output. Skipping either would neutralize the gate. Firing is no longer a
# dead-end regardless of status: the refusal message surfaces the
# `--allow-cross-phase-dirty` bypass, which always dispatches.
_INACTIVE_DIRTY_OWNER_STATUSES = frozenset({"unplanned"})


def _start_gate_recovery_actions(offending_phase: str, offending_status: str) -> list[str]:
    """Recovery options for a refused start gate, ordered most-reliable first.

    The `--allow-cross-phase-dirty` bypass is the only path *proven* to always
    dispatch (it skips the gate and records an audited start_gate_bypassed
    event), so it leads. Committing or stashing the overlapping paths also clears
    the gate directly. `reconcile --to-status planned` is offered ONLY for a
    `blocked` offender — the sole status that command accepts — and carries
    `--allow-dirty`, because the overlapping path is dirty in the tree by
    definition when the gate fires (otherwise reconcile's dirty-tree guard would
    reject it too). Recommending a command the downstream guards reject was the
    issue #1 bug; these actions are all reachable from the refused state.
    """
    actions = [
        'rerun with `phase-loop run --allow-cross-phase-dirty "<reason>"` to '
        "bypass the gate (records an audited start_gate_bypassed event)",
        "commit the overlapping path(s): `git add -- <path>` for each that exists, then "
        "`git commit -m \"<message>\" -- <path> <path>` with all of them, also the old name of a rename; "
        "or set them aside with `git stash -u` (untracked output is counted as dirty)",
    ]
    if offending_status == "blocked":
        actions.append(
            f"phase-loop reconcile --phase {offending_phase} "
            "--to-status planned --allow-dirty --reason <text>"
        )
    return actions


def _last_recorded_dirty_owners(events: list[dict]) -> dict[str, str]:
    """The phase that last recorded each path as its own. A start-gate refusal never counts."""
    owners: dict[str, str] = {}
    for event in events:
        if event.get("action") == "start_gate_refused":
            continue
        evidence = _dirty_evidence_from_metadata(event.get("metadata")) or {}
        for key in ("phase_owned_dirty_paths", "previous_phase_owned_paths"):
            owners.update((str(path), str(event.get("phase", "")).upper()) for path in evidence.get(key, ()))
    return owners


def _refused_start_evidence(
    event: dict, recorded_by: dict[str, str], other_owners: set[str], current_dirty: dict[str, str]
) -> tuple[str, dict[str, object] | None]:
    """The still dirty paths of one of ``other_owners`` in a start-gate refusal, as its evidence."""
    metadata = event.get("metadata")
    gate = metadata.get("start_gate") if isinstance(metadata, dict) else None
    paths = gate.get("overlapping_dirty_paths") if isinstance(gate, dict) else None
    named = str(gate.get("offending_phase") or "").upper() if isinstance(gate, dict) else ""
    for path in paths if isinstance(paths, list) else ():
        owner = recorded_by.get(str(path), named)
        if owner in other_owners and path in current_dirty:
            owned = [str(item) for item in paths if recorded_by.get(str(item), named) == owner]
            return owner, {"source": "start_gate", "phase_owned_dirty_paths": owned}
    return named, None


def _cross_phase_dirty_start_gate(
    repo: Path,
    current_phase: str,
    phase_status: dict[str, str] | None = None,
) -> dict[str, object] | None:
    current_phase = current_phase.upper()
    current_dirty = live_path_names(_dirty_paths(repo))
    if not current_dirty:
        return None
    status_by_phase = {
        str(alias).upper(): str(status)
        for alias, status in (phase_status or {}).items()
    }
    events = [event for event in read_events(repo) if isinstance(event, dict)]
    recorded_by = _last_recorded_dirty_owners(events)
    other_owners = {
        alias for alias, status in status_by_phase.items()
        if alias != current_phase and status not in _INACTIVE_DIRTY_OWNER_STATUSES
    }
    scanned_events = 0
    phases_seen: set[str] = set()
    for event in reversed(events):
        # Notes that repeat a status and runs that never started say nothing new about ownership,
        # so they do not use up the window (agent-harness#2749). A refusal in it is still read.
        if _event_only_repeats_status(event):
            continue
        if scanned_events == 50:
            break
        if not _event_refused_before_launch(event):
            scanned_events += 1
        prior_phase = str(event.get("phase", "")).upper()
        if not prior_phase or prior_phase == current_phase:
            continue
        if event.get("action") == "start_gate_refused":
            # agent-harness#2743: a refusal lists the paths of the phase that caused it, not
            # of the phase it refused. Hold them for the phase that recorded them, and keep
            # looking for the refused phase's own record.
            prior_phase, evidence = _refused_start_evidence(event, recorded_by, other_owners, current_dirty)
            if evidence is None:
                continue
        elif _event_refused_before_launch(event):
            # Nothing ran, so its empty path lists say nothing about the phase's files.
            continue
        else:
            evidence = None if prior_phase in phases_seen else _dirty_evidence_from_metadata(event.get("metadata"))
            if evidence is None:
                continue
            phases_seen.add(prior_phase)
        # Only an in-flight phase can hold a dirty-path lien. A phase that is
        # unplanned/complete/unknown — or no longer in the roadmap at all (status
        # absent) — has no live claim on the tree, so its stale ownership must not
        # block dispatch with no recovery path (issue #1).
        offending_status = status_by_phase.get(prior_phase)
        if offending_status is None or offending_status in _INACTIVE_DIRTY_OWNER_STATUSES:
            continue
        candidate_paths = [
            str(path)
            for path in (
                list(evidence.get("phase_owned_dirty_paths", ()))
                + list(evidence.get("previous_phase_owned_paths", ()))
            )
            if str(path)
        ]
        overlapping = sorted({current_dirty[path] for path in candidate_paths if path in current_dirty})
        if not overlapping:
            continue
        return {
            "status": "refused",
            "current_phase": current_phase,
            "offending_phase": prior_phase,
            "offending_status": offending_status,
            "last_event_timestamp": event.get("timestamp"),
            "overlapping_dirty_paths": overlapping,
            "scanned_events": scanned_events,
            "dirty_evidence_source": evidence.get("source"),
            "current_dirty_paths": sorted(set(current_dirty.values())),
            "next_actions": _start_gate_recovery_actions(prior_phase, offending_status),
        }
    return None


def _start_gate_refused_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    action: str,
    selection,
    blocker: dict[str, object],
    start_gate: dict[str, object],
) -> LoopEvent:
    terminal_summary = build_terminal_summary(
        terminal_status="blocked",
        terminal_blocker=blocker,
        verification_status="blocked",
        next_action=(
            f"Resolve dirty output from {start_gate['offending_phase']} before dispatching {phase}: "
            + " or ".join(str(item) for item in start_gate["next_actions"])
        ),
        dirty_paths=tuple(start_gate["overlapping_dirty_paths"]),
        unowned_dirty_paths=tuple(start_gate["overlapping_dirty_paths"]),
    )
    return LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=phase,
        action="start_gate_refused",
        status="blocked",
        model=selection.model,
        reasoning_effort=selection.effort,
        source=selection.source,
        override_reason=selection.override_reason,
        blocker=blocker,
        metadata={
            "trigger_action": action,
            "start_gate": start_gate,
            "terminal_summary": terminal_summary,
        },
        **event_provenance(roadmap, phase),
    )


def _start_gate_bypassed_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    action: str,
    selection,
    reason: str | None,
    start_gate: dict[str, object],
) -> LoopEvent:
    bypassed = dict(start_gate)
    bypassed["status"] = "bypassed"
    bypassed["reason"] = str(reason or "").strip()
    return LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=phase,
        action="start_gate_bypassed",
        status="planned",
        model=selection.model,
        reasoning_effort=selection.effort,
        source=selection.source,
        override_reason=selection.override_reason,
        metadata={
            "trigger_action": action,
            "start_gate": bypassed,
        },
        **event_provenance(roadmap, phase),
    )


def _governed_not_live_warning(run_mode: str) -> str | None:
    """Operator notice describing exactly how much governed enforcement is active.

    The planning gate and the pre-merge gate BOTH run live. The pre-merge gate
    runs INSIDE the closeout — after `git add`, before the commit — and reviews
    the EXACT staged index (`git diff --cached`), so the panel reviews precisely
    what will be committed. It is FAIL-CLOSED (governed is the opt-in enforcement
    mode): a genuine `block`, an unparseable verdict, or no reviewer disjoint from
    the author's vendor(s) HOLDS the merge as a non-human `review_gate_block`
    (never `human_required`; None for autonomous). One honest caveat remains: a
    held phase is not auto-repaired — the findings-driven executor re-dispatch is
    the documented remaining thread.
    """
    if run_mode == "governed":
        return (
            "phase-loop: NOTE — run_mode=governed: the planning and pre-merge gates are "
            "LIVE and FAIL-CLOSED. The pre-merge gate reviews the exact staged index "
            "(git diff --cached) inside the closeout, before the commit, via the real "
            "subscription panel (codex+gemini+claude+grok when available; Claude defaults "
            "to print). A block, an unparseable verdict, or no disjoint reviewer HOLDS "
            "the merge as a non-human review_gate_block. Caveat: a held phase is not "
            "auto-repaired (the findings-driven re-dispatch is the remaining thread). "
            "Track model-routing-v2."
        )
    return None


@contextlib.contextmanager
def _work_unit_admission_lock(repo: Path):
    """agent-harness#2051: serialize allocating a direct-lane attempt number with writing its
    state and launch event, across threads and processes, so overlapping calls for one lane
    get distinct attempts. Held only for that write, never across a launch."""
    from .file_lock import acquire_exclusive, release_exclusive
    from .runtime_paths import mkdir_non_group_writable

    lock_dir = repo / ".phase-loop"
    mkdir_non_group_writable(lock_dir, mode=0o755)
    with (lock_dir / "work-unit-admission.lock").open("a+", encoding="utf-8") as handle:
        acquire_exclusive(handle)
        try:
            yield
        finally:
            release_exclusive(handle)


def _host_executor_check(selected: str, *, run_mode: str) -> Callable[[object], None]:
    """agent-harness#2051: the ``executor_check`` for a phase or direct-lane host request.
    A governed run refuses a routed executor (``GovernedExecutorRefused``, turned into the
    typed result) and keeps the selected native executor (``HostOverrideViolation``, as for
    delegation), so the ledger's author attribution names what launches. An autonomous run
    accepts what host preparation proposes, as before."""
    pin = pin_executor(selected)

    def check(candidate: object) -> None:
        require_executor_allowed(candidate, boundary="host_request", run_mode=run_mode)
        if run_mode == "governed":
            pin(candidate)

    return check


def _in_run_mode_scope(effective_mode: Callable[[Mapping[str, Any]], str | None]):
    """agent-harness#2051: run the decorated entry point inside ``run_mode_scope`` for the
    mode ``effective_mode`` computes from its bound arguments (``None``: no scope), so the
    launch boundaries (``require_executor_allowed``) see the run's effective mode."""

    def decorate(fn):
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            mode = effective_mode(bound.arguments)
            if mode is None:
                return fn(*args, **kwargs)
            with run_mode_scope(mode):
                return fn(*args, **kwargs)

        return wrapper

    return decorate


def _in_review_round_scope(fn):
    """Count governed review rounds per run: each ``run_loop`` starts its own count."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with review_round_scope():
            return fn(*args, **kwargs)

    return wrapper


def _admission_snapshot(repo: Path, roadmap: Path, *, read_only: bool = False) -> StateSnapshot:
    # Later reconciliations may follow real work. Never label those safe to retry.
    try:
        return reconcile(repo, roadmap, read_only=read_only)
    except PendingPublication as exc:
        raise PendingPublicationAtAdmission(*exc.args) from exc


@_in_run_mode_scope(lambda args: args["run_mode"] if args["run_mode"] in RUN_MODES else None)
@_in_review_round_scope
def run_loop(
    repo: Path,
    roadmap: Path,
    phase: str | None = None,
    max_phases: int = 1,
    max_phases_explicit: bool = False,
    full_phase: bool = False,
    no_deprecation_hints: bool = False,
    model_profile: str | None = None,
    executor: str | None = None,
    allowed_executors: tuple[str, ...] = (),
    fallback_executors: tuple[str, ...] = (),
    disabled_executors: tuple[str, ...] = (),
    required_capabilities: tuple[str, ...] = (),
    model: str | None = None,
    effort: str | None = None,
    dry_run: bool = False,
    json_output: bool = False,
    action: str = "run",
    maintenance_options: MaintenanceOptions | None = None,
    observe: bool = True,
    keep_run_tmp: bool = False,
    stream_output: bool = False,
    bypass_approvals: bool = False,
    heartbeat_interval_seconds: int = 30,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    heartbeat_enabled: bool = True,
    closeout_mode: str = "manual",
    enable_tier_3: bool = False,
    tier_3_budget: int = 3,
    command_adapter_name: str | None = None,
    command_template: str | None = None,
    product_action_override: str | None = None,
    claude_execution_mode: str | None = None,
    work_unit_mode: bool = False,
    rotate_executors: str | None = None,
    rotation_mode: str = "phase",
    rotation_on_policy_pin: str = "skip",
    lane_scheduler_mode: str = "concurrent",
    max_parallel_lanes: int = 4,
    lane_memory_budget_bytes: int | None = None,
    source_bundle_path: str | Path | None = None,
    pipeline_mode: str | None = None,
    output_path: str | Path | None = None,
    stuck_loop_iterations: int = 5,
    stuck_loop_minutes: int = 30,
    force_replan: bool = False,
    dispatch_lock_enabled: bool = True,
    parallel_dispatch: bool = False,
    phase_scheduler_mode: str = "off",
    caller_run_id: str | None = None,
    lease_authority: object | None = None,
    allow_cross_phase_dirty_reason: str | None = None,
    allow_unowned_reason: str | None = None,
    run_mode: str = "autonomous",
    jevdrill_adapter: object | None = None,
    cancel_event=None,
    pi_plan_target: OfflinePiPlanTarget | None = None,
) -> tuple[StateSnapshot, list[LaunchResult]]:
    pi_plan = None
    if pi_plan_target is not None:
        from .lane_launch import lane_placement_mode
        from .pipeline_adapter.flag import dispatch_lock_enabled as operator_dispatch_lock_enabled
        from .thin_openshell_runner import OfflinePiPlanTarget, PiPlanRun

        if (
            type(pi_plan_target) is not OfflinePiPlanTarget or os.name != "posix"
            or not isinstance(phase, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", phase)
            or executor != "pi" or max_phases != 1 or full_phase or not observe
            or run_mode != "autonomous" or closeout_mode != "manual"
            or not dispatch_lock_enabled or not operator_dispatch_lock_enabled()
            or parallel_dispatch or phase_scheduler_mode != "off"
            or jevdrill_adapter is not None or lease_authority is not None
            or action != "run" or product_action_override not in {None, "plan"} or force_replan
            or work_unit_mode or rotate_executors or command_template or command_adapter_name
            or fallback_executors or bypass_approvals or enable_tier_3 or allow_unowned_reason is not None
            or allow_cross_phase_dirty_reason is not None
            or source_bundle_path or os.environ.get("PHASE_LOOP_SOURCE_BUNDLE")
            or (pipeline_mode or os.environ.get("PHASE_LOOP_PIPELINE_MODE") or "standalone") != "standalone"
            or "PI_SANDBOX_PLACEMENT" in os.environ or lane_placement_mode() != "disabled"
        ):
            raise ValueError("offline Pi planning requires one explicit standalone Pi plan with manual serial closeout")
        repo = Path(repo).resolve()
        phase = phase.upper()
        pi_plan = PiPlanRun(pi_plan_target, repo, roadmap, phase, cancel_event)
        roadmap = pi_plan.roadmap
        if phase not in {alias.upper() for alias in parse_roadmap_phases(roadmap)}:
            raise ValueError("offline Pi planning phase is missing from the selected roadmap")
        pi_plan.check_destination()
    if jevdrill_adapter is not None and (parallel_dispatch or phase_scheduler_mode != "off"):
        raise ValueError("JEV Drill integration requires serial phase dispatch")
    if closeout_mode not in CLOSEOUT_MODES:
        raise ValueError(f"invalid closeout mode: {closeout_mode}")
    if phase_scheduler_mode not in PHASE_SCHEDULER_MODES:
        raise ValueError(f"invalid phase scheduler mode: {phase_scheduler_mode}")
    if run_mode not in RUN_MODES:
        raise ValueError(f"invalid run mode: {run_mode}")
    effective_keep_run_tmp = bool(keep_run_tmp or keep_run_tmp_from_env())
    _governed_warning = _governed_not_live_warning(run_mode)
    if _governed_warning:
        # Fail loud, not silent (see docs/research/model-routing-v2-integration.md).
        print(_governed_warning, file=sys.stderr)
    # CS-0.6 top-of-loop advisory: a one-shot, non-blocking notice mirroring
    # `_governed_warning` above. A pure pre-scan (see consiliency_gates); a repo
    # with no `.consiliency/manifest` (no consent) is silent. try/except-guarded
    # so a bug here can never take down run_loop -- worst case it degrades to
    # silent, never raises.
    try:
        _top_of_loop_consiliency_gates = scan_consiliency_gates(repo)
    except Exception:
        _top_of_loop_consiliency_gates = None
    if _top_of_loop_consiliency_gates and _top_of_loop_consiliency_gates.get("status") in {"warn", "blocked"}:
        print(
            "phase-loop: .consiliency L0 gate findings "
            f"(status={_top_of_loop_consiliency_gates.get('status')}; non-blocking by default; "
            "set PHASE_LOOP_CONSILIENCY_GATES=off to silence)",
            file=sys.stderr,
        )
    # Slice G: bounded top-of-loop git-discipline self-heal. Detection is always
    # safe (pure reporting of the pipeline-owned vs human ref partition +
    # naming-drift advisories, human_required=False); the only auto-fix is the
    # inherently-idempotent `git worktree prune`. Deletion of the deletable set
    # is NOT performed here -- it is left to the opt-in `apply_self_heal_deletions`
    # which re-asserts the NEVER-DELETE-HUMAN-REFS partition at the mutation
    # boundary. try/except-guarded so a bug here can never take down run_loop.
    try:
        from .git_discipline import reconcile_git_discipline

        _git_discipline_self_heal = reconcile_git_discipline(Path(repo), execute_prune=True)
    except Exception:
        _git_discipline_self_heal = None
    if _git_discipline_self_heal and _git_discipline_self_heal.get("findings"):
        print(
            "phase-loop: git-discipline self-heal findings "
            f"({len(_git_discipline_self_heal['findings'])} advisory; non-blocking; "
            "human refs never touched)",
            file=sys.stderr,
        )
    # Baseline ledger length so the run-end review-findings summary reports only
    # events appended during THIS invocation, not the whole persisted ledger
    # across bounded `--max-phases` batches.
    _run_event_baseline = len(read_events(repo))
    if (
        phase_scheduler_mode == "concurrent"
        and closeout_mode == "manual"
        and concurrent_real_exec_integration_enabled()
    ):
        # Footgun guard (#130): real-exec concurrent transport lands each child's
        # DIRTY work on main; only a committing closeout (commit/push) commits it
        # before the next wave. Under manual closeout the work stays dirty on main
        # and the next wave's cross-phase start gate refuses — an opaque failure.
        # Fail loudly at startup instead.
        raise ValueError(
            "concurrent real-exec integration (PHASE_LOOP_CONCURRENT_REAL_EXEC) "
            "requires --closeout-mode commit or push; manual closeout would strand "
            "transported dirty work on the pipeline branch across waves"
        )
    if allow_cross_phase_dirty_reason is not None and not allow_cross_phase_dirty_reason.strip():
        raise ValueError("allow_cross_phase_dirty_reason must not be empty")
    allow_cross_phase_dirty_reason = allow_cross_phase_dirty_reason.strip() if allow_cross_phase_dirty_reason else None
    # BREAKGLASS: allow_unowned_reason is threaded RAW (None vs "" preserved) so the
    # closeout backstop can distinguish "no override requested" (None) from "override
    # requested with an empty reason" ("") and emit operator_override_missing_reason for
    # the latter. The CLI rejects an empty reason pre-run_loop; this preserves the
    # distinction for programmatic callers.
    if not isinstance(max_parallel_lanes, int) or max_parallel_lanes < 1:
        raise ValueError("max_parallel_lanes must be a positive integer")
    if lane_memory_budget_bytes is not None and (not isinstance(lane_memory_budget_bytes, int) or lane_memory_budget_bytes < 1):
        raise ValueError("lane_memory_budget_bytes must be a positive integer")
    require_literal(lane_scheduler_mode, ("off", "serialized", "concurrent"), "lane scheduler mode")
    try:
        rotation_state = RotationState.from_csv(
            rotate_executors,
            mode=rotation_mode,
            on_policy_pin=rotation_on_policy_pin,
        )
    except ValueError as exc:
        selection = resolve_profile(model_profile or product_action_override or "execute", model=model, effort=effort)
        blocker = {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"Invalid executor rotation options: {exc}",
            "required_human_inputs": (),
        }
        snapshot = _admission_snapshot(repo, roadmap, read_only=dry_run)
        selected = _select_ready_phase(repo, roadmap, snapshot.phases, phase)
        snapshot = StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phases=snapshot.phases,
            current_phase=selected,
            last_action=action,
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            human_required=False,
            blocker_class="contract_bug",
            blocker_summary=str(blocker["blocker_summary"]),
            required_human_inputs=(),
            **snapshot_provenance(roadmap),
        )
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=selected or "UNKNOWN",
                action=action,
                status="blocked",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                blocker=blocker,
                metadata={
                    "rotation": {
                        "status": "blocked",
                        "reason": "invalid_rotation_options",
                        "rotate_executors": rotate_executors,
                        "rotation_mode": rotation_mode,
                        "rotation_on_policy_pin": rotation_on_policy_pin,
                    },
                    "terminal_summary": build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=blocker,
                        verification_status="blocked",
                        next_action="Fix --rotate-executors, --rotation-mode, or --rotation-on-policy-pin before relaunching.",
                    ),
                },
                **event_provenance(roadmap, selected or "UNKNOWN"),
            ),
        )
        _write_state_and_handoff(
            repo,
            roadmap,
            snapshot,
            action=action,
            results=[],
            output_path=output_path,
            override_phase=selected,
            source_bundle_path=source_bundle_path or os.environ.get("PHASE_LOOP_SOURCE_BUNDLE"),
            pipeline_mode=pipeline_mode or os.environ.get("PHASE_LOOP_PIPELINE_MODE"),
        )
        return snapshot, []
    explicit_product_action = (
        product_action_override.lower()
        if isinstance(product_action_override, str) and product_action_override.lower() in PRODUCT_LOOP_ACTIONS
        else None
    )
    effective_source_bundle_path = source_bundle_path or os.environ.get("PHASE_LOOP_SOURCE_BUNDLE")
    effective_pipeline_mode = pipeline_mode or os.environ.get("PHASE_LOOP_PIPELINE_MODE") or "standalone"
    if action == "maintain-skills":
        return run_maintenance(
            repo=repo,
            roadmap=roadmap,
            options=maintenance_options or MaintenanceOptions(),
            model_profile=model_profile,
            model=model,
            effort=effort,
            dry_run=dry_run,
            json_output=json_output,
            observe=observe,
            stream_output=stream_output,
            bypass_approvals=bypass_approvals,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            quiet_warning_seconds=quiet_warning_seconds,
            quiet_blocker_seconds=quiet_blocker_seconds,
            heartbeat_enabled=heartbeat_enabled,
        )

    snapshot = _admission_snapshot(repo, roadmap, read_only=dry_run)
    classifications = snapshot.phases
    if pi_plan is not None and classifications.get(phase) != "unplanned":
        raise ValueError("offline Pi planning requires an unplanned phase")
    selected = _select_ready_phase(repo, roadmap, classifications, phase)
    results: list[LaunchResult] = []
    # agent-harness#2051: governed executor refusals recorded in this run. A run that
    # refused and launched nothing writes no TUI handoff (its blocked event stands).
    governed_executor_refusals: list[dict[str, object]] = []
    selection = resolve_profile(model_profile or explicit_product_action or "execute", model=model, effort=effort)
    caller_run_id = caller_run_id or os.environ.get("PHASE_LOOP_CALLER_RUN_ID") or f"phase-loop-{uuid.uuid4().hex}"
    dispatch_lock_context = _null_context()
    if dispatch_lock_enabled and not dry_run:
        try:
            dispatch_lock_context = DispatchLock(repo, roadmap, caller_run_id=caller_run_id).acquire()
        except DispatchLockContention as exc:
            blocker = {
                "human_required": False,
                "blocker_class": "concurrent_dispatch",
                "blocker_summary": exc.blocker_summary(roadmap),
                "required_human_inputs": (),
            }
            snapshot = StateSnapshot(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phases=classifications,
                current_phase=selected,
                last_action=action,
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                human_required=False,
                blocker_class="concurrent_dispatch",
                blocker_summary=str(blocker["blocker_summary"]),
                required_human_inputs=(),
                terminal_summary=build_terminal_summary(
                    terminal_status="blocked",
                    terminal_blocker=blocker,
                    verification_status="blocked",
                    next_action=str(blocker["blocker_summary"]),
                ),
                **snapshot_provenance(roadmap),
            )
            append_event(
                repo,
                LoopEvent(
                    timestamp=utc_now(),
                    repo=str(repo),
                    roadmap=str(roadmap),
                    phase=selected or "UNKNOWN",
                    action=action,
                    status="blocked",
                    model=selection.model,
                    reasoning_effort=selection.effort,
                    source=selection.source,
                    override_reason=selection.override_reason,
                    blocker=blocker,
                    metadata={
                        "dispatch_lock": {
                            "status": "blocked",
                            "lock_path": str(exc.lock_path),
                            "holder_pid": exc.holder_pid,
                            "elapsed_seconds": exc.elapsed_seconds,
                            "roadmap": exc.roadmap or str(roadmap),
                        },
                        "terminal_summary": snapshot.terminal_summary,
                    },
                    **event_provenance(roadmap, selected or "UNKNOWN"),
                ),
            )
            _write_state_and_handoff(
                repo,
                roadmap,
                snapshot,
                action=action,
                results=[],
                output_path=output_path,
                override_phase=selected,
                source_bundle_path=effective_source_bundle_path,
                pipeline_mode=effective_pipeline_mode,
            )
            return snapshot, []
    blocker = active_loop_blocker(repo, desired_mode="product")
    if blocker:
        snapshot = StateSnapshot(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phases=classifications,
            current_phase=selected,
            last_action=action,
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            human_required=blocker.human_required,
            blocker_class=blocker.blocker_class,
            blocker_summary=blocker.blocker_summary,
            required_human_inputs=blocker.required_human_inputs,
            **snapshot_provenance(roadmap),
        )
        _write_state_and_handoff(
            repo,
            roadmap,
            snapshot,
            action=action,
            results=[],
            output_path=output_path,
            override_phase=selected,
            source_bundle_path=effective_source_bundle_path,
            pipeline_mode=effective_pipeline_mode,
        )
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=selected or "UNKNOWN",
                action=action,
                status="blocked",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                blocker=blocker.to_json(),
                metadata={"active_loop": {"status": "blocked"}},
                **event_provenance(roadmap, selected or "UNKNOWN"),
            ),
        )
        return snapshot, []

    loop_context = active_loop(repo, "product") if not dry_run else _null_context()
    current = selected
    phase_cycles_completed = 0
    coordinator_waves = tuple(iter_waves(roadmap)) if parallel_dispatch and phase is None else ()
    coordinator_started_waves: set[int] = set()
    # Blocked phases the concurrent scheduler already gave a serial turn in this run,
    # ahead of independent work (agent-harness#2737) or because no phase was ready
    # (agent-harness#2783).
    serial_turn_taken: set[str] = set()
    # Phases that were blocked and whose repair was started in this run, and those that were
    # started again because their blocker no longer applied, for example after a repair of the
    # plan. The concurrent scheduler repairs a phase at most once per run and starts it again
    # at most once before and once after that (agent-harness#2785).
    repaired_this_run: set[str] = set()
    restarted_this_run: set[str] = set()
    # The phases that were already blocked at this run's first scheduling step.
    blocked_at_start: frozenset[str] | None = None
    # agent-harness#2824: closeouts of earlier runs whose commit still waits for a push. A run
    # tries each of them once.
    unpushed_closeouts: dict[str, dict[str, object]] = {
        item: closeout for item, status in classifications.items() if status == "blocked"
        and (closeout := _failed_closeout_push(repo, roadmap, item)) is not None
    } if closeout_mode == "push" and not dry_run else {}
    # Set per-phase by the concurrent scheduler so _prepare_phase_launch targets
    # the phase's isolated worktree; None for the serial/coordinator paths.
    concurrent_exec_repo: Path | None = None
    # Initialized before the loop so the concurrent path (which runs before the
    # loop's own assignment) reads None rather than an unbound name.
    coordinator_wave: tuple[int, tuple[str, ...]] | None = None
    if coordinator_waves and not max_phases_explicit:
        max_phases = sum(len(wave) for wave in coordinator_waves)
    elif phase_scheduler_mode == "concurrent" and phase is None and not max_phases_explicit:
        # Mirror the coordinator auto-size: without it the CLI default
        # (max_phases=1) would dispatch only the first wave and stop before the
        # concurrent wave ever fires. Size to the roadmap's total phase count so
        # the loop can walk every wave.
        max_phases = max(sum(len(wave) for wave in iter_waves(roadmap)), 1)
    iterations_remaining = max_phases if not full_phase else max(max_phases * 4, max_phases)
    if max_phases_explicit and not full_phase and not no_deprecation_hints and selected is not None:
        append_event(
            repo,
            LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=selected,
                action=action,
                status=classifications.get(selected, "unknown"),
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                metadata={
                    "max_phases_hint": {
                        "status": "emitted",
                        "legacy_unit": "dispatched_actions",
                        "full_phase_unit": "complete_phase_cycles",
                        "message": "--max-phases counts dispatched actions unless --full-phase is set.",
                    }
                },
                **event_provenance(roadmap, selected),
            ),
        )
    with dispatch_lock_context, loop_context:
        # Admission above predates the lock. Another writer may have exited in between.
        try:
            require_settled(repo, roadmap)
        except PendingPublication as exc:
            raise PendingPublicationAtAdmission(*exc.args) from exc

        def _execution_source_bundle(phase_alias: str, phase_plan: Path | None):
            # Asked after the full check of an execution, or to finish what a phase has started.
            return _present_write_limits(
                repo, roadmap, phase_alias, phase_plan,
                source_bundle_path=effective_source_bundle_path, pipeline_mode=effective_pipeline_mode)

        def _bundle_of_a_started_phase(phase_alias: str, phase_plan: Path | None):
            return _write_limits_of_a_started_phase(
                repo, roadmap, phase_alias, phase_plan,
                source_bundle_path=effective_source_bundle_path, pipeline_mode=effective_pipeline_mode)

        def _run_deferred_phase_closeout(
            phase_alias: str,
            closeout_snapshot: StateSnapshot,
            closeout_selection,
            failed_push: dict[str, object] | None = None,
        ) -> tuple[str, LoopEvent]:
            pending_meta = pending_run_scratch_for_phase(repo, phase_alias, roadmap=roadmap)
            pending_handle = RunScratchHandle.from_metadata(repo, pending_meta) if pending_meta else None
            ctx = (
                run_tmp_context(pending_handle.tmp_dir)
                if pending_handle is not None and pending_handle.tmp_dir.is_dir()
                else contextlib.nullcontext()
            )
            with ctx:
                new_status, closeout_event = _perform_phase_closeout(
                    repo,
                    roadmap,
                    phase_alias,
                    closeout_snapshot,
                    closeout_selection,
                    action=action,
                    closeout_mode=closeout_mode,
                    allow_unowned_reason=allow_unowned_reason,
                    run_mode=run_mode,
                    failed_push=failed_push,
                    source_bundle_path=effective_source_bundle_path,
                    pipeline_mode=effective_pipeline_mode,
                )
            cleanup_result: dict[str, object] = {}
            if pending_handle is not None:
                effective_keep = bool(pending_handle.keep_run_tmp or effective_keep_run_tmp)
                cleanup_result = cleanup_run_tmp(
                    pending_handle,
                    succeeded=new_status == "complete",
                    keep_run_tmp=effective_keep,
                )
                if cleanup_result:
                    meta = (
                        dict(closeout_event.metadata)
                        if isinstance(closeout_event.metadata, dict)
                        else {}
                    )
                    meta["run_tmp_cleanup"] = cleanup_result
                    if isinstance(meta.get("terminal_summary"), dict):
                        meta["terminal_summary"] = apply_run_tmp_cleanup_summary(
                            meta["terminal_summary"], cleanup_result
                        )
                    closeout_event = replace(closeout_event, metadata=meta)
            append_event(repo, closeout_event)
            if pending_handle is not None and new_status == "complete":
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=phase_alias,
                        action="run_scratch_resolved",
                        status="complete",
                        model=closeout_selection.model,
                        reasoning_effort=closeout_selection.effort,
                        source=closeout_selection.source,
                        metadata={
                            "scratch_token": pending_handle.scratch_token,
                            "run_tmp_cleanup": cleanup_result,
                        },
                        **event_provenance(roadmap, phase_alias),
                    ),
                )
            return new_status, closeout_event

        def _governed_refusal_outcome(refusal) -> "_DispatchOutcome":
            # agent-harness#2051: the typed blocked result for a governed executor refusal,
            # whichever stage raised it (selection, host preparation, builder output or a
            # concurrent lane's spec). It records no authorship.
            governed_executor_refusals.append(refusal.to_json())
            classifications[alias] = "blocked"
            refusal_blocker = {
                "human_required": False,
                "blocker_class": "review_gate_block",
                "blocker_summary": refusal.summary,
                "required_human_inputs": (),
            }
            append_event(repo, LoopEvent(
                timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=alias,
                action=action, status="blocked", model=selection.model,
                reasoning_effort=selection.effort, source=selection.source,
                override_reason=selection.override_reason, blocker=refusal_blocker,
                metadata={
                    "governed_executor_refusal": refusal.to_json(),
                    "terminal_summary": build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=refusal_blocker,
                        verification_status="blocked",
                        next_action=refusal.remediation,
                    ),
                },
                **event_provenance(roadmap, alias),
            ))
            return _DispatchOutcome("break", None)

        def _prepare_phase_launch(
            *, start_lanes: bool = False,
        ) -> "tuple[_DispatchOutcome | None, _DispatchPrep | None]":
            """``start_lanes``: treat a blocked phase as planned, because its lanes have yet to run."""
            nonlocal blocker, current, executor, phase_aliases, selection, snapshot, wave_index
            from .lane_wave_executor import lane_recovery_blocker
            if recovery_details := lane_recovery_blocker(repo, alias):
                recovery = {"human_required": False, "blocker_class": "contract_bug",
                            "blocker_summary": "lane_recovery_required", "required_human_inputs": ()}
                if _pi_lanes_go_to_openshell():
                    recovery["blocker_summary"] = _lane_recovery_text(
                        repo, roadmap, alias, "lane_recovery_required", recovery_details)
                classifications[alias] = "blocked"
                append_event(repo, LoopEvent(
                    timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=alias,
                    action=action, status="blocked", model=selection.model,
                    reasoning_effort=selection.effort, source=selection.source,
                    blocker=recovery, metadata={"lane_scheduler": {"reason": "lane_recovery_required", **recovery_details}},
                    **event_provenance(roadmap, alias),
                ))
                return (_DispatchOutcome("break", None), None)
            # #145: the fresh, injected operator-approval metadata for a release-dispatch
            # launch (None for non-release or when the gate fail-closed above).
            resolved_operator_approval: dict[str, object] | None = None
            # The selection for the deferred governed planning gate (None: no gate).
            planning_gate_selection = None
            # Digest of the plan a governed planning approval covers. Execution must launch
            # exactly this plan (None: no approval applies to this launch).
            governed_plan_sha256: str | None = None

            def _arm_planning_gate() -> None:
                # Decided once, after the action is known, for every branch that executes.
                nonlocal planning_gate_selection, governed_plan_sha256
                needed, governed_plan_sha256 = _planning_review_needed(repo, roadmap, alias, plan)
                if needed:
                    planning_gate_selection = selection

            def _governed_executor_refused(candidate: object) -> "tuple[_DispatchOutcome, None] | None":
                # agent-harness#2051: the one choke point for a phase's executor. A governed
                # run refuses a routed executor (Pi) where it is resolved, before any launch
                # spec, launch.json, host request, journal or handoff exists. The refusal
                # event names the executor only in metadata, so it is not authorship.
                refusal = governed_executor_refusal(candidate, run_mode=run_mode)
                if refusal is None:
                    return None
                return _record_governed_refusal(refusal)

            def _record_governed_refusal(refusal) -> "tuple[_DispatchOutcome, None]":
                return (_governed_refusal_outcome(refusal), None)

            def _deferred_planning_gate() -> "tuple[_DispatchOutcome, None] | None":
                # agent-harness#2051: deferred until the executor checks (and, with a host
                # integration, the host-prepared executor) are accepted.
                _pgate = _governed_planning_gate(
                    repo, roadmap, alias, plan, snapshot, planning_gate_selection, action,
                    governed_plan_sha256,
                )
                if _pgate is None:
                    return None
                classifications[alias], _pgate_event = _pgate
                append_event(repo, _pgate_event)
                return (_DispatchOutcome("break", None), None)

            def _dry_run_closeout_preview(pending_status: str) -> _DispatchOutcome:
                # #78: a dry run must never perform closeout side effects (governed
                # premerge panel, ``git add``, commit). Preview the pending closeout
                # and break WITHOUT threading ``dry_run`` into ``_perform_phase_closeout`` —
                # the guard lives at the call site so the closeout body stays
                # side-effect-free by construction (mirrors the launch-path dry-run
                # short-circuit that terminates with a ``dry_run`` terminal).
                terminal_summary = build_terminal_summary(
                    terminal_status="dry_run",
                    terminal_blocker=None,
                    verification_status="not_run",
                    next_action=(
                        f"Dry run only; closeout for {alias} was previewed, not performed "
                        "(no panel launched, index and worktree unchanged)."
                    ),
                )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status=classifications.get(alias, pending_status),
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        metadata={
                            "dry_run_only": True,
                            "closeout_preview": {
                                "pending_status": pending_status,
                                "closeout_mode": closeout_mode,
                            },
                            "terminal_summary": terminal_summary,
                            "pipeline_mode": effective_pipeline_mode,
                        },
                        **event_provenance(roadmap, alias),
                    ),
                )
                return _DispatchOutcome("break", None)
            if stop_requested(repo):
                current = alias
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action="operator_halt",
                        status=classifications.get(alias, "unknown"),
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        metadata=operator_halt_metadata(repo),
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            # Stuck-loop detection: refuse to dispatch another iteration if
            # this phase has been ping-ponging in `(action=run, status=executing)`
            # past the iteration cap or time ceiling.
            stuck = detect_stuck_loop(
                repo,
                roadmap,
                alias,
                max_iterations=stuck_loop_iterations,
                max_minutes=stuck_loop_minutes,
            )
            if stuck is not None:
                classifications[alias] = "blocked"
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action="run",
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        blocker={
                            "human_required": True,
                            "blocker_class": "stuck_loop",
                            "blocker_summary": (
                                f"Phase {alias} has been in run/executing for "
                                f"{stuck.get('iteration_count')} iterations over "
                                f"{stuck.get('elapsed_minutes')} minutes without "
                                f"converging to complete or blocked "
                                f"(trigger: {stuck.get('trigger')}). Investigate "
                                f"the executor's terminal_status emission; consider "
                                f"`phase-loop reopen --phase {alias}` to reset and "
                                f"re-plan, or `phase-loop reconcile` if the work is "
                                f"actually complete."
                            ),
                            "required_human_inputs": (),
                            "access_attempts": (),
                        },
                        metadata={"stuck_loop": stuck},
                        **event_provenance(roadmap, alias),
                    ),
                )
                current = alias
                return (_DispatchOutcome("break", None), None)
            if dry_run and results and alias == current:
                return (_DispatchOutcome("break", None), None)
            current = alias
            if coordinator_wave is not None:
                wave_index, phase_aliases = coordinator_wave
                _append_coordinator_event(
                    repo=repo,
                    roadmap=roadmap,
                    phase=alias,
                    action="coordinator.phase_dispatched",
                    status=classifications.get(alias, "unknown"),
                    selection=selection,
                    metadata={
                        "wave_index": wave_index,
                        "phase_alias": alias,
                        "phase_aliases": list(phase_aliases),
                    },
                )
            if classifications.get(alias) in {"awaiting_phase_closeout", "blocked"} and alias != snapshot.current_phase:
                # agent-harness#2738: this phase is not the current one, so read its own blocker
                # and paths for the closeout or repair below. Read them before the bypass event,
                # which records the phase as planned and drops its paths.
                snapshot = reconcile(repo, roadmap, read_only=dry_run, blocker_for=alias)
            start_gate = _cross_phase_dirty_start_gate(repo, alias, classifications)
            if start_gate is not None and allow_cross_phase_dirty_reason is None:
                if classifications.get(alias) == "blocked" and snapshot.human_required:
                    # agent-harness#2743: this phase stops for a person either way. A refusal
                    # event would replace that blocker with one that needs no person.
                    print(
                        f"phase-loop: {alias} also cannot start while {start_gate['offending_phase']} "
                        f"owns dirty path(s): {shown_paths(start_gate['overlapping_dirty_paths'])}",
                        file=sys.stderr,
                    )
                    return (_DispatchOutcome("break", None), None)
                classifications[alias] = "blocked"
                blocker = {
                    "human_required": False,
                    "blocker_class": "dirty_worktree_conflict",
                    "blocker_summary": (
                        f"Start gate refused {alias}: prior phase {start_gate['offending_phase']} "
                        f"(status {start_gate['offending_status']}) still owns "
                        f"{len(start_gate['overlapping_dirty_paths'])} dirty path(s). "
                        "Recover by one of: "
                        + "; ".join(str(action) for action in start_gate["next_actions"])
                        + "."
                    ),
                    "required_human_inputs": (),
                    "access_attempts": (),
                }
                append_event(
                    repo,
                    _start_gate_refused_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action=action,
                        selection=selection,
                        blocker=blocker,
                        start_gate=start_gate,
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            if start_gate is not None:
                append_event(
                    repo,
                    _start_gate_bypassed_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action=action,
                        selection=selection,
                        reason=allow_cross_phase_dirty_reason,
                        start_gate=start_gate,
                    ),
                )
            if start_lanes:
                classifications[alias] = "planned"
            status = classifications.get(alias, "unknown")
            plan = find_plan_artifact(repo, alias, roadmap=roadmap)
            stale_pipeline_plan = _stale_pipeline_plan_candidate(repo, roadmap, alias) if plan is None else None
            if not dry_run and status in {"planned", "executed"}:
                # #83: capture provenance BEFORE any branchgov switch — after the
                # switch the roadmap file may be gone, so recomputing it (here or
                # in any blocked/branch_switched emission) would crash
                # FileNotFoundError. Resolve + FETCH the shared base ONCE so the
                # orphan preflight and ensure_pipeline_branch evaluate the same
                # fetched base (no stale false-positive, no double git work).
                branchgov_provenance = event_provenance(roadmap, alias)
                branchgov_base_ref = (
                    _branchgov_resolve_and_fetch_base(repo, roadmap)
                    if _pipeline_branchgov_active(repo)
                    else None
                )
                # Consult the orphan preflight BEFORE switching — refuse cleanly
                # rather than switch + crash when the convention-branch switch
                # would orphan a locally-committed roadmap (no override).
                # Governed/opted-in runs fall through to the switch below.
                orphan_blocker = _branchgov_orphan_blocker_before_dispatch(
                    repo, roadmap, base_ref=branchgov_base_ref, base_already_fetched=True
                )
                if orphan_blocker is not None:
                    classifications[alias] = "blocked"
                    _emit_branchgov_blocked_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action=action,
                        selection=selection,
                        blocker=orphan_blocker,
                        provenance=branchgov_provenance,
                        preflight="roadmap_orphan",
                        next_action=(
                            "Push the roadmap to the pipeline-branch base before dispatch; "
                            "authority-pinned roadmaps cannot be orphaned with --allow-branchgov."
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                branch_blocker, branch_decision = _ensure_pipeline_branch_before_dispatch(
                    repo, roadmap, base_ref=branchgov_base_ref, base_already_fetched=True
                )
                if branch_decision is not None and branch_decision.diverged:
                    # #44: make the convention-branch switch visible (was silent).
                    # Reuse the pre-switch provenance — the roadmap may be gone now.
                    _append_coordinator_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action="coordinator.branch_switched",
                        status=classifications.get(alias, "unknown"),
                        selection=selection,
                        metadata={
                            "original_branch": branch_decision.original_branch,
                            "target_branch": branch_decision.target_branch,
                            # `branch_action` (not `action`) to avoid colliding with the
                            # event's own action field ("coordinator.branch_switched").
                            "branch_action": branch_decision.action,
                            "diverged": True,
                            "roadmap_version": _roadmap_version(roadmap),
                        },
                        provenance=branchgov_provenance,
                    )
                    # #83 fail-safe: if the switch (e.g. via --allow-branchgov over
                    # a genuine orphan) removed the roadmap, refuse cleanly here
                    # instead of letting the downstream roadmap read crash.
                    post_switch_blocker = _branchgov_roadmap_missing_after_switch(
                        repo, roadmap, restore_branch=branch_decision.original_branch
                    )
                    if post_switch_blocker is not None:
                        classifications[alias] = "blocked"
                        _emit_branchgov_blocked_event(
                            repo=repo,
                            roadmap=roadmap,
                            phase=alias,
                            action=action,
                            selection=selection,
                            blocker=post_switch_blocker,
                            provenance=branchgov_provenance,
                            preflight="roadmap_orphan_after_switch",
                            next_action=(
                                "Push the roadmap to the pipeline-branch base and re-run, "
                                "or run without --allow-branchgov so the preflight refuses "
                                "before switching."
                            ),
                        )
                        return (_DispatchOutcome("break", None), None)
                if branch_blocker is not None:
                    classifications[alias] = "blocked"
                    _emit_branchgov_blocked_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action=action,
                        selection=selection,
                        blocker=branch_blocker,
                        provenance=branchgov_provenance,
                        next_action="Resolve the pipeline branch governance blocker before dispatch.",
                    )
                    return (_DispatchOutcome("break", None), None)
            # agent-harness#2749: a phase that waits for a person stops below with its own blocker.
            waits_for_person = status == "blocked" and snapshot.human_required
            # A plan that requires a source bundle never loses it unasked: a new plan needs a bundle from
            # this run, which the planning below holds to the same requirement, or a person who asks for it.
            requires_bundle = effective_pipeline_mode == "pipeline_required" or _plan_requires_a_bundle(plan, stale_pipeline_plan)
            plans_again = stale_pipeline_plan is not None and explicit_product_action not in {"execute", "review"} and (
                force_replan or explicit_product_action == "plan" or bool(effective_source_bundle_path)
            )
            if (
                (
                    status in {"planned", "executed"} or explicit_product_action in {"execute", "review"}
                    or (requires_bundle and status not in {"blocked", "awaiting_phase_closeout"})
                    # Its blocker is gone, so the phase would start again below.
                    or (requires_bundle and status == "blocked" and repair_precondition_for_snapshot(
                        repo, roadmap, alias, plan, snapshot)["status"] == "cleared")
                )
                and stale_pipeline_plan is not None
                and not plans_again
                and not waits_for_person
            ):
                stale_plan, execution_diagnostic = stale_pipeline_plan
                classifications[alias] = "blocked"
                execution_blocker = pipeline_execution_blocker(execution_diagnostic)
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        blocker=execution_blocker,
                        metadata={
                            "pipeline_execution_preflight": {
                                "status": "blocked",
                                "diagnostic": execution_diagnostic.to_json(),
                                "plan": str(stale_plan),
                                "next_action": _after_a_plan_bundle_stop(repo, roadmap, alias, stale_plan, execution_diagnostic),
                            },
                            "terminal_summary": _pipeline_blocked_terminal_summary(
                                repo=repo,
                                roadmap=roadmap,
                                plan=stale_plan,
                                phase=alias,
                                blocker=execution_blocker,
                                diagnostic=execution_diagnostic,
                                next_action=_after_a_plan_bundle_stop(repo, roadmap, alias, stale_plan, execution_diagnostic),
                            ),
                        },
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            if (
                not dry_run
                and work_unit_mode
                and status in {"planned", "executed"}
                and plan is not None
            ):
                # agent-harness#244/#247: the lane-scheduler and work-unit dispatch
                # branches below fire BEFORE dispatch_decision/selection are resolved,
                # bypassing the direct path's execute-time preflight gates
                # (verification-evidence + acceptance/goal-coverage). Route through the
                # SAME _execute_dispatch_preflight_gates() helper the direct launch site
                # uses (below, ~launch_action == "execute") so PHASE_LOOP_VERIFY_ENFORCE
                # / PHASE_LOOP_ACCEPTANCE_ENFORCE are not silently inert for these modes.
                # `status in {"planned", "executed"}` is exactly the precondition under
                # which launch_action later resolves to "execute" (see below), so this is
                # the correct analog of the direct path's `launch_action == "execute"` gate.
                _dispatch_preflight_result = _dispatch_preflight_for_phase(repo, roadmap, plan, alias)
                if _dispatch_preflight_result is not None:
                    _dispatch_preflight_blocker, _dispatch_preflight_gate = _dispatch_preflight_result
                    classifications[alias] = "blocked"
                    _dispatch_preflight_terminal_summary = build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=_dispatch_preflight_blocker,
                        verification_status="blocked",
                        next_action=str(_dispatch_preflight_blocker["blocker_summary"]),
                    )
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=_dispatch_preflight_blocker,
                            metadata={
                                "execute_dispatch_preflight": {
                                    "status": "blocked",
                                    "gate": _dispatch_preflight_gate,
                                    "lane_scheduler_mode": lane_scheduler_mode,
                                    "work_unit_mode": work_unit_mode,
                                },
                                "terminal_summary": _dispatch_preflight_terminal_summary,
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
            if work_unit_mode and status in {"planned", "executed"} and plan is not None:
                supplied_bundle_diagnostic = _other_roadmap_only(phase_source_bundle_diagnostic(
                    repo, effective_source_bundle_path, phase=alias, roadmap=roadmap,
                    pipeline_mode=effective_pipeline_mode,
                ))
                execution_diagnostic = supplied_bundle_diagnostic or pipeline_execution_plan_diagnostic(
                    repo, plan, phase=alias, roadmap=roadmap, pipeline_mode=effective_pipeline_mode)
                if execution_diagnostic is not None:
                    classifications[alias] = "blocked"
                    execution_blocker = pipeline_execution_blocker(execution_diagnostic)
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=execution_blocker,
                            metadata={
                                "pipeline_execution_preflight": {
                                    "status": "blocked",
                                    "diagnostic": execution_diagnostic.to_json(),
                                    "plan": str(plan),
                                    "work_unit_mode": True,
                                },
                                "terminal_summary": _pipeline_blocked_terminal_summary(
                                    repo=repo,
                                    roadmap=roadmap,
                                    plan=plan,
                                    phase=alias,
                                    blocker=execution_blocker,
                                    diagnostic=execution_diagnostic,
                                    next_action=(
                                        _after_a_bundle_stop(repo, roadmap, alias, execution_diagnostic)
                                        if supplied_bundle_diagnostic is not None
                                        else _after_a_plan_bundle_stop(repo, roadmap, alias, plan, execution_diagnostic)
                                    ),
                                ),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                state = select_next_work_unit(repo, plan, alias, roadmap=roadmap)
                if state is None:
                    unit_artifacts = _work_unit_phase_artifacts(repo, roadmap, plan, alias)
                    verification = _run_execute_verification(repo=repo, roadmap=roadmap, plan=plan,
                        artifacts=unit_artifacts, phase_alias=alias)
                    merge_launch_metadata(unit_artifacts.get("metadata"), {"runner_verification": verification})
                    failed = _runner_verification_fails_closed(verification)
                    unit_blocker = {"human_required": False, "blocker_class": "repeated_verification_failure",
                                    "blocker_summary": verification.get("blocker_summary", verification.get("code"))} if failed else None
                    classifications[alias] = "blocked" if failed else "awaiting_phase_closeout"
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status=classifications[alias],
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            metadata={
                                "work_unit_mode": True,
                                "runner_verification": verification,
                                "terminal_summary": build_terminal_summary(
                                    terminal_status="blocked" if failed else "complete",
                                    terminal_blocker=unit_blocker,
                                    verification_status="blocked" if failed else "passed",
                                    artifact_paths={"verification": str(unit_artifacts["root"] / VERIFICATION_ARTIFACT_NAME)},
                                    next_action="All work units are complete; run phase closeout or reducer verification.",
                                ),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                work_unit_selected_executor = None
                work_unit_policy = {"source": "work_unit_mode", "dry_run": dry_run}
                if rotation_state is not None and rotation_state.mode == "work_unit":
                    pinned_executor = state.policy.get("executor") if isinstance(state.policy, dict) else None
                    if pinned_executor:
                        work_unit_selected_executor = str(pinned_executor)
                        rotation_state.consume_policy_pin()
                    else:
                        work_unit_selected_executor = rotation_state.current()
                        rotation_state.advance(work_unit_selected_executor)
                    work_unit_policy.update(
                        {
                            "executor": work_unit_selected_executor,
                            "rotation": {
                                "mode": rotation_state.mode,
                                "on_policy_pin": rotation_state.on_policy_pin,
                            },
                        }
                    )
                if (refused := _governed_executor_refused(work_unit_selected_executor)) is not None:
                    return refused
                if run_mode == "governed" and not dry_run:
                    # A work unit launches execution here, before any action is selected.
                    _arm_planning_gate()
                    if planning_gate_selection is not None:
                        if (gated := _deferred_planning_gate()) is not None:
                            return gated
                    if (changed := _governed_plan_changed(
                        repo, roadmap, alias, plan, selection, action, governed_plan_sha256,
                    )) is not None:
                        classifications[alias], _changed_event = changed
                        append_event(repo, _changed_event)
                        return (_DispatchOutcome("break", None), None)
                unit_artifacts = _work_unit_phase_artifacts(repo, roadmap, plan, alias)
                work_unit_policy["phase_test_context"] = unit_artifacts.phase_test_context
                launched = launch_work_unit_attempt(
                    repo,
                    roadmap,
                    plan,
                    state.identity,
                    policy=work_unit_policy,
                    artifacts={key: str(value) for key, value in unit_artifacts.items()},
                )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="executing",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        metadata={
                            "work_unit_mode": True,
                            "latest_work_unit": launched.to_json(),
                            **(
                                {
                                    "rotation": {
                                        "mode": rotation_state.mode,
                                        "selected_executor": work_unit_selected_executor,
                                        "on_policy_pin": rotation_state.on_policy_pin,
                                    }
                                }
                                if rotation_state is not None and rotation_state.mode == "work_unit"
                                else {}
                            ),
                            "terminal_summary": build_terminal_summary(
                                terminal_status="executing",
                                terminal_blocker=None,
                                verification_status="not_run",
                                next_action=f"Execute work unit {launched.work_unit_id}.",
                            ),
                        },
                        selected_executor=work_unit_selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                classifications[alias] = "executing"
                return (_DispatchOutcome("break", None), None)
            if status == "awaiting_phase_closeout":
                if dry_run:
                    # #78: preview the pending closeout and break — do not enter
                    # _perform_phase_closeout (governed panel / git add / commit).
                    return (_dry_run_closeout_preview("awaiting_phase_closeout"), None)
                if closeout_mode != "manual":
                    # model-routing-v2: the governed pre-merge gate now lives INSIDE
                    # _perform_phase_closeout (after `git add`, before the commit), so it
                    # reviews the exact staged index. Autonomous stays byte-identical via
                    # the run_mode guard inside the gate. (Relocated from here, where the
                    # commit set did not yet exist — advisor-panel reconciliation.)
                    classifications[alias], closeout_event = _run_deferred_phase_closeout(
                        alias, snapshot, selection
                    )
                    if phase:
                        return (_DispatchOutcome("break", None), None)
                    return (_DispatchOutcome("continue", None), None)
                return (_DispatchOutcome("break", None), None)
            launch_action = None
            if explicit_product_action == "repair" or status == "blocked":
                if snapshot.human_required:
                    failed_push = unpushed_closeouts.pop(alias, None)
                    if _stopped_for_its_push(alias, failed_push, snapshot):
                        classifications[alias], closeout_event = _run_deferred_phase_closeout(
                            alias, snapshot, selection, failed_push=failed_push
                        )
                        if phase:
                            return (_DispatchOutcome("break", None), None)
                        return (_DispatchOutcome("continue", None), None)
                    # BREAKGLASS (#71): a non-empty operator
                    # ``--closeout-allow-unowned`` reason breaks through a sticky
                    # human-required ``closeout_scope_violation`` — route into
                    # closeout so the unowned remainder is force-committed under the
                    # audited reason (secrets stay non-break-glassable inside
                    # ``_perform_phase_closeout``). This is "SL-1's rerun" that the
                    # BREAKGLASS protocol promises; the pre-fix short-circuit here
                    # meant the reason was recorded as an attestation event but never
                    # consumed. All OTHER human-required blockers (missing_secret,
                    # admin_approval, …) still short-circuit, and a dry run never
                    # force-commits.
                    break_glass_reason = allow_unowned_reason.strip() if allow_unowned_reason else None
                    if (
                        break_glass_reason
                        and snapshot.blocker_class == "closeout_scope_violation"
                        and closeout_mode != "manual"
                        and not dry_run
                        # agent-harness#2749: no closeout under a plan the check above would refuse.
                        and not (
                            stale_pipeline_plan is not None
                            and explicit_product_action in {"execute", "review"}
                        )
                    ):
                        classifications[alias], closeout_event = _run_deferred_phase_closeout(
                            alias, snapshot, selection
                        )
                        if phase:
                            return (_DispatchOutcome("break", None), None)
                        return (_DispatchOutcome("continue", None), None)
                    return (_DispatchOutcome("break", None), None)
                started_with_bundle, limits_unknown = _bundle_of_a_started_phase(alias, plan)
                if limits_unknown:
                    limits_blocker, after_limits_stop = _unknown_limits_stop(
                        repo, roadmap, alias, plan, limits_unknown, effective_pipeline_mode)
                    if dry_run:
                        print(f"phase-loop: {limits_blocker['blocker_summary']} {after_limits_stop}".rstrip(), file=sys.stderr)
                        return (_DispatchOutcome("break", None), None)
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=limits_blocker,
                            metadata={
                                "terminal_summary": build_terminal_summary(
                                    terminal_status="blocked",
                                    terminal_blocker=limits_blocker,
                                    verification_status="not_run",
                                    next_action=after_limits_stop or str(limits_blocker["blocker_summary"]),
                                ),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                recovered = _recover_verified_dirty_closeout(
                    repo,
                    roadmap,
                    alias,
                    plan,
                    snapshot,
                    selection,
                    action=action,
                    source_bundle=started_with_bundle,
                )
                if recovered is not None:
                    recovered_status, recovered_event = recovered
                    if recovered_status == "awaiting_phase_closeout" and closeout_mode != "manual" and dry_run:
                        # #78: the repair-recovery re-closeout is equally side-effecting
                        # (governed panel / git add / commit). Preview and break BEFORE
                        # persisting the recovery reclassification event, so a dry run of
                        # a blocked phase with verified-dirty automation stays fully inert
                        # (no ledger write, no panel, no commit).
                        return (_dry_run_closeout_preview("awaiting_phase_closeout"), None)
                    append_event(repo, recovered_event)
                    classifications[alias] = recovered_status
                    if recovered_status == "awaiting_phase_closeout" and closeout_mode != "manual":
                        closeout_snapshot = reconcile(repo, roadmap, blocker_for=alias)
                        classifications[alias], closeout_event = _run_deferred_phase_closeout(
                            alias, closeout_snapshot, selection
                        )
                        if phase:
                            return (_DispatchOutcome("break", None), None)
                        return (_DispatchOutcome("continue", None), None)
                    return (_DispatchOutcome("break", None), None)
                repair_precondition = repair_precondition_for_snapshot(repo, roadmap, alias, plan, snapshot)
                if repair_precondition["status"] == "cleared":
                    restarted_this_run.add(alias)
                    status = "planned" if plan is not None else "unplanned"
                    set_phase_status(
                        repo,
                        roadmap,
                        alias,
                        classifications,
                        status,
                        reason="repair_precondition_cleared",
                        trigger="live_dirty_worktree_check",
                        selection=selection,
                        action=action,
                        metadata={"repair_precondition": repair_precondition},
                    )
                elif repair_precondition["status"] == "sticky":
                    return (_DispatchOutcome("break", None), None)
                if repair_precondition["status"] != "cleared":
                    repair_context, repair_missing = _build_repair_context(repo, alias, plan, snapshot)
                    if repair_missing:
                        forbidden = None
                        if plan is None:  # perhaps because the phase changed a protected file: then name that file
                            changed = _dirty_paths(repo)
                            forbidden = _pipeline_boundary_blocker(
                                repo, roadmap, _latest_launch_plan_path(repo, roadmap, alias), started_with_bundle, changed,
                                changed_before=set(changed) - _own_earlier_files(repo, roadmap, alias), phase=alias,
                            )
                        append_event(
                            repo,
                            LoopEvent(
                                timestamp=utc_now(),
                                repo=str(repo),
                                roadmap=str(roadmap),
                                phase=alias,
                                action=action,
                                status="blocked",
                                model=selection.model,
                                reasoning_effort=selection.effort,
                                source=selection.source,
                                override_reason=selection.override_reason,
                                blocker=forbidden or {
                                    "human_required": False,
                                    "blocker_class": snapshot.blocker_class,
                                    "blocker_summary": (
                                        "Repair launch skipped because trusted repair context is incomplete. "
                                        "Inspect `.phase-loop/tui-handoff.md`, run `phase-loop handoff`, "
                                        "then verify `phase-loop status --json` before retrying repair."
                                        + (
                                            f" {_after_a_plan_bundle_stop(repo, roadmap, alias, *stale_pipeline_plan)}"
                                            if plan is None and stale_pipeline_plan is not None
                                            else f" {_reopen_without_a_plan(repo, roadmap, alias)}" if plan is None
                                            else f" {_reopen_after_a_commit(repo, roadmap, alias)}"
                                            if _pi_lanes_go_to_openshell() else ""
                                        )
                                    ),
                                    "required_human_inputs": (),
                                    "access_attempts": (),
                                },
                                metadata={
                                    "repair_launch": {
                                        "status": "blocked",
                                        "reason": "missing_trusted_repair_context",
                                        "missing": repair_missing,
                                        "state_path": str(state_path(repo)),
                                        "events_path": str(event_path(repo)),
                                        "handoff_path": str(tui_handoff_path(repo)),
                                        "recovery_commands": [
                                            "phase-loop handoff",
                                            "phase-loop status --json",
                                        ],
                                    }
                                },
                                **event_provenance(roadmap, alias),
                            ),
                        )
                        return (_DispatchOutcome("break", None), None)
                    launch_action = "repair"
                    repaired_this_run.add(alias)
                    restarted_this_run.discard(alias)
            if launch_action is None:
                repair_context = None
                if explicit_product_action in {"roadmap", "plan", "execute", "review"}:
                    launch_action = explicit_product_action
                elif status == "planned" and plan is not None:
                    latest_phase_status = _latest_phase_event_status(repo, alias)
                    if latest_phase_status != "planned":
                        launch_action = "execute"
                    elif not force_replan and is_plan_doc_current(repo, alias, plan, roadmap):
                        append_event(
                            repo,
                            LoopEvent(
                                timestamp=utc_now(),
                                repo=str(repo),
                                roadmap=str(roadmap),
                                phase=alias,
                                action=action,
                                status="plan_skipped",
                                model=selection.model,
                                reasoning_effort=selection.effort,
                                source=selection.source,
                                override_reason=selection.override_reason,
                                metadata={
                                    "plan_doc_skip": {
                                        "reason": "plan_doc_current",
                                        "plan_artifact": _repo_relative(repo, plan),
                                        "forced_replan": False,
                                    }
                                },
                                **event_provenance(roadmap, alias),
                            ),
                        )
                        launch_action = "execute"
                    else:
                        launch_action = "plan"
                else:
                    if status in {"planned", "executed"} and plan is not None:
                        launch_action = "execute"
                    elif plan is not None and not force_replan and is_plan_doc_current(repo, alias, plan, roadmap):
                        # Fix for issue #4: when phase status is "executing", "unplanned",
                        # or any non-{planned,executed} state but a current plan-doc exists,
                        # prefer execute over re-planning. Stale "executing" status from a
                        # prior abandoned run was forcing planner re-dispatch.
                        append_event(
                            repo,
                            LoopEvent(
                                timestamp=utc_now(),
                                repo=str(repo),
                                roadmap=str(roadmap),
                                phase=alias,
                                action=action,
                                status="plan_skipped",
                                model=selection.model,
                                reasoning_effort=selection.effort,
                                source=selection.source,
                                override_reason=selection.override_reason,
                                metadata={
                                    "plan_doc_skip": {
                                        "reason": "plan_doc_current",
                                        "plan_artifact": _repo_relative(repo, plan),
                                        "forced_replan": False,
                                        "trigger_status": status,
                                    }
                                },
                                **event_provenance(roadmap, alias),
                            ),
                        )
                        launch_action = "execute"
                    else:
                        launch_action = "plan"
            if pi_plan is not None and launch_action != "plan":
                raise ValueError("offline Pi planning requires a resolved plan action")
            # Governed execution and repair share the approved plan digest. The outer
            # guard keeps the autonomous default byte-identical (no panel probe, zero cost)
            # and keeps a dry run free of reviews. agent-harness#2051: the review itself runs
            # after the governed executor and lane checks below, so a refused executor never
            # reaches it.
            if run_mode == "governed" and not dry_run and launch_action in _DISPATCH_ACTIONS:
                _arm_planning_gate()
            planner_source_bundle_context = None
            execution_source_bundle_context = None
            replan_note = None
            if launch_action == "plan":
                planner_source_bundle_context, bundle_diagnostic = _read_phase_source_bundle(
                    repo,
                    effective_source_bundle_path,
                    phase=alias,
                    roadmap=roadmap,
                    pipeline_mode=(
                        "pipeline_required" if requires_bundle and effective_source_bundle_path else effective_pipeline_mode
                    ),
                )
                if bundle_diagnostic is not None:
                    classifications[alias] = "blocked"
                    bundle_blocker = {
                        "human_required": bundle_diagnostic.human_required,
                        "blocker_class": bundle_diagnostic.blocker_class,
                        "blocker_summary": (
                            f"Pipeline source bundle validation failed: {bundle_diagnostic.kind}. {bundle_diagnostic.message}"
                        ),
                        "required_human_inputs": (),
                    }
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=bundle_blocker,
                            metadata={
                                "planner_source_bundle_context": {
                                    "status": "blocked",
                                    "diagnostic": bundle_diagnostic.to_json(),
                                    "source_bundle_path": str(effective_source_bundle_path or ""),
                                    "pipeline_mode": effective_pipeline_mode or "standalone",
                                },
                                "terminal_summary": build_terminal_summary(
                                    terminal_status="blocked",
                                    terminal_blocker=bundle_blocker,
                                    verification_status="blocked",
                                    next_action=_after_a_bundle_stop(
                                        repo, roadmap, alias, bundle_diagnostic, reopen=True, needed=requires_bundle
                                    ),
                                ),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                replan_note = _replanned_for_a_bundle(
                    repo, alias, plan, stale_pipeline_plan, planner_source_bundle_context
                )
                if replan_note is not None:
                    print(f"phase-loop: {replan_note}", file=sys.stderr)
            elif launch_action in {"execute", "review", "repair"}:
                # Read once: the launch gets the bundle that was checked.
                supplied_bundle, supplied_bundle_diagnostic = _read_phase_source_bundle(
                    repo,
                    effective_source_bundle_path,
                    phase=alias,
                    roadmap=roadmap,
                    pipeline_mode=effective_pipeline_mode,
                )
                execution_diagnostic = pipeline_execution_plan_diagnostic(
                    repo, plan, phase=alias, roadmap=roadmap, pipeline_mode=effective_pipeline_mode,
                ) if plan is not None else None
                if launch_action == "repair":
                    supplied_bundle_diagnostic = _other_roadmap_only(supplied_bundle_diagnostic)
                    execution_diagnostic = _other_roadmap_only(execution_diagnostic)
                if supplied_bundle_diagnostic is not None:
                    classifications[alias] = "blocked"
                    execution_blocker = pipeline_execution_blocker(supplied_bundle_diagnostic)
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=execution_blocker,
                            metadata={
                                "pipeline_execution_preflight": {
                                    "status": "blocked",
                                    "diagnostic": supplied_bundle_diagnostic.to_json(),
                                    "source_bundle_path": str(effective_source_bundle_path or ""),
                                    "pipeline_mode": effective_pipeline_mode or "standalone",
                                    "next_action": _after_a_bundle_stop(
                                        repo, roadmap, alias, supplied_bundle_diagnostic, reopen=plan is None
                                    ),
                                },
                                "terminal_summary": _pipeline_blocked_terminal_summary(
                                    repo=repo,
                                    roadmap=roadmap,
                                    plan=plan,
                                    phase=alias,
                                    blocker=execution_blocker,
                                    diagnostic=supplied_bundle_diagnostic,
                                    next_action=_after_a_bundle_stop(
                                        repo, roadmap, alias, supplied_bundle_diagnostic, reopen=plan is None
                                    ),
                                ),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                if execution_diagnostic is not None:
                    classifications[alias] = "blocked"
                    execution_blocker = pipeline_execution_blocker(execution_diagnostic)
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=execution_blocker,
                            metadata={
                                "pipeline_execution_preflight": {
                                    "status": "blocked",
                                    "diagnostic": execution_diagnostic.to_json(),
                                    "plan": str(plan),
                                    "next_action": _after_a_plan_bundle_stop(repo, roadmap, alias, plan, execution_diagnostic),
                                },
                                "terminal_summary": _pipeline_blocked_terminal_summary(
                                    repo=repo,
                                    roadmap=roadmap,
                                    plan=plan,
                                    phase=alias,
                                    blocker=execution_blocker,
                                    diagnostic=execution_diagnostic,
                                    next_action=_after_a_plan_bundle_stop(repo, roadmap, alias, plan, execution_diagnostic),
                                ),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
                if launch_action != "repair":  # its limits come from the record of the execution
                    execution_source_bundle_context = supplied_bundle or _execution_source_bundle(alias, plan)
            plan_hints_doc = parse_dispatch_hints_doc(plan, kind="plan") if plan is not None else ({}, ())
            roadmap_hints_doc = parse_dispatch_hints_doc(roadmap, kind="roadmap")
            plan_dispatch_hints = (
                dispatch_hints_for_action(plan_hints_doc[0], launch_action) if plan is not None else None
            )
            roadmap_dispatch_hints = dispatch_hints_for_action(roadmap_hints_doc[0], launch_action)
            # Dispatch-hints parse errors (e.g. planner emitted a literal not in
            # DISPATCH_CAPABILITIES allowlist) surface as contract_bug blockers
            # rather than crashing the runner. Same pattern as F3 Execution Policy.
            dispatch_hints_parse_error = (plan_hints_doc[1] + roadmap_hints_doc[1])
            plan_execution_policy_doc = parse_execution_policy(plan, kind="plan") if plan is not None else None
            roadmap_execution_policy_doc = parse_execution_policy(roadmap, kind="roadmap")
            policy_parse_error = (
                (plan_execution_policy_doc.parse_error if plan_execution_policy_doc else None)
                or roadmap_execution_policy_doc.parse_error
            )
            if dispatch_hints_parse_error:
                first = dispatch_hints_parse_error[0]
                allowed_msg = (
                    "DispatchHints literal allowlist — see DISPATCH_CAPABILITIES / "
                    "EXECUTORS in phase_loop_runtime/models.py. "
                    "Either patch the plan to remove the invalid literal "
                    "OR add the literal to the runner allowlist and pip install."
                )
                classifications[alias] = "blocked"
                dispatch_blocker = {
                    "human_required": True,
                    "blocker_class": "contract_bug",
                    "blocker_summary": (
                        f"{first.path}: ## Dispatch Hints bucket {first.bucket!r} "
                        f"contains an invalid literal "
                        f"({first.invalid_literal or 'unknown'}). "
                        f"Runner error: {first.raw_message}. {allowed_msg}"
                    ),
                    "required_human_inputs": (),
                }
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        blocker=dispatch_blocker,
                        metadata={
                            "dispatch_hints_parse_error": {
                                "path": first.path,
                                "bucket": first.bucket,
                                "invalid_literal": first.invalid_literal,
                                "raw_message": first.raw_message,
                                "error_count": len(dispatch_hints_parse_error),
                            },
                        },
                        **event_provenance(roadmap, alias),
                    ),
                )
                current = alias
                return (_DispatchOutcome("break", None), None)
            if policy_parse_error is not None:
                classifications[alias] = "blocked"
                policy_blocker = {
                    "human_required": False,
                    "blocker_class": "contract_bug",
                    "blocker_summary": (
                        f"{policy_parse_error.path}:{policy_parse_error.line_number} — "
                        f"malformed Execution Policy line: {policy_parse_error.raw_line!r}"
                    ),
                    "required_human_inputs": (),
                }
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        blocker=policy_blocker,
                        metadata={
                            "execution_policy_parse_error": policy_parse_error.to_json(),
                            "terminal_summary": build_terminal_summary(
                                terminal_status="blocked",
                                terminal_blocker=policy_blocker,
                                verification_status="blocked",
                                next_action=(
                                    "Edit the Execution Policy block to match the documented grammar, "
                                    "or remove the block to fall back to defaults, before relaunching."
                                ),
                            ),
                        },
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            plan_execution_policy = (
                execution_policy_for_action(plan_execution_policy_doc, launch_action) if plan_execution_policy_doc is not None else None
            )
            roadmap_execution_policy = execution_policy_for_action(roadmap_execution_policy_doc, launch_action)
            plan_policy_dispatch_hints = execution_policy_dispatch_hints(plan_execution_policy)
            roadmap_policy_dispatch_hints = execution_policy_dispatch_hints(roadmap_execution_policy)
            effective_plan_dispatch_hints = plan_policy_dispatch_hints or plan_dispatch_hints
            effective_roadmap_dispatch_hints = roadmap_policy_dispatch_hints or roadmap_dispatch_hints
            from .lane_wave_executor import resumed_lane_executor
            lane_resume_executor = (
                resumed_lane_executor(repo, plan, alias)
                if launch_action == "execute" and plan is not None else None
            )
            rotation_preferred_executor = None
            rotation_policy_pin = bool(
                (plan_policy_dispatch_hints and plan_policy_dispatch_hints.preferred_executors)
                or (roadmap_policy_dispatch_hints and roadmap_policy_dispatch_hints.preferred_executors)
            )
            if rotation_state is not None and rotation_state.mode == "phase" and executor is None and lane_resume_executor is None:
                if rotation_policy_pin:
                    rotation_state.consume_policy_pin()
                else:
                    rotation_preferred_executor = rotation_state.current()
                    if (refused := _governed_executor_refused(rotation_preferred_executor)) is not None:
                        return refused
            # agent-harness#2051: an explicit or resumed executor preference is checked here,
            # before dispatch can fall back from it (a degraded Pi must not become Codex).
            if (refused := _governed_executor_refused(executor or lane_resume_executor)) is not None:
                return refused
            operator_dispatch_hints = _operator_dispatch_hints(
                action=launch_action,
                executor=executor or lane_resume_executor or rotation_preferred_executor,
                allowed_executors=allowed_executors,
                fallback_executors=fallback_executors,
                disabled_executors=disabled_executors,
                required_capabilities=required_capabilities,
            )
            # AUTOSEL (IF-0-AUTOSEL-2, lane c): resolve the DEFAULT executor via the
            # layered resolver and feed it as the seed. It is consulted by
            # resolve_dispatch_decision ONLY when no operator/plan/roadmap hint names
            # a preferred executor (i.e. the historical codex auto-seed); an explicit
            # hint still wins (Layer 1) and the seed is ignored. Rotation feeds
            # operator hints upstream, so the rotation path is unchanged.
            has_explicit_preferred = bool(
                (operator_dispatch_hints and operator_dispatch_hints.preferred_executors)
                or (effective_plan_dispatch_hints and effective_plan_dispatch_hints.preferred_executors)
                or (effective_roadmap_dispatch_hints and effective_roadmap_dispatch_hints.preferred_executors)
            )
            # Skip the resolver entirely when an explicit hint exists: its seed would
            # be ignored by resolve_dispatch_decision, and running the single-available
            # scan would shell out auth probes to executors the operator did not ask
            # for. Only compute the AUTO default when it can actually be consulted.
            # When it runs, feed it the SAME merged allowed/disabled/required policy
            # constraints dispatch enforces, so an AUTO pick is never something
            # dispatch would then hard-block as a preferred candidate.
            _launcher_module.refuse_unwired_executor_action(launch_action, dry_run=dry_run)
            if has_explicit_preferred:
                autosel_selection = None
            else:
                _merged_hints = merge_dispatch_hints(
                    action=launch_action,
                    operator=operator_dispatch_hints,
                    plan=effective_plan_dispatch_hints,
                    roadmap=effective_roadmap_dispatch_hints,
                )
                autosel_selection = resolve_default_executor(
                    DefaultResolutionContext(
                        action=launch_action,
                        explicit_executor=None,
                        dry_run=dry_run,
                        allowed_executors=_merged_hints.allowed_executors,
                        disabled_executors=_merged_hints.disabled_executors,
                        required_capabilities=_merged_hints.required_capabilities,
                        # #153 AUTO-gate coupling: feed the effective claude team mode
                        # so the resolver skips claude for an authoring action under
                        # subagent/agent_team (a pick the launcher would then block).
                        claude_execution_mode=claude_execution_mode,
                    )
                )
                if (refused := _governed_executor_refused(autosel_selection.executor)) is not None:
                    return refused
            dispatch_decision = resolve_dispatch_decision(
                action=launch_action,
                dry_run=dry_run,
                repo=repo,
                operator=operator_dispatch_hints,
                plan=effective_plan_dispatch_hints,
                roadmap=effective_roadmap_dispatch_hints,
                default_executor=autosel_selection.executor if autosel_selection is not None else None,
            )
            # agent-harness#2051: a governed run refuses a routed selection here, before the
            # Claude-model flip below can replace it.
            if (refused := _governed_executor_refused(dispatch_decision.selected_executor)) is not None:
                return refused
            if (
                not dispatch_decision.blocked
                and dispatch_decision.selected_executor == "pi"
            ):
                _pi_probe_selection = resolve_profile_for_executor(
                    action=launch_action,
                    executor="pi",
                    profile=model_profile,
                    model=model,
                    effort=effort,
                )
                _flipped_executor = claude_model_executor_flip_target(
                    executor="pi",
                    model=_pi_probe_selection.model,
                    plan_policy=plan_execution_policy,
                    roadmap_policy=roadmap_execution_policy,
                )
                if _flipped_executor is not None:
                    # agent-harness#1711: validate the post-flip Claude executor
                    # against dispatch constraints (disabled/allowed/capabilities)
                    # BEFORE the governed repair-loop guard and launch construction,
                    # so blocked flips fail closed and repair history lookup matches
                    # the actual Claude executor recorded on prior repair launches.
                    _flipped_operator_hints = DispatchHints(
                        preferred_executors=(_flipped_executor,),
                        allowed_executors=tuple(allowed_executors),
                        fallback_executors=tuple(fallback_executors),
                        disabled_executors=tuple(disabled_executors),
                        required_capabilities=tuple(required_capabilities),
                        source="claude-model-executor-flip",
                        action=launch_action,
                    )
                    dispatch_decision = resolve_dispatch_decision(
                        action=launch_action,
                        dry_run=dry_run,
                        repo=repo,
                        operator=_flipped_operator_hints,
                        plan=effective_plan_dispatch_hints,
                        roadmap=effective_roadmap_dispatch_hints,
                    )
                    if (refused := _governed_executor_refused(dispatch_decision.selected_executor)) is not None:
                        return refused
            if pi_plan is not None and not dispatch_decision.blocked and dispatch_decision.selected_executor != "pi":
                raise ValueError("offline Pi planning dispatch attempted executor substitution")
            if autosel_selection is not None and autosel_selection.is_auto:
                # A genuine layer-2/3 auto-pick that was actually consulted: surface
                # the provenance + the discoverable escape hatch (change #6).
                print(f"[autosel] {autosel_selection.provenance_log()}", file=sys.stderr)
            if rotation_state is not None and rotation_state.mode == "phase" and rotation_preferred_executor is not None:
                rotation_state.advance(dispatch_decision.selected_executor)
            repair_loop_pivot: dict[str, object] | None = None
            model_class_escalation_decision = None
            model_class_escalation_from_class: str | None = None
            repeated_repair_failures = 0
            if (
                launch_action == "repair"
                and not dispatch_decision.blocked
                and dispatch_decision.selected_executor
            ):
                repeated_repair_failures = _recent_repeated_repair_failures(
                    repo,
                    roadmap,
                    alias,
                    dispatch_decision.selected_executor,
                    snapshot,
                )
            if (
                launch_action == "repair"
                and not dispatch_decision.blocked
                and dispatch_decision.selected_executor
                and repeated_repair_failures >= 2
            ):
                def _effective_repair_executor(candidate: str) -> str:
                    if candidate == "pi":
                        _cand_selection = resolve_profile_for_executor(
                            action=launch_action,
                            executor="pi",
                            profile=model_profile,
                            model=model,
                            effort=effort,
                        )
                        _cand_flipped = claude_model_executor_flip_target(
                            executor="pi",
                            model=_cand_selection.model,
                            plan_policy=plan_execution_policy,
                            roadmap_policy=roadmap_execution_policy,
                        )
                        if _cand_flipped is not None:
                            return _cand_flipped
                    return candidate

                pivot_executor = _repair_fallback_candidate(
                    dispatch_decision,
                    operator_fallback_executors=fallback_executors,
                    disabled_executors=disabled_executors,
                    effective_executor=_effective_repair_executor,
                )
                repair_loop_pivot = {
                    "status": "pivoted" if pivot_executor else "blocked",
                    "phase": alias,
                    "from_executor": dispatch_decision.selected_executor,
                    "to_executor": pivot_executor,
                    "reason": "repeated_repair_failure_fingerprint",
                    "failure_fingerprint": _repair_failure_fingerprint(
                        snapshot.blocker_class, snapshot.blocker_summary
                    ),
                    "blocker_class": snapshot.blocker_class,
                    "blocker_summary": snapshot.blocker_summary,
                }
                if run_mode == "governed":
                    prior_escalation = _latest_applied_repair_model_class(
                        repo,
                        roadmap,
                        alias,
                        dispatch_decision.selected_executor,
                        snapshot,
                    )
                    model_class_escalation_from_class = str(
                        (prior_escalation or {}).get("model_class") or "implementer"
                    )
                    model_class_escalation_decision = next_escalation(
                        model_class=model_class_escalation_from_class,
                        patch_retries=repeated_repair_failures,
                        run_mode="governed",
                    )
                    repair_loop_pivot["model_class_escalation"] = {
                        "applied": False,
                        "action": model_class_escalation_decision.action,
                        "from_model_class": model_class_escalation_from_class,
                        "model_class": model_class_escalation_decision.model_class,
                        "from_model": selection.model,
                        "effective_model": selection.model,
                        "reason": model_class_escalation_decision.reason,
                        "not_applied_reason": "pending_policy_resolution",
                    }
                terminal_class_action = bool(
                    model_class_escalation_decision is not None
                    and model_class_escalation_decision.action != "escalate_class"
                )
                if pivot_executor and not terminal_class_action:
                    operator_dispatch_hints = DispatchHints(
                        preferred_executors=(pivot_executor,),
                        allowed_executors=dispatch_decision.allowed_executors,
                        fallback_executors=tuple(
                            executor for executor in dispatch_decision.fallback_executors if executor != pivot_executor
                        ),
                        disabled_executors=tuple(disabled_executors),
                        required_capabilities=tuple(required_capabilities),
                        source="repair-loop-pivot",
                        action=launch_action,
                    )
                    dispatch_decision = resolve_dispatch_decision(
                        action=launch_action,
                        dry_run=dry_run,
                        repo=repo,
                        operator=operator_dispatch_hints,
                        plan=None,
                        roadmap=None,
                    )
                    if (refused := _governed_executor_refused(dispatch_decision.selected_executor)) is not None:
                        return refused
                elif (
                    model_class_escalation_decision is not None
                    and model_class_escalation_decision.action == "escalate_class"
                    and model is None
                ):
                    repair_loop_pivot["status"] = "model_class_escalated"
                else:
                    classifications[alias] = "blocked"
                    escalation_record = repair_loop_pivot.get("model_class_escalation")
                    if isinstance(escalation_record, dict):
                        escalation_record["not_applied_reason"] = (
                            "explicit_operator_model"
                            if model is not None and not terminal_class_action
                            else "terminal_class_action"
                        )
                    loop_blocker = {
                        "human_required": False,
                        "blocker_class": "repeated_verification_failure",
                        "blocker_summary": (
                            f"Repair launch for {alias} repeated the same {dispatch_decision.selected_executor} "
                            "failure fingerprint twice and no runnable executor/model-class escalation remained."
                        ),
                        "required_human_inputs": (),
                        "access_attempts": (),
                    }
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=loop_blocker,
                            metadata={
                                "repair_loop_guard": repair_loop_pivot,
                                "dispatch_decision": dispatch_decision.to_json(),
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    return (_DispatchOutcome("break", None), None)
            if dispatch_decision.blocked:
                classifications[alias] = "blocked"
                dispatch_blocker = {
                    "human_required": False,
                    "blocker_summary": dispatch_decision.blocked_summary,
                    "required_human_inputs": (),
                }
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        blocker=dispatch_blocker,
                        metadata={
                            "dispatch_decision": dispatch_decision.to_json(),
                            **(
                                {
                                    "rotation": {
                                        "mode": rotation_state.mode,
                                        "preferred_executor": rotation_preferred_executor,
                                        "policy_pin": rotation_policy_pin,
                                        "on_policy_pin": rotation_state.on_policy_pin,
                                    }
                                }
                                if rotation_state is not None
                                else {}
                            ),
                            "dispatch_hints": {
                                "operator": operator_dispatch_hints.to_json() if operator_dispatch_hints else None,
                                "plan": effective_plan_dispatch_hints.to_json() if effective_plan_dispatch_hints else None,
                                "roadmap": effective_roadmap_dispatch_hints.to_json() if effective_roadmap_dispatch_hints else None,
                            },
                            **({"repair_loop_guard": repair_loop_pivot} if repair_loop_pivot else {}),
                            "execution_policy": {
                                "plan": plan_execution_policy.to_json() if plan_execution_policy else None,
                                "roadmap": roadmap_execution_policy.to_json() if roadmap_execution_policy else None,
                            },
                            "terminal_summary": build_terminal_summary(
                                terminal_status="blocked",
                                terminal_blocker=dispatch_blocker,
                                verification_status="blocked",
                                next_action=(
                                    f"{dispatch_decision.blocked_summary} Inspect the dispatch metadata in the latest event "
                                    "before retrying with different hints or a different executor."
                                ),
                            ),
                        },
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            resolved_executor = dispatch_decision.selected_executor or "codex"
            selection = resolve_profile_for_executor(
                action=launch_action,
                executor=resolved_executor,
                profile=model_profile,
                model=model,
                effort=effort,
                plan_policy=plan_execution_policy,
                roadmap_policy=roadmap_execution_policy,
            )
            try:
                execution_policy = resolve_execution_policy(
                    action=launch_action,
                    executor=resolved_executor,
                    model_selection=selection,
                    operator_model=model,
                    operator_effort=effort,
                    plan_policy=plan_execution_policy,
                    roadmap_policy=roadmap_execution_policy,
                    # A governed repair escalating to another class keeps the shipped
                    # effort; the per-executor implementer effort is for the implementer.
                    model_policy_rule=shipped_model_policy_rule(
                        launch_action,
                        None
                        if model_class_escalation_decision is not None
                        and model_class_escalation_decision.action == "escalate_class"
                        and model is None
                        else resolved_executor,
                    ),
                )
                if model_class_escalation_decision is not None:
                    escalation_application = apply_model_class_escalation(
                        execution_policy,
                        executor=execution_policy.executor,
                        decision=model_class_escalation_decision,
                        from_model_class=model_class_escalation_from_class,
                        operator_model_present=model is not None,
                    )
                    execution_policy = escalation_application.policy
                    escalation_record = (
                        repair_loop_pivot.get("model_class_escalation")
                        if repair_loop_pivot is not None
                        else None
                    )
                    if isinstance(escalation_record, dict):
                        escalation_record.update(
                            {
                                "applied": escalation_application.applied,
                                "action": escalation_application.action,
                                "from_model_class": escalation_application.from_model_class,
                                "model_class": escalation_application.model_class,
                                "from_model": escalation_application.from_model,
                                "effective_model": escalation_application.effective_model,
                                "reason": escalation_application.reason,
                            }
                        )
                        if escalation_application.not_applied_reason is None:
                            escalation_record.pop("not_applied_reason", None)
                        else:
                            escalation_record["not_applied_reason"] = escalation_application.not_applied_reason
                # agent-harness#2051: the effective policy executor, before it becomes a
                # dispatch preference below.
                if (refused := _governed_executor_refused(execution_policy.executor)) is not None:
                    return refused
                if (
                    repair_loop_pivot is not None
                    and repair_loop_pivot.get("status") == "pivoted"
                    and execution_policy.executor == repair_loop_pivot.get("from_executor")
                ):
                    raise ValueError(
                        f"Repair fallback pivoted away from `{repair_loop_pivot.get('from_executor')}`, "
                        f"but execution policy resolved back to `{execution_policy.executor}`."
                    )
                if execution_policy.executor != resolved_executor:
                    _post_policy_dispatch = resolve_dispatch_decision(
                        action=launch_action,
                        dry_run=dry_run,
                        repo=repo,
                        operator=DispatchHints(
                            preferred_executors=(execution_policy.executor,),
                            allowed_executors=tuple(allowed_executors),
                            fallback_executors=(),
                            disabled_executors=tuple(disabled_executors),
                            required_capabilities=tuple(required_capabilities),
                            source="execution-policy-executor",
                            action=launch_action,
                        ),
                        plan=effective_plan_dispatch_hints,
                        roadmap=effective_roadmap_dispatch_hints,
                    )
                    if (refused := _governed_executor_refused(_post_policy_dispatch.selected_executor)) is not None:
                        return refused
                    if _post_policy_dispatch.blocked:
                        raise ValueError(
                            _post_policy_dispatch.blocked_summary
                            or f"Dispatch policy rejected `{execution_policy.executor}` for `{launch_action}`."
                        )
                    if _post_policy_dispatch.selected_executor != execution_policy.executor:
                        raise ValueError(
                            f"Dispatch policy selected `{_post_policy_dispatch.selected_executor}` instead of "
                            f"execution policy executor `{execution_policy.executor}` for `{launch_action}`."
                        )
                    dispatch_decision = _post_policy_dispatch
                resolved_executor = execution_policy.executor
                selection = resolve_model_selection_from_policy(
                    profile=selection.profile,
                    resolved_policy=execution_policy,
                )
            except ValueError as exc:
                classifications[alias] = "blocked"
                policy_blocker = {
                    "human_required": False,
                    "blocker_class": "contract_bug",
                    "blocker_summary": f"Execution policy failed closed: {exc}",
                    "required_human_inputs": (),
                }
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        blocker=policy_blocker,
                        metadata={
                            "dispatch_decision": dispatch_decision.to_json(),
                            **(
                                {
                                    "rotation": {
                                        "mode": rotation_state.mode,
                                        "preferred_executor": rotation_preferred_executor,
                                        "policy_pin": rotation_policy_pin,
                                        "on_policy_pin": rotation_state.on_policy_pin,
                                    }
                                }
                                if rotation_state is not None
                                else {}
                            ),
                            "execution_policy": {
                                "plan": plan_execution_policy.to_json() if plan_execution_policy else None,
                                "roadmap": roadmap_execution_policy.to_json() if roadmap_execution_policy else None,
                                "blocked_reason": str(exc),
                            },
                            "terminal_summary": build_terminal_summary(
                                terminal_status="blocked",
                                terminal_blocker=policy_blocker,
                                verification_status="blocked",
                                next_action="Fix the execution policy or add an explicit supported fallback before retrying.",
                            ),
                        },
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            if (
                launch_action == "repair"
                and resolved_executor == "pi"
                and explicit_product_action in {None, "execute"}
                and _pi_lanes_go_to_openshell()
                and _where_the_phase_ran(repo, roadmap, alias) == "nowhere"
            ):
                # Nothing has run that a repair could mend, and a repair would start Pi on this host.
                repaired_this_run.discard(alias)
                return _prepare_phase_launch(start_lanes=True)
            # agent-harness#2051: governed preflight finishes before any launch construction.
            # The serialized scheduler's ready wave and lane executors are resolved here, so a
            # refused lane leaves no phase request, spec or launch.json; the same decision is
            # what the serialized launch uses. Only the serial dispatch path runs the lane
            # scheduler (a concurrent phase wave, ``concurrent_exec_repo``, launches whole phases).
            serialized_lane_wave = None
            if (
                run_mode == "governed"
                and launch_action == "execute"
                and plan is not None
                and jevdrill_adapter is None
                and concurrent_exec_repo is None
                and lane_scheduler_mode == "serialized"
            ):
                serialized_lane_wave = _plan_ready_lane_wave(
                    repo=repo, roadmap=roadmap, plan=plan, phase=alias, mode="serialized", dry_run=dry_run,
                )
                if (lane_refusal := _lane_wave_governed_refusal(
                    serialized_lane_wave, run_mode=run_mode, repo=repo, roadmap=roadmap, phase=alias,
                    action=action, selection=selection,
                )) is not None:
                    governed_executor_refusals.append(lane_refusal["refusal"])
                    classifications[alias] = lane_refusal["phase_status"]
                    append_event(repo, lane_refusal["event"])
                    return (_DispatchOutcome("break", None), None)
            # Without a host integration the review runs here; with one it runs once the
            # host-prepared executor is accepted (below).
            if planning_gate_selection is not None and jevdrill_adapter is None:
                if (gated := _deferred_planning_gate()) is not None:
                    return gated
            if not dry_run and launch_action == "execute":
                # #145: a release-dispatch launch must carry the typed operator approval
                # into the runner/executor context. Resolve + freshness-scope it here;
                # a missing/stale/malformed record fail-closes to the SAME admin_approval
                # emit path as the existing dirty/branch-sync release guard, and a fresh
                # valid record is stashed for injection into the launch/state/event
                # metadata just before the child is launched (below).
                approval_metadata, approval_blocker = _resolve_release_dispatch_operator_approval(
                    repo, roadmap, plan, alias
                )
                resolved_operator_approval = approval_metadata
                # #145 (CR: codex/grok): the approval is injected into the child-visible
                # launch metadata (`artifacts["metadata"]`), which only exists when the
                # run is observed. Under --no-observe a resolved approval would be
                # silently dropped and the child would still see it absent — the exact
                # third state we must not ship. Require --observe for an approval-gated
                # release-dispatch: fail CLOSED with a clear reason rather than launch
                # without the approval reaching the child.
                if approval_metadata is not None and not observe:
                    resolved_operator_approval = None
                    approval_blocker = ReleaseDispatchBlocker(
                        blocker_class="admin_approval",
                        blocker_summary=(
                            f"Release dispatch for {alias} has a valid operator approval, but "
                            "injecting it into the executor context requires an observed run."
                        ),
                        required_human_inputs=(
                            "Rerun the release-dispatch phase with --observe so the approval is "
                            "injected into the child's launch metadata for SL-0 verification.",
                        ),
                        metadata={
                            "guard": "release_dispatch",
                            "reason": "operator_approval_requires_observe",
                            "record_status": "requires_observe",
                            "phase": alias,
                        },
                    )
                release_blocker = release_dispatch_blocker(repo, plan) or approval_blocker
                if release_blocker:
                    classifications[alias] = "blocked"
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=release_blocker.to_blocker(),
                        metadata=release_blocker.metadata,
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                    )
                    snapshot = StateSnapshot(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phases=classifications,
                        current_phase=alias,
                        last_action=action,
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        human_required=True,
                        blocker_class=release_blocker.blocker_class,
                        blocker_summary=release_blocker.blocker_summary,
                        required_human_inputs=release_blocker.required_human_inputs,
                        **snapshot_provenance(roadmap),
                    )
                    _write_state_and_handoff(
                        repo,
                        roadmap,
                        snapshot,
                        action=action,
                        results=results,
                        output_path=output_path,
                        override_phase=selected,
                        source_bundle_path=effective_source_bundle_path,
                        pipeline_mode=effective_pipeline_mode,
                    )
                    return (_DispatchOutcome("break", None), None)
            if not dry_run and launch_action in {"execute", "repair"} and plan is not None:
                # agent-harness#244/#247: routed through the SINGLE shared
                # _execute_dispatch_preflight_gates() helper (also used by the
                # lane-scheduler and work-unit dispatch branches above) so this
                # direct-launch site and those execution modes share one
                # gate-invocation point instead of drifting copies.
                _direct_preflight_result = _dispatch_preflight_for_phase(repo, roadmap, plan, alias)
                verification_preflight_blocker = (
                    _direct_preflight_result[0]
                    if _direct_preflight_result is not None and _direct_preflight_result[1] == "verification_preflight"
                    else None
                )
                if verification_preflight_blocker is not None:
                    classifications[alias] = "blocked"
                    terminal_summary = build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=verification_preflight_blocker,
                        verification_status="blocked",
                        next_action=str(verification_preflight_blocker["blocker_summary"]),
                    )
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=verification_preflight_blocker,
                            metadata={
                                "verification_preflight": {
                                    "status": "blocked",
                                    "enforcement": _verification_enforcement_mode(),
                                },
                                "terminal_summary": terminal_summary,
                            },
                            selected_executor=dispatch_decision.selected_executor,
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    snapshot = StateSnapshot(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phases=classifications,
                        current_phase=alias,
                        last_action=action,
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        human_required=False,
                        blocker_class=str(verification_preflight_blocker["blocker_class"]),
                        blocker_summary=str(verification_preflight_blocker["blocker_summary"]),
                        required_human_inputs=(),
                        terminal_summary={"phase": alias, **terminal_summary},
                        **snapshot_provenance(roadmap),
                    )
                    _write_state_and_handoff(
                        repo,
                        roadmap,
                        snapshot,
                        action=action,
                        results=results,
                        output_path=output_path,
                        override_phase=selected,
                        source_bundle_path=effective_source_bundle_path,
                        pipeline_mode=effective_pipeline_mode,
                    )
                    return (_DispatchOutcome("break", None), None)
                # agent-harness#211/#244/#247: goal-coverage preflight (warn-default;
                # opt-in block via PHASE_LOOP_ACCEPTANCE_ENFORCE=block). Decidable check
                # that the plan's acceptance items reference every EC-<ALIAS>-<N> goal ID
                # of the phase. Reuses the SAME _execute_dispatch_preflight_gates() call
                # above rather than re-invoking the gate (matches the prior behavior: the
                # verification-preflight gate always ran first and short-circuited this).
                goal_coverage_blocker = (
                    _direct_preflight_result[0]
                    if _direct_preflight_result is not None and _direct_preflight_result[1] == "goal_coverage_preflight"
                    else None
                )
                if goal_coverage_blocker is not None:
                    classifications[alias] = "blocked"
                    terminal_summary = build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=goal_coverage_blocker,
                        verification_status="blocked",
                        next_action=str(goal_coverage_blocker["blocker_summary"]),
                    )
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action=action,
                            status="blocked",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            override_reason=selection.override_reason,
                            blocker=goal_coverage_blocker,
                            metadata={
                                "goal_coverage_preflight": {"status": "blocked", "enforcement": "block"},
                                "terminal_summary": terminal_summary,
                            },
                            selected_executor=dispatch_decision.selected_executor,
                            **event_provenance(roadmap, alias),
                        ),
                    )
                    snapshot = StateSnapshot(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phases=classifications,
                        current_phase=alias,
                        last_action=action,
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        human_required=False,
                        blocker_class=str(goal_coverage_blocker["blocker_class"]),
                        blocker_summary=str(goal_coverage_blocker["blocker_summary"]),
                        required_human_inputs=(),
                        terminal_summary={"phase": alias, **terminal_summary},
                        **snapshot_provenance(roadmap),
                    )
                    _write_state_and_handoff(
                        repo,
                        roadmap,
                        snapshot,
                        action=action,
                        results=results,
                        output_path=output_path,
                        override_phase=selected,
                        source_bundle_path=effective_source_bundle_path,
                        pipeline_mode=effective_pipeline_mode,
                    )
                    return (_DispatchOutcome("break", None), None)
            prompt_bundle = build_prompt(
                launch_action,
                roadmap=roadmap,
                phase=alias,
                plan=plan,
                blocker_summary=snapshot.blocker_summary,
                repair_context=repair_context,
                harness_target=resolved_executor,
                injection_mode_override="context_file" if resolved_executor == "command" else None,
                planner_source_bundle_context=planner_source_bundle_context,
            )
            command_adapter = (
                CommandAdapterConfig(
                    name=command_adapter_name,
                    template=command_template,
                    delivery_mode="context_file",
                )
                if resolved_executor == "command" and command_adapter_name and command_template
                else None
            )
            # Concurrent scheduling runs the child in a per-phase git worktree.
            # The child command embeds the repo path AND uses it as cwd, so the
            # launch request's repo/roadmap/plan must all point at the worktree
            # (not just repo=); otherwise the child reads the wrong tree. Runner
            # bookkeeping (events/state/reconcile) stays on the main repo.
            if concurrent_exec_repo is not None:
                _exec_repo = concurrent_exec_repo
                _exec_roadmap = _relocate_under(concurrent_exec_repo, repo, roadmap)
                _exec_plan = _relocate_under(concurrent_exec_repo, repo, plan) if plan is not None else None
            else:
                _exec_repo = repo
                _exec_roadmap = roadmap
                _exec_plan = plan
            host_request_kwargs = dict(
                executor=resolved_executor,
                action=launch_action,
                repo=_exec_repo,
                roadmap=_exec_roadmap,
                phase=alias,
                plan=_exec_plan,
                model_selection=selection,
                prompt_bundle=prompt_bundle,
                command_adapter=command_adapter,
                dispatch_decision=dispatch_decision,
                claude_execution_mode=claude_execution_mode,
                json_output=json_output,
                bypass_approvals=bypass_approvals,
            )
            # agent-harness#2051: host preparation may not hand a governed phase a routed or
            # substituted executor; a routed one becomes the typed result.
            host_executor_check = _host_executor_check(resolved_executor, run_mode=run_mode)
            host_reviewed = False
            if planning_gate_selection is not None and jevdrill_adapter is not None:
                # An integration that can name its executor without preparing (the shipped
                # JEV Drill adapter) has it accepted here, so the planning review runs before
                # its timed route preparation starts; preparation is rechecked below.
                try:
                    preflighted = preflight_host_executor(
                        jevdrill_adapter, mode="main", dry_run=dry_run,
                        executor_check=host_executor_check, **host_request_kwargs,
                    )
                except GovernedExecutorRefused as exc:
                    return _record_governed_refusal(exc.refusal)
                if preflighted:
                    if (gated := _deferred_planning_gate()) is not None:
                        return gated
                    host_reviewed = True
            try:
                prepared_request = prepare_host_request(
                    jevdrill_adapter, mode="main", dry_run=dry_run,
                    executor_check=host_executor_check, **host_request_kwargs,
                )
            except GovernedExecutorRefused as exc:
                return _record_governed_refusal(exc.refusal)
            if run_mode == "governed" and not dry_run and (
                launch_action in _DISPATCH_ACTIONS or prepared_request.get("action") in _DISPATCH_ACTIONS
            ):
                substituted = _dispatch_substitution_hold(
                    launch_action, _exec_repo, prepared_request.get("action"), prepared_request.get("repo"),
                ) or _plan_substitution_hold(_exec_plan, prepared_request.get("plan"))
                if substituted is not None:
                    classifications[alias], _substituted_event = _planning_hold(
                        repo, roadmap, alias, selection, action, substituted,
                    )
                    append_event(repo, _substituted_event)
                    return (_DispatchOutcome("break", None), None)
            if planning_gate_selection is not None and jevdrill_adapter is not None and not host_reviewed:
                if (gated := _deferred_planning_gate()) is not None:
                    return gated
            request = build_launch_request(**prepared_request)
            if jevdrill_adapter is not None:
                selection = request.model_selection
            try:
                spec = build_launch_spec(request)
            except GovernedExecutorRefused as exc:
                # agent-harness#2051: the spec the registered builder returned is routed or
                # substitutes another executor for the selected one.
                return _record_governed_refusal(exc.refusal)
            if pi_plan is not None:
                pi_plan.check_spec(spec)
            if spec.available:
                _launcher_module.refuse_unwired_executor_spec(spec, dry_run=dry_run)
            if (spec.available and not dry_run and launch_action != "review"
                    and spec.executor == "gemini"):
                from .agy_integrity import AgyImageUnqualified, trusted_command

                qualify_until = (time.monotonic() + spec.launch_timeout_seconds
                                 if spec.launch_timeout_seconds is not None else None)
                try:
                    trusted_command(
                        spec.command, cancel_event=cancel_event, deadline=qualify_until,
                        lookup_only=lease_authority is not None,
                    )
                except AgyImageUnqualified as exc:
                    # A program that is not there is the preflight's to record, as for the others.
                    if _launcher_module.missing_cli_summary(spec.executor, spec.command[0], exc) is None:
                        detail = f"{exc}: {exc.reason}" if exc.reason else str(exc)
                        spec = replace(spec, available=False, reason=detail)
            if not spec.available and (
                not dry_run
                or spec.executor == "command"
                or spec.unavailable_blocker_class is not None
            ):
                classifications[alias] = "blocked"
                event_blocker = {
                    "human_required": False,
                    "blocker_summary": spec.reason,
                    "required_human_inputs": (),
                }
                if spec.unavailable_blocker_class:
                    event_blocker["blocker_class"] = spec.unavailable_blocker_class
                # #153: a claude team-mode TEAMGOV block carries actionable remediation
                # (name the phase + the solo/plan-first escape hatches) rather than the
                # bare policy sentence. `None` for any other block keeps prior guidance.
                _team_remediation = _claude_team_block_remediation(spec, alias)
                artifacts = run_artifacts(repo, alias, launch_action, len(results) + 1, spec) if observe else {}
                terminal_summary = _persist_terminal_summary(
                    artifacts,
                    build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=event_blocker,
                        verification_status="blocked",
                        next_action=_team_remediation or spec.reason or "Provide a valid explicit adapter configuration before retrying.",
                        artifact_paths={key: str(value) for key, value in artifacts.items()} if artifacts else {},
                    ),
                )
                terminal_summary = _attach_work_unit_metric(
                    repo=repo,
                    phase=alias,
                    action=launch_action,
                    artifacts=artifacts,
                    request=request,
                    result=None,
                    terminal_summary=terminal_summary,
                )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                        blocker=event_blocker,
                        metadata={
                            "launch_request": request.to_json(),
                            "launch_spec": spec.to_json(),
                            "terminal_summary": terminal_summary,
                            "artifacts": {key: str(value) for key, value in artifacts.items()} if artifacts else {},
                        },
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            if pi_plan is not None and not dry_run and not pi_plan.cancelled():
                pi_plan.check_inputs()
            artifacts = run_artifacts(repo, alias, launch_action, len(results) + 1, spec) if observe else {}
            run_scratch: RunScratchHandle | None = None
            if not dry_run:
                if artifacts:
                    run_scratch = allocate_observed_run_tmp(
                        repo,
                        artifacts["root"],
                        run_id=artifacts["root"].name,
                        keep_run_tmp=effective_keep_run_tmp,
                    )
                    artifacts["tmp"] = run_scratch.tmp_dir
                else:
                    ephemeral_run_id = (
                        f"{utc_now().replace(':', '').replace('-', '')}"
                        f"-{alias.lower()}-{launch_action}-{secrets.token_hex(4)}"
                    )
                    run_scratch = allocate_ephemeral_run_tmp(
                        repo,
                        ephemeral_run_id,
                        keep_run_tmp=effective_keep_run_tmp,
                    )
            if artifacts:
                if launch_action in {"execute", "repair"} and plan is not None and not dry_run:
                    artifacts = _record_phase_test_launch(repo, roadmap, plan, artifacts, alias)
                merge_launch_metadata(artifacts.get("metadata"), {"execution_policy": execution_policy.to_json()})
                if run_scratch is not None:
                    merge_launch_metadata(artifacts.get("metadata"), {"tmp_dir": str(run_scratch.tmp_dir)})
                if resolved_operator_approval is not None:
                    # #145: inject the resolved, secret-free approval into the launch
                    # metadata the child reads, so SL-0 verifies it from runner context
                    # (not unstructured chat history) — the record is no longer
                    # absent_from_runner_context.
                    merge_launch_metadata(
                        artifacts.get("metadata"), {"operator_approval": resolved_operator_approval}
                    )
                if execution_source_bundle_context is not None:
                    merge_launch_metadata(
                        artifacts.get("metadata"),
                        {"pipeline_source_bundle": execution_source_bundle_context.to_json()},
                    )
            with (
                run_tmp_context(run_scratch.tmp_dir)
                if run_scratch is not None
                else contextlib.nullcontext()
            ):
                preflight = None
                if not dry_run:
                    preflight = pi_plan.preflight(spec) if pi_plan is not None else run_auth_preflight(spec)
            if preflight and preflight.metadata and artifacts:
                merge_launch_metadata(artifacts.get("metadata"), {"auth_preflight_result": preflight.metadata})
            if preflight and not preflight.ok:
                classifications[alias] = "blocked"
                event_blocker = {
                    "human_required": False,
                    "blocker_class": preflight.blocker_class,
                    "blocker_summary": preflight.blocker_summary,
                    "required_human_inputs": (),
                    "access_attempts": (),
                }
                suggested_ttl_seconds = getattr(preflight, "suggested_ttl_seconds", None)
                demoted_to = getattr(preflight, "demoted_to", None)
                if suggested_ttl_seconds is not None:
                    event_blocker["suggested_ttl_seconds"] = suggested_ttl_seconds
                if demoted_to:
                    event_blocker["demoted_to"] = demoted_to
                _record_preflight_degradation(repo, spec.executor, alias, preflight)
                start_limits = (
                    _bundle_of_a_started_phase(alias, plan)[0] if launch_action == "repair" or start_lanes
                    else execution_source_bundle_context if launch_action == "execute" else None
                )
                preflight_cleanup = cleanup_run_tmp(
                    run_scratch,
                    succeeded=False,
                    keep_run_tmp=effective_keep_run_tmp,
                )
                terminal_summary = _persist_terminal_summary(
                    artifacts,
                    build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=event_blocker,
                        verification_status="blocked",
                        next_action=f"{preflight.next_action} {_way_on_after_an_install(alias)}"
                        if getattr(preflight, "next_action", None) else (
                            f"Restore {_executor_display_name(spec.executor)} CLI auth or subscription readiness before retrying live execution."
                        ),
                        artifact_paths={key: str(value) for key, value in artifacts.items()} if artifacts else {},
                        run_tmp_cleanup=preflight_cleanup,
                    ),
                )
                terminal_summary = _attach_work_unit_metric(
                    repo=repo,
                    phase=alias,
                    action=launch_action,
                    artifacts=artifacts,
                    request=request,
                    result=None,
                    terminal_summary=terminal_summary,
                )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                        blocker=event_blocker,
                        metadata={
                            "launch_request": request.to_json(),
                            "launch_spec": spec.to_json(),
                            "auth_preflight_result": preflight.metadata or {},
                            "terminal_summary": terminal_summary,
                            "artifacts": {key: str(value) for key, value in artifacts.items()} if artifacts else {},
                            **({"run_tmp_cleanup": preflight_cleanup} if preflight_cleanup else {}),
                            # The next run repairs the phase, so it must know the limits of this start.
                            **({"pipeline_source_bundle": start_limits.to_json()} if start_limits is not None else {}),
                        },
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                return (_DispatchOutcome("break", None), None)
            # The last check before the launch, on the copy the launch request names (a
            # concurrent phase reads its own worktree's plan).
            if (changed := _governed_plan_changed(
                repo, roadmap, alias, request.plan, selection, action, governed_plan_sha256,
            )) is not None:
                classifications[alias], _changed_event = changed
                cleanup_run_tmp(run_scratch, succeeded=False, keep_run_tmp=effective_keep_run_tmp)
                append_event(repo, _changed_event)
                return (_DispatchOutcome("break", None), None)
            pre_launch_dirty_paths = _dirty_paths(repo) if not dry_run else []
            own_earlier_files = (
                _own_earlier_files(repo, roadmap, alias) if launch_action == "repair" and not dry_run else frozenset()
            )
            if (launch_action == "repair" or start_lanes) and not dry_run:
                # A repair, and lanes that go on after a pause, may write no more than the execution they finish.
                # Unknown limits have stopped both above: ``start_lanes`` begins as a repair.
                execution_source_bundle_context, _ = _bundle_of_a_started_phase(alias, plan)
            failed_launch_closeout_override: dict[str, object] | None = None
            if coordinator_wave is not None:
                wave_index, phase_aliases = coordinator_wave
                _append_coordinator_event(
                    repo=repo,
                    roadmap=roadmap,
                    phase=alias,
                    action="coordinator.worker_dispatched",
                    status=classifications.get(alias, "unknown"),
                    selection=selection,
                    metadata={
                        "wave_index": wave_index,
                        "phase_alias": alias,
                        "phase_aliases": list(phase_aliases),
                        "summary_path": str(worker_summary_path(repo, roadmap, alias)),
                    },
                )
            if (
                launch_action in {"execute", "repair"}
                and (lane_scheduler_mode != "concurrent" or max_parallel_lanes < 2)
                # There "serialized" only records the next lanes and launches nothing.
                and not (
                    lane_scheduler_mode == "serialized" and launch_action == "execute" and plan is not None
                    and concurrent_exec_repo is None
                )
            ):
                from .thin_openshell_runner import CONFIG_ENV, enabled_for

                if enabled_for(request.executor, dry_run=dry_run) and _lane_placement() != "enabled":
                    print(
                        f"phase-loop: {alias} runs as one Pi launch on this host, not in OpenShell, although {CONFIG_ENV} "
                        "is set: its lanes run there only with `--lane-scheduler concurrent` and at least "
                        "`--max-parallel-lanes 2`.",
                        file=sys.stderr,
                    )
            return (None, _DispatchPrep(
                artifacts=artifacts,
                dispatch_decision=dispatch_decision,
                execution_policy=execution_policy,
                execution_source_bundle_context=execution_source_bundle_context,
                failed_launch_closeout_override=failed_launch_closeout_override,
                launch_action=launch_action,
                plan=plan,
                pre_launch_dirty_paths=pre_launch_dirty_paths,
                own_earlier_files=own_earlier_files,
                repair_loop_pivot=repair_loop_pivot,
                request=request,
                rotation_policy_pin=rotation_policy_pin,
                rotation_preferred_executor=rotation_preferred_executor,
                selection=selection,
                spec=spec,
                autosel_provenance=(
                    autosel_selection.provenance_log()
                    if autosel_selection is not None and autosel_selection.is_auto
                    else None
                ),
                run_scratch=run_scratch,
                serialized_lane_wave=serialized_lane_wave,
                governed_plan_sha256=governed_plan_sha256,
                replan_note=replan_note,
                planning_source_bundle=(
                    planner_source_bundle_context
                    or _execution_source_bundle(alias, plan or (stale_pipeline_plan[0] if stale_pipeline_plan else None))
                ) if launch_action == "plan" and not dry_run else None,
            ))

        def _report_acceptance(prep: "_DispatchPrep", result, verdict: str | None) -> None:
            """JEVHOST GAPS §3.1: report an entered launch's acceptance verdict.

            Called once per entered launch, after the phase is classified. An interrupted
            run reports nothing, whatever its exit (the launcher's interrupt result exits
            130), so an interrupt never counts as a failed attempt. A failing observer
            appends one metadata-only ``jevdrill_acceptance_hook_failed`` diagnostic,
            which reconciliation ignores.
            """
            if result.interrupted:
                verdict = None
            failure = _deliver_acceptance(jevdrill_adapter, result, verdict)
            if failure is not None:
                _append_acceptance_hook_failure(repo, roadmap, alias, failure)

        def _finalize_phase_launch(
            prep: "_DispatchPrep",
            result,
            *,
            reduction_blocker: dict[str, object] | None = None,
            validated_plan_closeout: dict[str, object] | None = None,
        ) -> "_DispatchOutcome":
            nonlocal current, phase_aliases, snapshot, wave_index
            artifacts = prep.artifacts
            dispatch_decision = prep.dispatch_decision
            execution_policy = prep.execution_policy
            execution_source_bundle_context = prep.execution_source_bundle_context
            failed_launch_closeout_override = prep.failed_launch_closeout_override
            launch_action = prep.launch_action
            plan = prep.plan
            pre_launch_dirty_paths = prep.pre_launch_dirty_paths
            own_earlier_files = prep.own_earlier_files
            repair_loop_pivot = prep.repair_loop_pivot
            request = prep.request
            rotation_policy_pin = prep.rotation_policy_pin
            rotation_preferred_executor = prep.rotation_preferred_executor
            selection = prep.selection
            spec = prep.spec
            run_scratch: RunScratchHandle | None = (
                prep.run_scratch if isinstance(prep.run_scratch, RunScratchHandle) else None
            )

            def files_left() -> dict[str, object]:
                """Also for a launch that failed, for example a killed one: a repair follows it."""
                if dry_run or launch_action not in {"execute", "repair"}:
                    return {}
                left = _files_left_by_launch(repo, roadmap, plan, pre_launch_dirty_paths, own_earlier_files)
                record = {"files_left": left} if left else {}
                if execution_source_bundle_context is not None:
                    record["pipeline_source_bundle"] = execution_source_bundle_context.to_json()
                return record

            if reduction_blocker is not None:
                # GAPS §3.1: a reduction blocker is not judged on the run, so no verdict.
                classifications[alias] = "blocked"
                reduction_cleanup = cleanup_run_tmp(
                    run_scratch,
                    succeeded=False,
                    keep_run_tmp=effective_keep_run_tmp,
                )
                terminal_summary = _persist_terminal_summary(
                    artifacts,
                    build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=reduction_blocker,
                        verification_status="blocked",
                        next_action=str(reduction_blocker["blocker_summary"]),
                        artifact_paths={key: str(value) for key, value in artifacts.items()} if artifacts else {},
                        run_tmp_cleanup=reduction_cleanup,
                    ),
                )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                        blocker=reduction_blocker,
                        metadata={
                            "launch": result.event_metadata(),
                            **files_left(),
                            "terminal_summary": terminal_summary,
                            **({"run_tmp_cleanup": reduction_cleanup} if reduction_cleanup else {}),
                        },
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                snapshot = StateSnapshot(
                    timestamp=utc_now(),
                    repo=str(repo),
                    roadmap=str(roadmap),
                    phases=classifications,
                    current_phase=alias,
                    last_action=action,
                    model=selection.model,
                    reasoning_effort=selection.effort,
                    source=selection.source,
                    override_reason=selection.override_reason,
                    terminal_summary={"phase": alias, **terminal_summary},
                    **snapshot_provenance(roadmap),
                )
                _write_state_and_handoff(
                    repo,
                    roadmap,
                    snapshot,
                    action=action,
                    results=results,
                    output_path=output_path,
                    override_phase=selected,
                    source_bundle_path=effective_source_bundle_path,
                    pipeline_mode=effective_pipeline_mode,
                )
                current = alias
                return _DispatchOutcome("break", None)
            if artifacts:
                merge_launch_metadata(
                    artifacts.get("metadata"),
                    {
                        "process_pid": result.process_pid,
                        "process_group_id": result.process_group_id,
                        "started_at": result.started_at,
                        "finished_at": result.finished_at,
                        "returncode": result.returncode,
                        "codex_turn_completion": result.codex_turn_completion,
                        "timed_out": result.timed_out,
                        "interrupted": result.interrupted,
                        "stalled": result.stalled,
                        "cleanup_evidence": result.cleanup_evidence,
                    },
                )
            # GAPS §3.1: acceptance keeps the launcher's own exit, even when a trusted closeout
            # below normalizes the result for reduction.
            acceptance_launcher_failed = result.failed or not result.available
            failed_launch_closeout = (
                _trusted_failed_launch_closeout(result, spec) if result.failed and pi_plan is None else None
            )
            if failed_launch_closeout is not None:
                failed_launch_closeout_override = {
                    "reason": "failed wrapper returned a trusted shared automation closeout",
                    "automation_status": failed_launch_closeout.get("automation_status"),
                    "automation_verification_status": failed_launch_closeout.get("automation_verification_status"),
                    "original_returncode": failed_launch_closeout.get("original_returncode"),
                }
                result = replace(result, returncode=0)
                if artifacts:
                    merge_launch_metadata(
                        artifacts.get("metadata"),
                        {
                            "failed_launch_closeout_override": failed_launch_closeout_override,
                        },
                    )
            launch_contract_reason: dict[str, str] = {}
            launch_contract_blocker = _launch_contract_blocker(
                result, artifacts, spec.executor, alias, spec=spec, reason_out=launch_contract_reason,
                validated_closeout=validated_plan_closeout,
            )
            if result.failed:
                next_step = (
                    "" if find_plan_artifact(repo, alias, roadmap=roadmap) is not None
                    else _reopen_without_a_plan(repo, roadmap, alias)
                )
                launch_blocker = _missing_cli_blocker(result) or _agent_view_blocker(
                    result, alias, next_step=next_step
                ) or launch_contract_blocker or _executor_launch_failure_blocker(
                    spec.executor, alias, result.output, returncode=result.returncode, next_step=next_step,
                )
                if pi_plan is not None and launch_blocker is None:
                    launch_blocker = {
                        "human_required": False,
                        "blocker_class": "contract_bug",
                        "blocker_summary": result.output,
                        "required_human_inputs": (),
                    }
                classifications[alias] = "blocked" if launch_blocker else "unknown"
                failure_cleanup = cleanup_run_tmp(
                    run_scratch,
                    succeeded=False,
                    keep_run_tmp=effective_keep_run_tmp,
                )
                failure_metadata = _launch_failure_metadata(result, artifacts, request=request, spec=spec) | files_left()
                if prep.replan_note is not None:
                    failure_metadata["replanned_for_source_bundle"] = prep.replan_note
                if failure_cleanup:
                    failure_metadata["run_tmp_cleanup"] = failure_cleanup
                if launch_blocker:
                    failure_metadata["terminal_summary"] = _persist_terminal_summary(
                        artifacts,
                        build_terminal_summary(
                            terminal_status="blocked",
                            terminal_blocker=launch_blocker,
                            verification_status="blocked",
                            next_action=(
                                f"{result.output} Install it or select another executor. {_way_on_after_an_install(alias)}"
                                if result.unavailable_reason == EXECUTOR_CLI_MISSING else launch_blocker["blocker_summary"]
                            ),
                            artifact_paths={key: str(value) for key, value in artifacts.items()} if artifacts else {},
                            run_tmp_cleanup=failure_cleanup,
                        ),
                    )
                elif failure_cleanup and isinstance(failure_metadata.get("terminal_summary"), dict):
                    failure_metadata["terminal_summary"] = _persist_terminal_summary(
                        artifacts,
                        apply_run_tmp_cleanup_summary(failure_metadata["terminal_summary"], failure_cleanup),
                    )
                if pi_plan is not None:
                    failure_metadata["terminal_summary"] = _persist_pi_plan_acceptance(
                        artifacts, failure_metadata["terminal_summary"], pi_plan.evidence,
                    )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked" if launch_blocker else "unknown",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                        blocker=launch_blocker,
                        metadata=failure_metadata,
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                snapshot = StateSnapshot(
                    timestamp=utc_now(),
                    repo=str(repo),
                    roadmap=str(roadmap),
                    phases=classifications,
                    current_phase=alias,
                    last_action=action,
                    model=selection.model,
                    reasoning_effort=selection.effort,
                    source=selection.source,
                    override_reason=selection.override_reason,
                    terminal_summary={"phase": alias, **failure_metadata["terminal_summary"]},
                    **snapshot_provenance(roadmap),
                )
                _write_state_and_handoff(
                    repo,
                    roadmap,
                    snapshot,
                    action=action,
                    results=results,
                    output_path=output_path,
                    override_phase=selected,
                    source_bundle_path=effective_source_bundle_path,
                    pipeline_mode=effective_pipeline_mode,
                )
                current = alias
                _report_acceptance(prep, result, "infrastructure")
                return _DispatchOutcome("break", None)
            if launch_contract_blocker:
                classifications[alias] = "blocked"
                contract_cleanup = cleanup_run_tmp(
                    run_scratch,
                    succeeded=False,
                    keep_run_tmp=effective_keep_run_tmp,
                )
                failure_metadata = _launch_failure_metadata(result, artifacts, request=request, spec=spec) | files_left()
                if prep.replan_note is not None:
                    failure_metadata["replanned_for_source_bundle"] = prep.replan_note
                if contract_cleanup:
                    failure_metadata["run_tmp_cleanup"] = contract_cleanup
                failure_metadata["terminal_summary"] = _persist_terminal_summary(
                    artifacts,
                    build_terminal_summary(
                        terminal_status="blocked",
                        terminal_blocker=launch_contract_blocker,
                        verification_status="blocked",
                        next_action=str(launch_contract_blocker["blocker_summary"]),
                        artifact_paths={key: str(value) for key, value in artifacts.items()} if artifacts else {},
                        run_tmp_cleanup=contract_cleanup,
                    ),
                )
                if pi_plan is not None:
                    pi_plan.rollback_publication()
                    failure_metadata["terminal_summary"] = _persist_pi_plan_acceptance(
                        artifacts, failure_metadata["terminal_summary"], pi_plan.evidence,
                    )
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status="blocked",
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                        blocker=launch_contract_blocker,
                        metadata=failure_metadata,
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                snapshot = StateSnapshot(
                    timestamp=utc_now(),
                    repo=str(repo),
                    roadmap=str(roadmap),
                    phases=classifications,
                    current_phase=alias,
                    last_action=action,
                    model=selection.model,
                    reasoning_effort=selection.effort,
                    source=selection.source,
                    override_reason=selection.override_reason,
                    terminal_summary={"phase": alias, **failure_metadata["terminal_summary"]},
                    **snapshot_provenance(roadmap),
                )
                _write_state_and_handoff(
                    repo,
                    roadmap,
                    snapshot,
                    action=action,
                    results=results,
                    output_path=output_path,
                    override_phase=selected,
                    source_bundle_path=effective_source_bundle_path,
                    pipeline_mode=effective_pipeline_mode,
                )
                current = alias
                _report_acceptance(
                    prep,
                    result,
                    "infrastructure"
                    if acceptance_launcher_failed
                    else _LAUNCH_CONTRACT_ACCEPTANCE.get(launch_contract_reason.get("reason")),
                )
                return _DispatchOutcome("break", None)
            if dry_run:
                terminal_summary = _persist_terminal_summary(
                    artifacts,
                    build_terminal_summary(
                        terminal_status="dry_run",
                        terminal_blocker=None,
                        verification_status="not_run",
                        next_action="Dry run only; no child command was executed and phase state was not advanced.",
                        artifact_paths={key: str(value) for key, value in artifacts.items()} if artifacts else {},
                    ),
                )
                terminal_summary = _attach_work_unit_metric(
                    repo=repo,
                    phase=alias,
                    action=launch_action,
                    artifacts=artifacts,
                    request=request,
                    result=result,
                    terminal_summary=terminal_summary,
                )
                launch_event_metadata = result.event_metadata()
                if terminal_summary.get("metric_id"):
                    launch_event_metadata["metric_id"] = terminal_summary["metric_id"]
                if prep.autosel_provenance:
                    # Persist the AUTOSEL provenance on the launch event (grok CR #4)
                    # so the auto-pick rationale survives in detached/CI runs.
                    launch_event_metadata["autosel"] = prep.autosel_provenance
                append_event(
                    repo,
                    LoopEvent(
                        timestamp=utc_now(),
                        repo=str(repo),
                        roadmap=str(roadmap),
                        phase=alias,
                        action=action,
                        status=classifications.get(alias, "unplanned"),
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                        override_reason=selection.override_reason,
                        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                        metadata={
                            "launch": launch_event_metadata,
                            "launch_request": request.to_json(),
                            "launch_spec": spec.to_json(),
                            **(
                                {
                                    "dispatch_decision": request.dispatch_decision.to_json(),
                                    "dispatch_summary": describe_dispatch_decision(request.dispatch_decision),
                                }
                                if request.dispatch_decision is not None
                                else {}
                            ),
                            "artifacts": {key: str(value) for key, value in artifacts.items()} if artifacts else {},
                            "terminal_summary": terminal_summary,
                            "dry_run_only": True,
                            "pipeline_mode": effective_pipeline_mode,
                            **(
                                {
                                    "rotation": {
                                        "mode": rotation_state.mode,
                                        "preferred_executor": rotation_preferred_executor,
                                        "policy_pin": rotation_policy_pin,
                                        "on_policy_pin": rotation_state.on_policy_pin,
                                    }
                                }
                                if rotation_state is not None
                                else {}
                            ),
                        },
                        selected_executor=dispatch_decision.selected_executor,
                        **event_provenance(roadmap, alias),
                    ),
                )
                if phase:
                    return _DispatchOutcome("break", None)
                return _DispatchOutcome("break", None)
            if pi_plan is not None and pi_plan.publication is not None:
                # The first write-capable manifest import must follow the bound closeout.
                post_snapshot = reconcile(repo, roadmap, read_only=True, _publication=pi_plan.publication)
            else:
                post_snapshot = reconcile(repo, roadmap)
            post_launch = post_snapshot.phases.get(alias)
            status_after_launch = (
                post_launch
                if post_launch in {"planned", "complete", "blocked", "unknown", "executed", "awaiting_phase_closeout"}
                else ("planned" if dry_run else "executed")
            )
            if pi_plan is None or status_after_launch != "planned":
                set_phase_status(
                    repo,
                    roadmap,
                    alias,
                    classifications,
                    status_after_launch,
                    reason="launch_result_reduction",
                    trigger=launch_action,
                    selection=selection,
                    action=action,
                )
            event_blocker = None
            child_automation: dict[str, object] = {}
            post_launch_plan = find_plan_artifact(repo, alias, roadmap=roadmap)
            runner_verification: dict[str, object] | None = None
            # GAPS §3.1: set when a post-launch gate or verification judged this run's own
            # output and blocked the phase, so a blocked reduction reports ``quality``.
            acceptance_quality_failure = False
            runner_verification_blocked = False
            refused_by_boundary = False
            if not dry_run:
                verification_plan = post_launch_plan or plan
                if launch_action in {"execute", "repair"} and verification_plan is not None:
                    artifact_diff = getattr(result, "changed_paths", None)
                    from .phase_test_outcomes import AttributionError, _failure, launch_context, stored_phase_context
                    try:
                        context_ref = getattr(artifacts, "phase_test_context", None)
                        if context_ref is None and artifacts:
                            context_ref = stored_phase_context(repo, alias, roadmap)
                            if context_ref is None:
                                context_ref = launch_context(artifacts["root"])
                    except AttributionError as exc:
                        context_ref = _failure(exc)
                    if artifact_diff == () and context_ref is None:
                        runner_verification = {
                            "ok": True,
                            "status": "skipped_no_diff",
                            "artifact_diff": [],
                        }
                    else:
                        runner_verification = _run_execute_verification(
                            repo=repo,
                            roadmap=roadmap,
                            plan=verification_plan,
                            artifacts=artifacts,
                            phase_alias=alias,  # ah#85: the live run alias, so verification.json
                            # is attributed to this run's phase (not re-derived current_phase).
                        )
                        if runner_verification is not None and artifact_diff is not None:
                            runner_verification["artifact_diff"] = list(artifact_diff)
                    if runner_verification and artifacts:
                        merge_launch_metadata(artifacts.get("metadata"), {"runner_verification": runner_verification})
                    if _runner_verification_fails_closed(runner_verification):
                        runner_verification_blocked = True
                        acceptance_quality_failure = True
                        status_after_launch = "blocked"
                        set_phase_status(
                            repo,
                            roadmap,
                            alias,
                            classifications,
                            status_after_launch,
                            reason="runner_verification_failed",
                            trigger=launch_action,
                            selection=selection,
                            action=action,
                        )
                        event_blocker = {
                            "human_required": False,
                            "blocker_class": "repeated_verification_failure",
                            "blocker_summary": str(
                                runner_verification.get("blocker_summary")
                                or "Runner-owned verification failed before closeout reduction."
                            ),
                            "required_human_inputs": (),
                            "access_attempts": (),
                        }
                if validated_plan_closeout is not None:
                    # Offline Pi has already verified its plan and owns no Agent View session.
                    child_automation = validated_plan_closeout
                else:
                    child_automation = _parsed_child_automation(result, spec)
                    # Stop a finished Agent View session only after closeout verification.
                    stop_verified_agent_view_session(result, child_automation, cwd=spec.wrapped_cwd or None)
                if runner_verification:
                    child_automation["runner_verification"] = runner_verification
                if failed_launch_closeout_override and child_automation:
                    child_automation["failed_launch_closeout_override"] = failed_launch_closeout_override
                    child_automation["original_returncode"] = failed_launch_closeout_override.get("original_returncode")
                automation_status = child_automation.get("automation_status")
                validation_plan = post_launch_plan or plan
                # agent-harness#245/#247: produced-gates + goal-coverage (#211) closeout
                # re-check, routed through the SINGLE shared _closeout_gate_recheck()
                # helper (also used by the delegated-child completion below) so both
                # paths share one gate-invocation point instead of drifting copies.
                _gate_outcome = _closeout_gate_recheck(
                    repo, roadmap, validation_plan, child_automation, automation_status, event_blocker,
                )
                fleet_missing_gates = _gate_outcome.missing_gates
                fleet_produced_gates = _gate_outcome.produced_gates
                automation_status = _gate_outcome.automation_status
                if not runner_verification_blocked:
                    event_blocker = _gate_outcome.event_blocker
                    if _gate_outcome.blocked_reason is not None:
                        acceptance_quality_failure = True
                        status_after_launch = "blocked"
                        set_phase_status(
                            repo,
                            roadmap,
                            alias,
                            classifications,
                            status_after_launch,
                            reason=_gate_outcome.blocked_reason,
                            trigger=launch_action,
                            selection=selection,
                            action=action,
                        )
                else:
                    # agent-harness#2135: runner-owned verification failed closed; keep its
                    # blocker and runner_verification_failed transition authoritative while
                    # still recording produced-gates evidence and fleet metrics, and prevent
                    # downstream closeout/metric reduction from treating the child as complete.
                    automation_status = "blocked"
                if (
                    event_blocker is None
                    and child_automation
                    and _phase_status_literal(automation_status) == "complete"
                ):
                    tier3_audit = _runner_tier3_closeout_audit(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        cli_enable_tier3=enable_tier_3,
                        tier3_budget=tier_3_budget,
                        model=selection.model,
                        reasoning_effort=selection.effort,
                        source=selection.source,
                    )
                    if tier3_audit is not None:
                        child_automation["tier3_audit"] = tier3_audit["summary"]
                        if tier3_audit.get("blocker"):
                            # GAPS §3.1: the audit rejected the child's closeout evidence,
                            # unless the host could not run it (config error, BAML outage).
                            if not tier3_audit["summary"].get("config_error") and (
                                tier3_audit["blocker"].get("blocker_class") != "unretryable_external_outage"
                            ):
                                acceptance_quality_failure = True
                            status_after_launch = "blocked"
                            set_phase_status(
                                repo,
                                roadmap,
                                alias,
                                classifications,
                                status_after_launch,
                                reason="tier3_audit_blocked",
                                trigger=launch_action,
                                selection=selection,
                                action=action,
                            )
                            event_blocker = tier3_audit["blocker"]
                            automation_status = status_after_launch
                # CS-2.1 SA — emit the ledger-faithful fleet-metric events for this
                # closeout (velocity/burn_down on completion; promise break/repair
                # from the produced-gates diff). Best-effort: observability must
                # never break the enforcement loop, so failures are swallowed.
                _record_fleet_metrics_best_effort(
                    repo,
                    roadmap,
                    phase=alias,
                    completed=_phase_status_literal(automation_status) == "complete",
                    missing_gates=fleet_missing_gates,
                    produced_gates=fleet_produced_gates,
                )
                if not automation_status and launch_action == "plan" and post_launch_plan is not None:
                    artifact_automation = _parsed_artifact_automation(post_launch_plan, spec)
                    artifact_status = artifact_automation.get("automation_status")
                    if artifact_status == "planned":
                        child_automation = artifact_automation
                        automation_status = artifact_status
                if (
                    not runner_verification_blocked
                    and _requires_shared_automation_closeout(result, spec)
                    and not _repair_launch_cleared_phase(
                        launch_action,
                        post_launch,
                        post_snapshot,
                        alias,
                    )
                ):
                    if not automation_status:
                        acceptance_quality_failure = True  # GAPS §3.1: the output has no closeout
                        status_after_launch = "blocked"
                        set_phase_status(
                            repo,
                            roadmap,
                            alias,
                            classifications,
                            status_after_launch,
                            reason="missing_shared_automation_closeout",
                            trigger=launch_action,
                            selection=selection,
                            action=action,
                        )
                        event_blocker = {
                            "human_required": False,
                            "blocker_class": "repeated_verification_failure",
                            "blocker_summary": (
                                f"{_executor_display_name(spec.executor)} live launch for {alias} exited successfully but did not emit a valid shared automation closeout."
                            ),
                            "required_human_inputs": (),
                            "access_attempts": (),
                        }
                    elif child_automation.get("automation_parse_error"):
                        # GAPS §3.1: the child's closeout failed to parse, unless the BAML
                        # evaluator was unavailable and the closeout was never judged.
                        if child_automation.get("automation_parse_error_blocker_class") != "unretryable_external_outage":
                            acceptance_quality_failure = True
                        status_after_launch = "blocked"
                        set_phase_status(
                            repo,
                            roadmap,
                            alias,
                            classifications,
                            status_after_launch,
                            reason="automation_parse_error",
                            trigger=launch_action,
                            selection=selection,
                            action=action,
                        )
                        event_blocker = {
                            "human_required": False,
                            "blocker_class": child_automation.get("automation_parse_error_blocker_class")
                            or "repeated_verification_failure",
                            "blocker_summary": str(child_automation["automation_parse_error"]),
                            "required_human_inputs": (),
                            "access_attempts": (),
                        }
                    elif isinstance(automation_status, str):
                        # A delegated child refused or broken when its spec was built keeps
                        # its typed blocker; the parent's own blocker fields do not replace it.
                        delegated_child_blocker_kept = False
                        if automation_status == "delegated":
                            delegation_request = child_automation.get("delegation_request")
                            if isinstance(delegation_request, DelegationRequest):
                                # agent-harness#1135 (#22/#24): a BAML failure while building the
                                # child's prompt means the child was NOT launched.  Record it on
                                # the parent through the branch's blocked flow, so the parent's
                                # result is always persisted.  A fault after the child launched is
                                # recorded on the child by its own _parsed_child_automation path.
                                delegated_outcome = None
                                try:
                                    delegated_outcome = launch_delegated_child(
                                        repo=repo,
                                        roadmap=roadmap,
                                        parent_phase=alias,
                                        parent_action=launch_action,
                                        parent_executor=spec.executor,
                                        parent_run_id=artifacts.get("root").name if artifacts.get("root") else None,
                                        plan=plan,
                                        request=delegation_request,
                                        dry_run=dry_run,
                                        json_output=json_output,
                                        stream_output=stream_output,
                                        bypass_approvals=bypass_approvals,
                                        heartbeat_interval_seconds=heartbeat_interval_seconds,
                                        quiet_warning_seconds=quiet_warning_seconds,
                                        quiet_blocker_seconds=quiet_blocker_seconds,
                                        keep_run_tmp=effective_keep_run_tmp,
                                    )
                                except BamlWorkerError as exc:
                                    status_after_launch = "blocked"
                                    event_blocker = {
                                        "human_required": False,
                                        "blocker_class": "unretryable_external_outage",
                                        "blocker_summary": (
                                            f"delegated child NOT launched: BAML worker {exc.kind} after the retry budget"
                                        ),
                                        "required_human_inputs": (),
                                        "access_attempts": (),
                                    }
                                    delegated_status_reason = "delegated_child_not_launched"
                                except BamlValidationError as exc:
                                    status_after_launch = "blocked"
                                    event_blocker = {
                                        "human_required": False,
                                        "blocker_class": "contract_bug",
                                        "blocker_summary": f"delegated child NOT launched: closeout contract render refused ({exc})",
                                        "required_human_inputs": (),
                                        "access_attempts": (),
                                    }
                                    delegated_status_reason = "delegated_child_not_launched"
                                except GovernedExecutorRefused as exc:
                                    # agent-harness#2051: the delegated child's spec was refused when
                                    # it was built, before any child record. The parent (which ran)
                                    # is blocked with the typed refusal; the child authored nothing.
                                    status_after_launch = "blocked"
                                    event_blocker = {
                                        "human_required": False,
                                        "blocker_class": "review_gate_block",
                                        "blocker_summary": exc.refusal.summary,
                                        "required_human_inputs": (),
                                        "access_attempts": (),
                                    }
                                    child_automation["governed_executor_refusal"] = exc.refusal.to_json()
                                    delegated_status_reason = "delegated_child_not_launched"
                                    delegated_child_blocker_kept = True
                                except GovernedLaunchSpecContractError as exc:
                                    # The child's governed builder broke the spec contract before
                                    # any child record: a non-human contract bug on the parent.
                                    status_after_launch = "blocked"
                                    event_blocker = {
                                        "human_required": False,
                                        "blocker_class": "contract_bug",
                                        "blocker_summary": f"delegated child NOT launched: {exc}",
                                        "required_human_inputs": (),
                                        "access_attempts": (),
                                    }
                                    delegated_status_reason = "delegated_child_not_launched"
                                    delegated_child_blocker_kept = True
                                if delegated_outcome is not None:
                                    child_automation["delegated_child"] = delegated_outcome
                                    if delegated_outcome.get("governed_planning"):
                                        delegated_child_blocker_kept = True
                                    closeout = (
                                        delegated_outcome.get("launch_metadata", {})
                                        .get("parent_child", {})
                                        .get("child_closeout_result", {})
                                    )
                                    delegated_status_reason = "delegated_child_reduction"
                                    if isinstance(closeout, dict):
                                        status_after_launch, event_blocker = _delegated_child_status_and_blocker(closeout)
                                        if event_blocker is None:
                                            # agent-harness#245: re-check the produced-gates + goal-coverage
                                            # closeout gates HERE — this is the only reduction point for a
                                            # delegated child's OWN completion. It never reaches the direct
                                            # closeout re-check above (there, automation_status == "delegated",
                                            # not "complete", so both gates trivially pass). Route through the
                                            # SAME _closeout_gate_recheck() helper the direct site uses so
                                            # PHASE_LOOP_VERIFY_ENFORCE / PHASE_LOOP_ACCEPTANCE_ENFORCE stay in
                                            # parity between the direct and delegated paths. ``closeout`` is
                                            # normalized with an explicit terminal status (its native
                                            # "status" key doesn't match what validate_produced_gates()
                                            # expects); _delegated_child_closeout_result() also carries the
                                            # child's real produced_if_gates onto ``closeout`` (see
                                            # _delegated_child_produced_if_gates()) whenever the child emitted a
                                            # native BAML closeout, so validate_produced_gates() evaluates the
                                            # actual gate list here rather than the NATIVE-compatibility
                                            # warn-pass. That warn-pass still applies only to a genuine
                                            # legacy/plain-text child closeout with no native payload at all.
                                            closeout["automation_status"] = status_after_launch
                                            _delegated_gate_plan = post_launch_plan or plan
                                            _delegated_gate_outcome = _closeout_gate_recheck(
                                                repo, roadmap, _delegated_gate_plan, closeout, status_after_launch, event_blocker,
                                            )
                                            if _delegated_gate_outcome.blocked_reason is not None:
                                                status_after_launch = "blocked"
                                                event_blocker = _delegated_gate_outcome.event_blocker
                                                delegated_status_reason = _delegated_gate_outcome.blocked_reason
                                    else:
                                        status_after_launch = "blocked"
                                        event_blocker = {
                                            "human_required": False,
                                            "blocker_class": "repeated_verification_failure",
                                            "blocker_summary": "Delegated child did not return closeout metadata.",
                                            "required_human_inputs": (),
                                            "access_attempts": (),
                                        }
                                set_phase_status(
                                    repo,
                                    roadmap,
                                    alias,
                                    classifications,
                                    status_after_launch,
                                    reason=delegated_status_reason,
                                    trigger=launch_action,
                                    selection=selection,
                                    action=action,
                                )
                                automation_status = status_after_launch
                            else:
                                status_after_launch = "blocked"
                                set_phase_status(
                                    repo,
                                    roadmap,
                                    alias,
                                    classifications,
                                    status_after_launch,
                                    reason="delegation_request_invalid",
                                    trigger=launch_action,
                                    selection=selection,
                                    action=action,
                                )
                                child_automation["automation_parse_error"] = (
                                    f"{_executor_display_name(spec.executor)} live launch for {alias} requested delegation "
                                    "without a typed delegation_request block."
                                )
                                event_blocker = {
                                    "human_required": False,
                                    "blocker_class": "repeated_verification_failure",
                                    "blocker_summary": str(child_automation["automation_parse_error"]),
                                    "required_human_inputs": (),
                                    "access_attempts": (),
                                }
                                automation_status = status_after_launch
                        else:
                            automation_status_literal = _phase_status_literal(automation_status)
                            if automation_status_literal is None:
                                acceptance_quality_failure = True  # GAPS §3.1: invalid closeout status
                                status_after_launch = "blocked"
                                child_automation["automation_parse_error"] = (
                                    f"{_executor_display_name(spec.executor)} live launch for {alias} emitted an invalid "
                                    f"shared automation status: {automation_status!r}."
                                )
                                event_blocker = {
                                    "human_required": False,
                                    "blocker_class": "repeated_verification_failure",
                                    "blocker_summary": str(child_automation["automation_parse_error"]),
                                    "required_human_inputs": (),
                                    "access_attempts": (),
                                }
                                automation_status = status_after_launch
                            else:
                                status_after_launch = automation_status_literal
                        # The runner records the refusal below, with its blocker, and no event says
                        # "complete" before that.
                        refused_by_boundary = (
                            status_after_launch == "complete"
                            and launch_action in {"execute", "repair"}
                            and _pipeline_boundary_blocker(
                                repo, roadmap, post_launch_plan or plan, execution_source_bundle_context, _dirty_paths(repo),
                                phase=alias,
                            ) is not None
                        )
                        if not refused_by_boundary and (pi_plan is None or status_after_launch != "planned"):
                            set_phase_status(
                                repo,
                                roadmap,
                                alias,
                                classifications,
                                status_after_launch,
                                reason="launch_result_reduction",
                                trigger=launch_action,
                                selection=selection,
                                action=action,
                            )
                        automation_human_required = str(child_automation.get("automation_human_required", "")).lower() == "true"
                        automation_blocker_class = _optional_automation_literal(child_automation.get("automation_blocker_class"))
                        automation_blocker_summary = _optional_automation_literal(child_automation.get("automation_blocker_summary"))
                        automation_required_human_inputs = tuple(child_automation.get("automation_required_human_inputs", ()))
                        if not delegated_child_blocker_kept and (
                            automation_human_required or automation_blocker_class or automation_blocker_summary
                        ):
                            event_blocker = {
                                "human_required": automation_human_required,
                                "blocker_class": automation_blocker_class,
                                "blocker_summary": automation_blocker_summary,
                                "required_human_inputs": automation_required_human_inputs,
                                "access_attempts": (),
                            }
                        if automation_status == "blocked":
                            default_summary = (
                                f"{_executor_display_name(spec.executor)} live launch for {alias} reported blocked without "
                                "a frozen blocker class or actionable blocker summary."
                            )
                            if event_blocker is None:
                                event_blocker = {
                                    "human_required": False,
                                    "blocker_class": "repeated_verification_failure",
                                    "blocker_summary": default_summary,
                                    "required_human_inputs": (),
                                    "access_attempts": (),
                                }
                            else:
                                if not event_blocker.get("blocker_class"):
                                    event_blocker["blocker_class"] = "repeated_verification_failure"
                                if not event_blocker.get("blocker_summary"):
                                    event_blocker["blocker_summary"] = default_summary
            if (
                launch_action == "plan"
                and not dry_run
                and post_launch_plan is not None
                and status_after_launch in {"complete", "executed"}
                and event_blocker is None
            ):
                status_after_launch = "planned"
                if pi_plan is None:
                    set_phase_status(
                        repo,
                        roadmap,
                        alias,
                        classifications,
                        status_after_launch,
                        reason="planning_launch_produced_plan",
                        trigger=launch_action,
                        selection=selection,
                        action=action,
                    )
            if post_launch_plan is not None:
                plan = post_launch_plan

            # Written before the runner's own event, so not for work that the runner refuses.
            executor_closeout_event = None if runner_verification_blocked or refused_by_boundary else _executor_closeout_event(
                repo=repo,
                roadmap=roadmap,
                phase=alias,
                selection=selection,
                spec=spec,
                dispatch_decision=dispatch_decision,
                child_automation=child_automation,
            )
            if executor_closeout_event is not None and pi_plan is None:
                append_event(repo, executor_closeout_event)
            if event_blocker is None and child_automation:
                ratification_blocker = _emit_ratification_if_reached(
                    repo=repo,
                    roadmap=roadmap,
                    phase=alias,
                    plan=plan,
                    child_automation=child_automation,
                )
                if ratification_blocker is not None:
                    status_after_launch = "blocked"
                    event_blocker = ratification_blocker
                    set_phase_status(
                        repo,
                        roadmap,
                        alias,
                        classifications,
                        status_after_launch,
                        reason="ratification_event_blocked",
                        trigger=launch_action,
                        selection=selection,
                        action=action,
                    )

            missing_plan_after_planning: dict[str, object] = {}
            if (
                launch_action == "plan"
                and not dry_run
                and status_after_launch in {"planned", "executed", "complete"}
                and post_launch_plan is None
                and post_launch not in {"complete", "awaiting_phase_closeout", "blocked"}
            ):
                invalid_plan_artifacts: list[dict[str, str]] = []
                for candidate in sorted((repo / "plans").glob("phase-plan-v*-*.md")):
                    match = PLAN_RE.search(candidate.name)
                    if not match or match.group(2).lower() != alias.lower():
                        continue
                    diagnostic = plan_artifact_diagnostic(repo, candidate, roadmap, alias)
                    if diagnostic:
                        invalid_plan_artifacts.append(
                            {
                                "artifact": str(candidate),
                                "diagnostic": diagnostic,
                            }
                        )
                status_after_launch = "blocked"
                set_phase_status(
                    repo,
                    roadmap,
                    alias,
                    classifications,
                    status_after_launch,
                    reason="planning_launch_missing_current_plan_artifact",
                    trigger=launch_action,
                    selection=selection,
                    action=action,
                )
                missing_plan_after_planning = {
                    "reason": "planning_launch_missing_current_plan_artifact",
                    "expected_phase": alias,
                    "roadmap": str(roadmap),
                    "invalid_plan_artifacts": invalid_plan_artifacts,
                    "recovery_commands": [
                        f"codex-plan-phase {roadmap} {alias}",
                        f"{_phase_loop_cli()} status --repo {repo} --json",
                    ],
                }
                if invalid_plan_artifacts:
                    blocker_summary = (
                        f"Planning turn for {alias} wrote a phase plan artifact, but it does not match "
                        f"the current roadmap: {invalid_plan_artifacts[0]['diagnostic']} "
                        f"({invalid_plan_artifacts[0]['artifact']})."
                    )
                else:
                    blocker_summary = (
                        f"Planning turn for {alias} exited successfully but did not create a current phase plan artifact."
                    )
                event_blocker = {
                    "human_required": False,
                    "blocker_class": "repeated_verification_failure",
                    "blocker_summary": blocker_summary,
                    "required_human_inputs": (),
                    "access_attempts": (),
                }
            dirty_summary: dict[str, object] = {}
            # A repair that found work files, passed the runner's check and reports verified files left:
            # it finishes the phase, or stops for a person if the files are not the phase's own. A
            # repair that asks for a person gets one, whatever else holds.
            repair_asks_for_a_person = (
                launch_action == "repair"
                and str(child_automation.get("automation_human_required", "")).lower() == "true"
            )
            verified_repair = (
                launch_action == "repair"
                and not repair_asks_for_a_person
                and _optional_automation_literal(child_automation.get("automation_blocker_class")) == "dirty_worktree_conflict"
                and child_automation.get("automation_verification_status") == "passed"
                and runner_verification is not None
                and runner_verification.get("ok") is True
                and runner_verification.get("status") != "skipped_no_diff"
                and bool(
                    set(pre_launch_dirty_paths) & set(_dirty_paths(repo))
                    - set(parse_plan_ownership(repo, roadmap, plan).control_paths)
                )
            )
            repair_completion_success = launch_action == "repair" and _repair_completion_success(child_automation)
            executor_terminal_summary = _executor_terminal_summary(child_automation)
            completion_dirty_paths = _dirty_paths(repo) if status_after_launch == "complete" else []
            plan_dirty_paths = (
                _dirty_paths(repo)
                if closeout_mode != "manual" and launch_action in {"plan", "repair"} and status_after_launch == "planned"
                else []
            )
            blocked_plan_dirty_paths = (
                _dirty_paths(repo)
                if closeout_mode != "manual"
                and launch_action in {"plan", "repair"}
                and not runner_verification_blocked
                and status_after_launch == "blocked"
                and post_launch_plan is not None
                and not verified_repair
                and not bool((event_blocker or {}).get("human_required"))
                and (
                    post_launch == "planned"
                    or _optional_automation_literal(child_automation.get("automation_blocker_class"))
                    == "dirty_worktree_conflict"
                )
                else []
            )
            incomplete_execute_dirty_paths = (
                _dirty_paths(repo)
                if launch_action == "execute"
                and (
                    status_after_launch in {"planned", "executed"}
                    or _successful_missing_closeout_blocker(result, event_blocker)
                )
                else []
            )
            if completion_dirty_paths:
                dirty_summary = _classify_dirty_paths(
                    repo,
                    roadmap,
                    plan,
                    pre_launch_dirty_paths,
                    completion_dirty_paths,
                    allow_pre_existing_phase_owned=repair_completion_success,
                    current_phase=alias,
                    terminal_summary=executor_terminal_summary,
                    emit_runtime_relaxation_event=True,
                )
                boundary_blocker = _pipeline_boundary_blocker(
                    repo,
                    roadmap,
                    plan,
                    execution_source_bundle_context,
                    completion_dirty_paths,
                    phase=alias, changed_before=set(pre_launch_dirty_paths) - own_earlier_files,
                )
                if boundary_blocker is not None:
                    dirty_summary["pipeline_write_boundary"] = boundary_blocker
                if boundary_blocker is not None and not (repair_asks_for_a_person and event_blocker is not None):
                    status_after_launch, event_blocker = "blocked", boundary_blocker
                elif event_blocker is not None:
                    status_after_launch = "blocked"
                else:
                    status_after_launch, event_blocker = _dirty_outcome(
                        dirty_summary,
                        phase=alias,
                        blocked_summary="Phase reported complete but left dirty paths that are not closeout-safe.",
                    )
                set_phase_status(
                    repo,
                    roadmap,
                    alias,
                    classifications,
                    status_after_launch,
                    reason="completion_dirty_worktree_outcome",
                    trigger=launch_action,
                    selection=selection,
                    action=action,
                )
            elif plan_dirty_paths:
                dirty_summary = _classify_dirty_paths(
                    repo,
                    roadmap,
                    plan,
                    pre_launch_dirty_paths,
                    plan_dirty_paths,
                    current_phase=alias,
                    terminal_summary=executor_terminal_summary,
                    emit_runtime_relaxation_event=True,
                )
                # A repair that reports ``planned`` has left files too, held to the same limits.
                boundary_blocker = _pipeline_boundary_blocker(
                    repo,
                    roadmap,
                    plan,
                    execution_source_bundle_context,
                    plan_dirty_paths,
                    phase=alias, changed_before=set(pre_launch_dirty_paths) - own_earlier_files,
                ) if launch_action == "repair" else None
                if boundary_blocker is not None:
                    status_after_launch, event_blocker = "blocked", boundary_blocker
                    dirty_summary["pipeline_write_boundary"] = boundary_blocker
                else:
                    status_after_launch, event_blocker = _dirty_outcome(
                        dirty_summary,
                        phase=alias,
                        blocked_summary="Phase planning turn produced dirty paths that are not closeout-safe.",
                    )
                set_phase_status(
                    repo,
                    roadmap,
                    alias,
                    classifications,
                    status_after_launch,
                    reason="planning_dirty_worktree_outcome",
                    trigger=launch_action,
                    selection=selection,
                    action=action,
                )
            elif blocked_plan_dirty_paths:
                plan_dirty_paths = blocked_plan_dirty_paths
                dirty_summary = _classify_dirty_paths(
                    repo,
                    roadmap,
                    plan,
                    pre_launch_dirty_paths,
                    plan_dirty_paths,
                    current_phase=alias,
                    terminal_summary=executor_terminal_summary,
                    emit_runtime_relaxation_event=True,
                )
                boundary_blocker = _pipeline_boundary_blocker(
                    repo,
                    roadmap,
                    plan,
                    execution_source_bundle_context,
                    plan_dirty_paths,
                    phase=alias, changed_before=set(pre_launch_dirty_paths) - own_earlier_files,
                )
                if boundary_blocker is not None:
                    status_after_launch, event_blocker = "blocked", boundary_blocker
                    dirty_summary["pipeline_write_boundary"] = boundary_blocker
                else:
                    status_after_launch, event_blocker = _dirty_outcome(
                        dirty_summary,
                        phase=alias,
                        blocked_summary="Phase planning turn reported a stale or non-human blocker and produced dirty paths that are not closeout-safe.",
                    )
                set_phase_status(
                    repo,
                    roadmap,
                    alias,
                    classifications,
                    status_after_launch,
                    reason="blocked_planning_dirty_worktree_outcome",
                    trigger=launch_action,
                    selection=selection,
                    action=action,
                )
            elif incomplete_execute_dirty_paths:
                dirty_summary = _classify_dirty_paths(
                    repo,
                    roadmap,
                    plan,
                    pre_launch_dirty_paths,
                    incomplete_execute_dirty_paths,
                    current_phase=alias,
                    terminal_summary=executor_terminal_summary,
                    emit_runtime_relaxation_event=True,
                )
                boundary_blocker = _pipeline_boundary_blocker(
                    repo,
                    roadmap,
                    plan,
                    execution_source_bundle_context,
                    incomplete_execute_dirty_paths,
                    phase=alias, changed_before=set(pre_launch_dirty_paths) - own_earlier_files,
                )
                if boundary_blocker is not None:
                    status_after_launch, event_blocker = "blocked", boundary_blocker
                    dirty_summary["pipeline_write_boundary"] = boundary_blocker
                else:
                    status_after_launch, event_blocker = _dirty_outcome(
                        dirty_summary,
                        phase=alias,
                        blocked_summary="Phase execute turn ended without completion evidence and left dirty paths that are not closeout-safe.",
                    )
                set_phase_status(
                    repo,
                    roadmap,
                    alias,
                    classifications,
                    status_after_launch,
                    reason="incomplete_execute_dirty_worktree_outcome",
                    trigger=launch_action,
                    selection=selection,
                    action=action,
                )
            elif (
                (launch_action == "execute" or verified_repair)
                and not runner_verification_blocked
                and status_after_launch == "blocked"
                and _optional_automation_literal(child_automation.get("automation_blocker_class")) == "dirty_worktree_conflict"
                and child_automation.get("automation_verification_status") == "passed"
            ):
                verified_dirty_paths = _dirty_paths(repo)
                if verified_dirty_paths:
                    dirty_summary = _classify_dirty_paths(
                        repo,
                        roadmap,
                        plan,
                        pre_launch_dirty_paths,
                        verified_dirty_paths,
                        own_earlier_files=own_earlier_files,
                        current_phase=alias,
                        terminal_summary=executor_terminal_summary,
                        emit_runtime_relaxation_event=True,
                    )
                    boundary_blocker = _pipeline_boundary_blocker(
                        repo,
                        roadmap,
                        plan,
                        execution_source_bundle_context,
                        verified_dirty_paths,
                        phase=alias, changed_before=set(pre_launch_dirty_paths) - own_earlier_files,
                    )
                    if boundary_blocker is not None:
                        status_after_launch, event_blocker = "blocked", boundary_blocker
                        dirty_summary["pipeline_write_boundary"] = boundary_blocker
                    else:
                        status_after_launch, event_blocker = _dirty_outcome(
                            dirty_summary,
                            phase=alias,
                            blocked_summary="Phase reported verified dirty closeout but left dirty paths that are not closeout-safe.",
                        )
                    if status_after_launch == "awaiting_phase_closeout":
                        completion_dirty_paths = verified_dirty_paths
                    set_phase_status(
                        repo,
                        roadmap,
                        alias,
                        classifications,
                        status_after_launch,
                        reason="verified_dirty_closeout_outcome",
                        trigger=launch_action,
                        selection=selection,
                        action=action,
                    )
            if (
                status_after_launch == "blocked"
                and post_snapshot.current_phase == alias
                and event_blocker is None
                and (post_snapshot.human_required or post_snapshot.blocker_class or post_launch == "blocked")
            ):
                event_blocker = {
                    "human_required": post_snapshot.human_required,
                    "blocker_class": post_snapshot.blocker_class,
                    "blocker_summary": post_snapshot.blocker_summary,
                    "required_human_inputs": post_snapshot.required_human_inputs,
                    "access_attempts": post_snapshot.access_attempts,
                }
            if pi_plan is not None and (
                status_after_launch != "planned" or event_blocker is not None
                or executor_closeout_event is None or executor_closeout_event.status != "planned"
            ):
                pi_plan.rollback_publication()
                if event_blocker is None:
                    event_blocker = {
                        "human_required": False,
                        "blocker_class": "contract_bug",
                        "blocker_summary": "Offline Pi planning did not reduce to a planned closeout.",
                        "required_human_inputs": (),
                    }
                status_after_launch = set_phase_status(
                    repo, roadmap, alias, classifications, "blocked", reason="pi_plan_closeout_refused",
                    trigger=launch_action, selection=selection, action=action,
                )
            will_auto_closeout = status_after_launch == "awaiting_phase_closeout" and closeout_mode != "manual"
            if run_scratch is not None and not will_auto_closeout:
                launch_succeeded = (
                    status_after_launch == "complete"
                    or (launch_action == "plan" and status_after_launch == "planned")
                )
                run_tmp_cleanup = cleanup_run_tmp(
                    run_scratch,
                    succeeded=launch_succeeded,
                    keep_run_tmp=effective_keep_run_tmp,
                )
            else:
                run_tmp_cleanup = None
            launch_metadata = _launch_event_metadata(
                result,
                artifacts,
                request=request,
                spec=spec,
                status_after_launch=status_after_launch,
                event_blocker=event_blocker,
                child_automation=child_automation,
                completion_dirty_paths=completion_dirty_paths,
                plan_dirty_paths=plan_dirty_paths,
                incomplete_execute_dirty_paths=incomplete_execute_dirty_paths,
                dirty_summary=dirty_summary,
                missing_plan_after_planning=missing_plan_after_planning,
                execution_policy=execution_policy.to_json(),
                run_tmp_cleanup=run_tmp_cleanup,
            )
            if run_scratch is not None and status_after_launch == "awaiting_phase_closeout":
                launch_metadata["run_scratch"] = run_scratch.to_metadata()
            if runner_verification is not None:
                launch_metadata["runner_verification"] = runner_verification
            if status_after_launch in {"blocked", "awaiting_phase_closeout"}:
                launch_metadata |= files_left()
            if prep.planning_source_bundle is not None:
                launch_metadata["planning_source_bundle"] = prep.planning_source_bundle.to_json()
            if artifacts:
                # #145: surface the injected operator approval in the launch EVENT
                # metadata (durable in the ledger + carried to state), not only the
                # launch-metadata file the child reads.
                _injected_approval = (read_launch_metadata(artifacts.get("metadata")) or {}).get("operator_approval")
                if _injected_approval:
                    launch_metadata["operator_approval"] = _injected_approval
            if repair_loop_pivot:
                launch_metadata["repair_loop_guard"] = repair_loop_pivot
            if prep.replan_note is not None:
                launch_metadata["replanned_for_source_bundle"] = prep.replan_note
            if rotation_state is not None:
                launch_metadata["rotation"] = {
                    "mode": rotation_state.mode,
                    "preferred_executor": rotation_preferred_executor,
                    "policy_pin": rotation_policy_pin,
                    "on_policy_pin": rotation_state.on_policy_pin,
                }
            if pi_plan is not None and not dry_run:
                accepted = status_after_launch == "planned"
                if accepted:
                    if executor_closeout_event is None or executor_closeout_event.status != "planned":
                        raise ValueError("offline Pi planning requires a planned executor closeout")
                    pi_plan.evidence["verdict"] = "passed"
                launch_metadata["terminal_summary"] = _persist_pi_plan_acceptance(
                    artifacts, launch_metadata["terminal_summary"], pi_plan.evidence,
                )
                if accepted:
                    _commit_pi_plan_closeout(repo, pi_plan, executor_closeout_event)
                    set_phase_status(
                        repo, roadmap, alias, classifications, "planned", reason="launch_result_reduction",
                        trigger=launch_action, selection=selection, action=action,
                    )
            event = LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=alias,
                action=action,
                status=status_after_launch,
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
                blocker=event_blocker,
                metadata=launch_metadata,
                selected_executor=dispatch_decision.selected_executor,
                **event_provenance(roadmap, alias),
            )
            append_event(repo, event)
            status_after_closeout = status_after_launch
            if will_auto_closeout:
                closeout_snapshot = reconcile(repo, roadmap, blocker_for=alias)
                closeout_ctx = (
                    run_tmp_context(run_scratch.tmp_dir)
                    if run_scratch is not None and run_scratch.tmp_dir.is_dir()
                    else contextlib.nullcontext()
                )
                with closeout_ctx:
                    classifications[alias], closeout_event = _perform_phase_closeout(
                        repo,
                        roadmap,
                        alias,
                        closeout_snapshot,
                        selection,
                        action=action,
                        closeout_mode=closeout_mode,
                        allow_unowned_reason=allow_unowned_reason,
                        run_mode=run_mode,
                        source_bundle_path=effective_source_bundle_path,
                        pipeline_mode=effective_pipeline_mode,
                    )
                status_after_closeout = classifications[alias]
                if run_scratch is not None:
                    auto_cleanup = cleanup_run_tmp(
                        run_scratch,
                        succeeded=status_after_closeout == "complete",
                        keep_run_tmp=effective_keep_run_tmp,
                    )
                    if auto_cleanup:
                        closeout_meta = (
                            dict(closeout_event.metadata)
                            if isinstance(closeout_event.metadata, dict)
                            else {}
                        )
                        closeout_meta["run_tmp_cleanup"] = auto_cleanup
                        if isinstance(closeout_meta.get("terminal_summary"), dict):
                            closeout_meta["terminal_summary"] = apply_run_tmp_cleanup_summary(
                                closeout_meta["terminal_summary"], auto_cleanup
                            )
                        closeout_event = replace(closeout_event, metadata=closeout_meta)
                        launch_metadata["run_tmp_cleanup"] = auto_cleanup
                        if isinstance(launch_metadata.get("terminal_summary"), dict):
                            launch_metadata["terminal_summary"] = _persist_terminal_summary(
                                artifacts,
                                apply_run_tmp_cleanup_summary(
                                    launch_metadata["terminal_summary"], auto_cleanup
                                ),
                            )
                append_event(repo, closeout_event)
                if run_scratch is not None and status_after_closeout == "complete":
                    append_event(
                        repo,
                        LoopEvent(
                            timestamp=utc_now(),
                            repo=str(repo),
                            roadmap=str(roadmap),
                            phase=alias,
                            action="run_scratch_resolved",
                            status="complete",
                            model=selection.model,
                            reasoning_effort=selection.effort,
                            source=selection.source,
                            metadata={
                                "scratch_token": run_scratch.scratch_token,
                                "run_tmp_cleanup": auto_cleanup,
                            },
                            **event_provenance(roadmap, alias),
                        ),
                    )
            if status_after_closeout == "complete" and closeout_mode == "push" and (
                left_behind := _commit_left_behind(repo, roadmap, alias)
            ):
                unpushed_closeouts.pop(alias, None)  # This is its one try in this run.
                status_after_closeout, _event = _run_deferred_phase_closeout(
                    alias, snapshot, selection, failed_push=left_behind)
                classifications[alias] = status_after_closeout
            # GAPS §3.1 precedence: the launcher's own failure, then a rejection of the run's
            # output (even if a later closeout reduced the phase to success), then success.
            if acceptance_launcher_failed:
                acceptance_verdict = "infrastructure"
            elif acceptance_quality_failure:
                acceptance_verdict = "quality"
            elif status_after_closeout == "complete" or (launch_action == "plan" and status_after_closeout == "planned"):
                acceptance_verdict = "passed"
            else:
                acceptance_verdict = None
            _report_acceptance(prep, result, acceptance_verdict)
            if coordinator_wave is not None:
                wave_index, phase_aliases = coordinator_wave
                latest_snapshot = reconcile(repo, roadmap)
                latest_statuses = latest_snapshot.phases
                worker_terminal = launch_metadata.get("terminal_summary") if isinstance(launch_metadata, dict) else None
                if isinstance(worker_terminal, dict):
                    summary_path = write_worker_summary(repo, roadmap, alias, worker_terminal)
                else:
                    summary_path = worker_summary_path(repo, roadmap, alias)
                worker_summary_read = read_worker_summary(repo, roadmap, alias)
                if worker_summary_read["status"] != "ok":
                    set_phase_status(
                        repo,
                        roadmap,
                        alias,
                        classifications,
                        "blocked",
                        reason="worker_summary_ingest_failed",
                        trigger=launch_action,
                        selection=selection,
                        action=action,
                    )
                    latest_snapshot = reconcile(repo, roadmap)
                    latest_statuses = latest_snapshot.phases
                _append_coordinator_event(
                    repo=repo,
                    roadmap=roadmap,
                    phase=alias,
                    action="coordinator.worker_completed",
                    status=latest_statuses.get(alias, status_after_closeout),
                    selection=selection,
                    metadata={
                        "wave_index": wave_index,
                        "phase_alias": alias,
                        "phase_aliases": list(phase_aliases),
                        "phase_status": latest_statuses.get(alias, status_after_closeout),
                        "summary_path": str(summary_path),
                        "summary_read": worker_summary_read,
                    },
                )
                _append_coordinator_event(
                    repo=repo,
                    roadmap=roadmap,
                    phase=alias,
                    action="coordinator.phase_completed",
                    status=latest_statuses.get(alias, status_after_closeout),
                    selection=selection,
                    metadata={
                        "wave_index": wave_index,
                        "phase_alias": alias,
                        "phase_aliases": list(phase_aliases),
                        "phase_status": latest_statuses.get(alias, status_after_closeout),
                    },
                )
                if _parallel_wave_terminal(phase_aliases, latest_statuses):
                    failed_phases = [
                        phase_alias
                        for phase_alias in phase_aliases
                        if latest_statuses.get(phase_alias) in {"blocked", "unknown"}
                    ]
                    succeeded_phases = [
                        phase_alias
                        for phase_alias in phase_aliases
                        if latest_statuses.get(phase_alias) == "complete"
                    ]
                    _append_coordinator_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action="coordinator.wave_completed",
                        status=latest_statuses.get(alias, status_after_closeout),
                        selection=selection,
                        metadata={
                            "wave_index": wave_index,
                            "phase_aliases": list(phase_aliases),
                            "succeeded_phases": succeeded_phases,
                            "failed_phases": failed_phases,
                        },
                    )
            return _DispatchOutcome("fall", status_after_closeout)

        def _lane_placement() -> str:
            from .lane_launch import lane_placement_mode
            from .sandbox_policy import PlacementConfigError

            try:
                return lane_placement_mode()
            except PlacementConfigError:
                return "invalid"

        def _pi_lanes_go_to_openshell() -> bool:
            """Also with placement settings that cannot be read: then no Pi starts at all."""
            from .thin_openshell_runner import enabled_for

            return (
                lane_scheduler_mode == "concurrent" and max_parallel_lanes > 1 and jevdrill_adapter is None
                and enabled_for("pi", dry_run=dry_run) and _lane_placement() != "enabled"
            )

        def _dispatch_phase() -> "_DispatchOutcome":
            outcome, prep = _prepare_phase_launch()
            if outcome is not None:
                return outcome
            from .lane_wave_executor import execute_lane_waves, lane_recovery_blocker
            from .lane_capacity import LaneCapacity, memory_capacity
            from . import thin_openshell_runner

            prep_scratch: RunScratchHandle | None = (
                prep.run_scratch if isinstance(prep.run_scratch, RunScratchHandle) else None
            )
            scratch_finalized = False
            openshell_stop = False
            openshell_phase = prep.request.executor == "pi" and _pi_lanes_go_to_openshell()
            host_stop = None  # why one launch for the phase may not start, which would put Pi on this host
            no_plan = prep.launch_action == "execute" and prep.plan is None
            if openshell_phase and (no_plan or prep.launch_action == "repair"):
                host_stop = (
                    thin_openshell_runner.PLACEMENT_INVALID if _lane_placement() == "invalid"
                    else thin_openshell_runner.NO_PLAN if no_plan
                    else thin_openshell_runner.REPAIR_STOPS.get(_where_the_phase_ran(repo, roadmap, alias))
                )
            try:
                if (prep.launch_action == "execute" and prep.plan is not None) or host_stop is not None:
                    def lane_event(lane_id, metadata):
                        append_event(repo, LoopEvent(
                            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap),
                            phase=alias, action=action, status="executing",
                            model=prep.selection.model, reasoning_effort=prep.selection.effort,
                            source=prep.selection.source,
                            selected_executor=prep.dispatch_decision.selected_executor,
                            metadata={"lane_scheduler": {"lane_id": lane_id, **metadata}},
                            **event_provenance(roadmap, alias),
                        ))

                    if host_stop is not None:
                        openshell_stop = True
                        lane_status, lane_reason, lane_metadata = "blocked", host_stop, {"route": "openshell"}
                    elif jevdrill_adapter is not None:
                        # JEVHOST S4: lane workers build their own launch requests and
                        # would bypass the adapter, so an adapter run always takes the
                        # whole-phase path through launch_jevdrill, and says so.
                        lane_status, lane_reason, lane_metadata = "serial", "jevdrill_adapter", {
                            "requested_mode": lane_scheduler_mode,
                        }
                    elif recovery_details := lane_recovery_blocker(repo, alias):
                        lane_status, lane_reason, lane_metadata = "blocked", "lane_recovery_required", recovery_details
                    elif lane_scheduler_mode == "serialized":
                        decision = _launch_ready_lane_wave(
                            repo=repo, roadmap=roadmap, plan=prep.plan, phase=alias,
                            mode="serialized", action=action, selection=prep.selection, dry_run=dry_run,
                            run_mode=run_mode, planned=prep.serialized_lane_wave,
                        )
                        classifications[alias] = decision["phase_status"]
                        append_event(repo, decision["event"])
                        return _DispatchOutcome("break", None)
                    elif lane_scheduler_mode == "concurrent" and max_parallel_lanes > 1:
                        wave_prompts: dict[str, object] = {}
                        wave_state_lock = threading.Lock()

                        def prepare_lane(handle, assignment):
                            prompt = build_prompt(
                                "execute", roadmap=roadmap, phase=alias, plan=prep.plan,
                                harness_target=prep.request.executor,
                                injection_mode_override="context_file" if prep.request.executor == "command" else None,
                                harness_lane_assignment=assignment,
                            )
                            restrictions = "\nExecute only your assigned lane. Leave output dirty. Do not commit, push, publish, or perform phase closeout. Do not launch heavy/full suites; use only narrow capped lane checks under host headroom rules. The parent owns combined verification and heavy-run admission. Return the shared automation closeout for this lane only."
                            prompt = replace(prompt, body=prompt.body + restrictions,
                                             context_body=prompt.render_context() + restrictions)
                            wave_prompts[assignment.lane_id] = prompt
                            request = build_launch_request(
                                executor=prep.request.executor, action="execute", repo=handle.worktree_path,
                                roadmap=roadmap, phase=alias, plan=prep.plan, model_selection=prep.selection,
                                prompt_bundle=prompt, harness_lane_assignment=assignment,
                                command_adapter=prep.request.command_adapter,
                                dispatch_decision=prep.dispatch_decision,
                                json_output=prep.request.json_output, bypass_approvals=prep.request.bypass_approvals,
                                launch_timeout_seconds=prep.request.launch_timeout_seconds,
                                claude_execution_mode=prep.request.claude_execution_mode,
                            )
                            lane_spec = build_launch_spec(request)
                            if thin_openshell_wave:
                                lane_spec = replace(lane_spec, lane_parent_repo=repo)
                            _launcher_module.refuse_unwired_executor_spec(lane_spec, dry_run=dry_run)
                            if (prep.governed_plan_sha256 is not None
                                    and plan_sha256(request.plan) != prep.governed_plan_sha256):
                                raise ReviewHold(governed_hold(
                                    "governed_plan_changed", "the plan changed before the lane wave",
                                ))
                            return lane_spec

                        from . import lane_launch as _lane_launch

                        _placement_mode = _lane_placement()
                        thin_openshell_wave = _placement_mode == "disabled" and thin_openshell_runner.enabled_for(
                            prep.request.executor, dry_run=dry_run,
                        )
                        if thin_openshell_wave:
                            capacity = LaneCapacity(
                                max_parallel_lanes,
                                min(max_parallel_lanes, thin_openshell_runner.configured_capacity()),
                                "openshell", lane_memory_budget_bytes,
                            )
                        else:
                            capacity = memory_capacity(max_parallel_lanes, lane_memory_budget_bytes)
                        if _placement_mode == "invalid":
                            openshell_stop = openshell_phase
                            lane_status, lane_reason, lane_metadata = (
                                "blocked",
                                thin_openshell_runner.PLACEMENT_INVALID,
                                {"route": "refused"},
                            )
                        elif thin_openshell_wave and thin_openshell_runner.inherited_placement():
                            # Before any lane starts, so there is nothing to recover afterwards.
                            openshell_stop = True
                            lane_status, lane_reason, lane_metadata = (
                                "blocked", thin_openshell_runner.PLACEMENT_CONFLICT, {"route": "openshell"},
                            )
                        elif thin_openshell_wave and capacity.effective < 1:
                            openshell_stop = True
                            lane_status, lane_reason, lane_metadata = (
                                "blocked", thin_openshell_runner.NO_CAPACITY, {"route": "openshell"},
                            )
                        elif _placement_mode == "enabled" and capacity.effective < 1:
                            lane_status, lane_reason, lane_metadata = (
                                "blocked",
                                "capacity",
                                {"route": "lane_placement"},
                            )
                        elif _placement_mode != "enabled" and not thin_openshell_wave and capacity.effective < 2:
                            lane_status, lane_reason, lane_metadata = "serial", "capacity", {}
                        else:
                            if _placement_mode == "enabled":
                                # EC-ACTIVATE-7 (Consiliency/agent-harness#2103): route writable
                                # lane_execute wave units through lane_launch.place_lane; non-writer
                                # (reducer/review) units never enter the writer placement path.
                                wave_work_units: dict[str, object] = {}

                                def settle_wave_lane(lane_id: str, final_status: str) -> None:
                                    with wave_state_lock:
                                        unit_state = wave_work_units.get(lane_id)
                                        if unit_state is None:
                                            return
                                        settled_unit = replace(
                                            unit_state,
                                            status=final_status,
                                            updated_at=utc_now(),
                                        )
                                        wave_work_units[lane_id] = settled_unit
                                        write_work_unit_state(
                                            repo,
                                            settled_unit,
                                            roadmap=roadmap,
                                            plan=prep.plan,
                                            stamp_provenance=False,
                                        )

                                def place_wave_lane(handle, assignment, lane_spec, artifacts, scratch):
                                    resolved_executor = prep.request.executor
                                    if assignment.work_unit_kind != "lane_execute":
                                        return _lane_launch.LaneLaunchOutcome(
                                            status="refused",
                                            route="refused",
                                            code="sandbox_placement_workload_unsupported",
                                            reason="non_lane_execute_work_unit",
                                            executor=resolved_executor,
                                        )
                                    spec_executor = getattr(lane_spec, "executor", None)
                                    if spec_executor is not None and spec_executor != resolved_executor:
                                        return _lane_launch.LaneLaunchOutcome(
                                            status="refused",
                                            route="refused",
                                            code="sandbox_launch_input_mismatch",
                                            reason="executor_binding_mismatch",
                                            executor=resolved_executor,
                                        )
                                    artifacts_str = {k: str(v) for k, v in artifacts.items()}
                                    with wave_state_lock:
                                        identity = WorkUnitIdentity(
                                            phase=assignment.phase.upper(),
                                            kind=assignment.work_unit_kind,
                                            lane_id=assignment.lane_id,
                                            attempt=_next_work_unit_attempt(
                                                load_work_unit_state(repo, roadmap=roadmap),
                                                phase=assignment.phase.upper(),
                                                kind=assignment.work_unit_kind,
                                                lane_id=assignment.lane_id,
                                                roadmap=roadmap,
                                            ),
                                        )
                                        try:
                                            scheduler_ctx, precomputed_provenance, expected_neighbors = (
                                                _lane_launch.capture_lane_scheduler_context(
                                                    repo=repo,
                                                    roadmap=roadmap,
                                                    plan=prep.plan,
                                                    assignment=assignment,
                                                    work_unit_id=identity.work_unit_id,
                                                    executor=resolved_executor,
                                                )
                                            )
                                        except _lane_launch.LaneContextError as exc:
                                            return _lane_launch.LaneLaunchOutcome(
                                                status="refused",
                                                route="refused",
                                                code=exc.code,
                                                reason=exc.reason,
                                                admission_diagnostic=exc.diagnostic,
                                                executor=resolved_executor,
                                            )
                                        unit_policy: dict[str, object] = {
                                            "executor": resolved_executor,
                                            **launched_model_policy(lane_spec),
                                            "work_unit_kind": assignment.work_unit_kind,
                                            "harness_lane_assignment": assignment.to_json(),
                                            "source": "lane_scheduler",
                                            "mode": "concurrent",
                                            "dry_run": dry_run,
                                            "scheduler_context": scheduler_ctx,
                                            "scheduler_selected_neighbor_unit_ids": list(expected_neighbors),
                                        }
                                        state = launch_work_unit_attempt(
                                            repo,
                                            roadmap,
                                            prep.plan,
                                            identity,
                                            policy=unit_policy,
                                            artifacts=artifacts_str,
                                            provenance=precomputed_provenance,
                                        )
                                        wave_work_units[assignment.lane_id] = state

                                    _lane_instructions: str | None = None
                                    prompt_bundle = wave_prompts.get(assignment.lane_id)
                                    if resolved_executor != "pi" and prompt_bundle is not None:
                                        _delivery_mode = getattr(lane_spec, "delivery_mode", None)
                                        _delivery_payload = (
                                            prompt_bundle.render_prompt()
                                            if _delivery_mode == "prompt_only"
                                            else prompt_bundle.render_context()
                                        )
                                        if (
                                            len(_delivery_payload.encode("utf-8"))
                                            <= _lane_launch._MAX_INLINE_INSTRUCTIONS_BYTES
                                        ):
                                            _lane_instructions = _delivery_payload
                                        else:
                                            _compact_prompt = prompt_bundle.render_prompt()
                                            _lane_instructions = (
                                                _compact_prompt
                                                if len(_compact_prompt.encode("utf-8"))
                                                <= _lane_launch._MAX_INLINE_INSTRUCTIONS_BYTES
                                                else _delivery_payload
                                            )

                                    hb_path = artifacts.get("heartbeat")
                                    hb_started_mono = time.monotonic()
                                    hb_started_at = utc_now()
                                    hb_interval = max(1.0, float(heartbeat_interval_seconds))

                                    def _touch_lane_heartbeat() -> None:
                                        if hb_path is None:
                                            return
                                        try:
                                            write_run_heartbeat(
                                                hb_path,
                                                run_heartbeat_summary(
                                                    log_path=artifacts.get("log"),
                                                    heartbeat_path=hb_path,
                                                    pid=os.getpid(),
                                                    started_monotonic=hb_started_mono,
                                                    started_at=hb_started_at,
                                                    heartbeat_interval_seconds=max(1, int(hb_interval)),
                                                    quiet_warning_seconds=int(quiet_warning_seconds),
                                                    quiet_blocker_seconds=int(quiet_blocker_seconds),
                                                ),
                                            )
                                        except OSError:
                                            pass

                                    _touch_lane_heartbeat()
                                    hb_stop = threading.Event()

                                    def _hb_loop() -> None:
                                        while not hb_stop.wait(hb_interval):
                                            _touch_lane_heartbeat()

                                    hb_thread = threading.Thread(target=_hb_loop, daemon=True)
                                    hb_thread.start()

                                    def _mark_reconciliation_required(reason_code: str | None) -> None:
                                        _touch_lane_heartbeat()
                                        updated_policy = {
                                            **state.policy,
                                            "reconciliation_required": True,
                                            **(
                                                {"uncertain_code": str(reason_code)}
                                                if reason_code is not None
                                                else {}
                                            ),
                                        }
                                        with wave_state_lock:
                                            persisted = replace(
                                                state,
                                                status="running",
                                                policy=updated_policy,
                                                updated_at=utc_now(),
                                            )
                                            write_work_unit_state(
                                                repo,
                                                persisted,
                                                roadmap=roadmap,
                                                plan=prep.plan,
                                                stamp_provenance=False,
                                            )
                                            wave_work_units[assignment.lane_id] = persisted

                                    raw_lane_timeout = getattr(lane_spec, "launch_timeout_seconds", None)
                                    if raw_lane_timeout is None:
                                        resolved_lane_timeout = _lane_launch.DEFAULT_LANE_TIMEOUT_SECONDS
                                    elif isinstance(raw_lane_timeout, float) and raw_lane_timeout.is_integer():
                                        resolved_lane_timeout = int(raw_lane_timeout)
                                    else:
                                        resolved_lane_timeout = raw_lane_timeout

                                    launch_entered = [False]
                                    try:
                                        with run_tmp_context(scratch.tmp_dir):
                                            outcome = _lane_launch.place_lane(
                                                state,
                                                resolved_executor,
                                                cancelled=threading.Event(),
                                                repo=handle.worktree_path,
                                                spec=lane_spec,
                                                dry_run=dry_run,
                                                log_path=artifacts.get("log"),
                                                timeout_seconds=resolved_lane_timeout,
                                                expected_neighbor_unit_ids=expected_neighbors,
                                                instructions_text=_lane_instructions,
                                                on_launch_entered=lambda: launch_entered.__setitem__(0, True),
                                                lease_authority=handle.lease_authority,
                                            )
                                    except Exception:
                                        # Settle to blocked ONLY when ownership definitively never transferred;
                                        # preserve persisted `running` for reconciliation once launch_entered is True.
                                        if not launch_entered[0]:
                                            with wave_state_lock:
                                                write_work_unit_state(
                                                    repo,
                                                    replace(state, status="blocked", updated_at=utc_now()),
                                                    roadmap=roadmap,
                                                    plan=prep.plan,
                                                    stamp_provenance=False,
                                                )
                                        else:
                                            _mark_reconciliation_required("post_launch_exception")
                                        raise
                                    finally:
                                        hb_stop.set()
                                        hb_thread.join(timeout=2.0)

                                    outcome_status = getattr(outcome, "status", None)
                                    outcome_code = getattr(outcome, "code", None)
                                    if outcome_status == "uncertain":
                                        # Worker may still hold a live claim; preserve persisted `running`
                                        # with fresh heartbeat + reconciliation_required so resume never
                                        # silently supersedes a potentially live writer.
                                        _mark_reconciliation_required(outcome_code or "launch_uncertain")
                                        return outcome
                                    if outcome_status in {"refused", "failed"} or outcome_code is not None:
                                        settled_status = "blocked"
                                    elif outcome_status in {
                                        "dispatched",
                                        "launched",
                                        "completed",
                                        "dry_run",
                                        "succeeded",
                                    }:
                                        lr = getattr(outcome, "launch_result", None)
                                        lresp = getattr(outcome, "launch_response", None)
                                        term = getattr(lresp, "termination", None) if lresp is not None else None
                                        ev = getattr(lresp, "evidence", None) if lresp is not None else None
                                        exit_status = getattr(ev, "exit_status", None) if ev is not None else None
                                        if getattr(outcome, "released", None) is False and lr is None:
                                            _mark_reconciliation_required("release_unconfirmed")
                                            return outcome
                                        if (
                                            (lr is not None and lr.failed)
                                            or (
                                                isinstance(exit_status, int)
                                                and not isinstance(exit_status, bool)
                                                and exit_status != 0
                                            )
                                            or (term is not None and getattr(term, "reason", None) != "completed")
                                        ):
                                            settled_status = "blocked"
                                        else:
                                            # Defer settling to "complete" until execute_lane_waves()
                                            # verifies patch import, trusted closeout, and transport
                                            # via settle_wave_lane().
                                            return outcome
                                    else:
                                        settled_status = "blocked"
                                    settle_wave_lane(assignment.lane_id, settled_status)
                                    return outcome

                                try:
                                    lane_result = execute_lane_waves(
                                        repo=repo, roadmap=roadmap, plan=prep.plan, phase=alias,
                                        executor=prep.request.executor, max_workers=capacity.effective,
                                        prepare=prepare_lane, trusted_closeout=_trusted_concurrent_worker_closeout,
                                        event=lambda lane_id, metadata: lane_event(
                                            lane_id,
                                            {**metadata, "route": "lane_placement", "capacity": capacity.to_json()},
                                        ),
                                        dry_run=dry_run, caller_run_id=caller_run_id,
                                        keep_run_tmp=effective_keep_run_tmp,
                                        place_lane_worker=place_wave_lane,
                                        on_lane_settled=settle_wave_lane,
                                    )
                                except GovernedExecutorRefused as exc:
                                    # agent-harness#2051: a lane spec refused in a governed run is
                                    # one typed block for the phase, never a whole-phase fallback.
                                    return _governed_refusal_outcome(exc.refusal)
                                lane_status, lane_reason = lane_result.status, lane_result.reason
                                if lane_status == "serial" and lane_reason in {
                                    "worktree_unavailable",
                                    "ownership_ambiguous",
                                    "executor_pin_conflict",
                                }:
                                    lane_status = "blocked"
                                lane_metadata = {**lane_result.metadata, "route": "lane_placement"}
                            else:
                                try:
                                    lane_result = execute_lane_waves(
                                        repo=repo, roadmap=roadmap, plan=prep.plan, phase=alias,
                                        executor=prep.request.executor, max_workers=capacity.effective,
                                        prepare=prepare_lane, trusted_closeout=_trusted_concurrent_worker_closeout,
                                        event=lambda lane_id, metadata: lane_event(
                                            lane_id,
                                            {**metadata, "route": "interim_local", "capacity": capacity.to_json()},
                                        ),
                                        dry_run=dry_run, caller_run_id=caller_run_id,
                                        keep_run_tmp=effective_keep_run_tmp,
                                        keep_single_lanes=thin_openshell_wave,
                                        reopened_attempts=(
                                            _lane_attempts_before_a_reopen(repo, roadmap, alias)
                                            if thin_openshell_wave else frozenset()
                                        ),
                                    )
                                except GovernedExecutorRefused as exc:
                                    # agent-harness#2051: as above, for the unplaced lane route.
                                    return _governed_refusal_outcome(exc.refusal)
                                lane_status, lane_reason = lane_result.status, lane_result.reason
                                lane_metadata = {**lane_result.metadata, "route": "interim_local"}
                                if (
                                    thin_openshell_wave and lane_status == "serial"
                                    and lane_reason in thin_openshell_runner.STOPS
                                ):
                                    # No lane can start, and one launch for the phase would put Pi on this host.
                                    lane_status, openshell_stop = "blocked", True
                        lane_metadata = {**lane_metadata, "capacity": capacity.to_json()}
                    else:
                        lane_status, lane_reason, lane_metadata = "serial", "off", {}
                    if lane_status != "serial":
                        verification = None
                        if lane_status == "complete":
                            with (
                                run_tmp_context(prep_scratch.tmp_dir)
                                if prep_scratch is not None
                                else contextlib.nullcontext()
                            ):
                                verification = _run_execute_verification(
                                    repo=repo, roadmap=roadmap, plan=prep.plan,
                                    artifacts=prep.artifacts, phase_alias=alias,
                                )
                            merge_launch_metadata(prep.artifacts.get("metadata"), {"runner_verification": verification})
                            if _runner_verification_fails_closed(verification):
                                lane_status, lane_reason = "blocked", "integrated_verification_failed"
                        status = "blocked" if lane_status == "blocked" else (
                            "planned" if lane_status == "preview" else "awaiting_phase_closeout"
                        )
                        blocker = ({"human_required": False, "blocker_class": "contract_bug",
                                    "blocker_summary": lane_reason, "required_human_inputs": ()}
                                   if status == "blocked" else None)
                        if openshell_phase and blocker is not None:
                            if recovery_details := lane_recovery_blocker(repo, alias):
                                blocker["blocker_summary"] = _lane_recovery_text(
                                    repo, roadmap, alias, lane_reason, recovery_details)
                            elif lane_reason in thin_openshell_runner.PAUSES:
                                blocker["blocker_summary"] = thin_openshell_runner.PAUSES[lane_reason]
                        if lane_reason == "lane_transport_refused":
                            for lane in lane_metadata.get("lanes", {}).values():
                                if transport := lane.get("transport"):
                                    after = "" if blocker["blocker_summary"].endswith(".") else ":"
                                    blocker["blocker_summary"] += (
                                        f"{after} {transport['reason']}. The work is kept in {lane['worktree']}")
                        if openshell_stop:
                            # Only a person can go on: a repair would start Pi on this host.
                            before = (
                                f" It was blocked by: {snapshot.blocker_summary}"
                                if host_stop is not None and snapshot.blocker_summary else ""
                            )
                            way_on = _reopen_after_a_commit(repo, roadmap, alias, plan_first=no_plan)
                            blocker = {**blocker, "human_required": True, "blocker_summary": (
                                f"{thin_openshell_runner.stop_text(lane_reason, way_on)}{before}"
                            ), "required_human_inputs": (
                                "Unset one of the two variables, then reopen the phase."
                                if lane_reason == thin_openshell_runner.PLACEMENT_CONFLICT
                                else "Correct the cause that the blocker names, then reopen the phase.",
                            )}
                        if lane_reason == "integrated_verification_failed":
                            blocker = {"human_required": False, "blocker_class": "repeated_verification_failure",
                                       "blocker_summary": verification.get("blocker_summary") or lane_reason,
                                       "required_human_inputs": ()}
                        dirty_metadata = {}
                        dirty_summary: dict[str, object] = {}
                        gate_automation = {}
                        if lane_status == "blocked" and (failed_dirty_paths := _dirty_paths(repo)):
                            # agent-harness#2749: record what the failed lanes left, so the start
                            # gate still protects it. This does not change the blocker.
                            dirty_summary = _classify_dirty_paths(
                                repo, roadmap, prep.plan, prep.pre_launch_dirty_paths,
                                failed_dirty_paths, current_phase=alias,
                            )
                        if lane_status == "complete":
                            # Nonempty automation invokes every ordinary closeout gate;
                            # lane trust alone is not aggregate gate evidence.
                            gate_automation = {"automation_status": "complete"}
                            gates = _closeout_gate_recheck(repo, roadmap, prep.plan, gate_automation, "complete", blocker)
                            blocker = gates.event_blocker
                            if blocker is not None:
                                status = "blocked"
                            completion_dirty_paths = _dirty_paths(repo)
                            if completion_dirty_paths:
                                dirty_summary = _classify_dirty_paths(
                                    repo, roadmap, prep.plan, prep.pre_launch_dirty_paths,
                                    completion_dirty_paths, current_phase=alias,
                                    emit_runtime_relaxation_event=True,
                                )
                                boundary = _pipeline_boundary_blocker(
                                    repo, roadmap, prep.plan, prep.execution_source_bundle_context,
                                    completion_dirty_paths, phase=alias, changed_before=set(prep.pre_launch_dirty_paths),
                                )
                                if boundary is not None:
                                    blocker, status = boundary, "blocked"
                                    dirty_summary["pipeline_write_boundary"] = boundary
                                elif blocker is None:
                                    status, blocker = _dirty_outcome(
                                        dirty_summary,
                                        phase=alias,
                                        blocked_summary="Phase reported complete but left dirty paths that are not closeout-safe.",
                                    )
                                dirty_metadata = {"completion_dirty_worktree": {
                                    "reason": "complete_status_with_dirty_worktree", "terminal_status": "complete",
                                    "dirty_paths": completion_dirty_paths, **dirty_summary,
                                }}
                        will_lane_auto_closeout = status == "awaiting_phase_closeout" and closeout_mode != "manual"
                        lane_cleanup: dict[str, object] | None = None
                        if prep_scratch is not None and not will_lane_auto_closeout:
                            lane_cleanup = cleanup_run_tmp(
                                prep_scratch,
                                succeeded=status == "complete",
                                keep_run_tmp=effective_keep_run_tmp,
                            )
                            scratch_finalized = True
                        # Every phase owns the roadmap and the plan manifest. Holding them for this
                        # one would refuse all the others.
                        shared_paths = parse_plan_ownership(repo, roadmap, None).control_paths
                        terminal = build_terminal_summary(
                            terminal_status="complete" if status == "awaiting_phase_closeout" else status,
                            terminal_blocker=blocker,
                            verification_status=("passed" if verification.get("ok") else "not_run") if verification else "not_run",
                            next_action="Inspect lane evidence; phase closeout remains subject to ordinary authority.",
                            dirty_paths=dirty_summary.get("dirty_paths", ()),
                            phase_owned_dirty=bool(dirty_summary.get("phase_owned_dirty", False)),
                            phase_owned_dirty_paths=[
                                path for path in dirty_summary.get("phase_owned_dirty_paths", ())
                                if path not in shared_paths
                            ],
                            previous_phase_owned_paths=[
                                path for path in dirty_summary.get("previous_phase_owned_paths", ())
                                if path not in shared_paths
                            ],
                            unowned_dirty_paths=dirty_summary.get("unowned_dirty_paths", ()),
                            pre_existing_dirty_paths=dirty_summary.get("pre_existing_dirty_paths", ()),
                            run_tmp_cleanup=lane_cleanup,
                        )
                        _persist_terminal_summary(prep.artifacts, terminal)
                        classifications[alias] = status
                        append_event(repo, LoopEvent(
                            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=alias,
                            action=action, status=status, model=prep.selection.model,
                            reasoning_effort=prep.selection.effort, source=prep.selection.source,
                            selected_executor=prep.dispatch_decision.selected_executor, blocker=blocker,
                            metadata={"lane_scheduler": {"reason": lane_reason, **lane_metadata},
                                      "runner_verification": verification, "terminal_summary": terminal,
                                      "child_automation": gate_automation, **dirty_metadata,
                                      **({"pipeline_source_bundle": prep.execution_source_bundle_context.to_json()}
                                         if prep.execution_source_bundle_context is not None else {}),
                                      **({"run_scratch": prep_scratch.to_metadata()}
                                         if prep_scratch is not None and status == "awaiting_phase_closeout"
                                         else {}),
                                      **({"run_tmp_cleanup": lane_cleanup} if lane_cleanup else {})},
                            **event_provenance(roadmap, alias),
                        ))
                        if will_lane_auto_closeout:
                            with (
                                run_tmp_context(prep_scratch.tmp_dir)
                                if prep_scratch is not None and prep_scratch.tmp_dir.is_dir()
                                else contextlib.nullcontext()
                            ):
                                status, closeout_event = _perform_phase_closeout(
                                    repo, roadmap, alias, reconcile(repo, roadmap, blocker_for=alias), prep.selection,
                                    action=action, closeout_mode=closeout_mode,
                                    allow_unowned_reason=allow_unowned_reason, run_mode=run_mode,
                                    source_bundle_path=effective_source_bundle_path,
                                    pipeline_mode=effective_pipeline_mode,
                                )
                            classifications[alias] = status
                            if prep_scratch is not None:
                                lane_cleanup = cleanup_run_tmp(
                                    prep_scratch,
                                    succeeded=status == "complete",
                                    keep_run_tmp=effective_keep_run_tmp,
                                )
                                scratch_finalized = True
                                if lane_cleanup:
                                    cmeta = dict(closeout_event.metadata) if isinstance(closeout_event.metadata, dict) else {}
                                    cmeta["run_tmp_cleanup"] = lane_cleanup
                                    if isinstance(cmeta.get("terminal_summary"), dict):
                                        cmeta["terminal_summary"] = apply_run_tmp_cleanup_summary(
                                            cmeta["terminal_summary"], lane_cleanup
                                        )
                                    closeout_event = replace(closeout_event, metadata=cmeta)
                                    _persist_terminal_summary(
                                        prep.artifacts,
                                        apply_run_tmp_cleanup_summary(terminal, lane_cleanup),
                                    )
                            append_event(repo, closeout_event)
                            if prep_scratch is not None and status == "complete":
                                append_event(
                                    repo,
                                    LoopEvent(
                                        timestamp=utc_now(),
                                        repo=str(repo),
                                        roadmap=str(roadmap),
                                        phase=alias,
                                        action="run_scratch_resolved",
                                        status="complete",
                                        model=prep.selection.model,
                                        reasoning_effort=prep.selection.effort,
                                        source=prep.selection.source,
                                        metadata={
                                            "scratch_token": prep_scratch.scratch_token,
                                            "run_tmp_cleanup": lane_cleanup or {},
                                        },
                                        **event_provenance(roadmap, alias),
                                    ),
                                )
                        return _DispatchOutcome("break", status)
                    if lane_reason != "off":
                        lane_event(None, {"reason": lane_reason, **lane_metadata})
                with (
                    run_tmp_context(prep_scratch.tmp_dir)
                    if prep_scratch is not None
                    else contextlib.nullcontext()
                ):
                    launch_callable = launch_with_spec if pi_plan is None else functools.partial(
                        pi_plan.launch, artifacts=prep.artifacts,
                    )
                    result = launch_jevdrill(
                        jevdrill_adapter, launch_callable, prep.spec,
                        run_mode=run_mode,
                        dry_run=dry_run,
                        log_path=prep.artifacts.get("log"),
                        heartbeat_path=prep.artifacts.get("heartbeat") if heartbeat_enabled else None,
                        stream_output=stream_output,
                        heartbeat_interval_seconds=heartbeat_interval_seconds,
                        quiet_warning_seconds=quiet_warning_seconds,
                        quiet_blocker_seconds=quiet_blocker_seconds,
                        caller_run_id=caller_run_id,
                        lease_authority=lease_authority,
                    )
                    validated_plan_closeout = None
                    if pi_plan is not None:
                        result, validated_plan_closeout = pi_plan.finish(
                            result, prep.spec, parse_closeout=_parsed_child_automation,
                        )
                    results.append(result)
                    try:
                        final_outcome = _finalize_phase_launch(
                            prep, result, validated_plan_closeout=validated_plan_closeout,
                        )
                    except BaseException as failure:
                        if pi_plan is not None and not pi_plan.committed:
                            _recover_pi_plan_acceptance(prep.artifacts, pi_plan, failure)
                        raise
                    scratch_finalized = True
                    return final_outcome
            except ReviewHold as hold:
                classifications[alias], event = _planning_hold(
                    repo, roadmap, alias, prep.selection, action, hold.result,
                )
                append_event(repo, event)
                return _DispatchOutcome("break", None)
            finally:
                if prep_scratch is not None and not scratch_finalized:
                    cleanup_run_tmp(
                        prep_scratch,
                        succeeded=False,
                        keep_run_tmp=effective_keep_run_tmp,
                    )

        def _dispatch_concurrent_wave() -> str:
            """Dispatch a full ready wave of cross-phase-independent phases in
            isolated git worktrees, concurrently (IF-0-SCHED-1).

            Returns one of: ``"empty"`` (no ready phases and no blocked phase to give
            a turn — stop the loop), ``"serial"`` (no or one ready phase, every ready
            phase waits on a blocked one, or overlapping ownership, and the serial
            path's own choice may run — caller should fall back to it this iteration),
            ``"halt"`` (stop the loop), or
            ``"dispatched"`` (a wave was launched; caller should re-evaluate next
            iteration). Phases launch through ``run_phase_worker_pool`` and merge
            back conflict-free thanks to the ownership-disjointness gate; the
            per-roadmap DispatchLock still guards separate runner processes.
            """
            nonlocal alias, concurrent_exec_repo, phase_cycles_completed
            # ``push`` is the CLI default, so its dirty transport must not depend
            # on an opt-in environment flag. ``commit`` retains its legacy
            # committed-only behavior until that flag is explicitly enabled.
            real_exec_integration = closeout_mode == "push" or concurrent_real_exec_integration_enabled()
            # Reality-reconcile (no-op until RECONCILE/#129 lands) before readiness.
            reconciled = reconcile_against_git_reality(repo, roadmap, dict(classifications))
            waves = tuple(iter_waves(roadmap))
            ready = select_ready_phase_wave(waves, reconciled, "concurrent")
            # agent-harness#2737: the selector walks past a blocked phase, so what it
            # returns may still depend on one. Start only phases whose dependencies are
            # complete, from the first wave that has any.
            startable = _dependency_complete_waves(roadmap, waves, reconciled)
            wave = select_ready_phase_wave(startable, reconciled, "concurrent")
            # The serial path takes the first blocked phase without checking its
            # dependencies, and stops the run if it needs a person. Fall back to it only
            # when that choice may run and has not had the same turn in this run. The snapshot
            # holds that phase's own blocker.
            choice = _select_ready_phase(repo, roadmap, classifications)
            choice_blocked = classifications.get(choice) == "blocked"
            serial_allowed = True
            if choice_blocked:
                needs_person = snapshot.human_required or snapshot.blocker_class in STICKY_BLOCKER_CLASSES
                # Same condition as the break-glass closeout in _prepare_phase_launch.
                break_glass = (
                    snapshot.human_required
                    and snapshot.blocker_class == "closeout_scope_violation"
                    and bool((allow_unowned_reason or "").strip())
                    and closeout_mode != "manual"
                )
                push_again = _stopped_for_its_push(choice, unpushed_closeouts.get(choice), snapshot)
                # What a turn would do: start the phase again, or repair it.
                choice_plan = find_plan_artifact(repo, choice, roadmap=roadmap)
                cleared = repair_precondition_for_snapshot(
                    repo, roadmap, choice, choice_plan, snapshot
                )["status"] == "cleared"
                turn_used = choice in (restarted_this_run if cleared else repaired_this_run) and not (
                    # A verified repair that left files to commit: the turn finishes its closeout
                    # and launches nothing (_recover_verified_dirty_closeout).
                    _finishable_report(repo, roadmap, choice, choice_plan, _bundle_of_a_started_phase(choice, choice_plan)[0])
                )
                # Every branch below asks serial_allowed before it returns "serial".
                serial_allowed = any(choice in item for item in startable) and (
                    break_glass or push_again or not (needs_person or turn_used)
                )
            if not ready:
                # agent-harness#2783: every unfinished phase is blocked. Give the serial
                # choice one turn if it may be repaired. A phase that became blocked during
                # this run waits for the next one.
                if (
                    choice_blocked
                    and serial_allowed
                    and choice in (blocked_at_start or ())
                    and choice not in serial_turn_taken
                ):
                    serial_turn_taken.add(choice)
                    return "serial"
                return "empty"
            if not wave:
                # Every ready phase waits on a blocked one.
                return "serial" if serial_allowed else "halt"
            # With independent work ready, a blocked phase gets one serial turn first;
            # if that does not clear it, the independent work runs.
            serial_first = serial_allowed and choice not in serial_turn_taken
            if len(wave) == 1 and wave == ready and serial_first:
                if choice_blocked:
                    serial_turn_taken.add(choice)
                return "serial"
            diagnostics = validate_concurrent_phase_ownership(repo, roadmap, wave)
            if diagnostics:
                # Overlapping owned files: never silently race — serialize this
                # iteration and record why (typed lane-IR diagnostic).
                _append_coordinator_event(
                    repo=repo,
                    roadmap=roadmap,
                    phase=wave[0],
                    action="coordinator.concurrent_overlap_serialized",
                    status=classifications.get(wave[0], "unknown"),
                    selection=selection,
                    metadata={
                        "wave": list(wave),
                        "diagnostics": [diagnostic.to_json() for diagnostic in diagnostics],
                    },
                )
                if serial_first:
                    if choice_blocked:
                        serial_turn_taken.add(choice)
                    return "serial"
                wave = wave[:1]
            base_sha = resolve_base_sha(repo)
            target_branch = current_branch(repo)
            _append_coordinator_event(
                repo=repo,
                roadmap=roadmap,
                phase=wave[0],
                action="coordinator.concurrent_wave_started",
                status=classifications.get(wave[0], "unknown"),
                selection=selection,
                metadata={"wave": list(wave), "base_sha": base_sha, "target_branch": target_branch},
            )
            handles: dict[str, object] = {}
            preps: dict[str, object] = {}
            finalized_phases: set[str] = set()
            jobs: list[PhaseWorkerJob] = []
            # Temp branches to PRESERVE on teardown (integration conflict) so a
            # phase's committed work isn't force-deleted with no recovery ref.
            preserve_branches: set[str] = set()
            staged_artifacts: list[str] = []
            # "halt" propagates an operator stop or human-required gate detected
            # during prepare/finalize up to the main loop (serial mode honors these
            # via break; the wave must too, not silently run to completion).
            halt = False
            try:
                for ready_phase in wave:
                    alias = ready_phase
                    handle = create_phase_worktree(
                        repo, phase=ready_phase, target_branch=target_branch, base_sha=base_sha
                    )
                    _attach_scheduler_generation(handle, lease_authority=lease_authority)
                    handles[ready_phase] = handle
                    concurrent_exec_repo = handle.worktree_path
                    try:
                        outcome, prep = _prepare_phase_launch()
                    finally:
                        concurrent_exec_repo = None
                    if outcome is not None:
                        # Terminal during prepare (event already emitted). A break
                        # control (operator stop / human-required) halts the wave;
                        # a continue just drops this phase from the pool. Either way
                        # the worktree is reclaimed by the finally below.
                        if outcome.control == "break":
                            halt = True
                            break
                        continue
                    preps[ready_phase] = prep
                    from .executable_dependency_startup import acquire_child_dependency_task

                    prep_scratch = (
                        prep.run_scratch
                        if isinstance(prep.run_scratch, RunScratchHandle)
                        else None
                    )
                    jobs.append(
                        PhaseWorkerJob(
                            phase=ready_phase,
                            spec=prep.spec,
                            log_path=prep.artifacts.get("log"),
                            heartbeat_path=prep.artifacts.get("heartbeat") if heartbeat_enabled else None,
                            dry_run=dry_run,
                            stream_output=stream_output,
                            heartbeat_interval_seconds=heartbeat_interval_seconds,
                            quiet_warning_seconds=quiet_warning_seconds,
                            quiet_blocker_seconds=quiet_blocker_seconds,
                            worktree_handle=handle,
                            caller_run_id=caller_run_id,
                            lease_authority=getattr(handle, "lease_authority", None),
                            dependency_task=acquire_child_dependency_task(
                                f"phase-worker:{ready_phase}"
                            ),
                            closeout_mode=closeout_mode,
                            run_tmp_dir=prep_scratch.tmp_dir if prep_scratch is not None else None,
                        )
                    )
                if not halt and jobs:
                    pool_results = run_phase_worker_pool(repo, roadmap, jobs, run_mode=run_mode)
                    worker_by_phase = {item.phase: item for item in pool_results}
                    result_by_phase = {item.phase: item.result for item in pool_results}
                    for ready_phase in wave:
                        if ready_phase not in preps:
                            continue
                        result = result_by_phase.get(ready_phase)
                        if result is None:
                            continue
                        results.append(result)
                        worker = worker_by_phase[ready_phase]
                        worker_summary = getattr(worker, "terminal_summary", {})
                        trusted_closeout = _trusted_concurrent_worker_closeout(
                            result,
                            preps[ready_phase].spec,
                        )
                        if isinstance(worker_summary, dict):
                            worker_summary.update(trusted_closeout)
                        else:
                            worker_summary = trusted_closeout
                        worker_terminal_status = (
                            worker_summary.get("terminal_status") if isinstance(worker_summary, dict) else None
                        )
                        worker_verification_status = (
                            worker_summary.get("verification_status") if isinstance(worker_summary, dict) else None
                        )
                        ownership = parse_plan_ownership(repo, roadmap, preps[ready_phase].plan)
                        can_reduce = (
                            closeout_mode in {"commit", "push"}
                            and not result.failed
                            and worker_terminal_status == "complete"
                            and worker_verification_status == "passed"
                            and worker_summary.get("closeout_trusted") is True
                            and ownership.valid
                        )
                        can_transport_awaiting_closeout = (
                            real_exec_integration
                            and worker_summary.get("bare_awaiting_closeout") is True
                            and ownership.valid
                        )
                        parent_reduced = False
                        reduction_blocker: dict[str, object] | None = None
                        # Bring the child's work onto the pipeline branch BEFORE
                        # finalize — finalize's closeout/reconcile run on the main
                        # repo, so the work must be present there first.
                        if not can_reduce and not can_transport_awaiting_closeout:
                            # Failed, blocked, manual, ambiguous, and invalid-ownership
                            # generations remain exact recovery material; no child bytes
                            # may cross into the parent before finalization.
                            preserve_branches.add(ready_phase)
                            _append_coordinator_event(
                                repo=repo,
                                roadmap=roadmap,
                                phase=ready_phase,
                                action="coordinator.concurrent_generation_preserved",
                                status=classifications.get(ready_phase, "unknown"),
                                selection=selection,
                                metadata={
                                    "terminal_status": worker_terminal_status,
                                    "verification_status": worker_verification_status,
                                    "closeout_trusted": worker_summary.get("closeout_trusted"),
                                    "ownership_valid": ownership.valid,
                                    "preserved_branch": handles[ready_phase].temp_branch,
                                },
                            )
                        else:
                            # Real executors leave verified work DIRTY in the
                            # worktree and emit awaiting_phase_closeout; the parent
                            # closeout commits it. Transport the dirty work onto
                            # main as UNSTAGED changes so finalize's existing,
                            # ownership-gated closeout commits it — integrate
                            # (committed-only merge) would be a no-op and lose it.
                            transfer = _transfer_phase_worktree_dirty_for_reduction(
                                repo,
                                handles[ready_phase],
                                commit_message=f"phase-loop sched: transport {ready_phase}",
                                owns_path=ownership.matches_dirty_output,
                            )
                            if transfer.applied:
                                parent_reduced = True
                                staged_artifacts.extend(
                                    path for path in _dirty_paths(repo) if path.startswith("plans/")
                                )
                                _append_coordinator_event(
                                    repo=repo,
                                    roadmap=roadmap,
                                    phase=ready_phase,
                                    action="coordinator.concurrent_parent_reduction",
                                    status=classifications.get(ready_phase, "unknown"),
                                    selection=selection,
                                    metadata={
                                        "transfer": transfer.to_json(),
                                        "staged_artifacts": [
                                            path for path in _dirty_paths(repo) if path.startswith("plans/")
                                        ],
                                    },
                                )
                            if transfer.had_changes and not transfer.applied:
                                # Apply failed (gate bypassed): KEEP the temp branch
                                # so the committed work is recoverable, and let
                                # finalize block on the (work-absent) main tree
                                # rather than silently report success.
                                preserve_branches.add(ready_phase)
                                _append_coordinator_event(
                                    repo=repo,
                                    roadmap=roadmap,
                                    phase=ready_phase,
                                    action="coordinator.concurrent_transfer_conflict",
                                    status=classifications.get(ready_phase, "unknown"),
                                    selection=selection,
                                    metadata={
                                        "transfer": transfer.to_json(),
                                        "preserved_branch": handles[ready_phase].temp_branch,
                                    },
                                )
                                reduction_blocker = {
                                    "human_required": False,
                                    "blocker_class": "merge_conflict",
                                    "blocker_summary": (
                                        "Trusted child output was preserved because its worktree transfer did not apply; "
                                        "resolve the preserved generation before reducing this phase."
                                    ),
                                    "required_human_inputs": (),
                                    "access_attempts": (),
                                }
                                if getattr(transfer, "ignored_paths", ()):
                                    reduction_blocker = _ignored_transfer_blocker(
                                        ready_phase, handles[ready_phase], transfer.ignored_paths
                                    )
                        alias = ready_phase
                        ready_scratch = (
                            preps[ready_phase].run_scratch
                            if isinstance(preps[ready_phase].run_scratch, RunScratchHandle)
                            else None
                        )
                        with (
                            run_tmp_context(ready_scratch.tmp_dir)
                            if ready_scratch is not None
                            else contextlib.nullcontext()
                        ):
                            wave_outcome = _finalize_phase_launch(
                                preps[ready_phase], result, reduction_blocker=reduction_blocker
                            )
                        finalized_phases.add(ready_phase)
                        if (
                            parent_reduced
                            and ready_phase not in preserve_branches
                            and wave_outcome.status_after_closeout == "complete"
                        ):
                            receipt = result.supervisor_receipt
                            if isinstance(receipt, dict):
                                teardown = teardown_phase_worktree(
                                    repo,
                                    handles[ready_phase],
                                    supervisor_receipt={**receipt, "terminal_status": "complete"},
                                    transferred_to_parent=True,
                                )
                            else:
                                teardown = None
                            if teardown is None or not teardown.removed:
                                preserve_branches.add(ready_phase)
                                _append_coordinator_event(
                                    repo=repo,
                                    roadmap=roadmap,
                                    phase=ready_phase,
                                    action="coordinator.concurrent_teardown_preserved",
                                    status=classifications.get(ready_phase, "unknown"),
                                    selection=selection,
                                    metadata={
                                        "reason": teardown.reason if teardown is not None else "missing_supervisor_receipt",
                                        "preserved_branch": handles[ready_phase].temp_branch,
                                    },
                                )
                        # --full-phase counts completed phase cycles. The wave path
                        # `continue`s past the loop tail that does this in serial
                        # mode, so account for each terminal phase here instead.
                        if full_phase and wave_outcome.status_after_closeout in {
                            "complete",
                            "blocked",
                            "awaiting_phase_closeout",
                            "unknown",
                        }:
                            phase_cycles_completed += 1
                        if wave_outcome.control == "break":
                            halt = True
                if staged_artifacts:
                    _append_coordinator_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=wave[0],
                        action="coordinator.concurrent_parent_reduction",
                        status=classifications.get(wave[0], "unknown"),
                        selection=selection,
                        metadata={"staged_artifacts": sorted(set(staged_artifacts))},
                    )
            finally:
                from .executable_dependency_startup import release_unstarted_dependency_task

                for job in jobs:
                    release_unstarted_dependency_task(job.dependency_task)  # type: ignore[arg-type]
                # Every launch has returned before this point, so no descendant can
                # still need the parent copy of its descriptor. Preserve unresolved
                # generations, but release the coordinator's duplicate descriptor so
                # crash reclamation can prove the generation is no longer live.
                for handle in handles.values():
                    authority = getattr(handle, "lease_authority", None)
                    if authority is not None and getattr(authority, "is_open", lambda: False)():
                        authority.close()
                for ready_phase, prep in preps.items():
                    if ready_phase not in finalized_phases and isinstance(
                        getattr(prep, "run_scratch", None), RunScratchHandle
                    ):
                        cleanup_run_tmp(
                            prep.run_scratch,
                            succeeded=False,
                            keep_run_tmp=effective_keep_run_tmp,
                        )
                for ready_phase, handle in handles.items():
                    if ready_phase not in preserve_branches:
                        reclaim_phase_worktree(repo, handle)
            return "halt" if halt else "dispatched"

        while iterations_remaining > 0 and (not full_phase or phase_cycles_completed < max_phases):
            iterations_remaining -= 1
            snapshot = reconcile(repo, roadmap, read_only=dry_run)
            classifications = snapshot.phases
            if (
                phase_scheduler_mode == "concurrent"
                and phase is None
                and not coordinator_waves
                and not dry_run
                # Phases that run side by side are whole launches on this host, without their lanes.
                # An executor from the plan or a fallback can still be Pi, so this holds for all of them.
                and not _pi_lanes_go_to_openshell()
            ):
                if blocked_at_start is None:
                    blocked_at_start = frozenset(
                        item for item, status in classifications.items() if status == "blocked"
                    )
                wave_signal = _dispatch_concurrent_wave()
                if wave_signal == "empty":
                    current = None
                    break
                if wave_signal == "halt":
                    # Operator stop or human-required gate hit during the wave —
                    # honor it like serial mode rather than looping again.
                    break
                if wave_signal == "dispatched":
                    continue
                # "serial": fall through to single-phase dispatch below.
            # NOTE (lane d): today `coordinator_waves` is non-empty only when `phase`
            # is None (see its derivation, gated on `phase is None`), so this branch
            # is reached with `phase=None` and the explicit-phase case is served by
            # `_select_ready_phase` below. Passing `phase` here is a defensive
            # consistency guarantee: if that invariant ever changes, the wave selector
            # honors an explicit phase (bounded to the wave structure) exactly as the
            # serial selector does, rather than silently dropping it.
            alias = (
                _select_parallel_dispatch_phase(coordinator_waves, classifications, phase)
                if coordinator_waves
                else _select_ready_phase(repo, roadmap, classifications, phase)
            )
            if alias is None:
                current = None
                break
            coordinator_wave = _coordinator_wave_for_alias(coordinator_waves, alias)
            if coordinator_wave is not None:
                wave_index, phase_aliases = coordinator_wave
                if wave_index not in coordinator_started_waves:
                    coordinator_started_waves.add(wave_index)
                    _append_coordinator_event(
                        repo=repo,
                        roadmap=roadmap,
                        phase=alias,
                        action="coordinator.wave_started",
                        status=classifications.get(alias, "unknown"),
                        selection=selection,
                        metadata={
                            "wave_index": wave_index,
                            "phase_aliases": list(phase_aliases),
                        },
                    )
            control, status_after_closeout = _dispatch_phase()
            if control == "break":
                break
            if control == "continue":
                continue
            if full_phase:
                if status_after_closeout in {"complete", "blocked", "awaiting_phase_closeout", "unknown"}:
                    phase_cycles_completed += 1
                    if phase_cycles_completed >= max_phases or phase:
                        break
                    continue
                if phase and status_after_closeout == "planned":
                    continue
            if phase:
                break

    snapshot = reconcile(repo, roadmap, read_only=dry_run)
    classifications = snapshot.phases
    current = snapshot.current_phase
    snapshot = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phases=classifications,
        current_phase=current,
        last_action=action,
        model=selection.model,
        reasoning_effort=selection.effort,
        source=selection.source,
        override_reason=selection.override_reason,
        human_required=snapshot.human_required,
        blocker_class=snapshot.blocker_class,
        blocker_summary=snapshot.blocker_summary,
        required_human_inputs=snapshot.required_human_inputs,
        access_attempts=snapshot.access_attempts,
        dirty_paths=snapshot.dirty_paths,
        phase_owned_dirty_paths=snapshot.phase_owned_dirty_paths,
        previous_phase_owned_paths=snapshot.previous_phase_owned_paths,
        unowned_dirty_paths=snapshot.unowned_dirty_paths,
        pre_existing_dirty_paths=snapshot.pre_existing_dirty_paths,
        phase_owned_dirty=snapshot.phase_owned_dirty,
        terminal_summary=snapshot.terminal_summary,
        closeout_terminal_status=snapshot.closeout_terminal_status,
        closeout_summary=snapshot.closeout_summary,
        work_units=snapshot.work_units,
        latest_work_unit=snapshot.latest_work_unit,
        ledger_warnings=snapshot.ledger_warnings,
        ledger_duplicates_skipped=snapshot.ledger_duplicates_skipped,
        **snapshot_provenance(roadmap),
    )
    _write_state_and_handoff(
        repo,
        roadmap,
        snapshot,
        action=action,
        results=results,
        output_path=output_path,
        override_phase=selected,
        source_bundle_path=effective_source_bundle_path,
        pipeline_mode=effective_pipeline_mode,
        preserve_disk_work_units=False,
        # agent-harness#2051: a run that only refused a governed executor writes no TUI
        # handoff; its blocked event and returned state carry the refusal.
        write_handoff=not (governed_executor_refusals and not results),
    )
    _emit_review_findings_summary(repo, since=_run_event_baseline)
    return snapshot, results


@_in_run_mode_scope(lambda args: checked_run_mode(args["run_mode"]))
def launch_delegated_child(
    *,
    repo: Path,
    roadmap: Path,
    parent_phase: str,
    parent_action: str,
    plan: Path | None,
    request: DelegationRequest,
    parent_executor: str | None = None,
    parent_run_id: str | None = None,
    current_depth: int = 0,
    current_fanout: int = 0,
    max_depth: int = 2,
    max_fanout: int = 2,
    dry_run: bool = False,
    json_output: bool = False,
    stream_output: bool = False,
    bypass_approvals: bool = False,
    heartbeat_interval_seconds: int = 30,
    quiet_warning_seconds: int = 600,
    quiet_blocker_seconds: int = 1800,
    jevdrill_adapter: object | None = None,
    keep_run_tmp: bool = False,
    run_mode: str | None = None,
) -> dict[str, object]:
    """``run_mode``: ``"autonomous"`` or ``"governed"``; any other value is a ``ValueError``.
    ``None`` takes the enclosing run's mode, else ``PHASE_LOOP_RUN_MODE``, else autonomous.
    A governed execute or repair child launches only the exact plan the phase's planning gate
    approved. It runs no review of its own: without that approval it returns a blocked
    outcome with ``governed_planning`` and launches nothing."""
    decision = validate_delegation_request(
        repo,
        roadmap,
        plan,
        request,
        active_loop_mode="product",
        current_depth=current_depth,
        current_fanout=current_fanout,
        max_depth=max_depth,
        max_fanout=max_fanout,
        dry_run=dry_run,
    )
    parent_child = ParentChildRunMetadata(
        parent_phase=parent_phase.upper(),
        parent_action=parent_action,
        parent_executor=parent_executor,
        parent_run_id=parent_run_id,
        child_phase=parent_phase.upper(),
        child_action=request.product_action,
        request_id=request.request_id,
        child_executor=decision.selected_executor or request.target_executor,
        child_worktree_root=str(repo.resolve()),
    )
    selection = resolve_profile_for_executor(
        action=request.product_action,
        executor=decision.selected_executor or request.target_executor,
    )

    if not decision.approved:
        artifacts = run_artifacts(repo, parent_phase.upper(), request.product_action, 1, ["delegation", "denied"])
        terminal_summary = _persist_terminal_summary(
            artifacts,
            build_terminal_summary(
                terminal_status="blocked",
                terminal_blocker={
                    "human_required": decision.human_required,
                    "blocker_class": decision.blocker_class,
                    "blocker_summary": decision.summary,
                    "required_human_inputs": (),
                },
                verification_status="blocked",
                next_action=decision.summary,
                artifact_paths={key: str(value) for key, value in artifacts.items()},
            ),
        )
        terminal_summary = _attach_delegation_metric(
            repo=repo,
            phase=parent_phase.upper(),
            action=request.product_action,
            target_executor=request.target_executor,
            artifacts=artifacts,
            result=None,
            terminal_summary=terminal_summary,
            launch_metadata={"executor": request.target_executor},
        )
        parent_child = ParentChildRunMetadata(
            parent_phase=parent_child.parent_phase,
            parent_action=parent_child.parent_action,
            parent_executor=parent_child.parent_executor,
            parent_run_id=parent_child.parent_run_id,
            child_phase=parent_child.child_phase,
            child_action=parent_child.child_action,
            request_id=parent_child.request_id,
            child_executor=parent_child.child_executor,
            observed_launch_path=str(artifacts["metadata"]),
            child_artifact_root=str(artifacts["root"]),
            child_worktree_root=parent_child.child_worktree_root,
            child_closeout_result=_delegated_child_closeout_result(
                decision=decision,
                terminal_summary=terminal_summary,
                dry_run=dry_run,
            ),
        )
        launch_metadata = merge_launch_metadata(
            artifacts["metadata"],
            {
                "dispatch_decision": decision.dispatch_decision,
                "dispatch_summary": (
                    describe_dispatch_decision(DispatchDecision(selected_executor=None, **decision.dispatch_decision))
                    if isinstance(decision.dispatch_decision, dict)
                    else None
                ),
                "delegation_request": request.to_json(),
                "delegation_decision": decision.to_json(),
                "parent_child": parent_child.to_json(),
                "terminal_summary": terminal_summary,
            },
        )
        return {
            "decision": decision.to_json(),
            "result": None,
            "artifacts": {key: str(value) for key, value in artifacts.items()},
            "launch_metadata": launch_metadata,
            "terminal_summary": terminal_summary,
        }

    prompt_bundle = build_prompt(
        request.product_action,
        roadmap=roadmap,
        phase=parent_phase.upper(),
        plan=plan,
        blocker_summary=request.review_context,
        repair_context={"delegation_reason": request.reason} if request.repair_context else None,
        harness_target=decision.selected_executor or request.target_executor,
        delegation_request=request,
        parent_child_metadata=parent_child,
    )
    delegated_executor = decision.selected_executor or request.target_executor
    launch_request = build_host_request(
        jevdrill_adapter, build_launch_request, mode="delegated", dry_run=dry_run,
        # agent-harness#2051: host preparation keeps the broker-approved executor.
        executor_check=pin_executor(delegated_executor),
        executor=delegated_executor,
        action=request.product_action,
        repo=repo,
        roadmap=roadmap,
        phase=parent_phase.upper(),
        plan=plan,
        model_selection=selection,
        prompt_bundle=prompt_bundle,
        dispatch_decision=DispatchDecision(**decision.dispatch_decision) if isinstance(decision.dispatch_decision, dict) else None,
        delegation_request=request,
        parent_child_metadata=parent_child,
        json_output=json_output,
        bypass_approvals=bypass_approvals,
    )
    if jevdrill_adapter is not None:
        selection = launch_request.model_selection
    spec = build_launch_spec(launch_request)
    _launcher_module.refuse_unwired_executor_spec(spec, dry_run=dry_run)

    def _held_by_planning(artifacts: Mapping[str, Path]) -> dict[str, object] | None:
        if active_run_mode() != "governed" or dry_run:
            return None
        held = _direct_request_hold(repo, roadmap, parent_phase, plan, request.product_action, launch_request)
        if held is None:
            return None
        artifact_paths = {key: str(value) for key, value in artifacts.items()}
        summary = _persist_terminal_summary(dict(artifacts), build_terminal_summary(
            terminal_status="blocked",
            terminal_blocker=_planning_hold_blocker(parent_phase.upper(), held),
            verification_status="blocked",
            next_action=_DIRECT_PLANNING_REMEDY,
            artifact_paths=artifact_paths,
        ))
        lineage = {
            "delegation_request": request.to_json(),
            "delegation_decision": decision.to_json(),
            "parent_child": replace(parent_child, child_closeout_result=_delegated_child_closeout_result(
                decision=decision, terminal_summary=summary, dry_run=dry_run,
            )).to_json(),
            "terminal_summary": summary,
            "governed_planning": _planning_hold_metadata(held),
        }
        return {
            "decision": decision.to_json(),
            "result": None,
            "artifacts": artifact_paths,
            "launch_metadata": merge_launch_metadata(artifacts.get("metadata"), lineage) or lineage,
            "terminal_summary": summary,
            "governed_planning": _planning_hold_metadata(held),
        }

    # Held before any launch record exists, and checked again after the auth preflight.
    if (held_child := _held_by_planning({})) is not None:
        return held_child
    artifacts = run_artifacts(repo, parent_phase.upper(), request.product_action, 1, spec)
    if request.product_action in {"execute", "repair"} and plan is not None and not dry_run:
        artifacts = _record_phase_test_launch(repo, roadmap, plan, artifacts, parent_phase.upper())
    delegation_keep_tmp = bool(keep_run_tmp or keep_run_tmp_from_env())
    delegation_scratch: RunScratchHandle | None = (
        allocate_observed_run_tmp(
            repo,
            artifacts["root"],
            run_id=artifacts["root"].name,
            keep_run_tmp=delegation_keep_tmp,
        )
        if not dry_run
        else None
    )
    if delegation_scratch is not None:
        artifacts["tmp"] = delegation_scratch.tmp_dir
    delegation_scratch_finalized = False
    try:
        parent_child = ParentChildRunMetadata(
            parent_phase=parent_child.parent_phase,
            parent_action=parent_child.parent_action,
            parent_executor=parent_child.parent_executor,
            parent_run_id=parent_child.parent_run_id,
            child_phase=parent_child.child_phase,
            child_action=parent_child.child_action,
            request_id=parent_child.request_id,
            child_executor=parent_child.child_executor,
            observed_launch_path=str(artifacts["metadata"]),
            child_artifact_root=str(artifacts["root"]),
            child_worktree_root=parent_child.child_worktree_root,
        )
        launch_metadata = merge_launch_metadata(
            artifacts["metadata"],
            {
                "delegation_request": request.to_json(),
                "delegation_decision": decision.to_json(),
                "parent_child": parent_child.to_json(),
                **({"tmp_dir": str(delegation_scratch.tmp_dir)} if delegation_scratch is not None else {}),
            },
        )
        if not spec.available and (not dry_run or spec.unavailable_blocker_class is not None):
            child_blocker: dict[str, object] = {
                "human_required": False,
                "blocker_summary": spec.reason or f"{spec.executor} launch spec is unavailable.",
                "required_human_inputs": (),
            }
            if spec.unavailable_blocker_class:
                child_blocker["blocker_class"] = spec.unavailable_blocker_class
            delegation_cleanup = cleanup_run_tmp(
                delegation_scratch, succeeded=False, keep_run_tmp=delegation_keep_tmp
            )
            delegation_scratch_finalized = True
            terminal_summary = _persist_terminal_summary(
                artifacts,
                build_terminal_summary(
                    terminal_status="blocked",
                    terminal_blocker=child_blocker,
                    verification_status="blocked",
                    next_action=spec.reason or "Provide a valid launch configuration before retrying.",
                    artifact_paths={key: str(value) for key, value in artifacts.items()},
                    run_tmp_cleanup=delegation_cleanup,
                ),
            )
            terminal_summary = _attach_delegation_metric(
                repo=repo,
                phase=parent_phase.upper(),
                action=request.product_action,
                target_executor=decision.selected_executor or request.target_executor,
                artifacts=artifacts,
                result=None,
                terminal_summary=terminal_summary,
            )
            parent_child = ParentChildRunMetadata(
                parent_phase=parent_child.parent_phase,
                parent_action=parent_child.parent_action,
                parent_executor=parent_child.parent_executor,
                parent_run_id=parent_child.parent_run_id,
                child_phase=parent_child.child_phase,
                child_action=parent_child.child_action,
                request_id=parent_child.request_id,
                child_executor=parent_child.child_executor,
                observed_launch_path=parent_child.observed_launch_path,
                child_artifact_root=parent_child.child_artifact_root,
                child_worktree_root=parent_child.child_worktree_root,
                child_closeout_result=_delegated_child_closeout_result(
                    decision=decision,
                    terminal_summary=terminal_summary,
                    dry_run=dry_run,
                ),
            )
            launch_metadata = merge_launch_metadata(
                artifacts["metadata"],
                {
                    "parent_child": parent_child.to_json(),
                    "terminal_summary": terminal_summary,
                    **({"run_tmp_cleanup": delegation_cleanup} if delegation_cleanup else {}),
                },
            )
            return {
                "decision": decision.to_json(),
                "result": None,
                "artifacts": {key: str(value) for key, value in artifacts.items()},
                "launch_metadata": launch_metadata,
                "terminal_summary": terminal_summary,
            }
        with (
            run_tmp_context(delegation_scratch.tmp_dir)
            if delegation_scratch is not None
            else contextlib.nullcontext()
        ):
            preflight = None if dry_run else run_auth_preflight(spec)
        if preflight and preflight.metadata:
            merge_launch_metadata(artifacts["metadata"], {"auth_preflight_result": preflight.metadata})
        if preflight and not preflight.ok:
            child_blocker = {
                "human_required": False,
                "blocker_class": preflight.blocker_class,
                "blocker_summary": preflight.blocker_summary,
                "required_human_inputs": (),
            }
            suggested_ttl_seconds = getattr(preflight, "suggested_ttl_seconds", None)
            demoted_to = getattr(preflight, "demoted_to", None)
            if suggested_ttl_seconds is not None:
                child_blocker["suggested_ttl_seconds"] = suggested_ttl_seconds
            if demoted_to:
                child_blocker["demoted_to"] = demoted_to
            _record_preflight_degradation(repo, spec.executor, parent_phase.upper(), preflight)
            delegation_cleanup = cleanup_run_tmp(
                delegation_scratch, succeeded=False, keep_run_tmp=delegation_keep_tmp
            )
            delegation_scratch_finalized = True
            terminal_summary = _persist_terminal_summary(
                artifacts,
                build_terminal_summary(
                    terminal_status="blocked",
                    terminal_blocker=child_blocker,
                    verification_status="blocked",
                    next_action=preflight.blocker_summary or "Restore delegated child auth readiness before retrying.",
                    artifact_paths={key: str(value) for key, value in artifacts.items()},
                    run_tmp_cleanup=delegation_cleanup,
                ),
            )
            terminal_summary = _attach_delegation_metric(
                repo=repo,
                phase=parent_phase.upper(),
                action=request.product_action,
                target_executor=decision.selected_executor or request.target_executor,
                artifacts=artifacts,
                result=None,
                terminal_summary=terminal_summary,
            )
            parent_child = ParentChildRunMetadata(
                parent_phase=parent_child.parent_phase,
                parent_action=parent_child.parent_action,
                parent_executor=parent_child.parent_executor,
                parent_run_id=parent_child.parent_run_id,
                child_phase=parent_child.child_phase,
                child_action=parent_child.child_action,
                request_id=parent_child.request_id,
                child_executor=parent_child.child_executor,
                observed_launch_path=parent_child.observed_launch_path,
                child_artifact_root=parent_child.child_artifact_root,
                child_worktree_root=parent_child.child_worktree_root,
                child_closeout_result=_delegated_child_closeout_result(
                    decision=decision,
                    terminal_summary=terminal_summary,
                    dry_run=dry_run,
                ),
            )
            launch_metadata = merge_launch_metadata(
                artifacts["metadata"],
                {
                    "parent_child": parent_child.to_json(),
                    "terminal_summary": terminal_summary,
                    **({"run_tmp_cleanup": delegation_cleanup} if delegation_cleanup else {}),
                },
            )
            return {
                "decision": decision.to_json(),
                "result": None,
                "artifacts": {key: str(value) for key, value in artifacts.items()},
                "launch_metadata": launch_metadata,
                "terminal_summary": terminal_summary,
            }
        if (held_child := _held_by_planning(artifacts)) is not None:
            return held_child
        with (
            run_tmp_context(delegation_scratch.tmp_dir)
            if delegation_scratch is not None
            else contextlib.nullcontext()
        ):
            result = launch_jevdrill(
                jevdrill_adapter, launch_with_spec, spec,
                dry_run=dry_run,
                log_path=artifacts["log"],
                heartbeat_path=artifacts["heartbeat"],
                stream_output=stream_output,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                quiet_warning_seconds=quiet_warning_seconds,
                quiet_blocker_seconds=quiet_blocker_seconds,
            )
        child_automation = _parsed_child_automation(result, spec)
        missing_cli = _missing_cli_blocker(result) or _agent_view_blocker(result, parent_phase)
        terminal_status = "blocked" if missing_cli else "planned" if dry_run else ("unknown" if result.failed else "executed")
        preliminary_summary = {
            "terminal_status": terminal_status,
            "verification_status": "failed" if result.failed else ("not_run" if not dry_run else "passed"),
        }
        preliminary_closeout = _delegated_child_closeout_result(
            decision=decision,
            terminal_summary=preliminary_summary,
            child_automation=child_automation,
            dry_run=dry_run,
            launch_failed=result.failed,
        )
        parsed_child_status, parsed_child_blocker = _delegated_child_status_and_blocker(preliminary_closeout)
        parsed_child_verif = str(preliminary_closeout.get("verification_status") or "").strip().lower()
        delegated_succeeded = (
            not result.failed
            and parsed_child_blocker is None
            and parsed_child_status in {"planned", "executed", "complete", "awaiting_phase_closeout"}
            and parsed_child_verif not in {"failed", "blocked", "error"}
            and not child_automation.get("automation_parse_error")
        )
        delegation_cleanup = cleanup_run_tmp(
            delegation_scratch, succeeded=delegated_succeeded, keep_run_tmp=delegation_keep_tmp
        )
        delegation_scratch_finalized = True
        terminal_summary = _persist_terminal_summary(
            artifacts,
            build_terminal_summary(
                terminal_status=terminal_status,
                terminal_blocker=missing_cli or (
                    None if not result.failed else {"human_required": False, "blocker_summary": "Delegated child launch failed."}
                ),
                verification_status="failed" if result.failed else ("not_run" if not dry_run else "passed"),
                next_action=str(missing_cli["blocker_summary"]) if missing_cli else (
                    "Inspect the delegated child log and lineage metadata before retrying."
                    if result.failed
                    else "Inspect the delegated child artifacts through the runner metadata."
                ),
                artifact_paths={key: str(value) for key, value in artifacts.items()},
                run_tmp_cleanup=delegation_cleanup,
            ),
        )
        terminal_summary = _attach_delegation_metric(
            repo=repo,
            phase=parent_phase.upper(),
            action=request.product_action,
            target_executor=decision.selected_executor or request.target_executor,
            artifacts=artifacts,
            result=result,
            terminal_summary=terminal_summary,
        )
        parent_child = ParentChildRunMetadata(
            parent_phase=parent_child.parent_phase,
            parent_action=parent_child.parent_action,
            parent_executor=parent_child.parent_executor,
            parent_run_id=parent_child.parent_run_id,
            child_phase=parent_child.child_phase,
            child_action=parent_child.child_action,
            request_id=parent_child.request_id,
            child_executor=parent_child.child_executor,
            observed_launch_path=parent_child.observed_launch_path,
            child_artifact_root=parent_child.child_artifact_root,
            child_worktree_root=parent_child.child_worktree_root,
            child_closeout_result=_delegated_child_closeout_result(
                decision=decision,
                terminal_summary=terminal_summary,
                child_automation=child_automation,
                dry_run=dry_run,
                launch_failed=result.failed,
            ),
        )
        launch_metadata = merge_launch_metadata(
            artifacts["metadata"],
            {
                "parent_child": parent_child.to_json(),
                "terminal_summary": terminal_summary,
                **({"run_tmp_cleanup": delegation_cleanup} if delegation_cleanup else {}),
            },
        )
        return {
            "decision": decision.to_json(),
            "result": result.event_metadata(),
            "artifacts": {key: str(value) for key, value in artifacts.items()},
            "launch_metadata": launch_metadata,
            "terminal_summary": terminal_summary,
        }
    finally:
        if delegation_scratch is not None and not delegation_scratch_finalized:
            cleanup_run_tmp(
                delegation_scratch, succeeded=False, keep_run_tmp=delegation_keep_tmp
            )


class _SchedulerLeaseDescriptor(NamedTuple):
    identity: tuple[int, int]


def _trusted_concurrent_worker_closeout(result, spec) -> dict[str, object]:
    child_automation = _parsed_child_automation(result, spec)
    bare_awaiting_closeout = not result.failed and not child_automation and not result.output.strip()
    terminal_status = "awaiting_phase_closeout" if bare_awaiting_closeout else _phase_status_literal(
        child_automation.get("automation_status")
    )
    verification_status = str(child_automation.get("automation_verification_status") or "").strip().lower()
    human_required = str(child_automation.get("automation_human_required") or "").lower() == "true"
    has_blocker = bool(
        _optional_automation_literal(child_automation.get("automation_blocker_class"))
        or _optional_automation_literal(child_automation.get("automation_blocker_summary"))
    )
    required_human_inputs = child_automation.get("automation_required_human_inputs")
    trusted = (
        not result.failed
        and not child_automation.get("automation_parse_error")
        and terminal_status == "complete"
        and verification_status == "passed"
        and not human_required
        and not has_blocker
        and not required_human_inputs
    )
    return {
        "terminal_status": terminal_status or "unknown",
        "verification_status": verification_status or "not_run",
        "closeout_trusted": trusted,
        "bare_awaiting_closeout": bare_awaiting_closeout,
    }


def _transfer_phase_worktree_dirty_for_reduction(
    repo: Path,
    handle,
    *,
    commit_message: str,
    owns_path,
):
    transport = transfer_phase_worktree_dirty
    implementation = getattr(transport, "side_effect", None)
    target = implementation if callable(implementation) else transport
    try:
        parameters = inspect.signature(target).parameters.values()
    except (TypeError, ValueError):
        accepts_ownership_filter = True
    else:
        accepts_ownership_filter = any(
            parameter.name == "owns_path" or parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    kwargs = {"commit_message": commit_message}
    if accepts_ownership_filter:
        kwargs["owns_path"] = owns_path
    return transport(repo, handle, **kwargs)


class _SchedulerLeaseAuthority:
    """Bind a scheduler lease to one worktree generation without owning its fd."""

    def __init__(self, authority: object, generation_authority: object, generation: str, identity: str) -> None:
        self._authority = authority
        self._generation_authority = generation_authority
        self.generation = generation
        self.identity = identity
        self.path = getattr(generation_authority, "path", None)
        self._closed = False

    def fileno(self) -> int:
        return int(getattr(self._authority, "fileno")())

    def is_open(self) -> bool:
        if self._closed:
            return False
        try:
            os.fstat(self.fileno())
        except OSError:
            return False
        return bool(getattr(self._generation_authority, "is_open", lambda: True)())

    def close(self) -> None:
        if not self._closed:
            getattr(self._generation_authority, "close", lambda: None)()
            self._closed = True


def _attach_scheduler_generation(handle: object, *, lease_authority: object | None) -> None:
    """Keep the creator's handle as the one nonserialized scheduler identity."""
    material = "\0".join(
        str(getattr(handle, field, ""))
        for field in ("worktree_path", "temp_branch", "base_sha")
    ).encode("utf-8")
    digest = hashlib.sha256(material).hexdigest()
    if not getattr(handle, "generation", None):
        object.__setattr__(handle, "generation", f"sched-{digest[:16]}")
    if not hasattr(handle, "lease_authority"):
        object.__setattr__(
            handle,
            "lease_authority",
            lease_authority or _SchedulerLeaseDescriptor((int(digest[:8], 16), int(digest[8:16], 16))),
        )
        return
    if lease_authority is None or not callable(getattr(lease_authority, "fileno", None)):
        return
    generation_authority = getattr(handle, "lease_authority")
    generation = str(getattr(handle, "generation"))
    identity = str(getattr(handle, "lease_identity", getattr(generation_authority, "identity", "")))
    object.__setattr__(
        handle,
        "lease_authority",
        _SchedulerLeaseAuthority(lease_authority, generation_authority, generation, identity),
    )


def _plan_ready_lane_wave(*, repo: Path, roadmap: Path, plan: Path, phase: str, mode: str,
                          dry_run: bool) -> dict[str, object]:
    """agent-harness#2051: the read-only half of ``_launch_ready_lane_wave``. It selects the
    ready wave and resolves each lane's executor, so a governed run can refuse a routed
    lane before any phase or lane launch construction. It writes nothing."""
    from .plan_ir import parse_phase_plan_ir

    metadata: dict[str, object] = {"lane_scheduler": {"mode": mode, "dry_run": dry_run}}
    execution_diagnostic = pipeline_execution_plan_diagnostic(repo, plan, phase=phase, roadmap=roadmap)
    if execution_diagnostic is not None:
        return {"metadata": metadata, "execution_diagnostic": execution_diagnostic, "decision": None,
                "lane_executors": {}}
    ir = parse_phase_plan_ir(plan)
    bundle = load_execution_phase_source_bundle(repo, plan, phase=phase, roadmap=roadmap)
    work_units = trusted_work_unit_state_for_phase(repo, phase, roadmap=roadmap, plan=plan)
    base_sha = _current_head(repo)
    assignments = worktree_assignments_for_wave(repo, ir.lanes, branch=_current_branch(repo), mode=mode, base_sha=base_sha)
    decision = select_ready_lane_wave(ir, work_units, mode=mode, assignments=assignments, expected_base_sha=base_sha)
    metadata["lane_scheduler"]["decision"] = decision.to_json()
    lane_executors: dict[str, str] = {}
    if decision.status == "ready" and decision.ready_wave is not None:
        lane_executors = {
            lane_id: default_executor_for_work_unit(kind, scheduler_assigned=True)
            for lane_id, kind in decision.ready_wave.work_unit_kinds.items()
        }
    return {"metadata": metadata, "execution_diagnostic": None, "decision": decision, "bundle": bundle,
            "work_units": work_units, "lane_executors": lane_executors}


def _lane_wave_governed_refusal(planned: Mapping[str, object], *, run_mode: str, repo: Path, roadmap: Path,
                                phase: str, action: str, selection) -> dict[str, object] | None:
    """agent-harness#2051: the governed check over a planned wave's lane executors. Returns
    the blocked result (``phase_status``, ``event``, ``refusal``) when a lane is routed."""
    lane_executors = planned.get("lane_executors") or {}
    refusals = {
        lane_id: refusal for lane_id, lane_executor in lane_executors.items()
        if (refusal := governed_executor_refusal(lane_executor, run_mode=run_mode)) is not None
    }
    if not refusals:
        return None
    first = next(iter(refusals.values()))
    refusal_blocker = {
        "human_required": False,
        "blocker_class": "review_gate_block",
        "blocker_summary": first.summary,
        "required_human_inputs": (),
    }
    metadata = {key: (dict(value) if isinstance(value, dict) else value)
                for key, value in dict(planned["metadata"]).items()}
    refusal_json = {**first.to_json(), "lanes": sorted(refusals)}
    metadata["governed_executor_refusal"] = refusal_json
    metadata["terminal_summary"] = build_terminal_summary(
        terminal_status="blocked",
        terminal_blocker=refusal_blocker,
        verification_status="blocked",
        next_action=first.remediation,
    )
    return {
        "phase_status": "blocked",
        "refusal": refusal_json,
        "event": LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase,
            action=action, status="blocked", model=selection.model,
            reasoning_effort=selection.effort, source=selection.source,
            override_reason=selection.override_reason, blocker=refusal_blocker,
            metadata=metadata, **event_provenance(roadmap, phase),
        ),
    }


def _launch_ready_lane_wave(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path,
    phase: str,
    mode: str,
    action: str,
    selection,
    dry_run: bool,
    run_mode: str = "autonomous",
    planned: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Launch (or preview) the ready lane wave. ``planned`` is the ``_plan_ready_lane_wave``
    decision the caller already checked; without it the wave is planned here."""
    if planned is None:
        planned = _plan_ready_lane_wave(repo=repo, roadmap=roadmap, plan=plan, phase=phase, mode=mode,
                                        dry_run=dry_run)
    # agent-harness#2051: a governed run refuses a routed lane executor before any lane is
    # previewed, launched or recorded (the runner already checked a wave it planned).
    if (lane_refusal := _lane_wave_governed_refusal(
        planned, run_mode=run_mode, repo=repo, roadmap=roadmap, phase=phase, action=action,
        selection=selection,
    )) is not None:
        return {"phase_status": lane_refusal["phase_status"], "event": lane_refusal["event"]}
    metadata = planned["metadata"]
    execution_diagnostic = planned["execution_diagnostic"]
    if execution_diagnostic is not None:
        blocker = pipeline_execution_blocker(execution_diagnostic)
        metadata["pipeline_execution_preflight"] = {
            "status": "blocked",
            "diagnostic": execution_diagnostic.to_json(),
            "plan": str(plan),
            "lane_scheduler_mode": mode,
        }
        metadata["terminal_summary"] = _pipeline_blocked_terminal_summary(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            phase=phase,
            blocker=blocker,
            diagnostic=execution_diagnostic,
            next_action=_after_a_plan_bundle_stop(repo, roadmap, phase, plan, execution_diagnostic),
        )
        return {
            "phase_status": "blocked",
            "event": LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=phase,
                action=action,
                status="blocked",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                blocker=blocker,
                metadata=metadata,
                **event_provenance(roadmap, phase),
            ),
        }
    decision = planned["decision"]
    bundle = planned["bundle"]
    work_units = planned["work_units"]
    if decision.status == "ready" and decision.ready_wave is not None:
        lane_executors = planned["lane_executors"]
        launched: list[dict[str, object]] = []
        assignment_by_lane = {assignment.lane_id: assignment for assignment in decision.ready_wave.assignments}
        stopped = False
        for lane_id in decision.ready_wave.lane_ids:
            if stop_requested(repo):
                stopped = True
                break
            kind = decision.ready_wave.work_unit_kinds[lane_id]
            lane_executor = lane_executors[lane_id]
            assignment = assignment_by_lane.get(lane_id)
            identity = WorkUnitIdentity(
                phase=phase.upper(),
                kind=kind,
                lane_id=lane_id,
                attempt=_next_work_unit_attempt(
                    work_units,
                    phase.upper(),
                    kind,
                    lane_id,
                    repo=repo,
                    roadmap=roadmap,
                ),
            )
            if dry_run:
                launched.append({"identity": identity.to_json(), "status": "preview"})
                continue
            state = launch_work_unit_attempt(
                repo,
                roadmap,
                plan,
                identity,
                policy={
                    "source": "lane_scheduler",
                    "mode": mode,
                    "wave_id": decision.ready_wave.wave_id,
                    "dry_run": dry_run,
                    "executor": lane_executor,
                    "model": selection.model,
                    "effort": selection.effort,
                    "work_unit_kind": kind,
                    **({"worktree_assignment": assignment.to_json()} if assignment else {}),
                    **({"pipeline_source_bundle": bundle.to_json()} if bundle is not None else {}),
                },
                artifacts={},
            )
            work_units[state.work_unit_id] = state
            launched.append(state.to_json())
        metadata["lane_scheduler"]["launched_work_units"] = launched
        if stopped:
            metadata["lane_scheduler"]["stop_requested"] = True
        metadata["terminal_summary"] = build_terminal_summary(
            terminal_status="blocked" if stopped else "executing",
            terminal_blocker=None,
            verification_status="blocked" if stopped else "not_run",
            next_action=(
                f"Stop file interrupted lane scheduler wave {decision.ready_wave.wave_id}; inspect launched work units before retrying."
                if stopped
                else f"Execute lane scheduler wave {decision.ready_wave.wave_id}."
            ),
        )
        return {
            "phase_status": "blocked" if stopped else "executing",
            "event": LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=phase,
                action=action,
                status="blocked" if stopped else "executing",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                metadata=metadata,
                **event_provenance(roadmap, phase),
            ),
        }
    if decision.status == "empty":
        metadata["terminal_summary"] = build_terminal_summary(
            terminal_status="complete",
            terminal_blocker=None,
            verification_status="passed",
            next_action="All scheduler lanes are complete; run phase closeout or reducer verification.",
        )
        return {
            "phase_status": "awaiting_phase_closeout",
            "event": LoopEvent(
                timestamp=utc_now(),
                repo=str(repo),
                roadmap=str(roadmap),
                phase=phase,
                action=action,
                status="awaiting_phase_closeout",
                model=selection.model,
                reasoning_effort=selection.effort,
                source=selection.source,
                override_reason=selection.override_reason,
                metadata=metadata,
                **event_provenance(roadmap, phase),
            ),
        }
    blocker = {
        "human_required": False,
        "blocker_class": "contract_bug",
        "blocker_summary": "Lane scheduler could not select a safe ready wave.",
        "required_human_inputs": (),
    }
    metadata["terminal_summary"] = build_terminal_summary(
        terminal_status="blocked",
        terminal_blocker=blocker,
        verification_status="blocked",
        next_action="Inspect lane_scheduler decision diagnostics before retrying.",
    )
    return {
        "phase_status": "blocked",
        "event": LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action=action,
            status="blocked",
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            blocker=blocker,
            metadata=metadata,
            **event_provenance(roadmap, phase),
        ),
    }


def _resolve_work_unit_roadmap(repo: Path, plan: Path | None, roadmap: Path | None) -> Path | None:
    """Resolve the authoritative roadmap path for work-unit selectors and attempt numbering."""
    if roadmap is not None:
        return normalize_roadmap_path(repo, roadmap)
    if plan is not None and plan.is_file():
        try:
            from .plan_ir import parse_phase_plan_ir

            ir = parse_phase_plan_ir(plan)
            meta_roadmap = ir.metadata.get("roadmap") if isinstance(ir.metadata, dict) else None
            if isinstance(meta_roadmap, str) and meta_roadmap.strip():
                normalized = normalize_roadmap_path(repo, meta_roadmap)
                if normalized is not None:
                    return normalized
        except Exception:
            pass
        try:
            fm = parse_frontmatter(plan.read_text(encoding="utf-8"))
            fm_roadmap = fm.get("roadmap") if isinstance(fm, dict) else None
            if isinstance(fm_roadmap, str) and fm_roadmap.strip():
                normalized = normalize_roadmap_path(repo, fm_roadmap)
                if normalized is not None:
                    return normalized
        except Exception:
            pass
    snapshot = load_state(repo)
    if snapshot is not None and isinstance(snapshot.roadmap, str) and snapshot.roadmap.strip():
        snap_repo = Path(snapshot.repo) if isinstance(snapshot.repo, str) and snapshot.repo.strip() else repo
        candidate = Path(snapshot.roadmap.strip())
        if not candidate.is_absolute():
            candidate = snap_repo / candidate
        if candidate.is_file():
            return candidate
        return normalize_roadmap_path(repo, snapshot.roadmap)
    return None


def select_next_work_unit(
    repo: Path,
    plan: Path,
    phase: str,
    *,
    roadmap: Path | None = None,
) -> WorkUnitState | None:
    from .plan_ir import parse_phase_plan_ir

    effective_roadmap = _resolve_work_unit_roadmap(repo, plan, roadmap)
    existing = trusted_work_unit_state_for_phase(repo, phase, roadmap=effective_roadmap, plan=plan)
    ir = parse_phase_plan_ir(plan)
    if ir.diagnostics:
        return None
    by_lane = {
        state.identity.lane_id: state
        for state in existing.values()
        if state.identity.phase == phase.upper() and state.identity.kind in {"lane_execute", "phase_reducer"}
    }
    for lane in ir.lanes:
        state = by_lane.get(lane.lane_id)
        if state is not None and state.status in {"complete", "skipped"}:
            continue
        if state is not None and state.status == "blocked" and state.human_required:
            return None
        if any(by_lane.get(dep) is None or by_lane[dep].status != "complete" for dep in lane.depends_on):
            continue
        kind = (
            lane.execution_policy.work_unit_kind
            if lane.execution_policy and lane.execution_policy.work_unit_kind
            else ("phase_reducer" if lane.reducer_kind != "none" or not lane.owned_files else "lane_execute")
        )
        attempt = _next_work_unit_attempt(
            existing,
            phase.upper(),
            kind,
            lane.lane_id,
            repo=repo,
            roadmap=effective_roadmap,
        )
        return WorkUnitState(
            identity=WorkUnitIdentity(phase=phase.upper(), kind=kind, lane_id=lane.lane_id, attempt=attempt),
            status="planned" if kind == "phase_reducer" else "pending",
            policy=lane.execution_policy.to_json() if lane.execution_policy else {},
        )
    return None


def select_review_work_units(
    repo: Path,
    plan: Path,
    phase: str,
    *,
    roadmap: Path | None = None,
) -> tuple[WorkUnitState, ...]:
    from .discovery import execution_policy_for_action
    from .plan_ir import parse_phase_plan_ir

    effective_roadmap = _resolve_work_unit_roadmap(repo, plan, roadmap)
    existing = trusted_work_unit_state_for_phase(repo, phase, roadmap=effective_roadmap, plan=plan)
    ir = parse_phase_plan_ir(plan)
    if ir.diagnostics or ir.execution_policy is None:
        return ()
    review_policy = execution_policy_for_action(ir.execution_policy, "review")
    if review_policy is None or review_policy.work_unit_kind != "lane_review":
        return ()

    implementation_states = {
        state.identity.lane_id: state
        for state in existing.values()
        if state.identity.phase == phase.upper() and state.identity.kind == "lane_execute"
    }
    review_states = {
        state.identity.lane_id: state
        for state in existing.values()
        if state.identity.phase == phase.upper() and state.identity.kind == "lane_review"
    }
    selected: list[WorkUnitState] = []
    for lane in ir.lanes:
        if not lane.owned_files:
            continue
        implementation = implementation_states.get(lane.lane_id)
        if implementation is None or implementation.status != "complete":
            continue
        review = review_states.get(lane.lane_id)
        if review is not None and review.status in {"complete", "skipped", "running"}:
            continue
        attempt = _next_work_unit_attempt(
            existing,
            phase.upper(),
            "lane_review",
            lane.lane_id,
            repo=repo,
            roadmap=effective_roadmap,
        )
        selected.append(
            WorkUnitState(
                identity=WorkUnitIdentity(phase=phase.upper(), kind="lane_review", lane_id=lane.lane_id, attempt=attempt),
                status="pending",
                policy=review_policy.to_json(),
            )
        )
    return tuple(selected)


def select_phase_reducer_work_unit(
    repo: Path,
    plan: Path,
    phase: str,
    *,
    roadmap: Path | None = None,
) -> WorkUnitState | None:
    from .plan_ir import parse_phase_plan_ir

    effective_roadmap = _resolve_work_unit_roadmap(repo, plan, roadmap)
    existing = trusted_work_unit_state_for_phase(repo, phase, roadmap=effective_roadmap, plan=plan)
    ir = parse_phase_plan_ir(plan)
    if ir.diagnostics:
        return None
    states_by_lane_kind = {
        (state.identity.lane_id, state.identity.kind): state
        for state in existing.values()
        if state.identity.phase == phase.upper()
    }
    for lane in ir.lanes:
        if lane.reducer_kind == "none" and lane.owned_files:
            continue
        reducer = states_by_lane_kind.get((lane.lane_id, "phase_reducer"))
        if reducer is not None and reducer.status in {"complete", "skipped", "running"}:
            continue
        blocked_review = any(
            state.identity.kind == "lane_review" and state.status == "blocked"
            for state in existing.values()
            if state.identity.phase == phase.upper()
        )
        if blocked_review:
            return None
        producers_ready = all(
            (states_by_lane_kind.get((dependency, "lane_execute")) is not None)
            and states_by_lane_kind[(dependency, "lane_execute")].status == "complete"
            for dependency in lane.depends_on
        )
        if not producers_ready:
            continue
        reviews_ready = all(
            states_by_lane_kind.get((producer.lane_id, "lane_review")) is None
            or states_by_lane_kind[(producer.lane_id, "lane_review")].status in {"complete", "skipped"}
            for producer in ir.lanes
            if producer.owned_files and producer.lane_id in lane.depends_on
        )
        if not reviews_ready:
            continue
        attempt = _next_work_unit_attempt(
            existing,
            phase.upper(),
            "phase_reducer",
            lane.lane_id,
            repo=repo,
            roadmap=effective_roadmap,
        )
        return WorkUnitState(
            identity=WorkUnitIdentity(phase=phase.upper(), kind="phase_reducer", lane_id=lane.lane_id, attempt=attempt),
            status="pending",
            policy=lane.execution_policy.to_json() if lane.execution_policy else {},
        )
    return None


def _work_unit_launch_executor(policy: Mapping[str, object] | None) -> str | None:
    """agent-harness#2051: the runner-selected executor recorded on a work-unit launch."""
    executor = (policy or {}).get("executor")
    return executor if isinstance(executor, str) and executor in EXECUTORS else None


def launch_work_unit_attempt(
    repo: Path,
    roadmap: Path,
    plan: Path,
    identity: WorkUnitIdentity,
    *,
    policy: dict[str, object] | None = None,
    artifacts: dict[str, str] | None = None,
    retry_of: str | None = None,
    provenance: Mapping[str, str] | None = None,
) -> WorkUnitState:
    # agent-harness#2051: a governed run never records a work-unit launch for a routed
    # executor. The raw policy value is checked (it is what state and the launch record
    # persist); ``_work_unit_launch_executor`` only filters the optional ledger field.
    require_executor_allowed((policy or {}).get("executor"), boundary="work_unit_launch")
    artifact_paths = dict(artifacts or {})
    prov = dict(provenance) if provenance is not None else work_unit_provenance(repo, roadmap, identity.phase, plan=plan)
    prov_status = "verified" if (prov.get("phase_sha256") or prov.get("plan_sha256")) else None
    state = WorkUnitState(
        identity=identity,
        status="running",
        created_at=utc_now(),
        updated_at=utc_now(),
        policy=dict(policy or {}),
        artifacts=artifact_paths,
        heartbeat_path=artifact_paths.get("heartbeat"),
        terminal_summary_path=artifact_paths.get("terminal"),
        retry_of=retry_of,
        roadmap_sha256=prov.get("roadmap_sha256"),
        phase_sha256=prov.get("phase_sha256"),
        plan_sha256=prov.get("plan_sha256"),
        provenance_status=prov_status,
    )
    write_work_unit_state(repo, state, roadmap=roadmap, plan=plan, stamp_provenance=False)
    try:
        append_work_unit_event(
            repo,
            WorkUnitEventMetadata(
                identity=identity,
                status="running",
                event_type="launch",
                launch_metadata={"plan": str(plan), "policy": dict(policy or {})},
                artifacts=artifact_paths,
                heartbeat_path=state.heartbeat_path,
                terminal_summary_path=state.terminal_summary_path,
                retry_of=retry_of,
                selected_executor=_work_unit_launch_executor(policy),
            ),
            roadmap=roadmap,
            plan=plan,
            roadmap_sha256=state.roadmap_sha256,
            phase_sha256=state.phase_sha256,
            plan_sha256=state.plan_sha256,
            stamp_provenance=False,
        )
    except Exception:
        # Attempt ownership never transferred before event append failed: settle the
        # persisted running state to blocked so reconciliation does not see a ghost run.
        try:
            write_work_unit_state(
                repo,
                replace(state, status="blocked", updated_at=utc_now()),
                roadmap=roadmap,
                plan=plan,
                stamp_provenance=False,
            )
        except Exception:
            pass
        raise
    return state


@_in_run_mode_scope(lambda args: checked_run_mode(args["run_mode"]))
def launch_harness_lane_work_unit(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path,
    assignment: HarnessLaneAssignment,
    executor: str | None = None,
    action: str = "execute",
    dry_run: bool = True,
    json_output: bool = False,
    bypass_approvals: bool = False,
    command_adapter: CommandAdapterConfig | None = None,
    jevdrill_adapter: object | None = None,
    keep_run_tmp: bool = False,
    placement_config_root: Path | None = None,
    placement_lifecycle_factory: Callable[[str], object] | None = None,
    placement_service_factory: Callable[..., object] | None = None,
    placement_pi_launcher: Callable[..., object] | None = None,
    placement_pi_agent_dir: Path | None = None,
    placement_cancelled: object | None = None,
    placement_ttl_s: int | None = None,
    placement_timeout_seconds: int | None = None,
    placement_image_digest: str | None = None,
    placement_policy_vector: str | None = None,
    placement_pre_exec: Callable[[], object] | None = None,
    placement_withhold: Callable[[bytes], bool] | None = None,
    run_mode: str | None = None,
) -> dict[str, object]:
    """``run_mode`` (agent-harness#2051): ``"autonomous"`` or ``"governed"``; any other value
    is a ``ValueError``. ``None`` takes the enclosing run's mode when called inside one, else
    ``PHASE_LOOP_RUN_MODE``, else autonomous. A governed run refuses a routed lane executor,
    including one host preparation proposes, before any request, spec, launch.json,
    work-unit state, journal or launch exists, and returns a typed placement refusal.

    A governed lane that executes the plan launches only the exact plan the phase's planning
    gate approved. Lanes share that one approval and run no review of their own: without it
    the lane is a typed placement refusal with ``governed_planning``. A dry run is not
    checked."""
    from . import lane_launch as _lane_launch
    from .sandbox_policy import PlacementConfigError as _PlacementConfigError

    # Resolved once, by the ``_in_run_mode_scope`` wrapper (explicit, then the enclosing
    # run's mode, then ``PHASE_LOOP_RUN_MODE``).
    effective_run_mode = active_run_mode()

    def _governed_lane_refusal(candidate: object) -> dict[str, object] | None:
        # agent-harness#2051: the choke point for a direct lane's executor. Nothing is
        # written: no launch.json, work-unit state, journal, host request or handoff.
        refusal = governed_executor_refusal(candidate, run_mode=effective_run_mode)
        if refusal is None:
            return None
        return _typed_lane_refusal(refusal)

    def _typed_lane_refusal(refusal) -> dict[str, object]:
        # The typed placement refusal, whichever stage raised it.
        refusal_blocker = {
            "human_required": False,
            "blocker_class": "review_gate_block",
            "blocker_summary": refusal.summary,
            "required_human_inputs": (),
        }
        return {
            "request": {},
            "spec": {},
            "result": None,
            "state": None,
            "terminal_summary": build_terminal_summary(
                terminal_status="blocked",
                terminal_blocker=refusal_blocker,
                verification_status="blocked",
                next_action=refusal.remediation,
            ),
            "artifacts": {},
            "placement": _lane_launch.LaneLaunchOutcome(
                status="refused", route="refused", code=refusal.reason,
                reason=refusal.summary, executor=refusal.executor,
            ).to_json(),
            "governed_executor_refusal": refusal.to_json(),
        }

    if (refused := _governed_lane_refusal(executor)) is not None:
        return refused

    diagnostic = pipeline_execution_plan_diagnostic(repo, plan, phase=assignment.phase, roadmap=roadmap)
    if diagnostic is not None:
        blocker = pipeline_execution_blocker(diagnostic)
        terminal_summary = build_terminal_summary(
            terminal_status="blocked",
            terminal_blocker=blocker,
            verification_status="blocked",
            next_action=_after_a_plan_bundle_stop(repo, roadmap, assignment.phase, plan, diagnostic),
        )
        terminal_summary = _attach_phase_loop_closeout(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            phase=assignment.phase,
            terminal_summary=terminal_summary,
            blocker=blocker,
            pipeline_diagnostic=diagnostic,
        )
        return {
            "request": {},
            "spec": {},
            "result": None,
            "state": None,
            "terminal_summary": terminal_summary,
            "artifacts": {},
            "pipeline_execution_preflight": {
                "status": "blocked",
                "diagnostic": diagnostic.to_json(),
                "plan": str(plan),
            },
        }
    bundle = load_execution_phase_source_bundle(repo, plan, phase=assignment.phase, roadmap=roadmap)
    if bundle is not None:
        assignment = replace(
            assignment,
            metadata={**assignment.metadata, "pipeline_source_bundle": bundle.to_json()},
        )

    def _typed_placement_refusal(
        *,
        code: str,
        reason: str,
        admission_diagnostic: str | None = None,
        resolved_executor: str | None = None,
        route: str = "refused",
        req_json: dict[str, object] | None = None,
        spec_json: dict[str, object] | None = None,
        artifacts_map: dict[str, str] | None = None,
        state_json: dict[str, object] | None = None,
        placement_json: dict[str, object] | None = None,
        wu_cleanup: dict[str, object] | None = None,
    ) -> dict[str, object]:
        outcome_payload = placement_json or _lane_launch.LaneLaunchOutcome(
            status="refused",
            route=route,
            code=code,
            reason=reason,
            admission_diagnostic=admission_diagnostic,
            executor=resolved_executor,
        ).to_json()
        blocker_info: dict[str, object] = {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"{code}: {reason}",
            "required_human_inputs": (),
        }
        blocked_summary = build_terminal_summary(
            terminal_status="blocked",
            terminal_blocker=blocker_info,
            verification_status="blocked",
            next_action=f"Lane placement refused ({code}: {reason}).",
            artifact_paths=artifacts_map or {},
            work_unit=state_json,
            run_tmp_cleanup=wu_cleanup,
        )
        if artifacts_map and artifacts_map.get("terminal"):
            write_terminal_summary(Path(artifacts_map["terminal"]), blocked_summary)
        return {
            "request": req_json or {},
            "spec": spec_json or {},
            "result": None,
            "state": state_json,
            "terminal_summary": blocked_summary,
            "artifacts": artifacts_map or {},
            "placement": outcome_payload,
        }

    if getattr(assignment, "work_unit_kind", None) == "lane_execute":
        try:
            placement_mode = _lane_launch.lane_placement_mode(config_root=placement_config_root)
        except _PlacementConfigError:
            return _typed_placement_refusal(
                code="sandbox_launch_input_mismatch",
                reason="placement_config_invalid",
                resolved_executor=executor,
            )
        placement_active = placement_mode == "enabled"
    else:
        placement_mode = "disabled"
        placement_active = False
    if placement_active:
        # Guard order BEFORE build_host_request / build_launch_spec / refuse_unwired_executor_spec:
        # 1. jevdrill_adapter refusal (binding §6 E2-3)
        if jevdrill_adapter is not None:
            return _typed_placement_refusal(
                code="sandbox_launch_writer_route_refused",
                reason="jevdrill_adapter_placement_refused",
                resolved_executor=executor,
            )
        # 2. Resolve executor via capability_registry before any reserve or launch
        resolved_executor = (
            executor
            if executor is not None
            else default_executor_for_work_unit(assignment.work_unit_kind, scheduler_assigned=True)
        )
        # agent-harness#2051: a governed run refuses a routed default, never swaps it.
        if (refused := _governed_lane_refusal(resolved_executor)) is not None:
            return refused
        # 3. Refuse unsupported executors before building host specs or reserving
        if resolved_executor not in _lane_launch.SUPPORTED_LANE_EXECUTORS:
            return _typed_placement_refusal(
                code="sandbox_placement_workload_unsupported",
                reason="unsupported_lane_executor",
                resolved_executor=resolved_executor,
            )
    else:
        resolved_executor = executor if executor is not None else "codex"

    selection = resolve_profile_for_executor(action=action, executor=resolved_executor)
    prompt_bundle = build_prompt(
        action,
        roadmap=roadmap,
        phase=assignment.phase,
        plan=plan,
        harness_target=resolved_executor,
        injection_mode_override="context_file" if resolved_executor == "command" else None,
        harness_lane_assignment=assignment,
    )
    try:
        request = build_host_request(
            jevdrill_adapter, build_launch_request, mode="lane", dry_run=dry_run,
            # agent-harness#2051: host preparation may not hand a governed lane a routed or
            # substituted executor.
            executor_check=_host_executor_check(resolved_executor, run_mode=effective_run_mode),
            executor=resolved_executor,
            action=action,
            repo=repo,
            roadmap=roadmap,
            phase=assignment.phase,
            plan=plan,
            model_selection=selection,
            prompt_bundle=prompt_bundle,
            command_adapter=command_adapter,
            harness_lane_assignment=assignment,
            json_output=json_output,
            bypass_approvals=bypass_approvals,
        )
    except GovernedExecutorRefused as exc:
        return _typed_lane_refusal(exc.refusal)
    if jevdrill_adapter is not None:
        selection = request.model_selection
    try:
        spec = build_launch_spec(request)
    except GovernedExecutorRefused as exc:
        # agent-harness#2051: the spec the registered builder returned is routed or
        # substitutes another executor for the selected one.
        return _typed_lane_refusal(exc.refusal)
    is_non_pi_laneexec = placement_active and resolved_executor != "pi"
    if not is_non_pi_laneexec:
        _launcher_module.refuse_unwired_executor_spec(spec, dry_run=dry_run)

    def _held_by_planning(artifacts: Mapping[str, Path]) -> dict[str, object] | None:
        if effective_run_mode != "governed" or dry_run:
            return None
        held = _direct_request_hold(
            repo, roadmap, assignment.phase, plan, action, request, unit_kind=assignment.work_unit_kind,
        )
        if held is None:
            return None
        hold_blocker = _planning_hold_blocker(assignment.phase, held)
        artifact_paths = {key: str(value) for key, value in artifacts.items()}
        return {
            "request": {},
            "spec": {},
            "result": None,
            "state": None,
            "terminal_summary": _persist_terminal_summary(dict(artifacts), build_terminal_summary(
                terminal_status="blocked",
                terminal_blocker=hold_blocker,
                verification_status="blocked",
                next_action=_DIRECT_PLANNING_REMEDY,
                artifact_paths=artifact_paths,
            )),
            "artifacts": artifact_paths,
            "placement": _lane_launch.LaneLaunchOutcome(
                status="refused", route="refused", code=held.reason,
                reason=str(hold_blocker["blocker_summary"]), executor=resolved_executor,
            ).to_json(),
            "governed_planning": _planning_hold_metadata(held),
        }

    # Held before any launch record exists, and checked again before the attempt is recorded.
    if (held_lane := _held_by_planning({})) is not None:
        return held_lane
    artifacts = run_artifacts(repo, assignment.phase, action, 1, spec)
    if action in {"execute", "repair"} and plan is not None and not dry_run:
        artifacts = _record_phase_test_launch(repo, roadmap, plan, artifacts, assignment.phase)
    work_unit_keep_tmp = bool(keep_run_tmp or keep_run_tmp_from_env())
    work_unit_scratch: RunScratchHandle | None = (
        allocate_observed_run_tmp(
            repo,
            artifacts["root"],
            run_id=artifacts["root"].name,
            keep_run_tmp=work_unit_keep_tmp,
        )
        if not dry_run
        else None
    )
    if work_unit_scratch is not None:
        artifacts["tmp"] = work_unit_scratch.tmp_dir
        merge_launch_metadata(artifacts.get("metadata"), {"tmp_dir": str(work_unit_scratch.tmp_dir)})
    if not placement_active and getattr(assignment, "work_unit_kind", None) == "lane_execute":
        merge_launch_metadata(artifacts.get("metadata"), {"route": "interim_local"})
    from .t3_thread_runner import enabled_for as t3_codex_enabled

    work_unit_scratch_finalized = False
    try:
        if (not is_non_pi_laneexec and not spec.available
                and not t3_codex_enabled(spec, dry_run=dry_run)
                and (not dry_run or spec.unavailable_blocker_class is not None)):
            # DFCHROUTE / Consiliency/agent-harness#302: a non-available spec (e.g. the
            # Channel route without a session id, an unset route in CI, or an unmapped Gemini model
            # id) must surface a clean blocked summary BEFORE persisting a `running` work-unit
            # launch state/event, not leave the lane stuck as `running` or raise an opaque
            # ValueError from launch_with_spec.
            blocker: dict[str, object] = {
                "human_required": False,
                "blocker_summary": spec.reason or f"{spec.executor} launch spec is unavailable.",
                "required_human_inputs": (),
            }
            if spec.unavailable_blocker_class:
                blocker["blocker_class"] = spec.unavailable_blocker_class
            wu_cleanup = cleanup_run_tmp(
                work_unit_scratch, succeeded=False, keep_run_tmp=work_unit_keep_tmp
            )
            work_unit_scratch_finalized = True
            blocked_summary = build_terminal_summary(
                terminal_status="blocked",
                terminal_blocker=blocker,
                verification_status="blocked",
                next_action=spec.reason
                or "Resolve the launch prerequisite (e.g. set PHASE_LOOP_CLAUDE_ROUTE) before launching harness lane work.",
                artifact_paths={key: str(value) for key, value in artifacts.items()},
                run_tmp_cleanup=wu_cleanup,
            )
            write_terminal_summary(artifacts.get("terminal"), blocked_summary)
            return {
                "request": request.to_json(),
                "spec": spec.to_json(),
                "result": None,
                "state": None,
                "terminal_summary": blocked_summary,
                "artifacts": {key: str(value) for key, value in artifacts.items()},
            }
        identity = WorkUnitIdentity(
            phase=assignment.phase.upper(),
            kind=assignment.work_unit_kind,
            lane_id=assignment.lane_id,
            attempt=_next_work_unit_attempt(
                load_work_unit_state(repo, roadmap=roadmap),
                assignment.phase.upper(),
                assignment.work_unit_kind,
                assignment.lane_id,
                repo=repo,
                roadmap=roadmap,
            ),
        )
        artifacts_str = {key: str(value) for key, value in artifacts.items()}
        unit_policy: dict[str, object] = {
            "executor": resolved_executor,
            **launched_model_policy(spec),
            "work_unit_kind": assignment.work_unit_kind,
            "harness_lane_assignment": assignment.to_json(),
        }
        precomputed_provenance: dict[str, str] | None = None
        expected_neighbors: tuple[str, ...] | None = None
        if placement_active:
            try:
                scheduler_ctx, precomputed_provenance, expected_neighbors = (
                    _lane_launch.capture_lane_scheduler_context(
                        repo=repo,
                        roadmap=roadmap,
                        plan=plan,
                        assignment=assignment,
                        work_unit_id=identity.work_unit_id,
                        executor=resolved_executor,
                    )
                )
            except _lane_launch.LaneContextError as exc:
                wu_cleanup = cleanup_run_tmp(
                    work_unit_scratch, succeeded=False, keep_run_tmp=work_unit_keep_tmp
                )
                work_unit_scratch_finalized = True
                return _typed_placement_refusal(
                    code=exc.code,
                    reason=exc.reason,
                    admission_diagnostic=exc.diagnostic,
                    resolved_executor=resolved_executor,
                    req_json=request.to_json(),
                    spec_json=spec.to_json(),
                    artifacts_map=artifacts_str,
                    wu_cleanup=wu_cleanup,
                )
            unit_policy["scheduler_context"] = scheduler_ctx
            unit_policy["scheduler_selected_neighbor_unit_ids"] = list(expected_neighbors)

        if (held_lane := _held_by_planning(artifacts)) is not None:
            return held_lane
        if placement_active:
            # The placed attempt keeps the identity its scheduler context was captured with.
            state = launch_work_unit_attempt(
                repo,
                roadmap,
                plan,
                identity,
                policy=unit_policy,
                artifacts=artifacts_str,
                provenance=precomputed_provenance,
            )
        else:
            # agent-harness#2051: allocate the attempt number and write its state and launch
            # event together, under the work-unit admission lock, so overlapping calls for one
            # lane get distinct attempts. The lock is released before the launch.
            with _work_unit_admission_lock(repo):
                identity = replace(identity, attempt=_next_work_unit_attempt(
                    load_work_unit_state(repo, roadmap=roadmap), identity.phase, identity.kind,
                    identity.lane_id, repo=repo, roadmap=roadmap,
                ))
                state = launch_work_unit_attempt(
                    repo,
                    roadmap,
                    plan,
                    identity,
                    policy=unit_policy,
                    artifacts=artifacts_str,
                    provenance=precomputed_provenance,
                )

        def _settle_blocked(reason_text: str) -> WorkUnitState:
            blocked_wu = replace(state, status="blocked", updated_at=utc_now())
            write_work_unit_state(
                repo, blocked_wu, roadmap=roadmap, plan=plan, stamp_provenance=False
            )
            append_work_unit_event(
                repo,
                WorkUnitEventMetadata(
                    identity=identity,
                    status="blocked",
                    event_type="blocked",
                    launch_metadata={"reason": reason_text},
                    artifacts=artifacts_str,
                    heartbeat_path=blocked_wu.heartbeat_path,
                    terminal_summary_path=blocked_wu.terminal_summary_path,
                ),
                roadmap=roadmap,
                plan=plan,
                roadmap_sha256=blocked_wu.roadmap_sha256,
                phase_sha256=blocked_wu.phase_sha256,
                plan_sha256=blocked_wu.plan_sha256,
                stamp_provenance=False,
            )
            return blocked_wu

        if placement_active:
            cancel_ev = (
                placement_cancelled
                if isinstance(placement_cancelled, threading.Event)
                else threading.Event()
            )
            launch_entered = [False]

            try:
                with (
                    run_tmp_context(work_unit_scratch.tmp_dir)
                    if work_unit_scratch is not None
                    else contextlib.nullcontext()
                ):
                    _lane_instructions: str | None = None
                    if resolved_executor != "pi":
                        _delivery_mode = getattr(spec, "delivery_mode", None)
                        _delivery_payload = (
                            prompt_bundle.render_prompt()
                            if _delivery_mode == "prompt_only"
                            else prompt_bundle.render_context()
                        )
                        if (
                            len(_delivery_payload.encode("utf-8"))
                            <= _lane_launch._MAX_INLINE_INSTRUCTIONS_BYTES
                        ):
                            _lane_instructions = _delivery_payload
                        else:
                            _compact_prompt = prompt_bundle.render_prompt()
                            _lane_instructions = (
                                _compact_prompt
                                if len(_compact_prompt.encode("utf-8"))
                                <= _lane_launch._MAX_INLINE_INSTRUCTIONS_BYTES
                                else _delivery_payload
                            )
                    outcome = _lane_launch.place_lane(
                        state,
                        resolved_executor,
                        cancelled=cancel_ev,
                        repo=repo,
                        spec=spec,
                        dry_run=dry_run,
                        log_path=artifacts.get("log"),
                        lifecycle_factory=placement_lifecycle_factory,
                        service_factory=placement_service_factory,
                        pi_launcher=placement_pi_launcher,
                        pi_agent_dir=placement_pi_agent_dir,
                        expected_neighbor_unit_ids=expected_neighbors,
                        config_root=placement_config_root,
                        ttl_s=(
                            placement_ttl_s
                            if placement_ttl_s is not None
                            else _lane_launch.DEFAULT_LANE_TTL_S
                        ),
                        timeout_seconds=(
                            placement_timeout_seconds
                            if placement_timeout_seconds is not None
                            else _lane_launch.DEFAULT_LANE_TIMEOUT_SECONDS
                        ),
                        instructions_text=_lane_instructions,
                        policy_vector=(
                            placement_policy_vector
                            if placement_policy_vector is not None
                            else _lane_launch.DEFAULT_LANE_POLICY_VECTOR
                        ),
                        image_digest=placement_image_digest,
                        pre_exec=placement_pre_exec,
                        withhold=placement_withhold,
                        on_launch_entered=lambda: launch_entered.__setitem__(0, True),
                    )
            except Exception as exc:
                # Settle to blocked ONLY when ownership definitively never transferred;
                # preserve persisted `running` for reconciliation once launch_entered is True.
                if not launch_entered[0]:
                    try:
                        _settle_blocked(f"pre_launch_exception:{type(exc).__name__}")
                    except Exception:
                        pass
                raise

            if outcome.status in {"refused", "failed"}:
                blocked_state = _settle_blocked(
                    outcome.code or outcome.reason or f"placement_{outcome.status}"
                )
                wu_cleanup = cleanup_run_tmp(
                    work_unit_scratch, succeeded=False, keep_run_tmp=work_unit_keep_tmp
                )
                work_unit_scratch_finalized = True
                merge_launch_metadata(
                    artifacts.get("metadata"),
                    {
                        "route": outcome.route,
                        "placement": outcome.to_json(),
                    },
                )
                return _typed_placement_refusal(
                    code=outcome.code or "sandbox_launch_refused",
                    reason=outcome.reason or f"placement_{outcome.status}",
                    admission_diagnostic=outcome.admission_diagnostic,
                    resolved_executor=resolved_executor,
                    route=outcome.route,
                    req_json=request.to_json(),
                    spec_json=spec.to_json(),
                    artifacts_map=artifacts_str,
                    state_json=blocked_state.to_json(),
                    placement_json=outcome.to_json(),
                    wu_cleanup=wu_cleanup,
                )

            # Dispatched or uncertain: ownership transferred or may still hold a live claim.
            # Keep persisted state `running` for reconciliation; post-handoff summary/metrics
            # errors must NEVER overwrite `running` to `blocked`.
            pi_result = outcome.launch_result
            missing_cli = _missing_cli_blocker(pi_result) if pi_result is not None else None
            if missing_cli:
                # Nothing was started, so nothing can close this lane later.
                state = _settle_blocked(EXECUTOR_CLI_MISSING)
                wu_succeeded = False
                next_action_text = str(missing_cli["blocker_summary"])
                term_status = verif_status = "blocked"
            elif outcome.status == "uncertain":
                wu_succeeded = False
                next_action_text = "Reconcile uncertain LaneExec lane launch before retrying."
                term_status = "executing"
                verif_status = "not_run"
            elif pi_result is not None:
                wu_automation = _parsed_child_automation(pi_result, spec)
                wu_status = _phase_status_literal(wu_automation.get("automation_status")) if wu_automation else None
                wu_verif = str(wu_automation.get("automation_verification_status") or "").strip().lower()
                wu_succeeded = (
                    not pi_result.failed
                    and not wu_automation.get("automation_parse_error")
                    and wu_status not in {"blocked", "unknown"}
                    and wu_verif not in {"failed", "blocked", "error"}
                )
                next_action_text = (
                    "Dry-run fake harness lane launch recorded."
                    if dry_run
                    else "Await harness lane closeout."
                )
                term_status = "complete" if dry_run else "executing"
                verif_status = "passed" if dry_run else "not_run"
            else:
                wu_succeeded = True
                if outcome.reason == "dry_run":
                    next_action_text = "Dry-run LaneExec lane placement validated (no reservation or launch)."
                    term_status = "complete"
                    verif_status = "passed"
                else:
                    next_action_text = "Await LaneExec harness lane closeout."
                    term_status = "executing"
                    verif_status = "not_run"

            wu_cleanup = cleanup_run_tmp(
                work_unit_scratch, succeeded=wu_succeeded, keep_run_tmp=work_unit_keep_tmp
            )
            work_unit_scratch_finalized = True
            terminal_summary = build_terminal_summary(
                terminal_status=term_status,
                terminal_blocker=missing_cli,
                verification_status=verif_status,
                next_action=next_action_text,
                artifact_paths=artifacts_str,
                work_unit=state.to_json(),
                run_tmp_cleanup=wu_cleanup,
            )
            terminal_summary = _attach_phase_loop_closeout(
                repo=repo,
                roadmap=roadmap,
                plan=plan,
                phase=assignment.phase,
                terminal_summary=terminal_summary,
                changed_paths=assignment.owned_files,
            )
            write_terminal_summary(artifacts.get("terminal"), terminal_summary)
            metric = build_work_unit_metric(
                repo=repo,
                phase=assignment.phase,
                action=action,
                launch_metadata=merge_launch_metadata(
                    artifacts.get("metadata"),
                    {
                        "harness_lane_assignment": assignment.to_json(),
                        "route": outcome.route,
                        "placement": outcome.to_json(),
                    },
                ),
                launch_result=pi_result,
                terminal_summary=terminal_summary,
                artifact_paths=artifacts_str,
                lane_id=assignment.lane_id,
            )
            append_work_unit_metric(repo, metric)
            terminal_summary = {**terminal_summary, "metric_id": metric.metric_id}
            write_terminal_summary(artifacts.get("terminal"), terminal_summary)
            merge_launch_metadata(
                artifacts.get("metadata"),
                {
                    "metric_id": metric.metric_id,
                    "metrics_artifact": str(phase_loop_metrics_path(repo)),
                    "terminal_summary": terminal_summary,
                    "route": outcome.route,
                    "placement": outcome.to_json(),
                    **({"run_tmp_cleanup": wu_cleanup} if wu_cleanup else {}),
                },
            )
            return {
                "request": request.to_json(),
                "spec": spec.to_json(),
                "result": (
                    pi_result.event_metadata()
                    if pi_result is not None
                    else outcome.to_json()
                ),
                "state": state.to_json(),
                "terminal_summary": terminal_summary,
                "artifacts": artifacts_str,
                "placement": outcome.to_json(),
            }

        with (
            run_tmp_context(work_unit_scratch.tmp_dir)
            if work_unit_scratch is not None
            else contextlib.nullcontext()
        ):
            result = launch_jevdrill(jevdrill_adapter, launch_with_spec, spec, run_mode=effective_run_mode,
                                    dry_run=dry_run, log_path=artifacts.get("log"))
        wu_automation = _parsed_child_automation(result, spec)
        wu_status = _phase_status_literal(wu_automation.get("automation_status")) if wu_automation else None
        wu_verif = str(wu_automation.get("automation_verification_status") or "").strip().lower()
        wu_succeeded = (
            not result.failed
            and not wu_automation.get("automation_parse_error")
            and wu_status not in {"blocked", "unknown"}
            and wu_verif not in {"failed", "blocked", "error"}
        )
        wu_cleanup = cleanup_run_tmp(
            work_unit_scratch, succeeded=wu_succeeded, keep_run_tmp=work_unit_keep_tmp
        )
        work_unit_scratch_finalized = True
        missing_cli = _missing_cli_blocker(result) or _agent_view_blocker(result, assignment.phase)
        if missing_cli:
            state = _settle_blocked(result.unavailable_reason or "agent_view_blocked")
        terminal_summary = build_terminal_summary(
            terminal_status="blocked" if missing_cli else "complete" if dry_run else "executing",
            terminal_blocker=missing_cli,
            verification_status="blocked" if missing_cli else "passed" if dry_run else "not_run",
            next_action=str(missing_cli["blocker_summary"]) if missing_cli
            else "Dry-run fake harness lane launch recorded." if dry_run else "Await harness lane closeout.",
            artifact_paths=artifacts_str,
            work_unit=state.to_json(),
            run_tmp_cleanup=wu_cleanup,
        )
        terminal_summary = _attach_phase_loop_closeout(
            repo=repo,
            roadmap=roadmap,
            plan=plan,
            phase=assignment.phase,
            terminal_summary=terminal_summary,
            changed_paths=assignment.owned_files,
        )
        write_terminal_summary(artifacts.get("terminal"), terminal_summary)
        metric = build_work_unit_metric(
            repo=repo,
            phase=assignment.phase,
            action=action,
            launch_metadata=merge_launch_metadata(artifacts.get("metadata"), {"harness_lane_assignment": assignment.to_json()}),
            launch_result=result,
            terminal_summary=terminal_summary,
            artifact_paths=artifacts_str,
            lane_id=assignment.lane_id,
        )
        append_work_unit_metric(repo, metric)
        terminal_summary = {**terminal_summary, "metric_id": metric.metric_id}
        write_terminal_summary(artifacts.get("terminal"), terminal_summary)
        merge_launch_metadata(
            artifacts.get("metadata"),
            {
                "metric_id": metric.metric_id,
                "metrics_artifact": str(phase_loop_metrics_path(repo)),
                "terminal_summary": terminal_summary,
                **({"run_tmp_cleanup": wu_cleanup} if wu_cleanup else {}),
            },
        )
        return {
            "request": request.to_json(),
            "spec": spec.to_json(),
            "result": result.event_metadata(),
            "state": state.to_json(),
            "terminal_summary": terminal_summary,
            "artifacts": artifacts_str,
        }
    finally:
        if work_unit_scratch is not None and not work_unit_scratch_finalized:
            cleanup_run_tmp(
                work_unit_scratch, succeeded=False, keep_run_tmp=work_unit_keep_tmp
            )


def reduce_harness_lane_closeout(
    repo: Path,
    roadmap: Path,
    assignment: HarnessLaneAssignment,
    *,
    identity: WorkUnitIdentity | None = None,
    attempt: int | None = None,
    status: str = "complete",
    verification_status: str = "passed",
) -> WorkUnitState:
    if identity is None:
        phase_upper = assignment.phase.upper()
        if attempt is None:
            existing = load_work_unit_state(repo, roadmap=roadmap)
            matching = [
                wu
                for wu in existing.values()
                if wu.identity.phase.upper() == phase_upper
                and wu.identity.kind == assignment.work_unit_kind
                and wu.identity.lane_id == assignment.lane_id
            ]
            if matching:
                active_matching = [wu for wu in matching if wu.status not in {"complete", "superseded"}]
                chosen = max(active_matching or matching, key=lambda wu: wu.identity.attempt)
                attempt = chosen.identity.attempt
            else:
                attempt = 1
        identity = WorkUnitIdentity(
            phase=phase_upper,
            kind=assignment.work_unit_kind,
            lane_id=assignment.lane_id,
            attempt=attempt,
        )
    return record_work_unit_closeout(
        repo,
        roadmap,
        WorkUnitCloseout(
            identity=identity,
            status=status,
            closeout_summary={
                "verification_status": verification_status,
                "harness_lane_assignment": assignment.to_json(),
            },
        ),
    )


def record_work_unit_closeout(repo: Path, roadmap: Path, closeout: WorkUnitCloseout) -> WorkUnitState:
    closeout_summary = closeout.closeout_summary or closeout.automation
    plan_path = _plan_from_work_unit_state(repo, closeout, roadmap)
    existing = load_work_unit_state(repo, roadmap=roadmap).get(closeout.identity.work_unit_id)
    # Observed attempts carry the pre-child context. Legacy logical work-unit
    # records have no such reference and keep their historical reduction.
    if plan_path is not None and existing is not None and closeout.status == "complete":
        from .phase_test_outcomes import AttributionError, ContextArtifacts, _failure, stored_phase_context
        unit_artifacts = {key: Path(value) for key, value in existing.artifacts.items()}
        root = unit_artifacts.get("root")
        try:
            context = stored_phase_context(repo, closeout.identity.phase, roadmap)
        except AttributionError as exc:
            context = _failure(exc)
        if context is not None:
            if root is None:
                unit_artifacts = _work_unit_phase_artifacts(repo, roadmap, plan_path, closeout.identity.phase)
                existing = replace(existing, artifacts={k: str(v) for k, v in unit_artifacts.items()})
            else:
                unit_artifacts = ContextArtifacts(unit_artifacts, context)
            verification = _run_execute_verification(
                repo=repo, roadmap=roadmap, plan=plan_path, artifacts=unit_artifacts,
                phase_alias=closeout.identity.phase,
            )
            closeout_summary = {**closeout_summary, "runner_verification": verification}
            merge_launch_metadata(unit_artifacts.get("metadata"), {"runner_verification": verification})
            if _runner_verification_fails_closed(verification):
                closeout = replace(closeout, status="blocked", verification_status="blocked", human_required=False,
                    blocker_class="repeated_verification_failure", blocker_summary=str(verification.get("blocker_summary", verification.get("code"))))
    if plan_path is not None:
        closeout_summary = dict(closeout_summary)
        terminal_summary = closeout.terminal_summary or closeout_summary.get("terminal_summary") or {}
        attached = _attach_phase_loop_closeout(
            repo=repo,
            roadmap=roadmap,
            plan=plan_path,
            phase=closeout.identity.phase,
            terminal_summary=dict(terminal_summary) if isinstance(terminal_summary, dict) else {},
            automation=closeout.automation,
            blocker=closeout_summary.get("blocker") if isinstance(closeout_summary.get("blocker"), dict) else None,
            work_unit_closeout=closeout,
        )
        if attached.get("phase_loop_closeout"):
            closeout_summary["phase_loop_closeout"] = attached["phase_loop_closeout"]
    has_launch_provenance = existing is not None and bool(existing.phase_sha256 or existing.plan_sha256)
    carried_roadmap_sha = existing.roadmap_sha256 if has_launch_provenance else None
    carried_phase_sha = existing.phase_sha256 if has_launch_provenance else None
    carried_plan_sha = existing.plan_sha256 if has_launch_provenance else None
    carried_prov_status = existing.provenance_status if has_launch_provenance else "legacy_unprovenanced"
    state = WorkUnitState(
        identity=closeout.identity,
        status=closeout.status,
        created_at=existing.created_at if existing else utc_now(),
        updated_at=utc_now(),
        parent_phase_event_id=existing.parent_phase_event_id if existing else None,
        policy=existing.policy if existing else {},
        artifacts=existing.artifacts if existing else {},
        heartbeat_path=existing.heartbeat_path if existing else None,
        terminal_summary_path=existing.terminal_summary_path if existing else None,
        closeout_summary=closeout_summary,
        retry_of=existing.retry_of if existing else None,
        superseded_by=existing.superseded_by if existing else None,
        blocker=(
            {
                "human_required": closeout.human_required,
                "blocker_class": closeout.blocker_class,
                "blocker_summary": closeout.blocker_summary,
                "required_human_inputs": closeout.required_human_inputs,
            }
            if closeout.human_required or closeout.blocker_class or closeout.blocker_summary
            else None
        ),
        human_required=closeout.human_required,
        roadmap_sha256=carried_roadmap_sha,
        phase_sha256=carried_phase_sha,
        plan_sha256=carried_plan_sha,
        provenance_status=carried_prov_status,
    )
    write_work_unit_state(repo, state, roadmap=roadmap, stamp_provenance=False)
    append_work_unit_event(
        repo,
        WorkUnitEventMetadata(
            identity=closeout.identity,
            status=closeout.status,
            event_type="closeout",
            closeout_summary=closeout_summary,
            blocker=state.blocker,
        ),
        roadmap=roadmap,
        roadmap_sha256=carried_roadmap_sha,
        phase_sha256=carried_phase_sha,
        plan_sha256=carried_plan_sha,
        stamp_provenance=False,
    )
    return state


def supersede_work_unit_attempt(
    repo: Path,
    roadmap: Path,
    state: WorkUnitState,
    next_identity: WorkUnitIdentity,
) -> WorkUnitState:
    superseded = state.with_status("superseded", superseded_by=next_identity.work_unit_id)
    write_work_unit_state(repo, superseded, roadmap=roadmap, stamp_provenance=False)
    append_work_unit_event(
        repo,
        WorkUnitEventMetadata(
            identity=state.identity,
            status="superseded",
            event_type="supersede",
            superseded_by=next_identity.work_unit_id,
        ),
        roadmap=roadmap,
        roadmap_sha256=state.roadmap_sha256,
        phase_sha256=state.phase_sha256,
        plan_sha256=state.plan_sha256,
        stamp_provenance=False,
    )
    return superseded


@_in_run_mode_scope(lambda args: checked_run_mode(args["run_mode"]))
def resume_work_units(
    repo: Path,
    roadmap: Path,
    plan: Path,
    phase: str,
    *,
    stale_heartbeat_seconds: int = 1800,
    run_mode: str | None = None,
) -> WorkUnitState | None:
    """``run_mode`` (agent-harness#2051): ``"autonomous"`` or ``"governed"``; any other value
    is a ``ValueError``. ``None`` takes the enclosing run's mode when called inside one, else
    ``PHASE_LOOP_RUN_MODE``, else autonomous. A governed run refuses to relaunch an attempt
    whose recorded executor is routed (``GovernedExecutorRefused``, a ``ValueError``)
    before anything is superseded or written. A governed execution retry without a
    matching plan approval raises ``ReviewHold`` at the same boundary."""
    existing = trusted_work_unit_state_for_phase(repo, phase, roadmap=roadmap, plan=plan)
    active = [
        state
        for state in existing.values()
        if state.identity.phase == phase.upper() and state.status in {"running", "blocked", "awaiting-closeout"}
    ]
    human_blocker = next((state for state in active if state.status == "blocked" and state.human_required), None)
    if human_blocker is not None:
        return human_blocker
    for state in sorted(active, key=lambda item: item.updated_at, reverse=True):
        if state.status == "running" and (
            (isinstance(state.policy, dict) and state.policy.get("reconciliation_required") is True)
            or not _work_unit_heartbeat_is_stale(state, stale_heartbeat_seconds)
        ):
            return state
        if state.status in {"running", "blocked"}:
            # agent-harness#2051: the recorded executor is re-selected for the retry; a
            # governed run refuses a routed one before superseding or relaunching anything.
            refusal = governed_executor_refusal(
                state.policy.get("executor") if isinstance(state.policy, dict) else None,
                run_mode=active_run_mode(),  # resolved once by the ``_in_run_mode_scope`` wrapper
            )
            if refusal is not None:
                raise GovernedExecutorRefused(refusal)
            if active_run_mode() == "governed" and state.identity.kind in _PLAN_EXECUTING_UNITS:
                held = _direct_launch_plan_hold(repo, roadmap, state.identity.phase, selected=plan, effective=plan)
                if held is not None:
                    raise ReviewHold(held)
            next_identity = WorkUnitIdentity(
                phase=state.identity.phase,
                kind=state.identity.kind,
                lane_id=state.identity.lane_id,
                attempt=_next_work_unit_attempt(
                    existing,
                    state.identity.phase,
                    state.identity.kind,
                    state.identity.lane_id,
                    repo=repo,
                    roadmap=roadmap,
                ),
            )
            supersede_work_unit_attempt(repo, roadmap, state, next_identity)
            retry_artifacts = dict(state.artifacts)
            if state.heartbeat_path and "heartbeat" not in retry_artifacts:
                retry_artifacts["heartbeat"] = state.heartbeat_path
            if state.terminal_summary_path and "terminal" not in retry_artifacts:
                retry_artifacts["terminal"] = state.terminal_summary_path
            return launch_work_unit_attempt(
                repo,
                roadmap,
                plan,
                next_identity,
                policy=state.policy,
                artifacts=retry_artifacts,
                retry_of=state.work_unit_id,
            )
    return select_next_work_unit(repo, plan, phase, roadmap=roadmap)


def _next_work_unit_attempt(
    existing: dict[str, WorkUnitState],
    phase: str,
    kind: str,
    lane_id: str,
    *,
    repo: Path | None = None,
    roadmap: Path | None = None,
) -> int:
    phase_upper = phase.upper()
    attempts = [
        state.identity.attempt
        for state in existing.values()
        if state.identity.phase.upper() == phase_upper and state.identity.kind == kind and state.identity.lane_id == lane_id
    ]
    if repo is not None:
        snapshot = load_state(repo)
        if snapshot is not None and snapshot.work_units:
            include_snapshot = (
                True
                if roadmap is None
                else work_unit_roadmap_matches(snapshot.repo, snapshot.roadmap, repo, roadmap)[0]
            )
            if include_snapshot:
                for raw_value in snapshot.work_units.values():
                    if not isinstance(raw_value, dict):
                        continue
                    try:
                        rec = WorkUnitState.from_json(raw_value)
                    except (KeyError, TypeError, ValueError):
                        continue
                    if (
                        rec.identity.phase.upper() == phase_upper
                        and rec.identity.kind == kind
                        and rec.identity.lane_id == lane_id
                    ):
                        attempts.append(rec.identity.attempt)
        for event in read_work_unit_events(repo):
            if roadmap is not None and not work_unit_roadmap_matches(
                event.get("repo"),
                event.get("roadmap"),
                repo,
                roadmap,
            )[0]:
                continue
            wu_payload = event.get("work_unit")
            if not isinstance(wu_payload, dict):
                meta = event.get("metadata")
                wu_payload = meta.get("work_unit") if isinstance(meta, dict) else None
            if not isinstance(wu_payload, dict):
                continue
            try:
                identity = WorkUnitIdentity.from_json(wu_payload)
            except (KeyError, TypeError, ValueError):
                continue
            if (
                identity.phase.upper() == phase_upper
                and identity.kind == kind
                and identity.lane_id == lane_id
            ):
                attempts.append(identity.attempt)
    return (max(attempts) + 1) if attempts else 1


def _work_unit_heartbeat_is_stale(state: WorkUnitState, stale_heartbeat_seconds: int) -> bool:
    if not state.heartbeat_path:
        return True
    heartbeat = Path(state.heartbeat_path)
    if not heartbeat.exists():
        return True
    try:
        mtime = heartbeat.stat().st_mtime
    except OSError:
        return True
    import time

    return (time.time() - mtime) >= stale_heartbeat_seconds


def detect_stuck_loop(
    repo: Path,
    roadmap: Path,
    alias: str,
    max_iterations: int = 5,
    max_minutes: int = 30,
) -> dict[str, object] | None:
    """Detect a stuck plan↔execute ping-pong loop for the named phase.

    Reads the events.jsonl ledger for the named alias and looks for the
    pattern: repeated `(action=run, status=executing)` events without any
    intervening `complete` or `blocked` terminal status, AND either:

    - iteration count exceeds `max_iterations`, OR
    - elapsed time between the first such event and now exceeds
      `max_minutes`.

    Returns a metadata dict (suitable for embedding in a blocker payload)
    when stuck-loop detected, or None when the phase is progressing normally.
    """
    from datetime import datetime, timezone, timedelta

    # Read recent events for this alias
    executing_events: list[dict[str, object]] = []
    for event in read_events(repo):
        if event.get("phase") != alias:
            continue
        if Path(str(event.get("roadmap", ""))).resolve() != roadmap.resolve():
            continue
        action = event.get("action")
        status = event.get("status")
        # Any complete/blocked terminal resets the streak
        if status in {"complete", "blocked"}:
            executing_events.clear()
            continue
        # Only count run/executing events as part of the stuck streak
        if action == "run" and status == "executing":
            executing_events.append(event)

    if len(executing_events) < max_iterations:
        # Also check time-based ceiling
        if not executing_events:
            return None
        try:
            first_ts = datetime.fromisoformat(str(executing_events[0].get("timestamp", "")).rstrip("Z").replace("Z", "+00:00"))
            if first_ts.tzinfo is None:
                first_ts = first_ts.replace(tzinfo=timezone.utc)
            elapsed = datetime.now(timezone.utc) - first_ts
            if elapsed < timedelta(minutes=max_minutes):
                return None
            trigger = "time_ceiling"
            elapsed_minutes = int(elapsed.total_seconds() // 60)
        except (ValueError, TypeError):
            return None
    else:
        trigger = "iteration_cap"
        try:
            first_ts = datetime.fromisoformat(str(executing_events[0].get("timestamp", "")).rstrip("Z").replace("Z", "+00:00"))
            if first_ts.tzinfo is None:
                first_ts = first_ts.replace(tzinfo=timezone.utc)
            elapsed_minutes = int((datetime.now(timezone.utc) - first_ts).total_seconds() // 60)
        except (ValueError, TypeError):
            elapsed_minutes = -1

    return {
        "trigger": trigger,
        "iteration_count": len(executing_events),
        "iteration_cap": max_iterations,
        "elapsed_minutes": elapsed_minutes,
        "minutes_ceiling": max_minutes,
        "first_executing_timestamp": str(executing_events[0].get("timestamp", "")),
        "latest_executing_timestamp": str(executing_events[-1].get("timestamp", "")),
        "phase": alias,
    }


def _select_ready_phase(repo: Path, roadmap: Path, classifications: dict[str, str], phase: str | None = None) -> str | None:
    phases = [p.upper() for p in parse_roadmap_phases(roadmap)]
    if phase:
        return phase.upper()
    blocked = next((p for p in phases if classifications.get(p) == "blocked"), None)
    if blocked:
        return blocked
    awaiting_closeout = next((p for p in phases if classifications.get(p) == "awaiting_phase_closeout"), None)
    if awaiting_closeout:
        return awaiting_closeout
    return next((p for p in phases if classifications.get(p) != "complete"), None)


def _dependency_complete_waves(
    roadmap: Path,
    waves: tuple[tuple[str, ...], ...],
    classifications: dict[str, str],
) -> tuple[tuple[str, ...], ...]:
    """Drop from each of ``iter_waves``'s waves the phases that have a direct or
    indirect dependency which is not ``complete``. Any other status, or none, holds
    the dependent back. With no blocked phase, the first unfinished wave is unchanged."""
    aliases = tuple(alias for wave in waves for alias in wave)
    dependencies = _roadmap_phase_dependencies(roadmap.read_text(encoding="utf-8"), aliases)
    complete: set[str] = set()
    filtered: list[tuple[str, ...]] = []
    for wave in waves:
        kept = tuple(alias for alias in wave if dependencies[alias] <= complete)
        complete.update(alias for alias in kept if classifications.get(alias) == "complete")
        filtered.append(kept)
    return tuple(filtered)


def _relocate_under(worktree: Path, repo: Path, path: Path) -> Path:
    """Map a main-repo path to its equivalent inside ``worktree`` for the child's
    launch request. Falls back to the original path when ``path`` is not under
    ``repo`` (e.g. a roadmap passed by an absolute path outside the repo root) so
    concurrent dispatch degrades gracefully instead of raising ``ValueError``."""
    try:
        return worktree / path.resolve().relative_to(repo.resolve())
    except ValueError:
        return path


def _select_parallel_dispatch_phase(
    waves: tuple[tuple[str, ...], ...],
    classifications: dict[str, str],
    phase: str | None = None,
) -> str | None:
    if phase:
        # NEW-BUG: honor an explicit --phase on the concurrent (coordinator-waves)
        # path exactly as the serial path does (_select_ready_phase). Previously the
        # explicit phase was dropped here, so wave order picked the phase and a
        # fully-blocked earlier wave halted the loop even when the operator asked for
        # a ready independent phase in a later wave. Only dispatch it if it belongs to
        # the wave structure; otherwise there is nothing for this scheduler to run.
        target = phase.upper()
        return target if any(target in wave for wave in waves) else None
    for wave in waves:
        if any(classifications.get(alias) not in {"complete", "blocked"} for alias in wave):
            return next(
                (
                    alias
                    for alias in wave
                    if classifications.get(alias) != "complete" and classifications.get(alias) != "blocked"
                ),
                None,
            )
        if any(classifications.get(alias) == "blocked" for alias in wave):
            return None
    return None


def _coordinator_wave_for_alias(waves: tuple[tuple[str, ...], ...], alias: str) -> tuple[int, tuple[str, ...]] | None:
    for index, wave in enumerate(waves):
        if alias in wave:
            return index, wave
    return None


def _parallel_wave_terminal(wave: tuple[str, ...], classifications: dict[str, str]) -> bool:
    return all(classifications.get(alias) in {"complete", "blocked"} for alias in wave)


def _append_coordinator_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    action: str,
    status: str,
    selection,
    metadata: dict[str, object],
    provenance: dict[str, object] | None = None,
) -> None:
    # #83: callers that emit AFTER a branchgov switch (e.g. branch_switched) pass
    # a provenance captured before the switch — the roadmap file may be gone, so
    # recomputing event_provenance here would crash FileNotFoundError.
    if provenance is None:
        provenance = event_provenance(roadmap, phase)
    coordinator_metadata = {"coordinator": metadata}
    if action == "coordinator.concurrent_parent_reduction" and "staged_artifacts" in metadata:
        coordinator_metadata["staged_artifacts"] = metadata["staged_artifacts"]
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action=action,
            status=status if status in PHASE_STATUSES else "unknown",
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            # model-routing-v1 P4: attach the metadata-only route record only once
            # the selection is post-resolution (model_class set). Pre-resolution
            # coordinator events would otherwise carry a null model_class — the
            # headline field — exactly where the route record is meant to annotate
            # the routed tier (code-review finding, verified).
            metadata=(
                with_route_log(coordinator_metadata, selection)
                if getattr(selection, "model_class", None) is not None
                else coordinator_metadata
            ),
            **provenance,
        ),
    )


def _launch_event_metadata(
    result: LaunchResult,
    artifacts: dict[str, Path],
    *,
    request,
    spec,
    status_after_launch: str,
    event_blocker: dict | None,
    child_automation: dict[str, object],
    completion_dirty_paths: list[str],
    plan_dirty_paths: list[str],
    incomplete_execute_dirty_paths: list[str],
    dirty_summary: dict[str, object],
    missing_plan_after_planning: dict[str, object] | None = None,
    execution_policy: dict[str, object] | None = None,
    run_tmp_cleanup: Mapping[str, object] | None = None,
) -> dict:
    artifact_paths = {key: str(value) for key, value in artifacts.items()} if artifacts else {}
    metadata = {
        "launch": result.event_metadata(),
        "launch_request": request.to_json(),
        "launch_spec": spec.to_json(),
    }
    if child_automation:
        metadata["child_automation"] = child_automation
    if request.dispatch_decision is not None:
        metadata["dispatch_decision"] = request.dispatch_decision.to_json()
        metadata["dispatch_summary"] = describe_dispatch_decision(request.dispatch_decision)
    if execution_policy is not None:
        metadata["execution_policy"] = execution_policy
    if artifact_paths:
        metadata["artifacts"] = artifact_paths
        task_ledger = _task_ledger_event_metadata(
            artifacts,
            status_after_launch=status_after_launch,
            event_blocker=event_blocker,
        )
        if task_ledger:
            metadata["task_ledger"] = task_ledger
    if missing_plan_after_planning:
        metadata["missing_plan_after_planning"] = missing_plan_after_planning
    if completion_dirty_paths:
        metadata["completion_dirty_worktree"] = {
            "reason": "complete_status_with_dirty_worktree",
            "terminal_status": "complete",
            "dirty_paths": completion_dirty_paths,
            **dirty_summary,
        }
    if plan_dirty_paths:
        metadata["plan_dirty_worktree"] = {
            "reason": "plan_status_with_dirty_worktree",
            "terminal_status": "planned",
            "dirty_paths": plan_dirty_paths,
            **dirty_summary,
        }
    if incomplete_execute_dirty_paths:
        metadata["incomplete_execute_dirty_worktree"] = {
            "reason": "execute_status_without_completion_with_dirty_worktree",
            "terminal_status": "executed",
            "dirty_paths": incomplete_execute_dirty_paths,
            **dirty_summary,
        }
    terminal_status = "complete" if completion_dirty_paths else status_after_launch
    if plan_dirty_paths:
        terminal_status = "planned"
    if incomplete_execute_dirty_paths:
        terminal_status = "executed"
    verification_status = _terminal_verification_status(terminal_status, event_blocker)
    terminal_blocker = event_blocker
    next_action = _terminal_next_action(terminal_status, event_blocker, dirty_summary)
    child_baml_closeout = child_automation.get("native_closeout_payload") if isinstance(child_automation, dict) else None
    if not isinstance(child_baml_closeout, dict):
        child_baml_closeout = None
    extraction_failure = (
        child_automation.get("native_closeout_extraction_failure") if isinstance(child_automation, dict) else None
    )
    if not isinstance(extraction_failure, dict) and child_baml_closeout is None:
        extraction_failure = _native_closeout_extraction_failure(result, spec)
    terminal_summary = build_terminal_summary(
            terminal_status=terminal_status,
            terminal_blocker=terminal_blocker,
            verification_status=verification_status,
            next_action=next_action,
            dirty_paths=dirty_summary.get("dirty_paths", completion_dirty_paths or plan_dirty_paths or incomplete_execute_dirty_paths),
            phase_owned_dirty=bool(dirty_summary.get("phase_owned_dirty", False)),
            phase_owned_dirty_paths=dirty_summary.get("phase_owned_dirty_paths", ()),
            previous_phase_owned_paths=dirty_summary.get("previous_phase_owned_paths", ()),
            unowned_dirty_paths=dirty_summary.get("unowned_dirty_paths", ()),
            pre_existing_dirty_paths=dirty_summary.get("pre_existing_dirty_paths", ()),
            artifact_paths=artifact_paths,
            child_baml_closeout=child_baml_closeout,
            extraction_failure=extraction_failure,
            run_tmp_cleanup=run_tmp_cleanup,
        )
    terminal_summary = _attach_phase_loop_closeout(
        repo=Path(str(request.repo)),
        roadmap=Path(str(request.roadmap)),
        plan=Path(str(request.plan)) if request.plan is not None else None,
        phase=str(request.phase or ""),
        terminal_summary=terminal_summary,
        automation=child_automation,
        blocker=terminal_blocker,
        access_attempts=tuple(terminal_blocker.get("access_attempts", ())) if isinstance(terminal_blocker, dict) else (),
    )
    metadata["terminal_summary"] = _persist_terminal_summary(
        artifacts,
        terminal_summary,
        child_baml_closeout=child_baml_closeout,
        extraction_failure=extraction_failure,
    )
    metadata["terminal_summary"] = _attach_work_unit_metric(
        repo=Path(str(request.repo)),
        phase=str(request.phase or ""),
        action=str(request.action),
        artifacts=artifacts,
        request=request,
        result=result,
        terminal_summary=metadata["terminal_summary"],
    )
    metadata["launch"] = result.event_metadata()
    if metadata["terminal_summary"].get("metric_id"):
        metadata["launch"]["metric_id"] = metadata["terminal_summary"]["metric_id"]
    if run_tmp_cleanup:
        metadata["run_tmp_cleanup"] = dict(run_tmp_cleanup)
    return metadata


def _verification_enforcement_mode() -> str:
    """Execute-preflight posture. Unset -> ``warn`` (unchanged; see G-6)."""
    from .closeout_validation import verify_enforce_mode

    return verify_enforce_mode(default="warn")


def _runner_verification_fails_closed(runner_verification: dict[str, object] | None) -> bool:
    """Decide whether a runner-owned verification result must block closeout.

    A failing check on a new attempt's receipt blocks under every posture,
    including integrity failures that make its saved attribution unverifiable
    (owner decision). Legacy receipts' softer evidence-integrity findings follow
    ``PHASE_LOOP_VERIFY_ENFORCE``. A nonzero suite/command exit always blocks
    (agent-harness#219(b-i)).
    """
    if not runner_verification or runner_verification.get("ok", False):
        return False
    validation = runner_verification.get("validation")
    code = validation.get("code") if isinstance(validation, dict) else runner_verification.get("code")
    from .phase_test_outcomes import REFUSALS
    if code == "nonzero_exit" or code in REFUSALS:
        return True
    attribution = runner_verification.get("phase_test_attribution")
    if isinstance(attribution, dict) and (attribution.get("code") in REFUSALS or attribution.get("disposition") in {"outcome_proven", "not_applicable", "refused"}):
        # The primary integrity/extension code keeps precedence, but a failed
        # new receipt cannot reuse its saved attribution success under warn.
        return True
    return _verification_enforcement_mode() == "hard"


def _roadmap_dispatch_holds(roadmap_text: str) -> dict[str, list[str]]:
    """GOVLEAN amendment (2026-08-13): parse ``**Dispatch holds**`` declarations.

    A phase section may declare holds on OTHER phases — the new-phase-side encoding
    of a ratified execution gate that the roadmap grammar cannot express as a
    forward dependency (append-mode forbids editing existing phases). Returns a map
    of held-phase alias -> holder aliases.
    """
    holds: dict[str, list[str]] = {}
    for m in re.finditer(
        r"(?ms)^### Phase \d+[^\n]*\(([A-Za-z0-9]+)\)\n(.*?)(?=^### Phase |\Z)",
        roadmap_text,
    ):
        holder, body = m.group(1).upper(), m.group(2)
        fm = re.search(r"(?ms)^\*\*Dispatch holds\*\*\n(.*?)(?=^\*\*|\Z)", body)
        if not fm:
            continue
        for line in fm.group(1).splitlines():
            lm = re.match(r"^- ([A-Za-z0-9]+)\b", line.strip())
            if lm:
                holds.setdefault(lm.group(1).upper(), []).append(holder)
    return holds


def _phase_recorded_completed(repo: Path, roadmap: Path, alias: str) -> bool:
    """True iff plans/manifest.json records the phase entry (``<vN>-<ALIAS>``) completed.

    Unreadable/absent manifest or entry counts as NOT completed — for a dispatch
    hold that is the fail-closed direction.
    """
    ver = re.search(r"phase-plans-(v\d+)", roadmap.name)
    slug = (f"{ver.group(1)}-{alias}" if ver else alias).upper()
    try:
        data = _loads_strict_json((repo / "plans" / "manifest.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    entries = data if isinstance(data, list) else (data.get("entries") or data.get("plans") or [])
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("slug", "")).upper() == slug:
            return str(entry.get("status", "")).lower() == "completed"
    return False


def _dispatch_hold_blocker(repo: Path, roadmap: Path, plan: Path) -> dict[str, object] | None:
    """GOVLEAN amendment (2026-08-13, panel-ratified r2/r3): machine-enforced hold.

    Fails plan dispatch closed BY DEFAULT — independent of
    ``PHASE_LOOP_ACCEPTANCE_ENFORCE`` — when the live roadmap declares a
    ``**Dispatch holds**`` on the plan's phase and the holding phase is not yet
    recorded completed. Explicit recovery bypass: ``PHASE_LOOP_ALLOW_HELD_DISPATCH=1``.
    """
    if os.environ.get("PHASE_LOOP_ALLOW_HELD_DISPATCH", "").strip() == "1":
        return None
    from . import discovery as _discovery

    alias = str(_discovery.plan_metadata(plan).get("phase", "")).upper()
    if not alias:
        return None
    holds = _roadmap_dispatch_holds(roadmap.read_text(encoding="utf-8"))
    for holder in holds.get(alias, ()):  # empty when the phase is not held
        if not _phase_recorded_completed(repo, roadmap, holder):
            return {
                "human_required": False,
                "blocker_class": "contract_bug",
                "blocker_summary": (
                    f"Dispatch-hold guard: the roadmap holds {alias} dispatch until "
                    f"phase {holder} is recorded completed in plans/manifest.json; "
                    f"complete {holder} first (or set PHASE_LOOP_ALLOW_HELD_DISPATCH=1 "
                    "to bypass for recovery)."
                ),
                "required_human_inputs": (),
                "access_attempts": (),
            }
    return None


def _execute_goal_coverage_preflight(repo: Path, roadmap: Path, plan: Path) -> dict[str, object] | None:
    """agent-harness#211: warn-default goal-coverage preflight.

    Decidably checks that the plan's ``## Acceptance Criteria`` items reference every
    ``EC-<ALIAS>-<N>`` goal ID declared by the anchored roadmap phase. A gap (a
    forgotten goal or a dangling ref) is a non-blocking stderr advisory by default
    (autonomy-first); it BLOCKS only under ``PHASE_LOOP_ACCEPTANCE_ENFORCE=block``
    (``contract_bug``, never ``human_required``). A phase with no EC-IDs is
    ``not_applicable`` (legacy, no gate). Guarded so it can never take down run_loop.
    An audit crash fails CLOSED under enforcement, open otherwise."""
    enforce_block = os.environ.get("PHASE_LOOP_ACCEPTANCE_ENFORCE", "").strip().lower() == "block"
    # GOVLEAN amendment (2026-08-13): machine-readable dispatch holds run FIRST — the
    # hold is independent of goal coverage and must fire even for legacy plans. An
    # audit crash here fails OPEN (blast-radius bound: a parser bug must not block
    # every dispatch); a successfully parsed hold with an incomplete holder fails
    # CLOSED, including when the manifest itself is unreadable.
    try:
        _hold = _dispatch_hold_blocker(repo, roadmap, plan)
    except Exception as _hold_exc:  # pragma: no cover - defensive bound
        print(f"phase-loop: dispatch-hold audit errored ({_hold_exc})", file=sys.stderr)
        _hold = None
    if _hold is not None:
        return _hold
    try:
        from .goal_coverage import extract_acceptance_contracts, check_acceptance_falsifiers
        contracts = extract_acceptance_contracts(plan)
        falsifier_res = check_acceptance_falsifiers(contracts)
        # No acceptance items is a legacy/no-goal shape, not an invalid
        # falsifier claim.  Its non-vacuous enforcement is handled below by the
        # goal-coverage result, while the default path remains advisory.
        if contracts and not falsifier_res.get("valid", True):
            reason = falsifier_res.get("reason", "acceptance_falsifier_contract_invalid")
            return {
                "human_required": False,
                "blocker_class": "contract_bug",
                "blocker_summary": f"Acceptance falsifier contract failed: {reason}",
                "required_human_inputs": (),
                "access_attempts": (),
            }
    except Exception as _falsifier_exc:
        return {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"Acceptance falsifier contract errored: {_falsifier_exc}",
            "required_human_inputs": (),
            "access_attempts": (),
        }

    try:
        from .goal_coverage import check_goal_coverage

        result = check_goal_coverage(repo, plan, roadmap)
    except Exception as exc:
        print(f"phase-loop: goal-coverage audit errored ({exc})", file=sys.stderr)
        if enforce_block:
            return {
                "human_required": False,
                "blocker_class": "contract_bug",
                "blocker_summary": f"Goal-coverage audit failed under PHASE_LOOP_ACCEPTANCE_ENFORCE=block: {exc}",
                "required_human_inputs": (),
                "access_attempts": (),
            }
        return None
    # GOVLEAN amendment (2026-08-13, panel-ratified r2): a plan whose pinned
    # roadmap_sha256 no longer matches the live roadmap bytes was authored against
    # DIFFERENT roadmap content and is un-auditable — dispatching it silently would
    # let a pre-amendment plan execute under post-amendment rules (the PROOFGATE
    # re-gate hole both r2 seats named). This ONE anchor mismatch fails closed by
    # DEFAULT, independent of PHASE_LOOP_ACCEPTANCE_ENFORCE; recovery workflows may
    # bypass explicitly with PHASE_LOOP_ALLOW_STALE_ROADMAP_PLAN=1.
    stale_anchor = any(
        d.startswith("plan_anchor:mismatched_roadmap_sha256")
        for d in result.setup_diagnostics
    )
    if stale_anchor and os.environ.get("PHASE_LOOP_ALLOW_STALE_ROADMAP_PLAN", "").strip() != "1":
        return {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": (
                "Stale-roadmap dispatch guard: the plan pins a roadmap_sha256 for "
                "different roadmap bytes than the live roadmap; refresh the plan "
                "against the amended roadmap (or set "
                "PHASE_LOOP_ALLOW_STALE_ROADMAP_PLAN=1 to bypass for recovery)."
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }
    # A legacy phase with no EC-IDs (and no setup error) is not gated. But a SETUP
    # ERROR (stale roadmap_sha256, unresolvable phase, un-auditable plan) is also
    # applicable=False — it must NOT silently pass the gate (CR codex/Fable): an
    # un-auditable plan under enforcement fails closed, matching the CLI's exit-2.
    if result.not_applicable():
        if enforce_block:
            return {
                "human_required": False,
                "blocker_class": "contract_bug",
                "blocker_summary": (
                    "Goal-coverage gate (PHASE_LOOP_ACCEPTANCE_ENFORCE=block): "
                    "no declared EC goal IDs; add a non-vacuous acceptance contract."
                ),
                "required_human_inputs": (),
                "access_attempts": (),
            }
        return None
    if result.is_clean():
        return None
    gate = result.has_gaps() or result.has_setup_errors()
    print(
        "phase-loop: goal-coverage preflight "
        f"({'BLOCKED' if (enforce_block and gate) else 'advisory; non-blocking'}; "
        f"set PHASE_LOOP_ACCEPTANCE_ENFORCE=block to gate) — {result.blocker_summary()}",
        file=sys.stderr,
    )
    if enforce_block and gate:
        return {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"Goal-coverage gate (PHASE_LOOP_ACCEPTANCE_ENFORCE=block): {result.blocker_summary()}",
            "required_human_inputs": (),
            "access_attempts": (),
        }
    return None


def _goal_coverage_closeout_outcome(
    repo: Path, roadmap: Path, plan: Path, is_complete: bool
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """agent-harness#211: closeout re-check of goal coverage. Returns
    ``(evidence_json_or_None, blocker_or_None)``. Mirrors the preflight semantics at
    closeout (the mutation window): a gap OR a setup error warns by default and FAILS
    CLOSED under ``PHASE_LOOP_ACCEPTANCE_ENFORCE=block`` for a ``complete`` phase; an
    audit EXCEPTION likewise fails closed under enforcement (CR codex round 2 — the
    inline try/except previously swallowed it to a silent pass). ``not_applicable``
    (legacy, no IDs) is the only pass-through. Never ``human_required``."""
    enforce_block = os.environ.get("PHASE_LOOP_ACCEPTANCE_ENFORCE", "").strip().lower() == "block"

    def _blocker(summary: str) -> dict[str, object]:
        return {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": summary,
            "required_human_inputs": (),
            "access_attempts": (),
        }

    if is_complete:
        try:
            from .goal_coverage import extract_acceptance_contracts, check_acceptance_falsifiers
            contracts = extract_acceptance_contracts(plan)
            if not contracts:
                if enforce_block:
                    return None, _blocker(
                        "Goal-coverage closeout gate (PHASE_LOOP_ACCEPTANCE_ENFORCE=block): "
                        "no declared EC goal IDs; add a non-vacuous acceptance contract "
                        "(legacy missing_falsifier classification superseded)."
                    )
            else:
                falsifier_res = check_acceptance_falsifiers(contracts)
                if not falsifier_res.get("valid", True):
                    reason = falsifier_res.get("reason", "acceptance_falsifier_contract_invalid")
                    return None, _blocker(f"Acceptance falsifier contract failed at closeout: {reason}")
        except Exception as _falsifier_exc:
            return None, _blocker(f"Acceptance falsifier contract errored at closeout: {_falsifier_exc}")

    try:
        from .goal_coverage import check_goal_coverage

        coverage = check_goal_coverage(repo, plan, roadmap)
    except Exception as exc:
        print(f"phase-loop: goal-coverage closeout re-check errored ({exc})", file=sys.stderr)
        if enforce_block and is_complete:
            return None, _blocker(f"Goal-coverage closeout audit failed under PHASE_LOOP_ACCEPTANCE_ENFORCE=block: {exc}")
        return None, None
    if coverage.not_applicable():
        if enforce_block and is_complete:
            return coverage.to_json(), _blocker(
                "Goal-coverage closeout gate (PHASE_LOOP_ACCEPTANCE_ENFORCE=block): "
                "no declared EC goal IDs; add a non-vacuous acceptance contract."
            )
        return None, None
    evidence = coverage.to_json()
    if coverage.is_clean():
        return evidence, None  # record a passing re-check as evidence
    print(
        "phase-loop: goal-coverage closeout re-check "
        f"({'BLOCKED' if (enforce_block and is_complete) else 'advisory; non-blocking'}; "
        f"set PHASE_LOOP_ACCEPTANCE_ENFORCE=block to gate) — {coverage.blocker_summary()}",
        file=sys.stderr,
    )
    if enforce_block and is_complete:
        return evidence, _blocker(f"Goal-coverage gap at closeout (PHASE_LOOP_ACCEPTANCE_ENFORCE=block): {coverage.blocker_summary()}")
    return evidence, None


def _execute_verification_preflight_blocker(repo: Path, roadmap: Path, plan: Path) -> dict[str, object] | None:
    if _verification_enforcement_mode() != "hard":
        return None
    findings = validate_plan_verification_commands_for_intake(repo, plan)
    if findings:
        first = findings[0]
        summary = getattr(first, "message", None) or str(first)
        return {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"Plan verification command intake failed: {summary}",
            "required_human_inputs": (),
            "access_attempts": (),
        }
    suite_command, suite_findings = resolve_suite_command_doc(repo, roadmap, plan)
    if suite_findings:
        return {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"Suite command declaration is invalid: {suite_findings[0].message}",
            "required_human_inputs": (),
            "access_attempts": (),
        }
    if suite_command is None:
        return {
            "human_required": False,
            "blocker_class": "verification_evidence_missing",
            "blocker_summary": "Execute launch requires automation.suite_command when PHASE_LOOP_VERIFY_ENFORCE=hard.",
            "required_human_inputs": (),
            "access_attempts": (),
        }
    return None


class _CloseoutGateOutcome(NamedTuple):
    automation_status: object
    event_blocker: dict[str, object] | None
    blocked_reason: str | None
    missing_gates: tuple[str, ...]
    produced_gates: tuple[str, ...]


def _record_phase_test_launch(repo, roadmap, plan, artifacts, phase_alias):
    from .phase_test_outcomes import ContextArtifacts, record_attempt_context
    from .discovery import plan_verification_advisories
    context = record_attempt_context(repo, roadmap, plan, artifacts, phase_alias)
    advisories = plan_verification_advisories(repo, plan)
    merge_launch_metadata(artifacts.get("metadata"), {"verification_advisories": [
        {"code": f.code, "message": f.message, "stage": "suite" if f.command_index == -1 else f"commands:{f.command_index}"}
        for f in advisories
    ]})
    return ContextArtifacts(artifacts, context)


def _work_unit_phase_artifacts(repo, roadmap, plan, phase_alias):
    import secrets
    from .phase_test_outcomes import _atomic
    from .runtime_paths import mkdir_non_group_writable
    root = repo / ".phase-loop/runs" / ("work-unit-" + phase_alias.lower() + "-" + secrets.token_hex(12))
    mkdir_non_group_writable(root, mode=0o700)
    metadata = root / "launch.json"
    _atomic(metadata, {"phase": phase_alias, "action": "execute", "source": "work_unit_mode"})
    return _record_phase_test_launch(repo, roadmap, plan, {"root": root, "metadata": metadata}, phase_alias)


_DISPATCH_PHASE = contextvars.ContextVar("phase_test_dispatch_alias", default=None)


def _dispatch_preflight_for_phase(repo, roadmap, plan, phase_alias):
    token = _DISPATCH_PHASE.set(phase_alias)
    try:
        return _execute_dispatch_preflight_gates(repo, roadmap, plan)
    finally:
        _DISPATCH_PHASE.reset(token)


def _execute_dispatch_preflight_gates(repo: Path, roadmap: Path, plan: Path) -> tuple[dict[str, object], str] | None:
    """agent-harness#244/#247: the SINGLE shared execute-time preflight gate-invocation
    point. Runs the verification-evidence preflight (``_execute_verification_preflight_blocker``)
    then the acceptance/goal-coverage preflight (``_execute_goal_coverage_preflight``, #211),
    in the same order the historical direct-launch call site used. Every execute dispatch
    path — the direct launch, the lane-scheduler wave dispatch, and the work-unit attempt
    dispatch (agent-harness#244) — MUST route through this function rather than
    re-deriving the two gate calls, so ``PHASE_LOOP_VERIFY_ENFORCE`` /
    ``PHASE_LOOP_ACCEPTANCE_ENFORCE`` stay in parity across execution modes. Returns
    ``(blocker, gate_name)`` for the first gate that blocks (``gate_name`` is
    ``"verification_preflight"`` or ``"goal_coverage_preflight"``, used by callers to
    shape mode-specific event metadata), else ``None``."""
    from .phase_test_outcomes import AttributionError, _failure, prepare_phase_context
    from .discovery import parse_frontmatter_document
    try:
        alias = _DISPATCH_PHASE.get() or str(parse_frontmatter_document(plan.read_text()).get("phase", "unknown"))
        context = prepare_phase_context(repo, roadmap, plan, alias)
    except (OSError, ValueError) as exc:
        context = _failure(AttributionError(f"plan unreadable: {type(exc).__name__}"))
    verification_preflight_blocker = _execute_verification_preflight_blocker(repo, roadmap, plan)
    if verification_preflight_blocker is not None:
        return verification_preflight_blocker, "verification_preflight"
    goal_coverage_blocker = _execute_goal_coverage_preflight(repo, roadmap, plan)
    if goal_coverage_blocker is not None:
        return goal_coverage_blocker, "goal_coverage_preflight"
    return None


def _visual_evidence_view_status(repo: Path, terminal_view: Mapping[str, object]) -> "tuple[bool, str | None]":
    """FAV round-3 (codex CR): ``(is_valid, derivation_error_code)``. A
    runner-owned visual artifact is valid only when its path EXISTS inside
    the repo AND the observation DERIVED from the DECODED image (never the
    agent-supplied ``visual_evidence_observed``) is non-blank/non-uniform.
    Mirrors the closeout validator's ``_visual_evidence_status`` for the
    authoritative reduction path. ``derivation_error_code`` is populated
    (``"visual_evidence_undecodable"``/``"visual_evidence_cannot_verify"``)
    only when derivation itself could not run at all -- this function is
    ALWAYS called under the opt-in ``block`` posture (see the caller), so
    that must never be silently treated as a pass."""
    path = terminal_view.get("visual_evidence_path")
    if not path:
        return False, None
    resolved = resolve_visual_evidence_artifact(repo, str(path))
    if resolved is None:
        return False, None
    derived, derivation_error = derive_visual_observation_or_error(resolved)
    if derivation_error is not None:
        return False, derivation_error
    return derived.is_valid(), None


def _visual_evidence_closeout_outcome(
    repo: Path,
    plan: Path | None,
    child_automation: Mapping[str, object],
    automation_status: object,
) -> dict[str, object] | None:
    """FAV (issue #91 Fix 1 / #272): the AUTHORITATIVE visual-avatar-evidence
    gate.

    Mirrors the produced-gates / #243 verification-evidence pattern -- it runs
    at the SAME reduction site (``_closeout_gate_recheck``) so a visual-gate
    BLOCK under the opt-in ``PHASE_LOOP_REVIEW=block`` posture reaches the
    AUTHORITATIVE runner status/event and actually PREVENTS phase completion,
    instead of only nesting a ``blocked`` closeout under an outer ``complete``
    status the reducer still honors.

    #272 (decidable by construction): the trigger is the executor's DECLARED
    ``visual_render_declared`` bool alone -- read from the native closeout
    payload via ``visual_evidence_terminal_fields`` (the same lift the
    closeout validator and delegated-child propagation use), never
    re-derived from ``changed_paths``/plan-text heuristics. Those heuristics
    no longer feed this function at all; they only feed the non-blocking
    advisory in ``visual_avatar_evidence_validator``.

    Returns a non-human event blocker when a would-complete phase reported
    ``verification_status=passed``, DECLARED a visible render, and attached no
    valid runner-owned visual artifact (and no typed opt-out). Warn/off
    posture -> ``None`` (autonomy-first: the shortfall is still recorded in
    the nested closeout, the loop continues). Never sets ``human_required``
    (agent-recoverable)."""
    if plan is None:
        return None
    if _phase_status_literal(automation_status) != "complete":
        return None
    reported = str(
        child_automation.get("automation_verification_status")
        or child_automation.get("verification_status")
        or ""
    )
    if reported != "passed":
        return None
    if resolve_review_mode() != "block":
        return None
    payload = child_automation.get("native_closeout_payload")
    source = payload if isinstance(payload, Mapping) else child_automation
    terminal_view = visual_evidence_terminal_fields(source)
    if not bool(terminal_view.get("visual_render_declared")):
        return None
    opt_out = str(terminal_view.get("visual_evidence_opt_out") or "").strip()
    if opt_out in VISUAL_EVIDENCE_OPT_OUT_REASONS:
        return None
    is_valid, derivation_error = _visual_evidence_view_status(repo, terminal_view)
    if is_valid:
        return None
    if derivation_error is not None:
        # round-3 (codex CR): derivation itself could not run (undecodable
        # artifact, or no decoder available) -- this function only executes
        # under the opt-in `block` posture (checked above), so this MUST
        # fail closed rather than silently accept self-reported numbers.
        detail = (
            "no image decoder (Pillow) is available in this environment"
            if derivation_error == "visual_evidence_cannot_verify"
            else "the referenced artifact could not be decoded as an image"
        )
        return {
            "human_required": False,
            "blocker_class": "review_gate_block",
            "blocker_summary": (
                f"Review gate blocked closeout: {derivation_error} -- phase DECLARED "
                "visual_render_declared=true (issue #272: the declaration is the sole "
                "block trigger, independent of any owned surface or plan-text claim), "
                f"reported verification_status=passed, but {detail}; self-reported pixel "
                "observations are never accepted as a substitute for a decoded artifact."
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }
    return {
        "human_required": False,
        "blocker_class": "review_gate_block",
        "blocker_summary": (
            "Review gate blocked closeout: visual_evidence_missing_or_blank -- phase "
            "DECLARED visual_render_declared=true (issue #272: the declaration is the "
            "sole block trigger, independent of any owned surface or plan-text claim), "
            "reported verification_status=passed, but attached no valid runner-owned "
            "visual_evidence_path + a DECODED image whose derived pixel stats show real "
            "content (non_black_pixels>0, pixel_min!=pixel_max) and no typed "
            "visual_evidence_opt_out."
        ),
        "required_human_inputs": (),
        "access_attempts": (),
    }


def _closeout_gate_recheck(
    repo: Path,
    roadmap: Path,
    plan: Path | None,
    child_automation: dict[str, object],
    automation_status: object,
    event_blocker: dict[str, object] | None,
) -> _CloseoutGateOutcome:
    """agent-harness#245/#247: the SINGLE shared closeout gate re-check for the
    produced-gates gate (``validate_produced_gates``) and the acceptance/goal-coverage
    gate (``_goal_coverage_closeout_outcome``, #211). Mutates ``child_automation`` in
    place with gate evidence/warnings, exactly as the historical inline direct-path
    check did. Preserves the original asymmetric gating: produced-gates always runs (an
    earlier unrelated blocker, e.g. a runner-owned verification failure, does not
    suppress it); goal-coverage runs ONLY if no blocker has fired yet
    (``event_blocker is None``) — a produced-gates failure short-circuits the
    (redundant) goal-coverage re-check for the same reduction, matching the
    pre-existing direct-path behavior byte-for-byte. Every path that can reduce a
    phase to a terminal status from live automation output — the direct
    launch-result reduction AND the delegated-child completion (agent-harness#245) —
    MUST route through this function instead of re-deriving the two gate calls, so
    ``PHASE_LOOP_VERIFY_ENFORCE`` / ``PHASE_LOOP_ACCEPTANCE_ENFORCE`` stay in parity
    between the direct and delegated paths. Returns the (possibly updated)
    ``automation_status``/``event_blocker``, and — when a gate newly blocked — the
    ``set_phase_status`` reason the caller should record (``None`` if neither gate
    blocked)."""
    missing_gates: tuple[str, ...] = ()
    produced_gates: tuple[str, ...] = ()
    blocked_reason: str | None = None
    if plan is not None and child_automation:
        gate_validation = validate_produced_gates(plan, child_automation)
        missing_gates = tuple(str(g) for g in gate_validation.missing_gates)
        produced_gates = tuple(str(g) for g in gate_validation.produced_gates)
        if gate_validation.warning:
            child_automation["produced_gates_warning"] = gate_validation.warning
            child_automation["produced_gates_validation"] = gate_validation.to_json()
        if not gate_validation.ok:
            automation_status = "blocked"
            child_automation["produced_gates_validation"] = gate_validation.to_json()
            event_blocker = {
                "human_required": False,
                "blocker_class": gate_validation.blocker_class or "contract_bug",
                "blocker_summary": gate_validation.blocker_summary
                or "completed closeout produced_if_gates failed validation",
                "required_human_inputs": (),
                "access_attempts": (),
            }
            blocked_reason = "gate_validation_failed"
    # FAV (issue #91) Fix 1: authoritative visual-avatar-evidence gate, routed
    # through the SAME shared reduction helper as produced-gates/goal-coverage so
    # a visual BLOCK under opt-in reaches the authoritative status/event on both
    # the direct and delegated completion paths -- never left merely nested under
    # a successful outer status. Runs only when nothing else has blocked yet.
    if event_blocker is None and plan is not None and child_automation:
        _visual_blocker = _visual_evidence_closeout_outcome(repo, plan, child_automation, automation_status)
        if _visual_blocker is not None:
            automation_status = "blocked"
            event_blocker = _visual_blocker
            blocked_reason = "visual_evidence_missing_or_blank"
    if event_blocker is None and plan is not None and child_automation:
        _cov_evidence, _cov_blocker = _goal_coverage_closeout_outcome(
            repo, roadmap, plan,
            _phase_status_literal(automation_status) == "complete",
        )
        if _cov_evidence is not None:
            child_automation["goal_coverage"] = _cov_evidence
        if _cov_blocker is not None:
            automation_status = "blocked"
            event_blocker = _cov_blocker
            blocked_reason = "goal_coverage_gap"
    return _CloseoutGateOutcome(automation_status, event_blocker, blocked_reason, missing_gates, produced_gates)


def _run_execute_verification(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path,
    artifacts: dict[str, Path],
    phase_alias: str | None = None,
) -> dict[str, object]:
    """Thin redaction-guaranteeing wrapper around :func:`_run_execute_verification_impl`.

    agent-harness#243 CR recheck (codex, verified by grok): the prior source-redaction round
    (agent-harness#266 / #243) applied ``apply_diagnostics_redaction`` only on the impl's MAIN
    return path, right before the final ``return summary``. That left every EARLY return --
    e.g. the malformed-``suite_command`` branch, which still carries the full, unparsed
    ``operational_exemptions[].command`` string discovery.py stores verbatim -- exiting the
    function unredacted. Branch-by-branch redaction is exactly the failure mode that keeps
    recurring here (a future early return would trivially reintroduce the same gap), so this
    wrapper makes it structurally impossible: EVERY return value of the impl, regardless of
    which internal branch produced it, is routed through ``apply_diagnostics_redaction`` here,
    at the single point callers actually observe. ``apply_diagnostics_redaction`` mutates and
    returns its argument in place and is idempotent, so redacting an already-redacted summary
    (the impl's main-path branch, which still redacts internally for clarity/tests) is a no-op.
    """
    return apply_diagnostics_redaction(
        _run_execute_verification_impl(
            repo=repo, roadmap=roadmap, plan=plan, artifacts=artifacts, phase_alias=phase_alias,
        )
    )


# LEGIBLE (v10 SL-2, IF-0-LEGIBLE-2): the exact frozen frontmatter value that
# identifies the LEGIBLE plan itself. Only a plan carrying this literal
# declares the ``verification_evidence_sidecar.v1`` contract; every other
# phase's ordinary verification run is completely unaffected by the block
# below.
_LEGIBLE_CAPABILITY_MARKER = "phase_loop_runtime.legible_evidence:LEGIBLE_CAPABILITY_VERSION=legible.v1"


def _legible_verification_sidecar_declared(plan: Path) -> bool:
    """True only for the plan whose frontmatter declares LEGIBLE's frozen
    ``legible_capability_marker`` -- i.e. this run IS the LEGIBLE phase
    itself, never a downstream/unrelated phase."""
    try:
        text = Path(plan).read_text(encoding="utf-8")
    except OSError:
        return False
    return parse_frontmatter(text).get("legible_capability_marker") == _LEGIBLE_CAPABILITY_MARKER


def _capture_and_bind_legible_sidecar(*, repo: Path, run_dir: Path, artifact_path: Path) -> None:
    """LEGIBLE (SL-2): runner-owned (never executor-owned) capture. After
    ``run_verification`` returns a validated schema-v2 artifact and before
    the runner treats verification as complete, this runs the fixed
    ``reviewtruth_fable_transition`` probe adapter (never a caller-supplied
    command/route/env/timeout, never self-reported/handwritten evidence) and
    binds its bounded/redacted record into the artifact's v3 sidecar
    extension through :func:`verification_evidence._bind_sidecar_extension`
    -- the internal post-run binder, never the public ``run_verification``
    signature. Raises on any failure; the caller treats that as a required
    contract failure, not a crash to swallow."""
    expected_head = _current_head(repo) or "unknown"
    process_start_token = f"runner-{os.getpid()}-{secrets.token_hex(8)}"
    sidecar_record = legible_evidence.capture_fresh_process_verification_sidecar(
        repo,
        run_dir=run_dir,
        stage="phase_execute",
        expected_head=expected_head,
        process_start_token=process_start_token,
    )
    legible_verification_evidence._bind_sidecar_extension(
        artifact_path,
        namespace=legible_evidence.EXTENSION_NAMESPACE,
        record=asdict(sidecar_record),
    )


def _finalize_legible_operational_evidence(
    *,
    repo: Path,
    run_dir: Path,
    artifact_path: Path,
    stage: str,
    expected_head: str,
    bootstrap_head: str,
    process_start_token: str,
    sections: Mapping[str, Mapping[str, object]],
    post_aggregate_command: Sequence[str] | None = None,
    post_aggregate_timeout_s: float | None = None,
) -> Path:
    """Runner-owned C5/C7 entrypoint for the complete operational aggregate."""
    return legible_evidence.finalize_operational_attestation(
        repo=repo,
        run_dir=run_dir,
        artifact_path=artifact_path,
        stage=stage,
        expected_head=expected_head,
        bootstrap_head=bootstrap_head,
        process_start_token=process_start_token,
        sections=sections,
        post_aggregate_command=post_aggregate_command,
        post_aggregate_timeout_s=post_aggregate_timeout_s,
    )


_LEGIBLE_REFRESH_BASE = "648be2f68d6804ecdc4046bb7d4f5ee81a90c356"
_LEGIBLE_REFRESH_HEAD = "0f12c4614e859fd1082525be852fca4e52624890"
_LEGIBLE_ORIGINAL_TESTS_LANDING = "1c57cc43134506bfeb8f9c21220f8aeef32af384"
_LEGIBLE_TESTS_LANDING = "a76b9f8bc305b9dd7f663c4a071c9ec4c154b5ea"
_LEGIBLE_PR_BODY_SHA256 = "1b8410a0c2eab1c20f9d6e469336d933654003907425daded453b37faa7df0db"
_LEGIBLE_CANDIDATE_PR_NUMBER = 430


def _legible_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"git {' '.join(args)} failed: {proc.stderr.strip()}"
        )
    return proc.stdout.strip()


def _legible_file_record(repo: Path, path: Path) -> dict[str, object]:
    path = path.resolve(strict=True)
    rel = path.relative_to(repo.resolve()).as_posix()
    data = path.read_bytes()
    return {"path": rel, "byte_length": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _legible_pr_view(repo: Path) -> dict[str, object]:
    proc = subprocess.run(
        [
            "gh", "pr", "view", "347", "--repo", "Consiliency/agent-harness", "--json",
            "state,isDraft,headRefOid,baseRefName,baseRefOid,mergeCommit,mergedAt,body,statusCheckRollup,reviewDecision,reviews",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"cannot read Consiliency/agent-harness#347: {proc.stderr.strip()}"
        )
    try:
        payload = _loads_strict_json(proc.stdout)
    except (ValueError, RecursionError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 returned malformed JSON"
        ) from exc
    if not isinstance(payload, dict):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 snapshot is not an object"
        )
    return payload


def _legible_body_ancestors(repo: Path, body: str) -> list[str]:
    short_ids = re.findall(r"\|\s*`([0-9a-f]{7,40})`\s*\|", body)
    commits: list[str] = []
    for short_id in short_ids:
        commit = _legible_git(repo, "rev-parse", f"{short_id}^{{commit}}")
        if commit not in commits:
            commits.append(commit)
    if len(commits) != 6:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"Consiliency/agent-harness#347 body must bind exactly six commit rows, found {len(commits)}"
        )
    return commits


def _legible_successful_checks(snapshot: Mapping[str, object]) -> list[str]:
    checks = snapshot.get("statusCheckRollup")
    if not isinstance(checks, list) or not checks:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 has no required check evidence"
        )
    conclusions = [item.get("conclusion") for item in checks if isinstance(item, Mapping)]
    if not conclusions or any(value not in {"SUCCESS", "SKIPPED"} for value in conclusions):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 checks are not all successful"
        )
    return ["SUCCESS" for value in conclusions if value == "SUCCESS"]


def _legible_reviews_ready(snapshot: Mapping[str, object]) -> bool:
    return snapshot.get("reviewDecision") in {"", "APPROVED"}


def _legible_loaded_runtime_records(repo: Path, head: str) -> dict[str, dict[str, object]]:
    records: dict[str, dict[str, object]] = {}
    for rel in legible_evidence._LOADED_ATTESTATION_RUNTIME_PATHS:
        data = legible_evidence._blob_bytes(repo, head, rel)
        blob_oid = legible_evidence._blob_oid(repo, head, rel)
        if data is None or blob_oid is None:
            raise legible_evidence.LegibleProcessBootstrapError(
                f"loaded attestation runtime path is absent at {head}: {rel}"
            )
        records[rel] = {
            "path": rel,
            "blob_oid": blob_oid,
            "byte_length": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    return records


def _legible_transition_digest(payload: Mapping[str, object]) -> str:
    unsigned = {key: value for key, value in payload.items() if key != "seal_sha256"}
    return hashlib.sha256(
        json.dumps(unsigned, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def _legible_transition_artifact_paths(repo: Path, run_id: str) -> tuple[Path, Path]:
    run_dir = Path(repo) / ".phase-loop" / "runs" / run_id
    return run_dir / "legible-pr-transition.json", run_dir / "implementation-panel.json"


def _legible_transition_intent_path(repo: Path, run_id: str) -> Path:
    return Path(repo) / ".phase-loop" / "runs" / run_id / "legible-pr-transition-intent.json"


_LEGIBLE_EARLY_PROVER_MARKER = b"\n## Early prover evidence\n\n"


def _write_legible_transition_review_brief(run_dir: Path, expected_head: str) -> Path:
    path = run_dir / "transition-review-brief.md"
    path.write_text(
        "# LEGIBLE C4 transition review instructions\n\n"
        "Review only the Consiliency/agent-harness#347 transition slice for exact candidate "
        f"`{expected_head}`. Whole-candidate implementation review and verification belong to "
        "LEGIBLE C5 and C6 and are not authorized by this board. Flag blocking correctness, "
        "safety, or unmet transition-acceptance defects. End with exactly one of AGREE, "
        "PARTIALLY AGREE, or DISAGREE.\n",
        encoding="utf-8",
    )
    return path


def _validate_legible_transition_panel(repo: Path, panel_path: Path, expected_head: str) -> None:
    from .advisor_board.presets import CODE_REVIEW_BOARD

    try:
        panel = _loads_strict_json(panel_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition review panel is unreadable: {exc}"
        ) from exc
    if not isinstance(panel, dict) or set(panel) != {
        "schema", "head", "bundle_path", "bundle_sha256", "brief_path", "brief_sha256",
        "legs", "verdicts"
    }:
        raise legible_evidence.LegibleProcessBootstrapError("transition review panel schema is invalid")
    bundle_rel = panel.get("bundle_path")
    bundle_path = (repo / str(bundle_rel)).resolve()
    try:
        bundle_path.relative_to(panel_path.parent)
        bundle_bytes = bundle_path.read_bytes()
    except (OSError, ValueError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition review bundle is unavailable: {exc}"
        ) from exc
    brief_rel = panel.get("brief_path")
    raw_brief_path = repo / str(brief_rel)
    brief_path = raw_brief_path.resolve()
    try:
        brief_path.relative_to(panel_path.parent)
        brief_bytes = brief_path.read_bytes()
    except (OSError, ValueError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition review brief is unavailable: {exc}"
        ) from exc
    brief_text = brief_bytes.decode("utf-8", errors="replace")
    legs = panel.get("legs")
    verdicts = panel.get("verdicts")
    if (
        panel.get("schema") != "advisor_board.v1"
        or panel.get("head") != expected_head
        or not isinstance(bundle_rel, str)
        or bundle_path.is_symlink()
        or hashlib.sha256(bundle_bytes).hexdigest() != panel.get("bundle_sha256")
        or not isinstance(brief_rel, str)
        or raw_brief_path.is_symlink()
        or hashlib.sha256(brief_bytes).hexdigest() != panel.get("brief_sha256")
        or "Consiliency/agent-harness#347 transition slice" not in brief_text
        or "LEGIBLE C5 and C6" not in brief_text
        or "Whole-candidate implementation review" not in brief_text
        or not isinstance(legs, list)
        or len(legs) != len(CODE_REVIEW_BOARD.seats)
        or verdicts != {seat.model: "AGREE" for seat in CODE_REVIEW_BOARD.seats}
    ):
        raise legible_evidence.LegibleProcessBootstrapError("transition review panel identity is invalid")
    for seat, leg in zip(CODE_REVIEW_BOARD.seats, legs, strict=True):
        if not isinstance(leg, dict) or set(leg) != {
            "leg", "model", "seat_key", "status", "usable", "verdict", "artifact_path", "artifact_sha256"
        }:
            raise legible_evidence.LegibleProcessBootstrapError("transition review panel leg schema is invalid")
        expected = {
            "leg": seat.harness,
            "model": seat.model,
            "seat_key": seat.seat_key,
            "status": "OK",
            "usable": True,
            "verdict": "AGREE",
        }
        if any(leg.get(key) != value for key, value in expected.items()):
            raise legible_evidence.LegibleProcessBootstrapError("transition review panel is not unanimous")
        leg_path = (repo / str(leg.get("artifact_path"))).resolve()
        try:
            leg_path.relative_to(panel_path.parent)
            leg_bytes = leg_path.read_bytes()
            leg_payload = _loads_strict_json(leg_bytes)
        except (OSError, ValueError, RecursionError) as exc:
            raise legible_evidence.LegibleProcessBootstrapError(
                f"transition review panel leg is unavailable: {exc}"
            ) from exc
        if (
            leg_path.is_symlink()
            or hashlib.sha256(leg_bytes).hexdigest() != leg.get("artifact_sha256")
            or not isinstance(leg_payload, dict)
            or set(leg_payload) != {*expected, "text"}
            or any(leg_payload.get(key) != value for key, value in expected.items())
            or [line.strip() for line in str(leg_payload.get("text", "")).splitlines() if line.strip()][-1:]
            != ["AGREE"]
        ):
            raise legible_evidence.LegibleProcessBootstrapError("transition review panel leg failed validation")


def _validate_legible_early_prover(
    repo: Path,
    payload: Mapping[str, object],
    panel_path: Path,
) -> None:
    prover_rel = payload.get("early_prover_path")
    raw_prover_path = repo / str(prover_rel)
    prover_path = raw_prover_path.resolve()
    try:
        prover_path.relative_to(panel_path.parent)
        prover_bytes = prover_path.read_bytes()
        prover = _loads_strict_json(prover_bytes)
        panel = _loads_strict_json(panel_path.read_text(encoding="utf-8"))
        raw_bundle_path = repo / str(panel.get("bundle_path"))
        bundle_path = raw_bundle_path.resolve()
        bundle_path.relative_to(panel_path.parent)
        bundle_bytes = bundle_path.read_bytes()
    except (OSError, ValueError, RecursionError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition early-prover evidence is unavailable: {exc}"
        ) from exc
    prefix, marker, _suffix = bundle_bytes.partition(_LEGIBLE_EARLY_PROVER_MARKER)
    if (
        not isinstance(prover_rel, str)
        or raw_prover_path.is_symlink()
        or not prover_path.is_file()
        or hashlib.sha256(prover_bytes).hexdigest() != payload.get("early_prover_sha256")
        or not isinstance(prover, dict)
        or prover.get("schema") != "legible_c4_early_prover.v1"
        or prover.get("head") != payload.get("head")
        or prover.get("role") != "early_prover"
        or prover.get("binding_prover") is not False
        or prover.get("usable") is not False
        or not marker
        or _LEGIBLE_EARLY_PROVER_MARKER in _suffix
        or prover.get("bundle_path") != panel.get("bundle_path")
        or prover.get("bundle_sha256") != hashlib.sha256(prefix).hexdigest()
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "transition early-prover evidence failed identity validation"
        )


def _load_legible_transition_intent(repo: Path, path: Path) -> dict[str, object]:
    run_root = (repo / ".phase-loop" / "runs").resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(run_root)
        payload = _loads_strict_json(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"cannot load transition intent {path}: {exc}"
        ) from exc
    run_id = resolved.parent.name
    status = payload.get("status") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "legible_pr_transition_intent.v1"
        or payload.get("run_id") != run_id
        or status not in {"transition_intent", "transition_rebind_intent"}
        or payload.get("seal_sha256") != _legible_transition_digest(payload)
        or not isinstance(payload.get("ready_snapshot"), dict)
        or not isinstance(payload.get("expected_tree"), str)
        or (
            status == "transition_rebind_intent"
            and (
                payload.get("producer") != "post_merge_rebind"
                or payload.get("merge_published_by") != "Consiliency/agent-harness#347"
                or payload["ready_snapshot"].get("state") != "MERGED"
            )
        )
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition intent {run_id!r} failed identity validation"
        )
    panel_rel = payload.get("review_panel_path")
    raw_panel_path = repo / str(panel_rel)
    panel_path = raw_panel_path.resolve()
    try:
        panel_path.relative_to(resolved.parent)
        panel_bytes = panel_path.read_bytes()
    except (OSError, ValueError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition intent {run_id!r} review panel is unavailable: {exc}"
        ) from exc
    if (
        not isinstance(panel_rel, str)
        or raw_panel_path.is_symlink()
        or not panel_path.is_file()
        or hashlib.sha256(panel_bytes).hexdigest() != payload.get("review_panel_sha256")
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition intent {run_id!r} review panel failed digest validation"
        )
    _validate_legible_transition_panel(repo, panel_path, str(payload.get("head", "")))
    _validate_legible_early_prover(repo, payload, panel_path)
    return payload


def _seal_legible_transition(
    repo: Path,
    intent_path: Path,
    intent: Mapping[str, object],
    final_snapshot: Mapping[str, object],
) -> dict[str, object]:
    merged_at = final_snapshot.get("mergedAt")
    merge_commit = final_snapshot.get("mergeCommit")
    expected_snapshot = dict(intent["ready_snapshot"])
    expected_snapshot.update(
        {
            "state": "MERGED",
            "mergeCommit": {"oid": intent["server_merge"]},
            "mergedAt": merged_at,
        }
    )
    if (
        not isinstance(merged_at, str)
        or not merged_at
        or merge_commit != {"oid": intent.get("server_merge")}
        or final_snapshot != expected_snapshot
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 merged snapshot does not match the transition intent"
        )
    transition_path, _panel_path = _legible_transition_artifact_paths(
        repo, str(intent["run_id"])
    )
    is_rebind = intent.get("status") == "transition_rebind_intent"
    transition_payload: dict[str, object] = {
        "schema": "legible_pr_transition.v1",
        "run_id": intent["run_id"],
        "status": "transition_rebound" if is_rebind else "transition_sealed",
        "head": intent["head"],
        "builder_run_id": intent["builder_run_id"],
        "process_start_token": intent["process_start_token"],
        "server_base": intent["server_base"],
        "server_merge": intent["server_merge"],
        "pr_head": intent["pr_head"],
        "pr_state": "MERGED",
        "pr_merged_at": merged_at,
        "pr_merge_commit": intent["server_merge"],
        "review_decision": intent["review_decision"],
        "github_review_count": intent["github_review_count"],
        "review_panel_path": intent["review_panel_path"],
        "review_panel_sha256": intent["review_panel_sha256"],
        "early_prover_path": intent["early_prover_path"],
        "early_prover_sha256": intent["early_prover_sha256"],
        "transition_intent_path": intent_path.relative_to(repo).as_posix(),
        "transition_intent_sha256": hashlib.sha256(intent_path.read_bytes()).hexdigest(),
        "candidate_requires_integration": True,
    }
    if is_rebind:
        transition_payload.update(
            {
                "producer": intent["producer"],
                "expected_tree": intent["expected_tree"],
                "merge_published_by": intent["merge_published_by"],
            }
        )
    transition_payload["seal_sha256"] = _legible_transition_digest(transition_payload)
    atomic_write_text_durable(
        transition_path,
        json.dumps(transition_payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
    )
    return {
        **transition_payload,
        "transition_artifact": transition_path.relative_to(repo).as_posix(),
    }


def _recover_legible_pr_transition(
    repo: Path,
    *,
    expected_head: str,
    builder_run_id: str,
    snapshot: Mapping[str, object],
) -> dict[str, object]:
    matches: list[tuple[Path, dict[str, object]]] = []
    for path in (repo / ".phase-loop" / "runs").glob(
        "*/legible-pr-transition-intent.json"
    ):
        try:
            raw = _loads_strict_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        merge_commit = snapshot.get("mergeCommit")
        merge_oid = merge_commit.get("oid") if isinstance(merge_commit, Mapping) else None
        if (
            not isinstance(raw, dict)
            or raw.get("builder_run_id") != builder_run_id
            or raw.get("server_merge") != merge_oid
        ):
            continue
        intent = _load_legible_transition_intent(repo, path)
        if intent.get("head") == expected_head:
            matches.append((path, intent))
    if len(matches) != 1:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"expected one recoverable transition intent for {builder_run_id!r}, found {len(matches)}"
        )
    intent_path, intent = matches[0]
    transition_path, _panel_path = _legible_transition_artifact_paths(
        repo, str(intent["run_id"])
    )
    if transition_path.is_file():
        payload = _load_legible_transition(repo, str(intent["run_id"]))
        return {
            **payload,
            "transition_artifact": transition_path.relative_to(repo).as_posix(),
        }
    _legible_candidate_remote(repo, expected_head)
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main"], check=True)
    server_merge = str(intent["server_merge"])
    if (
        _legible_git(repo, "rev-parse", "origin/main") != server_merge
        or legible_evidence._commit_parents(repo, server_merge)
        != [intent["server_base"], intent["pr_head"]]
        or _legible_git(repo, "rev-parse", f"{server_merge}^{{tree}}")
        != intent["expected_tree"]
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "published Consiliency/agent-harness#347 merge does not match its recovery intent"
        )
    return _seal_legible_transition(repo, intent_path, intent, snapshot)


def _load_legible_transition(repo: Path, run_id: str) -> dict[str, object]:
    run_root = (repo / ".phase-loop" / "runs").resolve()
    transition_path, expected_panel_path = _legible_transition_artifact_paths(repo, run_id)
    path = transition_path.resolve()
    try:
        path.relative_to(run_root)
        payload = _loads_strict_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"cannot load transition run {run_id!r}: {exc}"
        ) from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "legible_pr_transition.v1"
        or payload.get("run_id") != run_id
        or payload.get("status") not in {"transition_sealed", "transition_rebound"}
        or payload.get("seal_sha256") != _legible_transition_digest(payload)
        or not payload.get("builder_run_id")
        or not payload.get("process_start_token")
        or payload.get("pr_state") != "MERGED"
        or not payload.get("pr_merged_at")
        or payload.get("pr_merge_commit") != payload.get("server_merge")
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} failed identity validation"
        )
    panel_rel = payload.get("review_panel_path")
    raw_panel_path = repo / str(panel_rel)
    panel_path = raw_panel_path.resolve()
    try:
        panel_path.relative_to(path.parent)
        panel_bytes = panel_path.read_bytes()
    except (OSError, ValueError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} review panel is unavailable: {exc}"
        ) from exc
    if (
        not isinstance(panel_rel, str)
        or panel_path != expected_panel_path.resolve()
        or raw_panel_path.is_symlink()
        or not panel_path.is_file()
        or hashlib.sha256(panel_bytes).hexdigest() != payload.get("review_panel_sha256")
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} review panel failed digest validation"
        )
    _validate_legible_transition_panel(repo, panel_path, str(payload.get("head", "")))
    _validate_legible_early_prover(repo, payload, panel_path)
    intent_rel = payload.get("transition_intent_path")
    raw_intent_path = repo / str(intent_rel)
    intent_path = raw_intent_path.resolve()
    try:
        intent_path.relative_to(path.parent)
        intent_bytes = intent_path.read_bytes()
    except (OSError, ValueError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} intent is unavailable: {exc}"
        ) from exc
    if (
        not isinstance(intent_rel, str)
        or raw_intent_path.is_symlink()
        or hashlib.sha256(intent_bytes).hexdigest() != payload.get("transition_intent_sha256")
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} intent failed digest validation"
        )
    intent = _load_legible_transition_intent(repo, intent_path)
    if any(
        payload.get(key) != intent.get(key)
        for key in (
            "run_id",
            "head",
            "builder_run_id",
            "process_start_token",
            "server_base",
            "server_merge",
            "pr_head",
            "review_decision",
            "github_review_count",
            "review_panel_path",
            "review_panel_sha256",
            "early_prover_path",
            "early_prover_sha256",
        )
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} drifted from its publish intent"
        )
    if (intent.get("status"), payload.get("status")) not in {
        ("transition_intent", "transition_sealed"),
        ("transition_rebind_intent", "transition_rebound"),
    }:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} has an invalid intent/transition type pairing"
        )
    if payload.get("status") == "transition_rebound" and (
        payload.get("producer") != intent.get("producer")
        or payload.get("merge_published_by") != intent.get("merge_published_by")
        or payload.get("expected_tree") != intent.get("expected_tree")
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"transition run {run_id!r} drifted from its post-merge rebind evidence"
        )
    return payload


def _load_legible_candidate_evidence(repo: Path, candidate_head: str) -> dict[str, object]:
    matches: list[dict[str, object]] = []
    runs_root = repo / ".phase-loop" / "runs"
    for path in runs_root.glob("*/legible-operational-evidence.json"):
        try:
            payload = _loads_strict_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if (
            not isinstance(payload, dict)
            or payload.get("schema") != "legible_evidence.v1"
            or payload.get("stage") != "candidate"
            or payload.get("expected_head") != candidate_head
            or payload.get("seal_sha256") != legible_evidence._operational_evidence_digest(payload)
            or not isinstance(payload.get("sections"), dict)
        ):
            continue
        matches.append(payload)
    if len(matches) != 1:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"expected exactly one sealed candidate evidence for {candidate_head}, found {len(matches)}"
        )
    return matches[0]


def _load_legible_candidate_process(repo: Path, candidate_head: str) -> dict[str, object]:
    payload = _load_legible_candidate_evidence(repo, candidate_head)
    process = payload.get("sections", {}).get("process_attestations", {}).get("candidate")
    if not isinstance(process, dict):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"sealed candidate evidence for {candidate_head} lacks its process identity"
        )
    return process


def _legible_candidate_pr_snapshot(
    repo: Path,
    candidate_head: str,
    *,
    require_merged: bool,
) -> dict[str, object]:
    proc = subprocess.run(
        [
            "gh", "pr", "view", str(_LEGIBLE_CANDIDATE_PR_NUMBER),
            "--repo", "Consiliency/agent-harness", "--json",
            "headRefName,headRefOid,state,baseRefName,mergeCommit,mergedAt,body",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = _loads_strict_json(proc.stdout) if proc.returncode == 0 else None
    except (ValueError, RecursionError):
        payload = None
    merge_commit = payload.get("mergeCommit") if isinstance(payload, dict) else None
    merge_oid = merge_commit.get("oid") if isinstance(merge_commit, Mapping) else None
    body = payload.get("body") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get("headRefOid") != candidate_head
        or not isinstance(payload.get("headRefName"), str)
        or payload.get("baseRefName") != "main"
        or not isinstance(body, str)
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"Consiliency/agent-harness#{_LEGIBLE_CANDIDATE_PR_NUMBER} delivery identity drifted"
        )
    if require_merged and (
        payload.get("state") != "MERGED"
        or not isinstance(payload.get("mergedAt"), str)
        or not payload.get("mergedAt")
        or not isinstance(merge_oid, str)
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"Consiliency/agent-harness#{_LEGIBLE_CANDIDATE_PR_NUMBER} must be MERGED "
            "before canonical-main attestation"
        )
    if not require_merged and payload.get("state") != "OPEN":
        raise legible_evidence.LegibleProcessBootstrapError(
            f"Consiliency/agent-harness#{_LEGIBLE_CANDIDATE_PR_NUMBER} must remain OPEN "
            "during candidate attestation"
        )
    parents = legible_evidence._commit_parents(repo, merge_oid) if merge_oid else []
    return {
        "repository": "Consiliency/agent-harness",
        "number": _LEGIBLE_CANDIDATE_PR_NUMBER,
        "state": payload["state"],
        "base_ref": payload["baseRefName"],
        "head": candidate_head,
        "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "merged_at": payload.get("mergedAt"),
        "merge_commit": merge_oid,
        "parents": parents,
    }


def _legible_candidate_remote(repo: Path, candidate_head: str) -> tuple[str, str]:
    proc = subprocess.run(
        [
            "gh", "pr", "view", str(_LEGIBLE_CANDIDATE_PR_NUMBER),
            "--repo", "Consiliency/agent-harness", "--json",
            "headRefName,headRefOid,state",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        payload = _loads_strict_json(proc.stdout) if proc.returncode == 0 else None
    except (ValueError, RecursionError):
        payload = None
    if (
        not isinstance(payload, dict)
        or payload.get("headRefOid") != candidate_head
        or not isinstance(payload.get("headRefName"), str)
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"Consiliency/agent-harness#{_LEGIBLE_CANDIDATE_PR_NUMBER} remote head "
            "is not the expected final candidate"
        )
    branch = payload["headRefName"]
    remote_ref = f"refs/remotes/origin/{branch}"
    fetch = subprocess.run(
        [
            "git", "-C", str(repo), "fetch", "origin",
            f"refs/heads/{branch}:{remote_ref}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if fetch.returncode != 0 or _legible_git(repo, "rev-parse", remote_ref) != candidate_head:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"cannot bind Consiliency/agent-harness#{_LEGIBLE_CANDIDATE_PR_NUMBER} "
            "to a fetched remote ref"
        )
    return remote_ref, candidate_head


def _partition_legible_verification_commands(
    commands: Sequence[Sequence[str]], stage: str
) -> tuple[list[list[str]], list[str] | None]:
    wrappers = [
        [str(part) for part in command]
        for command in commands
        if "phase_loop_runtime.legible_evidence" in " ".join(str(part) for part in command)
        and "canonical-main" in " ".join(str(part) for part in command)
    ]
    if len(wrappers) != 1:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"expected exactly one canonical-main LEGIBLE evidence wrapper, found {len(wrappers)}"
        )
    wrapper = wrappers[0]
    ordinary = [
        [str(part) for part in command]
        for command in commands
        if [str(part) for part in command] != wrapper
    ]
    return ordinary, wrapper if stage == "canonical-main" else None


def _legible_final_test_environment() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PHASE_LOOP_TDD_EXPECT_LEGIBLE", None)
    env["PYTHONPATH"] = "src"
    apply_run_tmp_env(env, active_run_tmp_dir(), include_claude=False)
    return env


def _run_legible_post_merge_transition(
    *,
    repo: Path,
    expected_head: str,
    builder_run_id: str,
    process_start_token: str,
    snapshot: Mapping[str, object],
) -> dict[str, object]:
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "fetch", "origin", "refs/pull/347/head"], check=True
    )
    _legible_candidate_remote(repo, expected_head)

    merge_value = snapshot.get("mergeCommit")
    server_merge = merge_value.get("oid") if isinstance(merge_value, Mapping) else None
    merged_at = snapshot.get("mergedAt")
    body = snapshot.get("body")
    if (
        snapshot.get("state") != "MERGED"
        or snapshot.get("isDraft") is True
        or snapshot.get("headRefOid") != _LEGIBLE_REFRESH_HEAD
        or snapshot.get("baseRefName") != "main"
        or snapshot.get("baseRefOid") != _LEGIBLE_REFRESH_BASE
        or not isinstance(server_merge, str)
        or not isinstance(merged_at, str)
        or not merged_at
        or not isinstance(body, str)
        or hashlib.sha256(body.encode("utf-8")).hexdigest() != _LEGIBLE_PR_BODY_SHA256
        or _legible_git(repo, "rev-parse", "origin/main") != server_merge
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 snapshot cannot authorize a candidate rebind"
        )

    server_parents = legible_evidence._commit_parents(repo, server_merge)
    refresh_parents = legible_evidence._commit_parents(repo, _LEGIBLE_REFRESH_HEAD)
    if (
        not server_parents
        or len(server_parents) != 2
        or not refresh_parents
        or len(refresh_parents) != 2
        or server_parents[1] != _LEGIBLE_REFRESH_HEAD
        or refresh_parents[1] != _LEGIBLE_REFRESH_BASE
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 ancestry cannot authorize a candidate rebind"
        )
    implementation_base, pr_head = server_parents
    raw_head = refresh_parents[0]
    external_path = legible_evidence._FROZEN_AGENT_HARNESS_347_PATH
    if (
        not legible_evidence._is_ancestor(repo, implementation_base, expected_head)
        or legible_evidence._changed_paths(repo, _LEGIBLE_REFRESH_BASE, pr_head)
        != [external_path]
        or legible_evidence._changed_paths(repo, implementation_base, server_merge)
        != [external_path]
        or legible_evidence._python_semantic_tokens(
            repo, _LEGIBLE_REFRESH_BASE, external_path
        )
        != legible_evidence._python_semantic_tokens(repo, pr_head, external_path)
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 path or candidate identity drifted"
        )

    body_ancestors = _legible_body_ancestors(repo, body)
    if any(
        not legible_evidence._is_ancestor(repo, commit, pr_head)
        for commit in body_ancestors
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 body commit is not an ancestor of its merged head"
        )
    checks = _legible_successful_checks(snapshot)
    if not _legible_reviews_ready(snapshot):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 required reviews are not satisfied"
        )

    expected_tree = legible_evidence._recomputed_merge_tree(
        repo, _LEGIBLE_REFRESH_BASE, implementation_base, pr_head
    )
    raw_blob = legible_evidence._blob_oid(repo, raw_head, external_path)
    refresh_blob = legible_evidence._blob_oid(repo, pr_head, external_path)
    merged_blob = legible_evidence._blob_oid(repo, server_merge, external_path)
    if (
        expected_tree is None
        or _legible_git(repo, "rev-parse", f"{server_merge}^{{tree}}") != expected_tree
        or raw_blob is None
        or refresh_blob is None
        or raw_blob == refresh_blob
        or merged_blob != refresh_blob
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 tree or refreshed blob identity drifted"
        )

    transition_path, panel_path = _legible_transition_artifact_paths(repo, builder_run_id)
    intent_path = _legible_transition_intent_path(repo, builder_run_id)
    run_dir = transition_path.parent
    mkdir_non_group_writable(run_dir)
    if any(path.exists() for path in (transition_path, intent_path, panel_path)):
        raise legible_evidence.LegibleProcessBootstrapError(
            "post-merge transition rebind refuses to overwrite existing builder evidence"
        )

    bundle_path = run_dir / "agent-harness-347-rebind-review-bundle.md"
    bundle_path.write_text(
        "# Consiliency/agent-harness#347 post-merge transition review\n\n"
        f"- candidate head: `{expected_head}`\n"
        f"- immutable merge commit: `{server_merge}`\n"
        f"- merge parents: `{json.dumps(server_parents)}`\n"
        f"- refreshed PR head: `{pr_head}`\n"
        f"- refresh parents: `{json.dumps(refresh_parents)}`\n"
        f"- frozen PR body SHA-256: `{_LEGIBLE_PR_BODY_SHA256}`\n"
        f"- body ancestor commits: `{json.dumps(body_ancestors)}`\n"
        f"- successful check conclusions: `{json.dumps(checks)}`\n"
        f"- singleton changed path: `{external_path}`\n"
        "- semantic-token equality across the refresh: `true`\n"
        "- refreshed blob, not the obsolete raw blob, is present at the merge: `true`\n"
        "- candidate descends from the immutable merge base: `true`\n"
        f"- recomputed private-index merge tree: `{expected_tree}`\n"
        "- this process did not publish or mutate the merged PR: `true`\n",
        encoding="utf-8",
    )
    early_prover_path = _run_legible_c4_early_prover(
        repo, run_dir, expected_head, bundle_path
    )
    early_prover = _loads_strict_json(early_prover_path.read_text(encoding="utf-8"))
    bundle_path.write_text(
        bundle_path.read_text(encoding="utf-8")
        + "\n## Early prover evidence\n\n"
        + f"- artifact: `{early_prover_path.relative_to(repo).as_posix()}`\n"
        + f"- artifact SHA-256: `{hashlib.sha256(early_prover_path.read_bytes()).hexdigest()}`\n"
        + f"- capability: `{early_prover.get('capability')}`\n"
        + f"- binding prover: `{early_prover.get('binding_prover')}`\n"
        + f"- outcome: `{early_prover.get('outcome')}`\n"
        + f"- degraded evidence audit: `{early_prover.get('degraded_evidence_reason')}`\n"
        + f"- status: `{early_prover.get('status')}`\n"
        + f"- usable: `{early_prover.get('usable')}`\n"
        + f"- codex_process_count: {early_prover.get('codex_process_count')}\n"
        + f"- grok_process_count: {early_prover.get('grok_process_count')}\n\n"
        + "## Ratified degraded-evidence interpretation\n\n"
        + "- `EC-REVIEWTRUTH-17` at `specs/phase-plans-v10.md:702` defines this "
        + "zero-launch receipt as the ratified "
        + "degraded-evidence path when Codex preflight fails and Grok confinement is unavailable; "
        + "review continues over the disclosed receipt.\n"
        + "- This transition board does not rewrite `binding_prover=false` in the receipt or "
        + "convert any reviewer verdict into early-prover evidence; EC-REVIEWTRUTH-17's distinct "
        + "Fable binding-prover reduction remains REVIEWTRUTH-owned.\n\n"
        + str(early_prover.get("text", ""))
        + "\n",
        encoding="utf-8",
    )
    brief_path = _write_legible_transition_review_brief(run_dir, expected_head)
    panel_path = _run_legible_panel(
        repo, run_dir, expected_head, bundle_path, brief_path=brief_path
    )
    _validate_legible_transition_panel(repo, panel_path, expected_head)

    intent_payload: dict[str, object] = {
        "schema": "legible_pr_transition_intent.v1",
        "run_id": builder_run_id,
        "status": "transition_rebind_intent",
        "producer": "post_merge_rebind",
        "head": expected_head,
        "builder_run_id": builder_run_id,
        "process_start_token": process_start_token,
        "server_base": implementation_base,
        "server_merge": server_merge,
        "pr_head": pr_head,
        "expected_tree": expected_tree,
        "ready_snapshot": dict(snapshot),
        "review_decision": snapshot.get("reviewDecision"),
        "github_review_count": len(snapshot.get("reviews", []))
        if isinstance(snapshot.get("reviews"), list)
        else 0,
        "review_panel_path": panel_path.relative_to(repo).as_posix(),
        "review_panel_sha256": hashlib.sha256(panel_path.read_bytes()).hexdigest(),
        "early_prover_path": early_prover_path.relative_to(repo).as_posix(),
        "early_prover_sha256": hashlib.sha256(early_prover_path.read_bytes()).hexdigest(),
        "merge_published_by": "Consiliency/agent-harness#347",
    }
    intent_payload["seal_sha256"] = _legible_transition_digest(intent_payload)
    atomic_write_text_durable(
        intent_path,
        json.dumps(intent_payload, indent=2, sort_keys=True) + "\n",
    )
    transition_payload: dict[str, object] = {
        "schema": "legible_pr_transition.v1",
        "run_id": builder_run_id,
        "status": "transition_rebound",
        "producer": "post_merge_rebind",
        "head": expected_head,
        "builder_run_id": builder_run_id,
        "process_start_token": process_start_token,
        "server_base": implementation_base,
        "server_merge": server_merge,
        "pr_head": pr_head,
        "expected_tree": expected_tree,
        "pr_state": "MERGED",
        "pr_merged_at": merged_at,
        "pr_merge_commit": server_merge,
        "review_decision": snapshot.get("reviewDecision"),
        "github_review_count": intent_payload["github_review_count"],
        "review_panel_path": intent_payload["review_panel_path"],
        "review_panel_sha256": intent_payload["review_panel_sha256"],
        "early_prover_path": intent_payload["early_prover_path"],
        "early_prover_sha256": intent_payload["early_prover_sha256"],
        "transition_intent_path": intent_path.relative_to(repo).as_posix(),
        "transition_intent_sha256": hashlib.sha256(intent_path.read_bytes()).hexdigest(),
        "merge_published_by": "Consiliency/agent-harness#347",
        "candidate_requires_integration": True,
    }
    transition_payload["seal_sha256"] = _legible_transition_digest(transition_payload)
    atomic_write_text_durable(
        transition_path,
        json.dumps(transition_payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
    )
    fsync_run_store_durable(repo, builder_run_id)
    return {
        **transition_payload,
        "transition_artifact": transition_path.relative_to(repo).as_posix(),
    }


def _run_legible_pr_transition(
    *, repo: Path, expected_head: str, builder_run_id: str, process_start_token: str
) -> dict[str, object]:
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "fetch", "origin", "refs/pull/347/head"], check=True
    )
    _legible_candidate_remote(repo, expected_head)
    snapshot = _legible_pr_view(repo)
    body = snapshot.get("body")
    base = _legible_git(repo, "rev-parse", "origin/main")
    if (
        snapshot.get("state") != "OPEN"
        or snapshot.get("headRefOid") != _LEGIBLE_REFRESH_HEAD
        or snapshot.get("baseRefName") != "main"
        or snapshot.get("baseRefOid") != _LEGIBLE_REFRESH_BASE
        or not isinstance(body, str)
        or hashlib.sha256(body.encode("utf-8")).hexdigest() != _LEGIBLE_PR_BODY_SHA256
        or legible_evidence._changed_paths(repo, _LEGIBLE_REFRESH_BASE, _LEGIBLE_REFRESH_HEAD)
        != [legible_evidence._FROZEN_AGENT_HARNESS_347_PATH]
        or legible_evidence._python_semantic_tokens(
            repo, _LEGIBLE_REFRESH_BASE, legible_evidence._FROZEN_AGENT_HARNESS_347_PATH
        )
        != legible_evidence._python_semantic_tokens(
            repo, _LEGIBLE_REFRESH_HEAD, legible_evidence._FROZEN_AGENT_HARNESS_347_PATH
        )
        or not legible_evidence._is_ancestor(repo, base, expected_head)
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 pre-merge identity or candidate-base binding drifted"
        )
    body_ancestors = _legible_body_ancestors(repo, body)
    if any(not legible_evidence._is_ancestor(repo, commit, _LEGIBLE_REFRESH_HEAD) for commit in body_ancestors):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 body commit is not an ancestor of its head"
        )
    checks = _legible_successful_checks(snapshot)
    if not _legible_reviews_ready(snapshot):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 required reviews are not satisfied"
        )
    expected_tree = legible_evidence._recomputed_merge_tree(
        repo, _LEGIBLE_REFRESH_BASE, base, _LEGIBLE_REFRESH_HEAD
    )
    if expected_tree is None or legible_evidence._changed_paths(repo, base, expected_tree) != [
        legible_evidence._FROZEN_AGENT_HARNESS_347_PATH
    ]:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 does not produce the frozen clean merge result"
        )
    run_id = f"legible-transition-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(4)}"
    run_dir = repo / ".phase-loop" / "runs" / run_id
    mkdir_non_group_writable(run_dir.parent)
    run_dir.mkdir(mode=0o755, parents=False, exist_ok=False)
    bundle_path = run_dir / "agent-harness-347-review-bundle.md"
    bundle_path.write_text(
        "# Consiliency/agent-harness#347 transition review\n\n"
        "- PR: `https://github.com/Consiliency/agent-harness/pull/347`\n"
        f"- candidate head: `{expected_head}`\n"
        f"- frozen PR head: `{_LEGIBLE_REFRESH_HEAD}`\n"
        f"- merge-time base: `{base}`\n"
        f"- frozen PR body SHA-256: `{_LEGIBLE_PR_BODY_SHA256}`\n"
        f"- body ancestor commits: `{json.dumps(body_ancestors)}`\n"
        f"- successful check conclusions: `{json.dumps(checks)}`\n"
        "- singleton changed path: `"
        f"{legible_evidence._FROZEN_AGENT_HARNESS_347_PATH}`\n"
        "- semantic-token equality at the frozen path: `true`\n"
        "- candidate descends from the merge-time base: `true`\n"
        f"- recomputed private-index merge tree: `{expected_tree}`\n"
        "- recomputed merge changes exactly the singleton frozen path: `true`\n",
        encoding="utf-8",
    )
    early_prover_path = _run_legible_c4_early_prover(
        repo, run_dir, expected_head, bundle_path
    )
    early_prover = _loads_strict_json(early_prover_path.read_text(encoding="utf-8"))
    bundle_path.write_text(
        bundle_path.read_text(encoding="utf-8")
        + "\n## Early prover evidence\n\n"
        + f"- artifact: `{early_prover_path.relative_to(repo).as_posix()}`\n"
        + f"- artifact SHA-256: `{hashlib.sha256(early_prover_path.read_bytes()).hexdigest()}`\n"
        + f"- capability: `{early_prover.get('capability')}`\n"
        + f"- binding prover: `{early_prover.get('binding_prover')}`\n"
        + f"- outcome: `{early_prover.get('outcome')}`\n"
        + f"- degraded evidence audit: `{early_prover.get('degraded_evidence_reason')}`\n"
        + f"- status: `{early_prover.get('status')}`\n"
        + f"- usable: `{early_prover.get('usable')}`\n"
        + f"- codex_process_count: {early_prover.get('codex_process_count')}\n"
        + f"- grok_process_count: {early_prover.get('grok_process_count')}\n\n"
        + "## Ratified degraded-evidence interpretation\n\n"
        + "- `EC-REVIEWTRUTH-17` at `specs/phase-plans-v10.md:702` defines this "
        + "zero-launch receipt as the ratified "
        + "degraded-evidence path when Codex preflight fails and Grok confinement is unavailable; "
        + "review continues over the disclosed receipt.\n"
        + "- This transition board does not rewrite `binding_prover=false` in the receipt or "
        + "convert any reviewer verdict into early-prover evidence; EC-REVIEWTRUTH-17's distinct "
        + "Fable binding-prover reduction remains REVIEWTRUTH-owned.\n\n"
        + str(early_prover.get("text", ""))
        + "\n",
        encoding="utf-8",
    )
    brief_path = _write_legible_transition_review_brief(run_dir, expected_head)
    panel_path = _run_legible_panel(
        repo, run_dir, expected_head, bundle_path, brief_path=brief_path
    )
    _legible_candidate_remote(repo, expected_head)
    if _legible_pr_view(repo) != snapshot:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 changed after review and before mutation"
        )
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main"], check=True)
    if _legible_git(repo, "rev-parse", "origin/main") != base:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness main advanced after review and before mutation"
        )
    if snapshot.get("isDraft") is True:
        subprocess.run(
            ["gh", "pr", "ready", "347", "--repo", "Consiliency/agent-harness"],
            cwd=repo,
            check=True,
        )
    expected_ready_snapshot = dict(snapshot)
    expected_ready_snapshot["isDraft"] = False
    _legible_candidate_remote(repo, expected_head)
    if _legible_pr_view(repo) != expected_ready_snapshot:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 changed while being marked ready"
        )
    if not _legible_reviews_ready(expected_ready_snapshot):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 required reviews are not satisfied"
        )
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main"], check=True)
    if _legible_git(repo, "rev-parse", "origin/main") != base:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness main advanced while the transition was marked ready"
        )
    merge_object = subprocess.run(
        [
            "git", "-C", str(repo), "commit-tree", expected_tree,
            "-p", base, "-p", _LEGIBLE_REFRESH_HEAD,
        ],
        input="Merge Consiliency/agent-harness#347\n",
        capture_output=True,
        text=True,
        check=False,
    )
    server_merge = merge_object.stdout.strip()
    if merge_object.returncode != 0 or re.fullmatch(r"[0-9a-f]{40}", server_merge) is None:
        raise legible_evidence.LegibleProcessBootstrapError(
            "could not create the exact Consiliency/agent-harness#347 merge object"
        )
    intent_path = _legible_transition_intent_path(repo, run_id)
    intent_payload: dict[str, object] = {
        "schema": "legible_pr_transition_intent.v1",
        "run_id": run_id,
        "status": "transition_intent",
        "head": expected_head,
        "builder_run_id": builder_run_id,
        "process_start_token": process_start_token,
        "server_base": base,
        "server_merge": server_merge,
        "pr_head": _LEGIBLE_REFRESH_HEAD,
        "expected_tree": expected_tree,
        "ready_snapshot": expected_ready_snapshot,
        "review_decision": snapshot.get("reviewDecision"),
        "github_review_count": len(snapshot.get("reviews", []))
        if isinstance(snapshot.get("reviews"), list)
        else 0,
        "review_panel_path": panel_path.relative_to(repo).as_posix(),
        "review_panel_sha256": hashlib.sha256(panel_path.read_bytes()).hexdigest(),
        "early_prover_path": early_prover_path.relative_to(repo).as_posix(),
        "early_prover_sha256": hashlib.sha256(early_prover_path.read_bytes()).hexdigest(),
    }
    intent_payload["seal_sha256"] = _legible_transition_digest(intent_payload)
    atomic_write_text_durable(
        intent_path,
        json.dumps(intent_payload, indent=2, sort_keys=True) + "\n",
    )
    fsync_run_store_durable(repo, run_id)
    try:
        publish = subprocess.run(
            ["git", "-C", str(repo), "push", "origin", f"{server_merge}:refs/heads/main"],
            capture_output=True,
            text=True,
            check=False,
        )
    except subprocess.CalledProcessError as exc:
        publish = exc
    if publish.returncode != 0:
        raise legible_evidence.LegibleProcessBootstrapError(
            "atomic Consiliency/agent-harness#347 merge publish was rejected"
        )
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "main"], check=True)
    if (
        _legible_git(repo, "rev-parse", "origin/main") != server_merge
        or
        legible_evidence._commit_parents(repo, server_merge) != [base, _LEGIBLE_REFRESH_HEAD]
        or _legible_git(repo, "rev-parse", f"{server_merge}^{{tree}}") != expected_tree
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 server merge does not match the recomputed tree"
        )
    final_snapshot: dict[str, object] | None = None
    for _attempt in range(30):
        observed_snapshot = _legible_pr_view(repo)
        merged_at = observed_snapshot.get("mergedAt")
        expected_merged_snapshot = dict(expected_ready_snapshot)
        expected_merged_snapshot.update(
            {
                "state": "MERGED",
                "mergeCommit": {"oid": server_merge},
                "mergedAt": merged_at,
            }
        )
        if (
            isinstance(merged_at, str)
            and merged_at
            and observed_snapshot == expected_merged_snapshot
        ):
            final_snapshot = observed_snapshot
            break
        time.sleep(1)
    if final_snapshot is None:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 was not recognized as the exact server merge"
        )
    return _seal_legible_transition(repo, intent_path, intent_payload, final_snapshot)


def _legible_test_record(
    repo: Path,
    *,
    junit_path: Path,
    log_path: Path,
    mode: str,
    execution_head: str,
    exit_code: int,
    argv: list[str],
) -> dict[str, object]:
    evidence = legible_evidence.collect_test_execution_evidence(
        repo, junit_path=junit_path, expected_total=84, mode=mode
    )
    junit_rel = junit_path.resolve().relative_to(repo.resolve()).as_posix()
    log_rel = log_path.resolve().relative_to(repo.resolve()).as_posix()
    log_bytes = log_path.read_bytes()
    capability_bytes = legible_evidence._blob_bytes(
        repo,
        execution_head,
        "phase-loop-runtime/src/phase_loop_runtime/legible_evidence.py",
    )
    record: dict[str, object] = {
        "argv": argv,
        "execution_head": execution_head,
        "exit_code": exit_code,
        "capability_marker_present": (
            capability_bytes is not None
            and legible_evidence._CAPABILITY_MARKER_BYTES in capability_bytes
        ),
        "log_path": log_rel,
        "log_byte_length": len(log_bytes),
        "log_sha256": hashlib.sha256(log_bytes).hexdigest(),
        "junit_path": junit_rel,
        "passed": evidence.passed,
        "skipped": evidence.skipped,
        "failed": evidence.failed,
        "errors": evidence.errors,
    }
    if mode == "forced_red":
        rows = legible_evidence._parse_junit(junit_path)
        record["failure_markers"] = {
            nodeid: message.split("LEGIBLE_RED::", 1)[1].split(":", 1)[0]
            for nodeid, (status, message) in rows.items()
            if status == "failure" and message.startswith("LEGIBLE_RED::")
        }
        record["anchor_nodeids"] = list(evidence.nodeids)
    return record


def _run_legible_c4_early_prover(
    repo: Path, run_dir: Path, expected_head: str, bundle_path: Path
) -> Path:
    degraded_reason = (
        "the REVIEWTRUTH external-tool preflight and isolated workspace-write executor "
        "required by Consiliency/agent-harness#398 are not installed"
    )
    payload = {
        "schema": "legible_c4_early_prover.v1",
        "head": expected_head,
        "bundle_path": bundle_path.relative_to(repo).as_posix(),
        "bundle_sha256": hashlib.sha256(bundle_path.read_bytes()).hexdigest(),
        "role": "early_prover",
        "capability": "can_probe",
        "binding_prover": False,
        "outcome": "DEGRADED_NO_LAUNCH",
        "degraded_evidence_reason": degraded_reason,
        "status": "DEGRADED",
        "usable": False,
        "codex_process_count": 0,
        "grok_process_count": 0,
        "codex_preflight": {
            "verdict": "FAIL",
            "failure_reasons": ["external_tool_preflight_unavailable"],
            "agent_launch_count": 0,
        },
        "codex_launch": {
            "launched": False,
            "codex_process_count": 0,
        },
        "grok_fallback": {
            "os_confinement_available": False,
            "launched": False,
            "grok_process_count": 0,
            "reason": "os_confinement_unavailable",
        },
        "text": f"{degraded_reason}; no early prover process was launched",
    }
    path = run_dir / "c4-early-prover.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _run_legible_panel(
    repo: Path,
    run_dir: Path,
    expected_head: str,
    bundle_path: Path,
    *,
    brief_path: Path | None = None,
) -> Path:
    from .advisor_board.backing import (
        prepare_review_isolation_authorization,
        reset_review_instruction_digest,
        set_review_instruction_digest,
    )
    from .advisor_board.presets import CODE_REVIEW_BOARD
    from .panel_invoker import (
        ReviewLandingTier,
        _govlean_authority_switched,
        _resolve_brief,
        invoke_board,
        president_blocks_landing,
        president_finding_rulings,
        president_forcing_decision,
        review_policy_for_tier,
    )
    from .president_adapter import build_president_invoke

    # ah#736 (CR r2): a run directory carries exactly ONE attempt's board
    # records. A landing (``implementation-panel.json``) written by an earlier
    # attempt must not survive beside this attempt's president record, which
    # may be a refusal -- a reader would see a landing and a refusal for the
    # same run and could not tell which one this attempt produced. Every prior
    # ``implementation-panel*.json`` is invalidated BEFORE any artifact of this
    # attempt is published, so a crash anywhere below leaves no landing record
    # at all rather than the previous attempt's.
    for stale in sorted(run_dir.glob("implementation-panel*.json*")):
        if stale.is_symlink() or stale.is_file():
            stale.unlink()

    stream_dir = run_dir / "implementation-panel-stream"
    invoke_kwargs: dict[str, object] = {
        # This is canonical authority only.  The broker still launches providers
        # in its private output scratch and never mounts this live tree.
        "repo_dir": repo,
        "artifact_ref": str(bundle_path),
        "stream_dir": stream_dir,
    }
    # ah#736: the exact-head implementation board is a production-code landing.
    # Post-switch (GOVLEAN authority in the target's ``plans/manifest.json``) the
    # invoker already refuses a tierless call (``review_landing_tier_required``),
    # so the frozen tier policy -- four named seats + a mandatory president
    # ruling -- is declared here, with the president seam bound to the same board
    # and stream directory the legs use. Pre-switch repos keep the tierless,
    # president-free call byte-for-byte (the invoker applies no landing policy
    # there), so nothing is newly gated before the authority switch.
    landing_policy = None
    president_invoke = None
    if _govlean_authority_switched(repo):
        landing_policy = review_policy_for_tier(ReviewLandingTier.PRODUCTION_CODE)
        from .advisor_board.config import BoardConfigError, load_president_ladder
        from .panel_invoker import PRESIDENT_LADDER_INVALID, PresidentPolicyError

        # The configured president order (built-in < user < repo), refused -- never
        # silently replaced by the built-in order -- when malformed.
        try:
            president_ladder = load_president_ladder(repo, review_base=True)
        except BoardConfigError as exc:
            raise PresidentPolicyError(PRESIDENT_LADDER_INVALID, str(exc)) from exc
        president_invoke = build_president_invoke(
            CODE_REVIEW_BOARD, repo_dir=repo, stream_dir=stream_dir, ladder=president_ladder,
        )
        invoke_kwargs["landing_tier"] = ReviewLandingTier.PRODUCTION_CODE
        invoke_kwargs["president_invoke"] = president_invoke
    if brief_path is not None:
        invoke_kwargs["brief_ref"] = str(brief_path)
    instruction_token: object | None = None
    if invoke_board is _PRODUCTION_INVOKE_BOARD:
        # The operation capability must bind the exact brief that the eventual
        # invoker stages, and the canonical repository that owns the candidate.
        # Provider scratch remains private to the panel implementation.
        resolved_brief = _resolve_brief("review", str(brief_path) if brief_path else None)
        instruction_token = set_review_instruction_digest(resolved_brief)
        try:
            invoke_kwargs["review_authorization"] = prepare_review_isolation_authorization(
                CODE_REVIEW_BOARD,
                bundle_path.read_text(encoding="utf-8"),
                mode="review",
                canonical_repo_authority=repo,
            )
            invoke_kwargs["canonical_repo_authority"] = repo
        except Exception:
            reset_review_instruction_digest(instruction_token)
            raise
    try:
        result = invoke_board(CODE_REVIEW_BOARD, "", **invoke_kwargs)
    finally:
        if instruction_token is not None:
            reset_review_instruction_digest(instruction_token)
    # The candidate tree is a receipt field, so it is resolved only when a leg
    # actually carries broker evidence; a run without brokered legs never needs
    # the head to be a resolvable Git object.
    tree: str | None = None
    legs: list[dict[str, object]] = []
    verdicts: dict[str, str] = {}
    for seat, outcome in zip(CODE_REVIEW_BOARD.seats, result.legs, strict=True):
        lines = [line.strip() for line in outcome.text.splitlines() if line.strip()]
        verdict = lines[-1] if lines and lines[-1] in {"AGREE", "PARTIALLY AGREE", "DISAGREE"} else "EMPTY"
        leg_path = run_dir / f"implementation-panel-{outcome.leg}.json"
        leg_payload = {
            "leg": outcome.leg,
            "model": seat.model,
            "seat_key": outcome.seat_key,
            "status": outcome.status,
            "usable": outcome.usable,
            "verdict": verdict,
            "text": outcome.text,
        }
        placement_evidence = getattr(outcome, "sandbox_placement_evidence", None)
        if isinstance(placement_evidence, Mapping) and placement_evidence:
            # agent-harness#896: where this leg's sandbox was placed, for every leg that
            # staged one -- failed and non-brokered legs included.
            leg_payload["sandbox_placement_evidence"] = dict(placement_evidence)
        broker_evidence = getattr(outcome, "harden_isolation_evidence", None)
        if isinstance(broker_evidence, Mapping):
            # This is the actual parent_unix_broker_v1 observation from the
            # execution boundary, retained beside the run-owned seat result so
            # a later HARDEN evidence reducer need not trust a copied summary.
            leg_payload["harden_isolation_evidence"] = dict(broker_evidence)
            if tree is None:
                tree = subprocess.check_output(
                    ["git", "-C", str(repo), "rev-parse", expected_head + "^{tree}"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                ).strip()
            provider_model = broker_evidence.get("provider_model")
            if not isinstance(provider_model, str) or not provider_model:
                raise legible_evidence.LegibleProcessBootstrapError(
                    "brokered implementation-panel leg lacks resolved provider model"
                )
            receipt_payload = {
                "schema": "harden_broker_run_receipt.v1",
                "head": expected_head,
                "tree": tree,
                "harness": outcome.leg,
                "model": provider_model,
                "seat_key": outcome.seat_key,
                "status": outcome.status,
                "report": outcome.text,
                "report_sha256": hashlib.sha256(outcome.text.encode("utf-8")).hexdigest(),
                "report_bytes": len(outcome.text.encode("utf-8")),
                "broker": dict(broker_evidence),
            }
            receipt_path = run_dir / f"implementation-panel-{outcome.leg}.harden-broker-run.json"
            receipt_path.write_text(
                json.dumps(receipt_payload, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n",
                encoding="utf-8",
            )
            leg_payload["harden_isolation_receipt"] = {
                "path": receipt_path.relative_to(repo).as_posix(),
                "sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
            }
        leg_path.write_text(json.dumps(leg_payload, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
        legs.append(
            {
                key: leg_payload[key]
                for key in ("leg", "model", "seat_key", "status", "usable", "verdict")
            }
            | {
                "artifact_path": leg_path.relative_to(repo).as_posix(),
                "artifact_sha256": hashlib.sha256(leg_path.read_bytes()).hexdigest(),
            }
        )
        verdicts[seat.model] = verdict
    # ah#736: a president refusal surfaces as every leg UNAVAILABLE carrying the
    # typed reason; name it so the operator sees the ruling gap, not a generic
    # disagreement.
    refusal = next(
        (
            str(getattr(outcome, "detail", "") or "")
            for outcome in result.legs
            if str(getattr(outcome, "detail", "") or "").startswith("president_ruling_missing:")
        ),
        None,
    )
    # A board with no eligible seat is blocked before the ladder runs, so no leg names it.
    refusal = refusal or getattr(result, "president_block_reason", None)
    ruling = None
    if landing_policy is not None and landing_policy.requires_president:
        # The ladder walk is persisted BEFORE any landing decision so a refusal,
        # a missing ruling, and a BLOCKING ruling all leave the same durable
        # record (every seam attempt, the finding list, the ruling or the typed
        # refusal) beside the leg artifacts; only ``implementation-panel.json``
        # is withheld.
        ruling = getattr(result, "president", None)
        president_path = run_dir / "implementation-panel-president.json"
        president_payload = {
            "schema": "advisor_board_president.v1",
            "head": expected_head,
            "model": ruling.model if ruling is not None else None,
            "text": ruling.text if ruling is not None else None,
            "rulings": [
                {"finding_id": r.finding_id, "disposition": r.disposition, "reason": r.reason}
                for r in (president_finding_rulings(ruling) if ruling is not None else ())
            ],
            "forcing_decision": president_forcing_decision(ruling) if ruling is not None else None,
            "substantive_rounds": ruling.substantive_rounds if ruling is not None else 0,
            "format_reasks": ruling.format_reasks if ruling is not None else 0,
            "findings": list(getattr(result, "president_findings", ())),
            "attempts": [
                attempt.as_record()
                for attempt in (president_invoke.attempts if president_invoke else ())
            ],
            "refusal": refusal,
        }
        _write_panel_record(
            president_path, json.dumps(president_payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
    if len(legs) != 4 or any(
        leg["status"] != "OK" or leg["usable"] is not True or leg["verdict"] != "AGREE"
        for leg in legs
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "mandatory exact-head LEGIBLE implementation board did not unanimously AGREE"
            + (f" ({refusal})" if refusal else "")
        )
    if landing_policy is not None and landing_policy.requires_president:
        # ah#736: the ruling is mandatory whenever the tier says so -- a result
        # without one (a stand-in board, a refusal, an older invoker) fails the
        # landing closed instead of passing on the seat verdicts alone.
        if ruling is None:
            raise legible_evidence.LegibleProcessBootstrapError(
                "mandatory exact-head LEGIBLE implementation board returned no president ruling"
                + (f" ({refusal})" if refusal else "")
            )
        if president_blocks_landing(ruling):
            raise legible_evidence.LegibleProcessBootstrapError(
                "president ruled a LEGIBLE implementation board finding BLOCKING"
            )
    panel_path = run_dir / "implementation-panel.json"
    panel_payload: dict[str, object] = {
        "schema": "advisor_board.v1",
        "head": expected_head,
        "bundle_path": bundle_path.relative_to(repo).as_posix(),
        "bundle_sha256": hashlib.sha256(bundle_path.read_bytes()).hexdigest(),
        "legs": legs,
        "verdicts": verdicts,
    }
    if brief_path is not None:
        panel_payload.update(
            {
                "brief_path": brief_path.relative_to(repo).as_posix(),
                "brief_sha256": hashlib.sha256(brief_path.read_bytes()).hexdigest(),
            }
        )
    _write_panel_record(
        panel_path,
        json.dumps(
            panel_payload,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
    )
    return panel_path


def _write_panel_record(path: Path, text: str) -> None:
    """Publish a board record atomically: the file is either the previous
    invalidated state (absent) or the complete new record, never a partial
    write that a later reader could mistake for a landing decision."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_legible_builder_process(
    repo: Path,
    builder_dir: Path,
    builder_run_id: str,
    phase_candidate: str,
) -> dict[str, object]:
    path = builder_dir / "legible-builder-process.json"
    expected_fields = {
        "schema",
        "run_id",
        "stage",
        "head",
        "bootstrap_head",
        "repo_realpath",
        "cli_path",
        "cli_sha256",
        "python_executable",
        "process_id",
        "process_start_token",
        "loaded_runtime_blobs",
    }
    try:
        payload = _loads_strict_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise legible_evidence.LegibleProcessBootstrapError(
            "builder process identity is missing or malformed"
        ) from exc
    if (
        path.is_symlink()
        or not isinstance(payload, dict)
        or set(payload) != expected_fields
        or payload.get("schema") != "legible_builder_process.v1"
        or payload.get("run_id") != builder_run_id
        or payload.get("stage") != "builder"
        or payload.get("head") != phase_candidate
        or payload.get("bootstrap_head") != phase_candidate
        or not isinstance(payload.get("process_id"), int)
        or payload.get("process_id", 0) <= 0
        or not isinstance(payload.get("python_executable"), str)
        or not payload.get("python_executable")
        or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("process_start_token", "")))
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "builder process identity is not bound to the phase candidate"
        )
    loaded = payload.get("loaded_runtime_blobs")
    if (repo / "plans" / "phase-plan-v10-LEGIBLE.md").is_file():
        if not isinstance(loaded, Mapping) or set(loaded) != set(
            legible_evidence._LOADED_ATTESTATION_RUNTIME_PATHS
        ):
            raise legible_evidence.LegibleProcessBootstrapError(
                "builder process identity lacks the exact runtime inventory"
            )
        cli_path = Path(str(payload.get("cli_path", "")))
        try:
            cli_bytes = cli_path.read_bytes()
        except OSError as exc:
            raise legible_evidence.LegibleProcessBootstrapError(
                "builder process identity CLI path is unreadable"
            ) from exc
        if (
            cli_path.is_symlink()
            or hashlib.sha256(cli_bytes).hexdigest() != payload.get("cli_sha256")
        ):
            raise legible_evidence.LegibleProcessBootstrapError(
                "builder process identity CLI bytes drifted"
            )
        for rel, record in loaded.items():
            blob_bytes = legible_evidence._blob_bytes(repo, phase_candidate, rel)
            if (
                not isinstance(record, Mapping)
                or set(record) != {"path", "blob_oid", "byte_length", "sha256"}
                or record.get("path") != rel
                or record.get("blob_oid") != legible_evidence._blob_oid(repo, phase_candidate, rel)
                or blob_bytes is None
                or record.get("byte_length") != len(blob_bytes)
                or record.get("sha256") != hashlib.sha256(blob_bytes).hexdigest()
            ):
                raise legible_evidence.LegibleProcessBootstrapError(
                    f"builder process identity runtime drift: {rel}"
                )
    return payload


def _run_legible_operational_attestation(
    *,
    repo: Path,
    plan: Path,
    stage: str,
    expected_head: str,
    builder_run_id: str,
    candidate_head: str | None,
    process_start_token: str,
    loaded_runtime_blobs: Mapping[str, object],
) -> dict[str, object]:
    repo = repo.resolve()
    snapshot = _legible_pr_view(repo)
    if snapshot.get("state") == "OPEN":
        if stage != "candidate" or candidate_head is not None:
            raise legible_evidence.LegibleProcessBootstrapError(
                "the Consiliency/agent-harness#347 transition is candidate-stage only"
            )
        return _run_legible_pr_transition(
            repo=repo,
            expected_head=expected_head,
            builder_run_id=builder_run_id,
            process_start_token=process_start_token,
        )
    if snapshot.get("state") != "MERGED":
        raise legible_evidence.LegibleProcessBootstrapError(
            f"Consiliency/agent-harness#347 has unsupported state {snapshot.get('state')!r}"
        )

    if stage == "candidate" and candidate_head is None:
        transition_path, _panel_path = _legible_transition_artifact_paths(repo, builder_run_id)
        if transition_path.is_file():
            transition = _load_legible_transition(repo, builder_run_id)
            if transition.get("head") != expected_head:
                raise legible_evidence.LegibleProcessBootstrapError(
                    "completed C4 transition is bound to a different candidate"
                )
            return {
                **transition,
                "transition_artifact": transition_path.relative_to(repo).as_posix(),
            }
        builder_intents: list[Path] = []
        for path in (repo / ".phase-loop" / "runs").glob(
            "*/legible-pr-transition-intent.json"
        ):
            try:
                raw = _loads_strict_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(raw, dict) and raw.get("builder_run_id") == builder_run_id:
                builder_intents.append(path)
        if builder_intents:
            return _recover_legible_pr_transition(
                repo,
                expected_head=expected_head,
                builder_run_id=builder_run_id,
                snapshot=snapshot,
            )
        return _run_legible_post_merge_transition(
            repo=repo,
            expected_head=expected_head,
            builder_run_id=builder_run_id,
            process_start_token=process_start_token,
            snapshot=snapshot,
        )

    transition = _load_legible_transition(repo, builder_run_id)
    source_builder_run_id = str(transition["builder_run_id"])
    transition_panel_path = repo / str(transition["review_panel_path"])
    transition_panel = _loads_strict_json(transition_panel_path.read_text(encoding="utf-8"))
    transition_evidence_paths = (
        repo / str(transition["early_prover_path"]),
        repo / str(transition_panel["bundle_path"]),
        repo / str(transition_panel["brief_path"]),
    )

    integration = expected_head if stage == "candidate" else candidate_head
    if not integration or not legible_evidence._is_ancestor(repo, integration, expected_head):
        raise legible_evidence.LegibleProcessBootstrapError(
            "canonical-main attestation is not descended from the supplied candidate head"
        )
    integration_parents = legible_evidence._commit_parents(repo, integration)
    if not integration_parents or len(integration_parents) != 2:
        raise legible_evidence.LegibleProcessBootstrapError(
            "candidate head is not the required two-parent target integration"
        )
    phase_candidate, server_merge = integration_parents
    server_parents = legible_evidence._commit_parents(repo, server_merge)
    if not server_parents or len(server_parents) != 2:
        raise legible_evidence.LegibleProcessBootstrapError(
            "Consiliency/agent-harness#347 server merge is not a two-parent merge"
        )
    implementation_base, pr_head = server_parents
    merge_oid = snapshot.get("mergeCommit")
    if isinstance(merge_oid, Mapping):
        merge_oid = merge_oid.get("oid")
    body = snapshot.get("body")
    if (
        merge_oid != server_merge
        or snapshot.get("headRefOid") != pr_head
        or pr_head != _LEGIBLE_REFRESH_HEAD
        or not isinstance(snapshot.get("mergedAt"), str)
        or not snapshot.get("mergedAt")
        or not isinstance(body, str)
        or hashlib.sha256(body.encode("utf-8")).hexdigest() != _LEGIBLE_PR_BODY_SHA256
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 identity drifted"
        )
    if (
        transition.get("head") != phase_candidate
        or transition.get("server_merge") != server_merge
        or transition.get("pr_head") != pr_head
        or transition.get("pr_state") != snapshot.get("state")
        or transition.get("pr_merged_at") != snapshot.get("mergedAt")
        or transition.get("pr_merge_commit") != merge_oid
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "C4 transition identity is not bound to the merged PR and phase candidate"
        )
    body_ancestors = _legible_body_ancestors(repo, body)
    checks = _legible_successful_checks(snapshot)
    if not _legible_reviews_ready(snapshot):
        raise legible_evidence.LegibleProcessBootstrapError(
            "merged Consiliency/agent-harness#347 review state is not satisfied"
        )

    builder_dir = (repo / ".phase-loop" / "runs" / source_builder_run_id).resolve()
    try:
        builder_dir.relative_to((repo / ".phase-loop" / "runs").resolve())
    except ValueError as exc:
        raise legible_evidence.LegibleProcessBootstrapError("builder run identity escapes runner root") from exc
    default_junit = builder_dir / "legible-tests-only-default.junit.xml"
    red_junit = builder_dir / "legible-tests-only-red.junit.xml"
    default_log = builder_dir / "legible-tests-only-default.log"
    red_log = builder_dir / "legible-tests-only-red.log"
    if not all(path.is_file() for path in (default_junit, red_junit, default_log, red_log)):
        raise legible_evidence.LegibleProcessBootstrapError(
            f"builder run {source_builder_run_id!r} lacks the frozen default/RED JUnit and raw-log pairs"
        )
    builder_process = _load_legible_builder_process(
        repo, builder_dir, source_builder_run_id, phase_candidate
    )
    builder_token = str(builder_process["process_start_token"])
    if builder_token == process_start_token:
        raise legible_evidence.LegibleProcessBootstrapError("builder and attester process identities collide")

    run_id = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-legible-attest-{secrets.token_hex(4)}"
    run_dir = repo / ".phase-loop" / "runs" / run_id
    mkdir_non_group_writable(run_dir.parent)
    run_dir.mkdir(mode=0o755, parents=False, exist_ok=False)
    candidate_remote_ref, candidate_remote_oid = _legible_candidate_remote(repo, integration)
    implementation_pr_snapshot = _legible_candidate_pr_snapshot(
        repo,
        integration,
        require_merged=stage == "canonical-main",
    )
    prior_candidate_evidence: dict[str, object] | None = None
    if stage == "canonical-main":
        prior_candidate_evidence = _load_legible_candidate_evidence(repo, integration)
        prior_implementation_pr = (
            prior_candidate_evidence.get("sections", {})
            .get("chronology", {})
            .get("implementation_pull_request")
        )
        if not isinstance(prior_implementation_pr, Mapping) or any(
            prior_implementation_pr.get(field) != implementation_pr_snapshot.get(field)
            for field in ("repository", "number", "base_ref", "head", "body_sha256")
        ):
            raise legible_evidence.LegibleProcessBootstrapError(
                "merged implementation pull request drifted from candidate evidence"
            )
    roadmap = repo / "specs" / "phase-plans-v10.md"
    commands, operational_exemptions = verification_commands_from_plan(plan)
    commands, post_aggregate_command = _partition_legible_verification_commands(commands, stage)
    suite_command, suite_findings = resolve_suite_command_doc(repo, roadmap, plan)
    if suite_findings:
        raise legible_evidence.LegibleProcessBootstrapError(suite_findings[0].message)
    verification_result = run_verification(
        repo,
        run_dir,
        commands,
        suite_command,
        None,
        float(os.environ.get("PHASE_LOOP_VERIFY_TIMEOUT_SECONDS", "1200")),
        operational_exemptions=operational_exemptions,
        python_pin=resolve_python_pin(roadmap, plan),
        phase_alias="LEGIBLE",
    )
    artifact_path = run_dir / VERIFICATION_ARTIFACT_NAME
    verification_validation = validate_verification_artifact(artifact_path)
    if not verification_validation.ok:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"broad attestation verification failed: {verification_validation.code}"
        )

    final_junit = run_dir / "legible-final.junit.xml"
    final_log = run_dir / "legible-final.log"
    final_env = _legible_final_test_environment()
    final_argv = [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_legible_roadmap_contract.py",
        "tests/test_legible_evidence.py",
        f"--junitxml={final_junit.resolve()}",
        "-q",
    ]
    final_run = subprocess.run(
        final_argv,
        cwd=repo / "phase-loop-runtime",
        env=final_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=float(os.environ.get("PHASE_LOOP_VERIFY_TIMEOUT_SECONDS", "1200")),
    )
    final_log.write_bytes(final_run.stdout)
    if final_run.returncode != 0:
        raise legible_evidence.LegibleProcessBootstrapError(
            f"installed-marker LEGIBLE JUnit failed with exit {final_run.returncode}"
        )

    probe_records: list[dict[str, object]] = []
    probe_paths: list[Path] = []
    probe_data = legible_evidence.roadmap_assumptions.load_probe_sidecar(repo)
    for probe in probe_data["probes"]:
        observation = legible_evidence.roadmap_assumptions.observe_assumption_probe(repo, probe)
        finding = legible_evidence.roadmap_assumptions._evaluate(probe["expected"], observation)
        if finding is not None:
            raise legible_evidence.LegibleProcessBootstrapError(
                f"roadmap assumption probe {probe['id']} failed: {finding}"
            )
        state = "resolved"
        if probe["kind"] == "reviewtruth_fable_transition":
            state = legible_evidence.roadmap_assumptions._classify_reviewtruth_transition(observation) or ""
        if state not in {"pending", "resolved"}:
            raise legible_evidence.LegibleProcessBootstrapError(
                f"roadmap assumption probe {probe['id']} has no closed transition state"
            )
        response_path = run_dir / f"{probe['id'].lower()}.json"
        response_path.write_text(
            json.dumps(
                {"probe_id": probe["id"], "state": state, "observation": observation},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        response_bytes = response_path.read_bytes()
        probe_paths.append(response_path)
        probe_records.append(
            {
                "schema": "roadmap_assumption_probe.v1",
                "probe_id": probe["id"],
                "state": state,
                "response_path": response_path.relative_to(repo).as_posix(),
                "response_sha256": hashlib.sha256(response_bytes).hexdigest(),
                "response_byte_length": len(response_bytes),
            }
        )

    bundle_path = run_dir / "implementation-review-bundle.md"
    bundle_path.write_text(
        "# LEGIBLE exact-head implementation review\n\n"
        f"- head: `{expected_head}`\n"
        f"- candidate: `{integration}`\n"
        f"- plan: `{plan}`\n"
        f"- roadmap: `{roadmap}`\n"
        "- inspect the referenced checkout and finish with exactly AGREE or DISAGREE\n",
        encoding="utf-8",
    )
    panel_path = _run_legible_panel(repo, run_dir, expected_head, bundle_path)

    pr_snapshot_path = run_dir / "agent-harness-347-snapshot.json"
    refresh_parents = legible_evidence._commit_parents(repo, pr_head)
    pr_snapshot = {
        "base": implementation_base,
        "refresh_base": _LEGIBLE_REFRESH_BASE,
        "state": transition["pr_state"],
        "merged_at": transition["pr_merged_at"],
        "body": body,
        "body_ancestor_commits": body_ancestors,
        "changed_paths": [legible_evidence._FROZEN_AGENT_HARNESS_347_PATH],
        "checks": checks,
        "head": pr_head,
        "head_tree": _legible_git(repo, "rev-parse", f"{pr_head}^{{tree}}"),
        "merge_commit": server_merge,
        "merge_tree": _legible_git(repo, "rev-parse", f"{server_merge}^{{tree}}"),
        "review_decision": transition["review_decision"],
        "github_review_count": transition["github_review_count"],
        "refresh_parents": refresh_parents,
        "remote_head_oid": pr_head,
    }
    pr_snapshot_path.write_text(
        json.dumps(pr_snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    frozen_nodeids = legible_evidence._load_frozen_nodeids(repo)
    owned_digest = hashlib.sha256(
        "".join(f"{path}\n" for path in legible_evidence._LEGIBLE_OWNED_PATHS).encode("utf-8")
    ).hexdigest()
    frozen_refs = {
        "tests_landing": _LEGIBLE_TESTS_LANDING,
        "implementation_base": implementation_base,
        "phase_candidate": phase_candidate,
        "candidate_head": integration,
    }
    cli_path = repo / "phase-loop-runtime" / "src" / "phase_loop_runtime" / "cli.py"
    roadmap_status = legible_evidence.collect_roadmap_status(repo, required=True)
    refresh_tree = legible_evidence._recomputed_merge_tree(
        repo, _LEGIBLE_REFRESH_BASE, _LEGIBLE_REFRESH_BASE, pr_head
    )
    server_tree = legible_evidence._recomputed_merge_tree(
        repo, _LEGIBLE_REFRESH_BASE, implementation_base, pr_head
    )
    integration_tree = legible_evidence._recomputed_merge_tree(
        repo, implementation_base, phase_candidate, server_merge
    )
    external_path = legible_evidence._FROZEN_AGENT_HARNESS_347_PATH
    current_process = {
        "run_id": run_id,
        "parent_run_id": builder_run_id,
        "head": expected_head,
        "bootstrap_head": expected_head,
        "repo_realpath": str(repo),
        "cli_path": str(cli_path),
        "cli_sha256": hashlib.sha256(cli_path.read_bytes()).hexdigest(),
        "python_executable": sys.executable,
        "process_start_token": process_start_token,
        "loaded_runtime_blobs": dict(loaded_runtime_blobs),
    }
    process_attestations: dict[str, Mapping[str, object]] = {
        "builder": builder_process,
        "transition": {
            "run_id": builder_run_id,
            "parent_run_id": source_builder_run_id,
            "process_start_token": transition["process_start_token"],
        },
    }
    if stage == "candidate":
        process_attestations["candidate"] = current_process
    else:
        assert prior_candidate_evidence is not None
        prior_candidate = (
            prior_candidate_evidence.get("sections", {})
            .get("process_attestations", {})
            .get("candidate")
        )
        if not isinstance(prior_candidate, dict):
            raise legible_evidence.LegibleProcessBootstrapError(
                "sealed candidate evidence lacks its process identity"
            )
        process_attestations["candidate"] = prior_candidate
        current_process["parent_run_id"] = prior_candidate["run_id"]
        process_attestations["canonical_main"] = current_process
    default_argv = [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_legible_roadmap_contract.py",
        "tests/test_legible_evidence.py",
        f"--junitxml={default_junit.resolve()}",
        "-q",
    ]
    red_argv = [
        *default_argv[:-2],
        f"--junitxml={red_junit.resolve()}",
        "-q",
    ]
    sections: dict[str, Mapping[str, object]] = {
        "roadmap_status": roadmap_status,
        "chronology": {
            "refresh_base": _LEGIBLE_REFRESH_BASE,
            "original_tests_landing": _LEGIBLE_ORIGINAL_TESTS_LANDING,
            "tests_landing": _LEGIBLE_TESTS_LANDING,
            "implementation_base": implementation_base,
            "phase_candidate": phase_candidate,
            "pr_head": pr_head,
            "server_merge": server_merge,
            "candidate_head": integration,
            "candidate_remote_ref": candidate_remote_ref,
            "candidate_remote_oid": candidate_remote_oid,
            "implementation_pull_request": implementation_pr_snapshot,
            "plan_path": plan.relative_to(repo).as_posix(),
            "plan_sha256": hashlib.sha256(plan.read_bytes()).hexdigest(),
            "roadmap_path": roadmap.relative_to(repo).as_posix(),
            "roadmap_sha256": hashlib.sha256(roadmap.read_bytes()).hexdigest(),
            "owned_paths": list(legible_evidence._LEGIBLE_OWNED_PATHS),
            "owned_paths_count": len(legible_evidence._LEGIBLE_OWNED_PATHS),
            "owned_paths_sha256": owned_digest,
            "original_frozen_test_blobs": {
                rel: legible_evidence._blob_oid(repo, _LEGIBLE_ORIGINAL_TESTS_LANDING, rel)
                for rel in legible_evidence.FROZEN_TEST_PATHS
            },
            "frozen_test_blobs": {
                rel: {
                    name: legible_evidence._blob_oid(repo, ref, rel)
                    for name, ref in frozen_refs.items()
                }
                for rel in legible_evidence.FROZEN_TEST_PATHS
            },
        },
        "process_attestations": process_attestations,
        "test_execution": {
            "nodeid_count": len(frozen_nodeids),
            "nodeid_digest": hashlib.sha256("\n".join(frozen_nodeids).encode("utf-8")).hexdigest(),
            "default": _legible_test_record(
                repo,
                junit_path=default_junit,
                log_path=default_log,
                mode="default",
                execution_head=implementation_base,
                exit_code=0,
                argv=default_argv,
            ),
            "forced_red": _legible_test_record(
                repo,
                junit_path=red_junit,
                log_path=red_log,
                mode="forced_red",
                execution_head=implementation_base,
                exit_code=1,
                argv=red_argv,
            ),
            "final": _legible_test_record(
                repo,
                junit_path=final_junit,
                log_path=final_log,
                mode="final",
                execution_head=expected_head,
                exit_code=final_run.returncode,
                argv=final_argv,
            ),
        },
        "pull_request": {
            "repository": "Consiliency/agent-harness",
            "number": 347,
            "state": transition["pr_state"],
            "merged_at": transition["pr_merged_at"],
            "review_decision": transition["review_decision"],
            "github_review_count": transition["github_review_count"],
            "base": implementation_base,
            "refresh_base": _LEGIBLE_REFRESH_BASE,
            "head": pr_head,
            "remote_head_oid": pr_head,
            "merge_commit": server_merge,
            "parents": [implementation_base, pr_head],
            "refresh_parents": refresh_parents,
            "body_ancestor_commits": body_ancestors,
            "snapshot_path": pr_snapshot_path.relative_to(repo).as_posix(),
            "snapshot_sha256": hashlib.sha256(pr_snapshot_path.read_bytes()).hexdigest(),
            "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "changed_paths": [external_path],
            "comment_tokens_equal": True,
            "external_blobs": {
                "refresh_base": legible_evidence._blob_oid(repo, _LEGIBLE_REFRESH_BASE, external_path),
                "implementation_base": legible_evidence._blob_oid(repo, implementation_base, external_path),
                "phase_candidate": legible_evidence._blob_oid(repo, phase_candidate, external_path),
                "head": legible_evidence._blob_oid(repo, pr_head, external_path),
                "server_merge": legible_evidence._blob_oid(repo, server_merge, external_path),
                "integration": legible_evidence._blob_oid(repo, integration, external_path),
            },
            "recomputed_trees": {
                "refresh": refresh_tree,
                "server": server_tree,
                "integration": integration_tree,
            },
        },
        "target_integration": {
            "candidate": phase_candidate,
            "server_merge": server_merge,
            "integration": integration,
            "parents": [phase_candidate, server_merge],
            "recomputed_tree": integration_tree,
        },
        "assumption_probes": {"execution_head": expected_head, "records": probe_records},
        "artifacts": {"records": []},
    }
    artifact_sources = [
        repo / roadmap_status["registry_path"],
        roadmap,
        repo / legible_evidence.roadmap_assumptions.PROBE_SIDECAR_REL,
        plan,
        repo / "plans" / "manifest.json",
        *(repo / rel for rel in legible_evidence._LOADED_ATTESTATION_RUNTIME_PATHS),
        *_legible_transition_artifact_paths(repo, builder_run_id),
        _legible_transition_intent_path(repo, builder_run_id),
        *transition_evidence_paths,
        *(repo / rel for rel in legible_evidence.FROZEN_TEST_PATHS),
        default_junit,
        red_junit,
        final_junit,
        default_log,
        red_log,
        builder_dir / "legible-builder-process.json",
        final_log,
        artifact_path,
        run_dir / VERIFICATION_LOG_NAME,
        bundle_path,
        panel_path,
        *sorted(run_dir.glob("implementation-panel-*.json")),
        *probe_paths,
        pr_snapshot_path,
    ]
    if prior_candidate_evidence is not None:
        candidate_run_id = (
            prior_candidate_evidence.get("sections", {})
            .get("process_attestations", {})
            .get("candidate", {})
            .get("run_id")
        )
        if not isinstance(candidate_run_id, str) or not candidate_run_id:
            raise legible_evidence.LegibleProcessBootstrapError(
                "sealed candidate evidence lacks its run identity"
            )
        artifact_sources.append(
            repo
            / ".phase-loop"
            / "runs"
            / candidate_run_id
            / "legible-operational-evidence.json"
        )
    unique_sources = {path.resolve(): path for path in artifact_sources}
    sections["artifacts"] = {
        "records": [_legible_file_record(repo, unique_sources[path]) for path in sorted(unique_sources)]
    }
    evidence_path = _finalize_legible_operational_evidence(
        repo=repo,
        run_dir=run_dir,
        artifact_path=artifact_path,
        stage=stage,
        expected_head=expected_head,
        bootstrap_head=expected_head,
        process_start_token=process_start_token,
        sections=sections,
        post_aggregate_command=post_aggregate_command,
        post_aggregate_timeout_s=float(
            os.environ.get("PHASE_LOOP_VERIFY_TIMEOUT_SECONDS", "1200")
        ),
    )
    if stage == "canonical-main":
        verification = legible_evidence.validate_operational_evidence(
            repo=repo, path=evidence_path, stage=stage, expected_head=expected_head
        )
        if not verification.ok:
            raise legible_evidence.LegibleProcessBootstrapError(
                f"canonical-main LEGIBLE wrapper failed: {verification.finding}"
            )
    return {
        "status": "sealed",
        "head": expected_head,
        "candidate_head": integration,
        "builder_run_id": builder_run_id,
        "run_id": run_id,
        "verification_artifact": str(artifact_path.relative_to(repo)),
        "evidence_path": str(evidence_path.relative_to(repo)),
        "verification_run_id": verification_result.run_id,
    }


def run_legible_operational_attestation(
    *,
    repo: Path,
    stage: str,
    expected_head: str,
    builder_run_id: str,
    candidate_head: str | None,
    process_start_token: str,
    loaded_runtime_blobs: Mapping[str, object] | None,
) -> dict[str, object]:
    """Fresh-process LEGIBLE attestation entrypoint.

    Registry-free fixture repositories do not carry the LEGIBLE plan and retain
    the public bootstrap behavior. The canonical plan is handled by the closed
    runner-owned collector below.
    """
    plan = Path(repo) / "plans" / "phase-plan-v10-LEGIBLE.md"
    if not plan.is_file() or not _legible_verification_sidecar_declared(plan):
        return {
            "status": "not_applicable",
            "head": expected_head,
            "builder_run_id": builder_run_id,
            "candidate_head": candidate_head,
            "process_start_token": process_start_token,
        }
    if not isinstance(loaded_runtime_blobs, Mapping) or set(loaded_runtime_blobs) != set(
        legible_evidence._LOADED_ATTESTATION_RUNTIME_PATHS
    ):
        raise legible_evidence.LegibleProcessBootstrapError(
            "canonical LEGIBLE attestation lacks pre-import runtime records"
        )
    return _run_legible_operational_attestation(
        repo=Path(repo),
        plan=plan,
        stage=stage,
        expected_head=expected_head,
        builder_run_id=builder_run_id,
        candidate_head=candidate_head,
        process_start_token=process_start_token,
        loaded_runtime_blobs=loaded_runtime_blobs,
    )


def _run_execute_verification_impl(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path,
    artifacts: dict[str, Path],
    phase_alias: str | None = None,
) -> dict[str, object]:
    run_dir = artifacts.get("root")
    if run_dir is None:
        return {
            "ok": False,
            "code": "missing_run_dir",
            "blocker_summary": "Runner-owned verification requires an observed run directory.",
        }
    commands, operational_exemptions = verification_commands_from_plan(plan)
    suite_command, suite_findings = resolve_suite_command_doc(repo, roadmap, plan)
    if suite_findings:
        return {
            "ok": False,
            "code": suite_findings[0].code,
            "blocker_summary": suite_findings[0].message,
            "suite_command": None,
            "operational_exemptions": operational_exemptions,
        }
    manifests = detect_changed_dependency_manifests(repo, "HEAD")
    install_argv = resolve_install_command(repo, manifests) if manifests else None
    env_refresh = (
        {"triggered": True, "manifests": manifests, "install_argv": install_argv or [], "exit_code": 127}
        if manifests and install_argv is None
        else ({"triggered": True, "manifests": manifests, "install_argv": install_argv} if manifests else None)
    )
    # agent-harness#1139: observe each declared producer invocation on its own, so the
    # record credits a producer only with what IT wrote. Evidence only: nothing here can
    # change the verification outcome, and nothing is written into run_dir or
    # verification.json.
    output_recorder = None
    output_record_error: str | None = None
    try:
        output_recorder = generated_outputs.ProducerRecorder.for_repo(repo)
    except Exception as exc:  # noqa: BLE001 - an invalid declaration records nothing (audit exits 2)
        output_record_error = f"generated-outputs declaration unusable: {exc}"
    from .phase_test_outcomes import OutcomeObserver, _failure, observe_phase_tests, stored_phase_context, expected_phase_context
    try:
        attempt_context = getattr(artifacts, "phase_test_context", None)
        if attempt_context is None:
            from .discovery import parse_frontmatter_document
            context_alias = phase_alias or str(parse_frontmatter_document(plan.read_text()).get("phase", "unknown"))
            attempt_context = stored_phase_context(repo, context_alias, roadmap)
    except Exception as exc:
        attempt_context = _failure(exc)
    if phase_alias is None and attempt_context is not None:
        phase_alias = str(attempt_context.get("phase_alias", "unknown"))
    outcome_observer = OutcomeObserver(repo, run_dir, plan, attempt_context, commands, suite_command, phase_alias or "unknown") if attempt_context is not None else None
    with observe_verification_stages(output_recorder), observe_phase_tests(outcome_observer):
        result = run_verification(
            repo,
            run_dir,
            commands,
            suite_command,
            env_refresh,
            float(os.environ.get("PHASE_LOOP_VERIFY_TIMEOUT_SECONDS", "1200")),
            operational_exemptions=operational_exemptions,
            python_pin=resolve_python_pin(roadmap, plan),
            phase_alias=phase_alias,  # ah#85: record the LIVE run alias, not re-derived current_phase
        )
    if output_recorder is not None:
        try:
            output_recorder.write(
                source="runner-verification", run_id=result.run_id, phase_alias=phase_alias
            )
        except Exception as exc:  # noqa: BLE001 - missing evidence leaves the outputs blocking
            output_recorder.errors.append(f"record write failed: {exc}")
        if output_recorder.errors:
            output_record_error = "; ".join(output_recorder.errors)
    if output_record_error:
        # Visible, never silent: the audit would otherwise only say "no producer record".
        print(f"phase-loop: generated-outputs recording problem: {output_record_error}", file=sys.stderr)
    artifact_path = run_dir / VERIFICATION_ARTIFACT_NAME
    attribution = outcome_observer.finalize(artifact_path) if outcome_observer is not None else {"disposition": "legacy_unchecked"}

    # LEGIBLE (v10 SL-2, IF-0-LEGIBLE-2): narrowly scoped to the LEGIBLE plan's
    # own execution only (see ``_legible_verification_sidecar_declared``).
    # Every other phase's ``run_verification``/validation call is byte-for-byte
    # unchanged.
    sidecar_declared = _legible_verification_sidecar_declared(plan)
    sidecar_error: str | None = None
    if sidecar_declared:
        try:
            _capture_and_bind_legible_sidecar(repo=repo, run_dir=run_dir, artifact_path=artifact_path)
        except Exception as exc:  # noqa: BLE001 - a required-sidecar failure blocks, it never crashes the runner
            sidecar_error = str(exc)

    required_namespaces = (legible_evidence.EXTENSION_NAMESPACE,) if sidecar_declared and sidecar_error is None else ()
    with expected_phase_context(attempt_context):
        validation = validate_verification_artifact_for_plan(artifact_path, required_namespaces=required_namespaces)
    validation_json = validation.to_json()
    summary = {
        "ok": validation.ok and sidecar_error is None,
        "code": validation.code if sidecar_error is None else "legible_sidecar_binding_failed",
        "verification_artifact_path": str(artifact_path),
        "verification_log_path": str(run_dir / VERIFICATION_LOG_NAME),
        "suite_command": suite_command,
        "env_refresh": env_refresh,
        "verification_exit_summary": validation_json.get("exit_summary", {}),
        "operational_exemptions": operational_exemptions,
        "validation": validation_json,
        "run_id": result.run_id,
        "phase_test_attribution": attribution,
    }
    if attribution.get("ok") is False and (validation.ok or validation.code == "phase_attribution_unverifiable") and sidecar_error is None:
        summary.update(ok=False, code=attribution["code"], human_required=False)
        validation_json.update(ok=False, code=attribution["code"], findings=[attribution["blocker_summary"]])
    if sidecar_error is not None:
        summary["legible_sidecar_error"] = sidecar_error
    if output_record_error:
        summary["generated_outputs_record_error"] = output_record_error
    # agent-harness#266 (source redaction) / agent-harness#243 CR recheck (whole-summary
    # redaction): this ``summary`` becomes ``runner_verification`` below, which is then merged
    # verbatim into ``launch.json`` (``merge_launch_metadata`` at the launch-action call site)
    # and copied into ``child_automation`` -- both of which are read back RAW by
    # ``inspect_state()`` / ``phase-loop state --json`` and by the run ledger event a repair
    # prompt directs an agent to inspect. Redact any secret/PII-shaped value to metadata-only
    # (or a ``<redacted:field>`` placeholder) HERE, at the single point this whole persisted
    # summary is first assembled, so every derived copy (launch.json, child_automation, the
    # ledger event) inherits the redacted form instead of each downstream call site needing its
    # own redaction pass (or forgetting one). This covers BOTH the nested
    # ``validation["diagnostics"]`` list AND sibling command/argv-shaped fields -- most notably
    # ``suite_command``, which a prior round left unredacted right beside the redacted
    # diagnostic even though, for a failing suite, it carries the IDENTICAL secret argv. The
    # on-disk ``verification.log`` is untouched -- only this egress copy is narrowed.
    summary = apply_diagnostics_redaction(summary)
    if sidecar_error is not None:
        summary["blocker_summary"] = f"Runner-owned verification failed: {summary['code']}"
    elif not validation.ok:
        summary["blocker_summary"] = f"Runner-owned verification failed: {validation.code}"
    elif not summary["ok"]:
        summary["blocker_summary"] = attribution.get("blocker_summary", "Run a selected phase test or add an exact regression binding.")
    from .phase_test_outcomes import REFUSALS
    if summary["code"] in REFUSALS or attribution.get("code") in REFUSALS:
        summary["human_required"] = False
        summary["blocker_summary"] = str(summary.get("blocker_summary", "")) + "; run a selected phase test or add an exact regression binding."
    return summary


def _executor_closeout_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    selection,
    spec,
    dispatch_decision: DispatchDecision,
    child_automation: dict[str, object],
) -> LoopEvent | None:
    payload = child_automation.get("native_closeout_payload")
    if not isinstance(payload, dict):
        return None
    if child_automation.get("automation_parse_error"):
        return None
    validation = child_automation.get("produced_gates_validation")
    if isinstance(validation, dict) and validation.get("ok") is False:
        return None
    source_status = _phase_status_literal(payload.get("terminal_status"))
    if source_status is None:
        return None
    metadata = {
        "executor_closeout_event": {
            "source_status": source_status,
            "verification_status": payload.get("verification_status"),
            "produced_if_gates": list(payload.get("produced_if_gates") or ()),
            "dirty_paths": list(payload.get("dirty_paths") or ()),
        },
        "child_automation": child_automation,
    }
    return LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=phase,
        # DEF-4: keep executor-terminal closeouts distinct from runner-classified run events.
        action="executor.closeout",
        status=source_status,
        model=selection.model,
        reasoning_effort=selection.effort,
        source=selection.source,
        override_reason=selection.override_reason,
        command=metadata_command(spec.command, spec.prompt_bundle.render_prompt()),
        metadata=metadata,
        selected_executor=dispatch_decision.selected_executor,
        **event_provenance(roadmap, phase),
    )


def _runner_tier3_closeout_audit(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    cli_enable_tier3: bool,
    tier3_budget: int,
    model: str,
    reasoning_effort: str,
    source: str,
) -> dict[str, object] | None:
    try:
        config = load_evidence_audit_config(repo)
    except EvidenceAuditConfigError as exc:
        return {
            "summary": {
                "tier3_enabled": False,
                "config_error": str(exc),
            },
            "blocker": {
                "human_required": False,
                "blocker_class": "contract_bug",
                "blocker_summary": f"Malformed evidence-audit config: {exc}",
                "required_human_inputs": (),
                "access_attempts": (),
            },
        }

    phase_config = config.phase_config(phase)
    excluded = config.tier3_excluded(phase)
    tier3_enabled = bool(phase_config.tier3_enabled or cli_enable_tier3)
    summary: dict[str, object] = {
        "tier2_enabled": phase_config.tier2_enabled,
        "tier3_enabled": tier3_enabled and not excluded,
        "tier3_excluded": excluded,
        "tier3_budget": max(0, int(tier3_budget)),
        "tier3_calls_made": 0,
    }
    if not phase_config.tier2_enabled or not tier3_enabled or excluded:
        return {"summary": summary}

    audit = run_tier3_runner_audit(
        repo,
        tier3_budget=max(0, int(tier3_budget)),
        confidence_threshold=phase_config.tier3_confidence_threshold,
    )
    summary.update(audit.to_json())
    for record in audit.invocations:
        _append_tier3_audit_event(
            repo=repo,
            roadmap=roadmap,
            phase=phase,
            metadata={
                **record.metadata,
                "tier3_budget": audit.tier3_budget,
                "tier3_calls_made": audit.tier3_calls_made,
            },
            model=model,
            reasoning_effort=reasoning_effort,
            source=source,
        )
    return {"summary": summary, **({"blocker": audit.blocker} if audit.blocker else {})}


def _append_tier3_audit_event(
    *,
    repo: Path,
    roadmap: Path,
    phase: str,
    metadata: dict[str, object],
    model: str,
    reasoning_effort: str,
    source: str,
) -> None:
    payload = {
        "timestamp": utc_now(),
        "repo": str(repo),
        "roadmap": str(roadmap),
        "phase": phase,
        "action": "evidence_audit_tier3",
        "status": "executed",
        "model": model,
        "reasoning_effort": reasoning_effort,
        "source": source,
        "metadata": metadata,
        "git_topology": collect_git_topology(repo),
        "schema_version": 2,
        **event_provenance(roadmap, phase),
    }
    append_payload(repo, payload, roadmap=roadmap)


def _attach_work_unit_metric(
    *,
    repo: Path,
    phase: str,
    action: str,
    artifacts: dict[str, Path],
    request,
    result: LaunchResult | None,
    terminal_summary: dict[str, object],
) -> dict[str, object]:
    if not artifacts:
        return terminal_summary
    artifact_paths = {key: str(value) for key, value in artifacts.items()}
    launch_metadata = merge_launch_metadata(artifacts.get("metadata"), {})
    metric = build_work_unit_metric(
        repo=repo,
        phase=phase,
        action=action,
        launch_metadata=launch_metadata,
        launch_result=result,
        terminal_summary=terminal_summary,
        artifact_paths=artifact_paths,
    )
    append_work_unit_metric(repo, metric)
    terminal_summary = {**terminal_summary, "metric_id": metric.metric_id}
    if artifacts.get("terminal") is not None:
        write_terminal_summary(artifacts.get("terminal"), terminal_summary)
    merge_launch_metadata(
        artifacts.get("metadata"),
        {
            "metric_id": metric.metric_id,
            "metrics_artifact": str(phase_loop_metrics_path(repo)),
            "terminal_summary": terminal_summary,
        },
    )
    return terminal_summary


def _attach_delegation_metric(
    *,
    repo: Path,
    phase: str,
    action: str,
    target_executor: str,
    artifacts: dict[str, Path],
    result: LaunchResult | None,
    terminal_summary: dict[str, object],
    launch_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    if not artifacts:
        return terminal_summary
    launch_metadata = {
        "executor": target_executor,
        **(launch_metadata or merge_launch_metadata(artifacts.get("metadata"), {})),
    }
    metric = build_work_unit_metric(
        repo=repo,
        phase=phase,
        action=action,
        launch_metadata=launch_metadata,
        launch_result=result,
        terminal_summary=terminal_summary,
        artifact_paths={key: str(value) for key, value in artifacts.items()},
    )
    append_work_unit_metric(repo, metric)
    terminal_summary = {**terminal_summary, "metric_id": metric.metric_id}
    write_terminal_summary(artifacts.get("terminal"), terminal_summary)
    merge_launch_metadata(
        artifacts.get("metadata"),
        {
            "metric_id": metric.metric_id,
            "metrics_artifact": str(phase_loop_metrics_path(repo)),
            "terminal_summary": terminal_summary,
        },
    )
    return terminal_summary


def _operator_dispatch_hints(
    *,
    action: str,
    executor: str | None,
    allowed_executors: tuple[str, ...],
    fallback_executors: tuple[str, ...],
    disabled_executors: tuple[str, ...],
    required_capabilities: tuple[str, ...],
) -> DispatchHints | None:
    hints = DispatchHints(
        preferred_executors=(executor,) if executor else (),
        allowed_executors=tuple(allowed_executors),
        fallback_executors=tuple(fallback_executors),
        disabled_executors=tuple(disabled_executors),
        required_capabilities=tuple(required_capabilities),
        source="operator",
        action=action,
    )
    return None if hints.is_empty() else hints


def _build_repair_context(
    repo: Path,
    phase: str,
    plan: Path | None,
    snapshot: StateSnapshot,
) -> tuple[dict[str, object] | None, list[str]]:
    missing: list[str] = []
    terminal_summary = snapshot.terminal_summary
    if not terminal_summary or terminal_summary.get("phase") != phase:
        missing.append("terminal_summary")
    dirty_paths = list(snapshot.dirty_paths) or list((terminal_summary or {}).get("dirty_paths", ()))
    phase_owned_dirty_paths = list(snapshot.phase_owned_dirty_paths) or list(
        (terminal_summary or {}).get("phase_owned_dirty_paths", ())
    )
    previous_phase_owned_paths = list(snapshot.previous_phase_owned_paths) or list(
        (terminal_summary or {}).get("previous_phase_owned_paths", ())
    )
    unowned_dirty_paths = list(snapshot.unowned_dirty_paths) or list((terminal_summary or {}).get("unowned_dirty_paths", ()))
    pre_existing_dirty_paths = list(snapshot.pre_existing_dirty_paths) or list(
        (terminal_summary or {}).get("pre_existing_dirty_paths", ())
    )
    phase_owned_dirty = snapshot.phase_owned_dirty or bool((terminal_summary or {}).get("phase_owned_dirty", False))
    if plan is None:
        missing.append("phase_plan")
    context = {
        "state_path": str(state_path(repo)),
        "events_path": str(event_path(repo)),
        "handoff_path": str(tui_handoff_path(repo)),
        "handoff_command": f"{_phase_loop_cli()} handoff --repo {repo}",
        "status_command": f"{_phase_loop_cli()} status --repo {repo} --json",
        "plan_path": str(plan) if plan is not None else "none",
        "terminal_summary": terminal_summary or {},
        "dirty_paths": dirty_paths,
        "phase_owned_dirty_paths": phase_owned_dirty_paths,
        "previous_phase_owned_paths": previous_phase_owned_paths,
        "unowned_dirty_paths": unowned_dirty_paths,
        "pre_existing_dirty_paths": pre_existing_dirty_paths,
        "phase_owned_dirty": phase_owned_dirty,
        "closeout_summary": snapshot.closeout_summary or {},
        "artifact_paths": _latest_phase_artifacts(repo, phase),
    }
    return (context if not missing else None), missing


def repair_precondition_for_snapshot(
    repo: Path,
    roadmap: Path,
    phase: str,
    plan: Path | None,
    snapshot: StateSnapshot,
) -> dict[str, object]:
    blocker_class = snapshot.blocker_class
    if snapshot.human_required or blocker_class in STICKY_BLOCKER_CLASSES:
        return {
            "status": "sticky",
            "reason": "sticky_blocker",
            "dirty_summary": {},
        }
    if blocker_class != "dirty_worktree_conflict":
        # #59: a bounded repair child that reshaped the plan and emitted a valid
        # planned/not_run/clean closeout (no blocker) resolves the stale non-human
        # blocker — clear it so the phase re-executes from the repaired plan instead
        # of looping repair. Keyed on the child's OWN evidence (not blocker_class
        # alone) AND a clean tree, so a genuinely un-repaired blocker still repairs.
        if _latest_planned_repair_child_automation(repo, phase) is not None and not _dirty_paths(repo):
            return {
                "status": "cleared",
                "reason": "planned_repair_closeout_cleared",
                "dirty_summary": {},
            }
        return {
            "status": "repair_required",
            "reason": "unsupported_live_repair_precondition",
            "dirty_summary": {},
        }

    dirty_paths = _dirty_paths(repo)
    dirty_summary = _classify_dirty_paths(repo, roadmap, plan, dirty_paths, dirty_paths, current_phase=phase) if dirty_paths else {
        "dirty_paths": [],
        "phase_owned_dirty_paths": [],
        "previous_phase_owned_paths": [],
        "expected_sibling_dirty_paths": [],
        "expected_sibling_dirty": False,
        "unowned_dirty_paths": [],
        "pre_existing_dirty_paths": [],
        "phase_owned_dirty": False,
        "ownership_errors": [],
        "rename_sources_promoted": [],
    }
    if (
        not dirty_summary.get("unowned_dirty_paths")
        and not dirty_summary.get("pre_existing_dirty_paths")
        and not dirty_summary.get("ownership_errors")
    ):
        return {
            "status": "cleared",
            "reason": "live_dirty_worktree_precondition_cleared",
            "dirty_summary": dirty_summary,
        }
    return {
        "status": "repair_required",
        "reason": "live_dirty_worktree_still_blocked",
        "dirty_summary": dirty_summary,
    }


def _recover_verified_dirty_closeout(
    repo: Path,
    roadmap: Path,
    phase: str,
    plan: Path | None,
    snapshot: StateSnapshot,
    selection,
    *,
    action: str,
    source_bundle=None,
) -> tuple[str, LoopEvent] | None:
    automation = _finishable_report(repo, roadmap, phase, plan, source_bundle)
    if not automation:
        return None
    dirty_paths = _dirty_paths(repo)
    plan_for_ownership = plan or _latest_launch_plan_path(repo, roadmap, phase)
    dirty_summary = _classify_dirty_paths(repo, roadmap, plan_for_ownership, [], dirty_paths, current_phase=phase)
    status, blocker = _dirty_outcome(
        dirty_summary,
        phase=phase,
        blocked_summary="Phase reported verified dirty closeout but left dirty paths that are not closeout-safe.",
    )
    terminal_status = "complete" if status == "awaiting_phase_closeout" else "blocked"
    terminal_blocker = blocker
    metadata = {
        "verified_dirty_closeout_recovery": {
            "source": "child_automation",
            "child_automation": automation,
            "plan_path": str(plan_for_ownership) if plan_for_ownership is not None else None,
            "plan_source": "current" if plan is not None else "latest_launch",
        },
        "completion_dirty_worktree": {
            "reason": "verified_dirty_closeout_recovery",
            "terminal_status": "complete",
            "dirty_paths": dirty_paths,
            **dirty_summary,
        },
        "terminal_summary": build_terminal_summary(
            terminal_status=terminal_status,
            terminal_blocker=terminal_blocker,
            verification_status="passed" if status == "awaiting_phase_closeout" else "blocked",
            next_action=_terminal_next_action(terminal_status, terminal_blocker, dirty_summary),
            dirty_paths=dirty_summary.get("dirty_paths", dirty_paths),
            phase_owned_dirty=bool(dirty_summary.get("phase_owned_dirty", False)),
            phase_owned_dirty_paths=dirty_summary.get("phase_owned_dirty_paths", ()),
            previous_phase_owned_paths=dirty_summary.get("previous_phase_owned_paths", ()),
            unowned_dirty_paths=dirty_summary.get("unowned_dirty_paths", ()),
            pre_existing_dirty_paths=dirty_summary.get("pre_existing_dirty_paths", ()),
            artifact_paths=_latest_phase_artifacts(repo, phase),
        ),
    }
    return (
        status,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action=action,
            status=status,
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            blocker=blocker,
            metadata=metadata,
            **event_provenance(roadmap, phase),
        ),
    )


def _latest_verified_dirty_child_automation(repo: Path, roadmap: Path, phase: str) -> dict[str, object] | None:
    """The phase's newest report, if it says "verified, files left to commit".

    An older report says nothing about the files that are there now (agent-harness#2789). So the
    search ends at the newest recorded launch, also when it left no report, at a completed closeout
    and at a ``reopen``. Refused starts, hints and dry runs launch nothing and do not end it. A
    repair that is killed together with the runner leaves no record, so it does not end it either.
    A report that the runner itself refused does not count."""
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        metadata = event.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        automation = metadata.get("child_automation")
        if isinstance(automation, dict):
            verified = (
                automation.get("automation_status") == "blocked"
                and _optional_automation_literal(automation.get("automation_blocker_class")) == "dirty_worktree_conflict"
                and automation.get("automation_verification_status") == "passed"
                and str(automation.get("automation_human_required", "")).lower() != "true"
            )
            return dict(automation) if verified and not _runner_refused_report(event, metadata) else None
        launch = metadata.get("launch")
        action = str(event.get("action") or "")
        if (
            (isinstance(launch, dict) and not launch.get("dry_run"))
            or action == "phase_reopen"
            or (event.get("status") in {"executing", "complete"} and not action.startswith("coordinator."))
        ):
            return None
    return None


def _recorded_check(metadata: object) -> dict | None:
    """The result of the runner's own check on an event. Early releases kept it only in the report."""
    metadata = metadata if isinstance(metadata, dict) else {}
    automation = metadata.get("child_automation")
    for place in (metadata, automation if isinstance(automation, dict) else {}):
        if isinstance(place.get("runner_verification"), dict):
            return place["runner_verification"]
    return None


def _runner_refused_report(event: dict, metadata: dict) -> bool:
    """The runner's own result on the same event wins over what the executor reports: a failed
    check, or a blocker of the runner's own. ``dirty_worktree_conflict`` is the report's own class,
    and also the runner's for files that need sorting, which the closeout decides again.
    ``repeated_verification_failure`` also stands for a report that the runner missed, so there the
    recorded check decides."""
    blocker = event.get("blocker")
    blocker_class = blocker.get("blocker_class") if isinstance(blocker, dict) else None
    return blocker_class not in {None, "dirty_worktree_conflict", "repeated_verification_failure"} or (
        _runner_verification_fails_closed(_recorded_check(metadata))
    )


def _finishable_report(
    repo: Path, roadmap: Path, phase: str, plan: Path | None, source_bundle
) -> dict[str, object] | None:
    """The report that a closeout may finish now, without another launch. The files may have
    changed since the launch, so the write boundary is asked again. A changed protected file can put the
    plan out of date, so without a current plan that of the last launch counts."""
    automation = _latest_verified_dirty_child_automation(repo, roadmap, phase)
    dirty_paths = _dirty_paths(repo) if automation else []
    if not dirty_paths:
        return None
    launch_plan = plan or _latest_launch_plan_path(repo, roadmap, phase)
    if _pipeline_boundary_blocker(repo, roadmap, launch_plan, source_bundle, dirty_paths, phase=phase) is not None:
        return None
    return automation


def _control_files_only(repo: Path, roadmap: Path, phase: str, snapshot: StateSnapshot) -> bool:
    control = parse_plan_ownership(repo, roadmap, find_plan_artifact(repo, phase, roadmap=roadmap)).control_paths
    paths = (*snapshot.dirty_paths, *snapshot.phase_owned_dirty_paths, *snapshot.previous_phase_owned_paths)
    return bool(paths) and all(path in control for path in paths)


def _last_check_failed(repo: Path, roadmap: Path, phase: str, *, of_last_launch: bool = False) -> bool:
    """Whether the runner's newest check of the phase failed. A skipped check decides nothing.
    ``of_last_launch``: only a check that belongs to the newest launch."""
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        result = _recorded_check(event.get("metadata"))
        if result is not None and result.get("status") != "skipped_no_diff":
            return _runner_verification_fails_closed(result)
        metadata = event.get("metadata")
        launch = metadata.get("launch") if isinstance(metadata, dict) else None
        if of_last_launch and isinstance(launch, dict) and not launch.get("dry_run"):
            return False
    return False


def _content_id(repo: Path, path: str) -> str | None:
    """What is at a dirty path now; ``None`` if that cannot be told."""
    target = repo / path
    try:
        if target.is_symlink():
            return "link:" + hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
        if target.is_file():
            with target.open("rb") as file:
                return "file:" + hashlib.file_digest(file, "sha256").hexdigest()
    except OSError:
        return None
    # A quoted name is not the name on the disk, so nothing is known about that file.
    return None if "\\" in path or os.path.lexists(target) else "deleted"


def _files_left_by_launch(
    repo: Path, roadmap: Path, plan: Path | None, before: list[str], own_earlier_files: frozenset[str]
) -> dict[str, str]:
    """The owned files that this launch left, with their content. A file that was there before the
    launch is not one of them, unless an earlier launch of the phase left it."""
    ownership = parse_plan_ownership(repo, roadmap, plan)
    others = set(before) - own_earlier_files
    left = {
        path: _content_id(repo, path) for path in _dirty_paths(repo)
        if path not in others and path not in ownership.control_paths and ownership.matches_dirty_output(path)
    }
    return {path: content for path, content in left.items() if content is not None}


def _own_earlier_files(repo: Path, roadmap: Path, phase: str) -> frozenset[str]:
    """The files that the phase's newest launch left and nobody has changed since."""
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        metadata = event.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        launch = metadata.get("launch")
        if isinstance(launch, dict) and not launch.get("dry_run"):
            left = metadata.get("files_left")
            if not isinstance(left, dict):
                return frozenset()
            return frozenset(path for path, content in left.items() if _content_id(repo, path) == content)
        if event.get("action") == "phase_reopen" or event.get("status") == "complete":
            return frozenset()
    return frozenset()


def _planned_repair_closeout(automation: dict[str, object]) -> bool:
    # #59: the repair child reshaped the plan and emitted a VALID planned closeout —
    # planned + explicitly not_run, a clean tree (no dirty paths), no blocker, not
    # human-required. The signal that the stale non-human blocker is resolved and the
    # phase should re-execute from the repaired plan rather than loop repair.
    #
    # Fail-CLOSED (CR): the load-bearing positive signals a valid planned-repair
    # closeout ALWAYS emits non-null — `status=planned`, `verification_status=not_run`,
    # and an empty `dirty_paths` LIST — are each required present-and-valid (an absent
    # field yields None via `.get()` and fails its check). The human/blocker fields are
    # deliberately NOT presence-required: the event ledger strips null values on
    # serialization, so a clean closeout's `human_required=null` / `blocker_class=null`
    # can be legitimately absent on read-back (this is exactly the #59 payload). A
    # genuinely human-required child instead carries the non-null `"true"` rejected
    # below, and a real blocker carries a non-null class; so absence is safe.
    if _phase_status_literal(automation.get("automation_status")) != "planned":
        return False
    if automation.get("automation_verification_status") != "not_run":
        return False
    dirty = automation.get("dirty_paths")
    if not isinstance(dirty, list) or dirty:
        return False
    # Not human-required: false / null / none / absent all pass; only an explicit
    # `true` keeps the human gate.
    if str(automation.get("automation_human_required", "")).lower() == "true":
        return False
    if _optional_automation_literal(automation.get("automation_blocker_class")):
        return False
    if _optional_automation_literal(automation.get("automation_blocker_summary")):
        return False
    return True


def _phase_events_newest_first(repo: Path, roadmap: Path, phase: str) -> Iterable[dict]:
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() == phase.upper()
            and roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            yield event


def _a_lane_started(lanes: Mapping[str, object], not_started: set) -> bool:
    """Whether a lane event tells of a lane that really started. Asked newest first: the end of a wave
    says which of its lanes, reported before it, never did."""
    attempt, records = lanes.get("attempt"), lanes.get("lanes")
    if isinstance(records, dict):  # the end of a wave
        if all(record.get("status") in {"prepared", "cancelled_before_launch"} for record in records.values()):
            not_started.add(attempt)
            return False
        return True
    return bool(lanes.get("lane_id")) and attempt not in not_started


def _where_the_phase_ran(repo: Path, roadmap: Path, phase: str) -> str:
    """Where the newest execution of the phase ran, from real launches only: ``openshell`` (or
    another sandbox) or ``host`` for Pi, ``other`` for another executor. ``nowhere`` if a repair
    has nothing to mend: no execution since the phase was last opened, or lanes that only paused."""
    from .thin_openshell_runner import PAUSES

    not_started: set = set()
    for event in _phase_events_newest_first(repo, roadmap, phase):
        if event.get("action") in {"phase_reopen", "manual_recovery"}:
            return "nowhere"
        metadata = event.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("dry_run_only"):
            continue
        lanes, request = metadata.get("lane_scheduler"), metadata.get("launch_request")
        if isinstance(lanes, dict):
            if lanes.get("reason") in PAUSES:
                return "nowhere"
            if not _a_lane_started(lanes, not_started):
                continue
            if (lanes.get("executor") or event.get("selected_executor")) != "pi":
                return "other"
            capacity = lanes.get("capacity")
            in_openshell = isinstance(capacity, dict) and capacity.get("reason") == "openshell"
            return "openshell" if in_openshell or lanes.get("route") == "lane_placement" else "host"
        if "launch" in metadata and isinstance(request, dict) and request.get("action") == "execute":
            return "host" if request.get("executor") == "pi" else "other"
    return "nowhere"


def _openshell_lanes_changed_nothing(repo: Path, roadmap: Path, phase: str) -> bool:
    """Whether all lanes of the phase finished in OpenShell without a change to the present commit,
    and its check passed on that. A lane that failed, or that changed a file, says no."""
    for event in _phase_events_newest_first(repo, roadmap, phase):
        metadata = event.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        lanes, check = metadata.get("lane_scheduler"), metadata.get("runner_verification")
        records = lanes.get("lanes") if isinstance(lanes, dict) else None
        if not isinstance(records, dict) or not records:
            if event.get("status") == "awaiting_phase_closeout":
                continue
            return False
        return (
            event.get("status") == "awaiting_phase_closeout"
            and lanes.get("reason") == "accepted"
            and (lanes.get("capacity") or {}).get("reason") == "openshell"
            and lanes.get("head") == _git_output(repo, "rev-parse", "HEAD")
            and all(record.get("status") == "complete" and not record.get("paths") for record in records.values())
            and isinstance(check, dict)
            and check.get("ok") is True
        )
    return False


def _reopened_after_its_lanes_ran(repo: Path, roadmap: Path, phase: str) -> bool:
    """Whether a person opened the phase again after lanes of it had run, and it has not been completed
    since. Only then can its work already be in a commit."""
    reopened, not_started = False, set()
    for event in _phase_events_newest_first(repo, roadmap, phase):
        if event.get("action") in {"phase_reopen", "manual_recovery"}:
            reopened = True
        elif not reopened:
            if event.get("status") == "complete":
                return False
        else:
            metadata = event.get("metadata")
            lanes = metadata.get("lane_scheduler") if isinstance(metadata, dict) else None
            if isinstance(lanes, dict) and _a_lane_started(lanes, not_started):
                return True
    return False


def _lane_attempts_before_a_reopen(repo: Path, roadmap: Path, phase: str) -> frozenset[str]:
    """The lane attempts from before a person last opened the phase again."""
    events = iter(_phase_events_newest_first(repo, roadmap, phase))
    for event in events:
        if event.get("action") in {"phase_reopen", "manual_recovery"}:
            break
    found = [(event.get("metadata") or {}).get("lane_scheduler") for event in events]
    return frozenset(lanes["attempt"] for lanes in found if isinstance(lanes, dict) and lanes.get("attempt"))


def _reopen_command(repo: Path, roadmap: Path, phase: str) -> str:
    roadmap_arg = shlex.quote(roadmap_repo_relative_path(repo, roadmap))
    return f"`phase-loop reopen --roadmap {roadmap_arg} --phase {phase} --reason \"<why>\"`"


def _run_command(repo: Path, roadmap: Path, phase: str) -> str:
    roadmap_arg = shlex.quote(roadmap_repo_relative_path(repo, roadmap))
    return f"`phase-loop run --roadmap {roadmap_arg} --phase {phase}`"


def _reopen_after_a_commit(repo: Path, roadmap: Path, phase: str, *, plan_first: bool = False) -> str:
    """``reopen`` refuses uncommitted work, and lanes start from the last commit."""
    plans = f", then {_run_command(repo, roadmap, phase)}, which plans it," if plan_first else ""
    return (
        f"Commit everything that is not committed yet. Then run {_reopen_command(repo, roadmap, phase)}{plans} "
        "and the phase again."
    )


def _lane_recovery_text(repo: Path, roadmap: Path, phase: str, reason: str, details: Mapping[str, object]) -> str:
    records = [_repo_relative(repo, Path(str(path))) for path in details.get("journal_paths") or ()]
    records += [str(unit) for unit in details.get("work_unit_ids") or ()]
    return (
        f"A lane of this phase failed or was interrupted ({reason}), and nothing starts again before a person has "
        f"settled it. The record is {', '.join(records)}. Settle it as \"Deliberate recovery\" in "
        "docs/phase-loop/lane-scheduler.md of agent-harness says: look at the lane's log and worktree, keep or discard "
        f"its output, and move the record out of `lane-attempts`. {_reopen_after_a_commit(repo, roadmap, phase)}"
    )


def _latest_planned_repair_child_automation(repo: Path, phase: str) -> dict[str, object] | None:
    # #59: clear ONLY when the most recent DECISIVE event for the phase is a valid
    # planned repair closeout. A later blocked / blocker event — even one that carries
    # no `child_automation` (e.g. a runner-emitted repeated_verification_failure) —
    # supersedes an earlier planned child and must NOT clear. Walk newest→oldest and
    # decide on the first decisive event.
    #
    # A BLOCK is checked BEFORE the child payload (CR): a single launch event can be
    # blocked parent-side (e.g. missing produced gates / a governed block) while STILL
    # carrying a `child_automation` whose `automation_status=="planned"` — that event
    # is a block, not a repair, so a planned child payload on a blocked event must not
    # be read as cleared.
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        if event.get("status") == "blocked" or event.get("blocker"):
            return None
        metadata = event.get("metadata")
        automation = metadata.get("child_automation") if isinstance(metadata, dict) else None
        if isinstance(automation, dict):
            return dict(automation) if _planned_repair_closeout(automation) else None
    return None


def _repair_completion_success(automation: dict[str, object]) -> bool:
    if _phase_status_literal(automation.get("automation_status")) != "complete":
        return False
    if automation.get("automation_verification_status") != "passed":
        return False
    if str(automation.get("automation_human_required", "")).lower() == "true":
        return False
    if _optional_automation_literal(automation.get("automation_blocker_class")):
        return False
    if _optional_automation_literal(automation.get("automation_blocker_summary")):
        return False
    return True


def _recent_repeated_repair_failures(
    repo: Path,
    roadmap: Path,
    phase: str,
    executor: str,
    snapshot: StateSnapshot,
    *,
    threshold: int = 2,
) -> int:
    fingerprint = _repair_failure_fingerprint(snapshot.blocker_class, snapshot.blocker_summary)
    if not fingerprint:
        return 0
    current_provenance = event_provenance(roadmap, phase)
    count = 0
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        if (
            event.get("roadmap_sha256") != current_provenance["roadmap_sha256"]
            or event.get("phase_sha256") != current_provenance["phase_sha256"]
        ):
            continue
        metadata = event.get("metadata")
        launch_request = metadata.get("launch_request") if isinstance(metadata, dict) else None
        if not isinstance(launch_request, dict) or launch_request.get("action") != "repair":
            continue
        if launch_request.get("executor") != executor:
            continue
        if event.get("status") != "blocked":
            break
        blocker = event.get("blocker")
        if not isinstance(blocker, dict):
            break
        if _repair_failure_fingerprint(blocker.get("blocker_class"), blocker.get("blocker_summary")) != fingerprint:
            break
        count += 1
        if count >= threshold:
            return count
    return count


def _latest_applied_repair_model_class(
    repo: Path,
    roadmap: Path,
    phase: str,
    executor: str,
    snapshot: StateSnapshot,
) -> dict[str, object] | None:
    """Recover the last provenance-bound class escalation that reached launch."""
    fingerprint = _repair_failure_fingerprint(snapshot.blocker_class, snapshot.blocker_summary)
    if not fingerprint:
        return None
    current_provenance = event_provenance(roadmap, phase)
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        if event.get("selected_executor") != executor:
            continue
        if (
            event.get("roadmap_sha256") != current_provenance["roadmap_sha256"]
            or event.get("phase_sha256") != current_provenance["phase_sha256"]
        ):
            continue
        metadata = event.get("metadata")
        if not isinstance(metadata, dict) or not isinstance(metadata.get("launch"), dict):
            continue
        launch_request = metadata.get("launch_request")
        if not isinstance(launch_request, dict):
            continue
        if launch_request.get("action") != "repair" or launch_request.get("executor") != executor:
            continue
        repair_guard = metadata.get("repair_loop_guard")
        escalation = repair_guard.get("model_class_escalation") if isinstance(repair_guard, dict) else None
        if not isinstance(escalation, dict) or escalation.get("applied") is not True:
            continue
        if repair_guard.get("failure_fingerprint") != fingerprint:
            continue
        model_class = escalation.get("model_class")
        effective_model = escalation.get("effective_model")
        model_selection = launch_request.get("model_selection")
        if not isinstance(model_class, str) or not isinstance(effective_model, str):
            continue
        if not isinstance(model_selection, dict):
            continue
        if (
            model_selection.get("model_class") != model_class
            or model_selection.get("model") != effective_model
            or event.get("model") != effective_model
        ):
            continue
        return dict(escalation)
    return None


def _repair_failure_fingerprint(blocker_class: object, blocker_summary: object) -> str | None:
    if not blocker_class and not blocker_summary:
        return None
    summary = re.sub(r"\s+", " ", str(blocker_summary or "")).strip().lower()
    return f"{blocker_class or 'none'}:{summary}"


def _repair_fallback_candidate(
    dispatch_decision: DispatchDecision,
    *,
    operator_fallback_executors: tuple[str, ...],
    disabled_executors: tuple[str, ...],
    effective_executor: Callable[[str], str] | None = None,
) -> str | None:
    selected = dispatch_decision.selected_executor
    effective_selected = effective_executor(selected) if (effective_executor is not None and selected) else selected
    disabled = set(disabled_executors)
    allowed = set(dispatch_decision.allowed_executors)
    for executor in (*operator_fallback_executors, *dispatch_decision.fallback_executors):
        if executor == selected or executor in disabled:
            continue
        if allowed and executor not in allowed:
            continue
        if effective_executor is not None and effective_executor(executor) == effective_selected:
            continue
        return executor
    return None


def _latest_launch_plan_path(repo: Path, roadmap: Path, phase: str) -> Path | None:
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        metadata = event.get("metadata")
        if not isinstance(metadata, dict):
            continue
        launch_request = metadata.get("launch_request")
        if not isinstance(launch_request, dict):
            continue
        plan_value = launch_request.get("plan")
        if not isinstance(plan_value, str) or not plan_value:
            continue
        plan = Path(plan_value).expanduser()
        if not plan.is_absolute():
            plan = repo / plan
        if plan.exists():
            return plan
    return None


def _phase_loop_cli() -> Path:
    return Path("phase-loop")


def _latest_phase_artifacts(repo: Path, phase: str) -> dict[str, str]:
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        metadata = event.get("metadata") or {}
        artifacts = metadata.get("artifacts")
        if isinstance(artifacts, dict) and artifacts:
            return {key: str(value) for key, value in artifacts.items()}
        launch = metadata.get("launch") or {}
        if isinstance(launch, dict) and launch.get("log_path"):
            log = Path(str(launch["log_path"]))
            return {
                "root": str(log.parent),
                "metadata": str(log.parent / "launch.json"),
                "log": str(log),
                "heartbeat": str(launch.get("heartbeat_path") or (log.parent / "heartbeat.json")),
                "terminal": str(launch.get("terminal_path") or (log.parent / "terminal-summary.json")),
            }
    return {}


def _launch_failure_metadata(result: LaunchResult, artifacts: dict[str, Path], *, request, spec) -> dict[str, object]:
    artifact_paths = {key: str(value) for key, value in artifacts.items()} if artifacts else {}
    payload = {
        "launch": result.event_metadata(),
        "launch_request": request.to_json(),
        "launch_spec": spec.to_json(),
        "artifacts": artifact_paths,
        "terminal_summary": _persist_terminal_summary(
            artifacts,
            build_terminal_summary(
                terminal_status="unknown",
                terminal_blocker=None,
                verification_status="failed",
                next_action="Inspect the final log and event ledger before resuming.",
                artifact_paths=artifact_paths,
            ),
        ),
    }
    payload["terminal_summary"] = _attach_work_unit_metric(
        repo=Path(str(request.repo)),
        phase=str(request.phase or ""),
        action=str(request.action),
        artifacts=artifacts,
        request=request,
        result=result,
        terminal_summary=payload["terminal_summary"],
    )
    if payload["terminal_summary"].get("metric_id"):
        payload["launch"]["metric_id"] = payload["terminal_summary"]["metric_id"]
    task_ledger = _task_ledger_event_metadata(artifacts, status_after_launch="unknown", event_blocker=None)
    if task_ledger:
        payload["task_ledger"] = task_ledger
    return payload


def _commit_pi_plan_closeout(repo: Path, pi_plan: PiPlanRun, event: LoopEvent) -> None:
    """Commit before phase bookkeeping. An append can fail after writing the event."""
    if pi_plan.publication is None:
        raise ValueError("Missing offline Pi publication before closeout")
    require_settled(repo, pi_plan.roadmap, owner=pi_plan.publication)
    binding = {key: pi_plan.evidence[key] for key in ("attempt_id", "plan_sha256")}
    event = replace(event, metadata={**(event.metadata or {}), "pi_plan_closeout": binding})
    try:
        append_event(repo, event)
        pi_plan.committed = True
    except BaseException:
        # Only a readable ledger without this attempt permits rollback.
        try:
            pi_plan.committed = any(
                row.get("action") == "executor.closeout"
                and row.get("status") == "planned"
                and row.get("phase") == event.phase
                and row.get("roadmap") == event.roadmap
                and (row.get("metadata") or {}).get("pi_plan_closeout") == binding
                for row in read_events(repo)
            )
        except BaseException:
            pi_plan.evidence["verdict"] = "indeterminate"
        raise
    finally:
        if pi_plan.committed:
            # If retirement fails, readers can still verify the committed binding.
            with contextlib.suppress(OSError):
                pi_plan.retire_publication()


def _recover_pi_plan_acceptance(
    artifacts: dict[str, Path], pi_plan: PiPlanRun, failure: BaseException,
) -> None:
    """Keep the original error and preserve a plan whose closeout may have been written."""
    if pi_plan.evidence["verdict"] != "indeterminate":
        try:
            pi_plan.rollback_publication()
            pi_plan.evidence["verdict"] = "refused"
        except BaseException:
            pi_plan.evidence["verdict"] = "indeterminate"
            failure.add_note("Offline Pi plan rollback could not be confirmed.")
    try:
        _persist_pi_plan_acceptance(
            artifacts,
            build_terminal_summary(
                terminal_status="blocked", terminal_blocker=None,
                verification_status="blocked",
                next_action=(
                    "Inspect the offline Pi planning ledger and plan before retrying."
                    if pi_plan.evidence["verdict"] == "indeterminate"
                    else "Inspect the offline Pi planning acceptance write failure."
                ),
            ),
            pi_plan.evidence,
        )
    except BaseException:
        failure.add_note("Offline Pi planning recovery receipts could not be confirmed.")


def _persist_pi_plan_acceptance(
    artifacts: dict[str, Path], summary: dict[str, object], evidence: dict[str, object],
) -> dict[str, object]:
    acceptance = dict(evidence)
    summary = _persist_terminal_summary(artifacts, {**summary, "pi_plan_acceptance": acceptance})
    merge_launch_metadata(artifacts["metadata"], {"pi_plan_acceptance": acceptance})
    return summary


def _persist_terminal_summary(
    artifacts: dict[str, Path],
    summary: dict[str, object],
    child_baml_closeout: dict[str, object] | None = None,
    extraction_failure: dict[str, object] | None = None,
) -> dict[str, object]:
    summary = apply_child_terminal_summary_overlay(
        summary,
        child_baml_closeout=child_baml_closeout,
        extraction_failure=extraction_failure,
    )
    terminal_path = artifacts.get("terminal")
    if terminal_path is not None:
        write_terminal_summary(terminal_path, summary)
    metadata_path = artifacts.get("metadata")
    if metadata_path is not None:
        runtime = {
            "updated_at": utc_now(),
            "terminal_status": summary.get("terminal_status"),
            "verification_status": summary.get("verification_status"),
            "superseded": bool(summary.get("terminal_status")),
        }
        merge_launch_metadata(
            metadata_path,
            {
                "terminal_summary": summary,
                "task_ledger_runtime": runtime,
            },
        )
    return summary


def _pipeline_blocked_terminal_summary(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path,
    phase: str,
    blocker: dict,
    diagnostic,
    next_action: str,
) -> dict[str, object]:
    return _attach_phase_loop_closeout(
        repo=repo,
        roadmap=roadmap,
        plan=plan,
        phase=phase,
        terminal_summary=build_terminal_summary(
            terminal_status="blocked",
            terminal_blocker=blocker,
            verification_status="blocked",
            next_action=next_action,
        ),
        blocker=blocker,
        pipeline_diagnostic=diagnostic,
    )


def _attach_phase_loop_closeout(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path | None,
    phase: str,
    terminal_summary: dict[str, object],
    automation: dict[str, object] | None = None,
    blocker: dict | None = None,
    access_attempts: tuple[dict, ...] | list[dict] = (),
    changed_paths: tuple[str, ...] | list[str] = (),
    work_unit_closeout: WorkUnitCloseout | None = None,
    pipeline_diagnostic=None,
    force_closeout: bool = False,
) -> dict[str, object]:
    if plan is None:
        return terminal_summary
    try:
        metadata = parse_pipeline_plan_metadata(plan)
    except ValueError:
        return terminal_summary
    if metadata.empty and pipeline_diagnostic is None and not force_closeout and not changed_paths:
        return terminal_summary
    bundle = None if pipeline_diagnostic is not None else load_execution_phase_source_bundle(repo, plan, phase=phase, roadmap=roadmap)
    docs_freshness = scan_docs_freshness(repo, plan_path=plan, changed_paths=changed_paths)
    consiliency_gates = scan_consiliency_gates(repo)
    closeout = build_phase_loop_closeout(
        phase_alias=phase,
        plan_path=plan,
        source_bundle=bundle,
        plan_metadata=metadata,
        pipeline_diagnostic=pipeline_diagnostic,
        terminal_summary=terminal_summary,
        automation=automation or {},
        blocker=blocker or {},
        access_attempts=access_attempts,
        changed_paths=changed_paths,
        artifact_paths=terminal_summary.get("artifact_paths") if isinstance(terminal_summary.get("artifact_paths"), dict) else {},
        evidence_refs=terminal_summary.get("evidence_refs") if isinstance(terminal_summary.get("evidence_refs"), list) else (),
        work_unit_closeout=work_unit_closeout,
        docs_freshness=docs_freshness,
        consiliency_gates=consiliency_gates,
        repo_root=str(repo),
    )
    if phase_loop_closeout_diagnostic(closeout) is not None:
        return terminal_summary
    return {**terminal_summary, "phase_loop_closeout": closeout}


def _plan_from_work_unit_state(repo: Path, closeout: WorkUnitCloseout, roadmap: Path) -> Path | None:
    if isinstance(closeout.closeout_summary, dict):
        plan = closeout.closeout_summary.get("plan")
        if isinstance(plan, str) and plan:
            path = Path(plan)
            return path if path.is_absolute() else repo / path
    existing = load_work_unit_state(repo, roadmap=roadmap).get(closeout.identity.work_unit_id)
    if existing and isinstance(existing.policy, dict):
        plan = existing.policy.get("plan")
        if isinstance(plan, str) and plan:
            path = Path(plan)
            return path if path.is_absolute() else repo / path
    return find_plan_artifact(repo, closeout.identity.phase, roadmap=roadmap)


def _task_ledger_event_metadata(
    artifacts: dict[str, Path],
    *,
    status_after_launch: str,
    event_blocker: dict[str, object] | None,
) -> dict[str, object] | None:
    task_snapshot = artifacts.get("task_snapshot")
    hook_manifest = artifacts.get("hook_manifest")
    if task_snapshot is None and hook_manifest is None:
        return None
    return {
        "task_snapshot_path": str(task_snapshot) if task_snapshot is not None else None,
        "hook_manifest_path": str(hook_manifest) if hook_manifest is not None else None,
        "status_after_launch": status_after_launch,
        "blocked": bool(event_blocker),
    }


def _parsed_child_automation(result: LaunchResult, spec) -> dict[str, object]:
    text = extract_executor_output_text(result, spec)
    parsed = {}
    native_failure: dict[str, object] | None = None
    for source, candidate in _native_closeout_text_candidates(result, spec, text):
        native = _parse_native_closeout_status(candidate)
        if native.get("baml_worker_outage"):
            # agent-harness#1135 (#24): the closeout was NOT evaluated.  No later
            # candidate may stand in for it; the outage is the result.
            native["native_closeout_source"] = source
            log_path = getattr(result, "log_path", None)
            if log_path:
                # The operator deciding whether to re-run needs the preserved output.
                native["automation_blocker_summary"] = str(native["automation_blocker_summary"]).replace(
                    "preserved in the launch log", f"preserved at {log_path}"
                )
            parsed = native
            text = candidate
            native_failure = None
            break
        if native and not native.get("automation_parse_error"):
            native["native_closeout_source"] = source
            parsed = native
            text = candidate
            native_failure = None
            break
        if native and native_failure is None:
            native_failure = {
                "reason": "malformed_native_closeout",
                "source": source,
                "classification": "native_closeout_extraction",
            }
            native["native_closeout_extraction_failure"] = native_failure
            parsed = native
            text = candidate
    if not parsed:
        parsed = parse_automation_status(text)
        native_failure = _native_closeout_extraction_failure(result, spec, text=text)
        if parsed and native_failure:
            parsed["native_closeout_extraction_failure"] = native_failure
    if text and parsed:
        parsed["raw_output_excerpt"] = text[:1000]
        delegation_request = _parse_delegation_request(text)
        if delegation_request is not None:
            parsed["delegation_request"] = delegation_request
    _annotate_automation_parse_error(parsed, _executor_display_name(spec.executor), spec.prompt_bundle.workflow_command)
    missing_completed_closeout = (
        spec.executor == "codex" and result.codex_turn_completion is not None
        and (not result.codex_turn_completion.get("completed") or not parsed)
    )
    if not result.dry_run and result.returncode is not None and not parsed.get("baml_worker_outage") and (
        missing_completed_closeout or parsed.get("automation_status") == "executing"
    ):
        summary = (
            f"{_executor_display_name(spec.executor)} exited without a terminal closeout "
            f"(returncode={result.returncode}); no completed-turn closeout was accepted. "
            "Inspect the retained child output before resuming; interim progress is not closeout evidence."
        )
        # Do not let the native-payload overlay restore the rejected progress
        # status in terminal-summary.json.
        parsed.pop("native_closeout_payload", None)
        parsed.update({
            "automation_status": "blocked",
            "automation_verification_status": "blocked",
            "automation_blocker_class": "contract_bug",
            "automation_blocker_summary": summary,
            "automation_human_required": "false",
            "automation_required_human_inputs": [],
            "automation_next_skill": "none",
            "automation_next_command": "none",
            "automation_parse_error": summary,
            "automation_parse_error_blocker_class": "contract_bug",
            "native_closeout_extraction_failure": {
                "reason": "executor_exited_without_closeout",
                "source": parsed.get("native_closeout_source", "output"),
                "classification": "native_closeout_extraction",
            },
        })
    return parsed


def _parse_native_closeout_status(text: str) -> dict[str, object]:
    # Extract the closeout dict from the raw executor output (which may be
    # JSONL with many event lines before the final closeout JSON), then
    # serialize it back to JSON before handing to BAML. Passing raw multi-
    # line text to BAML causes it to fail "Failed to find any
    # PhaseLoopCloseoutV1 @stream.not_null" on intermediate event lines.
    extracted = _find_json_closeout_payload(text)
    if not extracted:
        return {}
    try:
        payload, parse_errors = parse_closeout_payload_doc(json.dumps(extracted), kind="native_closeout")
    except BamlWorkerError as exc:
        # agent-harness#1135 (#24): the worker could not evaluate the closeout.
        # That is "not evaluated", never a verdict on the closeout content.
        summary = (
            f"closeout NOT evaluated: BAML worker {exc.kind} (rc={exc.rc}) after the retry budget; "
            "executor output preserved in the launch log"
        )
        return {
            "automation_status": "blocked",
            "automation_next_skill": "codex-plan-phase",
            "automation_next_command": "none",
            "automation_human_required": "false",
            "automation_blocker_class": "unretryable_external_outage",
            "automation_blocker_summary": summary,
            "automation_required_human_inputs": [],
            "automation_verification_status": "blocked",
            "automation_parse_error": summary,
            "automation_parse_error_blocker_class": "unretryable_external_outage",
            "baml_worker_outage": exc.kind,
        }
    except BamlValidationError as exc:
        return {
            "automation_status": "blocked",
            "automation_next_skill": "codex-plan-phase",
            "automation_next_command": "none",
            "automation_human_required": "false",
            "automation_blocker_class": "contract_bug",
            "automation_blocker_summary": f"BAML closeout validation failed: {exc}",
            "automation_required_human_inputs": [],
            "automation_verification_status": "blocked",
            "automation_parse_error": f"BAML closeout validation failed: {exc}",
            "automation_parse_error_blocker_class": "contract_bug",
        }
    if parse_errors:
        first_error = parse_errors[0]
        invalid_literal = first_error.invalid_literal or "unknown"
        summary = (
            f"Closeout payload contains invalid literal {invalid_literal} "
            f"for field {first_error.field}; either patch the executor prompt "
            f"or add {invalid_literal} to the runner allowlist."
        )
        return {
            "automation_status": "blocked",
            "automation_next_skill": "codex-plan-phase",
            "automation_next_command": "none",
            "automation_human_required": "false",
            "automation_blocker_class": "contract_bug",
            "automation_blocker_summary": summary,
            "automation_required_human_inputs": [],
            "automation_verification_status": "blocked",
            "automation_parse_error": first_error.raw_message,
            "automation_parse_error_blocker_class": "contract_bug",
            "automation_parse_errors": [
                {
                    "source": error.source,
                    "field": error.field,
                    "raw_message": error.raw_message,
                    "invalid_literal": error.invalid_literal,
                }
                for error in parse_errors
            ],
        }
    if payload is None:
        return {}
    terminal_status = str(payload.get("terminal_status") or "")
    verification_status = str(payload.get("verification_status") or "not_run")
    blocker_class = str(payload.get("blocker_class") or "none")
    blocker_summary = str(payload.get("blocker_summary") or "none")
    human_required = bool(payload.get("human_required", False))
    required_inputs = payload.get("required_human_inputs")
    if not isinstance(required_inputs, list):
        required_inputs = []
    return {
        "automation_status": terminal_status,
        "automation_next_skill": "none",
        "automation_next_command": str(payload.get("next_action") or "none"),
        "automation_human_required": "true" if human_required else "false",
        "automation_blocker_class": blocker_class,
        "automation_blocker_summary": blocker_summary,
        "automation_required_human_inputs": [str(item) for item in required_inputs],
        "automation_verification_status": verification_status,
        "produced_if_gates": payload.get("produced_if_gates"),
        "dirty_paths": payload.get("dirty_paths"),
        "native_closeout_payload": payload,
    }


def _executor_terminal_summary(child_automation: dict[str, object]) -> dict[str, object]:
    payload = child_automation.get("native_closeout_payload")
    if isinstance(payload, dict):
        return payload
    return child_automation


def _find_json_closeout_payload(text: str) -> dict[str, object] | None:
    decoder = json.JSONDecoder()
    closeout: dict[str, object] | None = None
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            data, _end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and {"terminal_status", "verification_status", "dirty_paths"}.issubset(data):
            closeout = data
    return closeout


def _native_closeout_text_candidates(result: LaunchResult, spec, output_text: str) -> tuple[tuple[str, str], ...]:
    if spec.executor == "codex" and result.codex_turn_completion is not None:
        return (("codex_final_message", output_text),)
    candidates: list[tuple[str, str]] = [("output", output_text)]
    log_path = Path(result.log_path) if result.log_path else None
    if log_path is not None:
        try:
            log_text = log_path.read_text(encoding="utf-8")
        except OSError:
            log_text = ""
        if log_text and log_text != output_text:
            candidates.append(("output_log", log_text))
    return tuple(candidates)


def _native_closeout_extraction_failure(
    result: LaunchResult,
    spec,
    *,
    source: str = "output",
    text: str | None = None,
) -> dict[str, object] | None:
    if text is None:
        text = extract_executor_output_text(result, spec)
        for candidate_source, candidate in _native_closeout_text_candidates(result, spec, text):
            if _find_json_closeout_payload(candidate):
                return None
            source = candidate_source
            text = candidate
    if _find_json_closeout_payload(text):
        return None
    stripped = text.strip()
    if result.timed_out or result.interrupted or result.stalled or stripped.count("{") > stripped.count("}"):
        reason = "truncated_output"
    elif "terminal_status" in stripped or "verification_status" in stripped:
        reason = "malformed_native_closeout"
    else:
        reason = "missing_native_closeout"
    return {
        "reason": reason,
        "source": source,
        "classification": "native_closeout_extraction",
    }


def _parsed_artifact_automation(plan: Path, spec) -> dict[str, object]:
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError:
        return {}
    parsed = parse_automation_status(text)
    if text and parsed:
        parsed["raw_output_excerpt"] = text[:1000]
        parsed["automation_source"] = "plan_artifact"
        parsed["automation_artifact"] = str(plan)
    _annotate_automation_parse_error(parsed, _executor_display_name(spec.executor), spec.prompt_bundle.workflow_command)
    return parsed


def _trusted_failed_launch_closeout(result: LaunchResult, spec) -> dict[str, object] | None:
    parsed = _parsed_child_automation(result, spec)
    if not parsed or parsed.get("automation_parse_error"):
        return None
    status = parsed.get("automation_status")
    if not isinstance(status, str):
        return None
    status_literal = _phase_status_literal(status)
    if status_literal not in {"planned", "executed", "awaiting_phase_closeout", "complete"}:
        return None
    if str(parsed.get("automation_human_required", "")).lower() == "true":
        return None
    if _optional_automation_literal(parsed.get("automation_blocker_class")):
        return None
    if _optional_automation_literal(parsed.get("automation_blocker_summary")):
        return None
    if parsed.get("automation_verification_status") not in {"not_run", "passed"}:
        return None
    parsed = dict(parsed)
    parsed["original_returncode"] = result.returncode
    return parsed


def _annotate_automation_parse_error(parsed: dict[str, object], executor_label: str, workflow_command: str) -> None:
    if parsed:
        missing = [
            key
            for key in (
                "automation_status",
                "automation_next_skill",
                "automation_next_command",
                "automation_human_required",
                "automation_blocker_class",
                "automation_blocker_summary",
                "automation_verification_status",
                "automation_required_human_inputs",
            )
            if key not in parsed
        ]
        if missing:
            parsed["automation_parse_error"] = (
                f"{executor_label} live launch for {workflow_command} emitted a malformed shared automation closeout. "
                f"Missing fields: {', '.join(missing)}."
            )


def _parse_delegation_request(text: str) -> DelegationRequest | None:
    if "delegation_request:" not in text:
        return None
    match = re.search(r"(?ms)^delegation_request:\s*\n(?P<body>.*?)(?=^automation:\s*$|\Z)", text)
    if not match:
        return None
    request: dict[str, object] | None = None
    if yaml is not None:
        try:
            payload = yaml.safe_load("delegation_request:\n" + match.group("body"))
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("delegation_request"), dict):
            request = payload["delegation_request"]
    if request is None:
        request = _parse_plain_delegation_request(match.group("body"))
    if not request:
        return None
    budget = request.get("budget")
    delegation_budget = None
    if isinstance(budget, dict):
        delegation_budget = DelegationBudget(
            max_tokens=budget.get("max_tokens") if isinstance(budget.get("max_tokens"), int) else None,
            max_seconds=budget.get("max_seconds") if isinstance(budget.get("max_seconds"), int) else None,
            max_cost_usd=budget.get("max_cost_usd") if isinstance(budget.get("max_cost_usd"), (int, float)) else None,
            notes=str(budget.get("notes") or budget.get("rationale")) if budget.get("notes") or budget.get("rationale") else None,
        )
    owned_files = request.get("owned_files") or ()
    if not isinstance(owned_files, (list, tuple)):
        owned_files = (str(owned_files),)
    try:
        return DelegationRequest(
            request_id=str(request["request_id"]),
            product_action=str(request["product_action"]),
            target_executor=str(request["target_executor"]),
            reason=str(request["reason"]),
            owned_files=tuple(str(item) for item in owned_files),
            expected_output=str(request["expected_output"]),
            priority=str(request.get("priority") or "normal"),
            review_context=str(request["review_context"]) if request.get("review_context") is not None else None,
            repair_context=str(request["repair_context"]) if request.get("repair_context") is not None else None,
            budget=delegation_budget,
            metadata={"source": "child_automation_delegation_request"},
        )
    except Exception:
        return None


def _parse_plain_delegation_request(body: str) -> dict[str, object]:
    request: dict[str, object] = {}
    current_list: str | None = None
    current_map: str | None = None
    for raw_line in body.splitlines():
        if not raw_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if line.startswith("- ") and current_list:
            items = request.setdefault(current_list, [])
            if isinstance(items, list):
                items.append(_plain_yaml_value(line[2:]))
            continue
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        key = key.strip()
        value = raw_value.strip()
        if current_map and indent > 2:
            nested = request.setdefault(current_map, {})
            if isinstance(nested, dict):
                nested[key] = _plain_yaml_value(value)
            continue
        current_list = None
        current_map = None
        if not value:
            if key == "owned_files":
                request[key] = []
                current_list = key
            elif key == "budget":
                request[key] = {}
                current_map = key
            else:
                request[key] = None
            continue
        request[key] = _plain_yaml_value(value)
    return request


def _plain_yaml_value(value: str) -> object:
    text = value.strip().strip("'\"")
    if text == "[]":
        return []
    if re.fullmatch(r"-?\d+", text):
        try:
            return int(text)
        except ValueError:
            return text
    if re.fullmatch(r"-?\d+\.\d+", text):
        try:
            return float(text)
        except ValueError:
            return text
    return text


def _requires_shared_automation_closeout(result: LaunchResult, spec) -> bool:
    if spec.executor not in {"codex", "claude", "gemini", "grok", "opencode", "pi", "command"}:
        return False
    return result.executor == spec.executor


def _repair_launch_cleared_phase(
    launch_action: str,
    post_launch: str | None,
    post_snapshot: StateSnapshot,
    alias: str,
) -> bool:
    if launch_action != "repair":
        return False
    if post_launch not in {"planned", "complete", "awaiting_phase_closeout"}:
        return False
    if post_snapshot.current_phase == alias and (post_snapshot.human_required or post_snapshot.blocker_class):
        return False
    return True


def _successful_missing_closeout_blocker(result: LaunchResult, blocker: dict | None) -> bool:
    if result.returncode != 0 or result.timed_out or result.interrupted or result.stalled:
        return False
    if not blocker or blocker.get("human_required"):
        return False
    if blocker.get("blocker_class") != "repeated_verification_failure":
        return False
    summary = str(blocker.get("blocker_summary") or "")
    return "did not emit a valid shared automation closeout" in summary


OPERATOR_APPROVAL_RECORD_NAME = "operator-approval.json"


def operator_approval_record_path(repo: Path) -> Path:
    """The metadata-only operator-approval record a release-dispatch launch reads."""
    return phase_loop_dir(repo) / OPERATOR_APPROVAL_RECORD_NAME


def _resolve_release_dispatch_operator_approval(
    repo: Path,
    roadmap: Path,
    plan: Path | None,
    phase: str,
) -> tuple[dict[str, object] | None, ReleaseDispatchBlocker | None]:
    """#145: resolve + freshness-scope the typed operator approval a release-dispatch
    launch requires, so the runner INJECTS it into the launch/state/event context
    instead of the executor discovering it absent (``record_status=
    absent_from_runner_context``) and closing with ``admin_approval`` before the
    mutation — even when the outer run used ``--bypass-approvals``.

    Division of labour (per #145): the child's SL-0 gate still does the *target
    coverage* check (``OperatorApproval.covers``); the runner's job is
    resolve + scope + inject + fail-closed-on-absent. So this NEVER does coverage
    here. It fail-closes to a sticky ``admin_approval`` blocker only when a fresh,
    valid record cannot be injected: absent, unreadable/malformed, secret-bearing
    (rejected by ``operator_approval_from``), or STALE.

    Freshness is scoped to this exact roadmap PATH + phase ALIAS (normalized). It is
    NOT content-bound: the frozen ``OperatorApproval`` (UNATTEND) carries no roadmap/
    phase sha256, so a record survives an in-place content change of the same
    roadmap/phase. Two hardening follow-ups are therefore out of scope here and
    deliberately deferred (see the PR): (1) content-bound freshness (add sha256 to the
    record schema and compare against current provenance), and (2) authenticity — the
    record is a hand-writable file, weaker than ``_closeout_allow_unowned_attested``'s
    runner-emitted ledger event; a planted file with repo write access is trusted, the
    same threat surface as the rest of phase-loop's file-based ledger. The scope here
    is #145's stated mandate: represent the operator's *metadata-only* approval in
    runner context so SL-0 need not read unstructured chat history.

    The gate is PLAN-DECLARED opt-in: it applies only to a release-dispatch plan
    whose frontmatter sets ``phase_loop_requires_operator_approval: true`` (the plan
    whose SL-0 gate requires the record, per #145). An existing release-dispatch plan
    that does not opt in launches unchanged — no new blanket approval requirement.

    Returns ``(approval_metadata, None)`` to inject when a fresh valid record
    exists, ``(None, blocker)`` when required-but-unavailable, and ``(None, None)``
    when the plan is not a release-dispatch plan or does not require approval."""
    if plan is None or not is_release_dispatch_plan(plan):
        return None, None
    if str(plan_metadata(plan).get("phase_loop_requires_operator_approval", "")).lower() != "true":
        return None, None
    record_path = operator_approval_record_path(repo)

    def _fail_closed(reason_key: str, human_reason: str) -> ReleaseDispatchBlocker:
        return ReleaseDispatchBlocker(
            blocker_class="admin_approval",
            blocker_summary=(
                f"Release dispatch for {phase} requires a typed operator approval record; "
                f"{human_reason}."
            ),
            required_human_inputs=(
                f"Write a metadata-only approval to `{record_path}` naming the approved "
                "targets, source, watch-window owner, and this roadmap/phase/run.",
                # admin_approval is a STICKY blocker (like missing_secret): writing the
                # record and rerunning does NOT auto-clear it. Clear the sticky gate with
                # the standard recovery, then rerun:
                f"phase-loop reconcile --phase {phase} --to-status planned "
                "--reason 'operator approval recorded' --force",
            ),
            metadata={
                "guard": "release_dispatch",
                "reason": f"operator_approval_{reason_key}",
                "record_path": str(record_path),
                "record_status": reason_key,
                "phase": phase,
            },
        )

    if not record_path.exists():
        return None, _fail_closed("absent", "no approval record is present")
    try:
        payload = _loads_strict_json(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None, _fail_closed("malformed", "the approval record is unreadable or not valid JSON")
    try:
        approval = operator_approval_from(payload)
    except OperatorApprovalError:
        return None, _fail_closed(
            "malformed", "the approval record is malformed or carried a secret-bearing key"
        )
    if approval.phase.upper() != phase.upper() or not _roadmap_ref_matches(repo, roadmap, approval.roadmap):
        return None, _fail_closed(
            "stale", "the approval record is scoped to a different roadmap/phase"
        )
    return approval.to_metadata(), None


def _roadmap_ref_matches(repo: Path, roadmap: Path, ref: str) -> bool:
    """True when the approval's ``roadmap`` ref names this launch's roadmap, tolerant
    of absolute vs repo-relative vs ``./``/symlink path forms (CR: agy/grok — a bare
    string-set compare false-stales a valid approval written in a different path form).
    Normalizes both sides via ``resolve()`` before comparing; fail-closed on any
    OS error (a non-resolvable ref is treated as non-matching = stale)."""
    if not isinstance(ref, str) or not ref:
        return False
    if is_windows_drive_relative_or_root_only(ref, windows_repo=_is_windows_repo_path(repo)):
        return False
    normalized_ref = normalize_roadmap_ref(ref)
    expected_rel = roadmap_repo_relative_path(repo, roadmap)
    if normalized_ref == expected_rel or ref == str(roadmap) or normalized_ref == str(roadmap):
        return True
    try:
        return (repo / normalized_ref).resolve() == roadmap.resolve()
    except OSError:
        return False


def _launch_contract_blocker(
    result: LaunchResult,
    artifacts: dict[str, Path],
    executor: str,
    phase: str,
    *,
    spec=None,
    reason_out: dict[str, str] | None = None,
    validated_closeout: dict[str, object] | None = None,
) -> dict[str, object] | None:
    """The zero-exit launch-contract blocker, if any.

    When ``reason_out`` is given, the reason selected here is written to
    ``reason_out["reason"]`` at the check itself (JEVHOST GAPS §3.1), so a caller never
    re-derives it from state that may have changed since.
    """

    def selected(blocker: dict[str, object], reason: str) -> dict[str, object]:
        if reason_out is not None:
            reason_out["reason"] = reason
        return blocker

    if result.stalled:
        return selected({
            "human_required": False,
            "blocker_class": "stalled_child_observation",
            "blocker_summary": (
                f"{_executor_display_name(executor)} live launch for {phase} went silent past the quiet-blocker threshold "
                "(no log output, child still running) and required process-group cleanup before it could emit a terminal summary."
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }, "stalled")
    if result.timed_out:
        return selected({
            "human_required": False,
            "blocker_class": "repeated_verification_failure",
            "blocker_summary": (
                f"{_executor_display_name(executor)} live launch for {phase} exceeded the runner timeout and required process-group cleanup."
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }, "timed_out")
    if result.interrupted:
        return selected({
            "human_required": False,
            "blocker_class": "repeated_verification_failure",
            "blocker_summary": (
                f"{_executor_display_name(executor)} live launch for {phase} was interrupted and required process-group cleanup."
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }, "interrupted")
    cleanup = result.cleanup_evidence if isinstance(result.cleanup_evidence, dict) else {}
    if cleanup.get("process_alive_after_cleanup"):
        return selected({
            "human_required": False,
            "blocker_class": "repeated_verification_failure",
            "blocker_summary": (
                f"{_executor_display_name(executor)} live launch for {phase} failed to fully clean up the child process boundary."
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }, "cleanup_left_child")
    if spec is not None:
        parsed = validated_closeout if validated_closeout is not None else _parsed_child_automation(result, spec)
        failure = parsed.get("native_closeout_extraction_failure") or {}
        if failure.get("reason") == "executor_exited_without_closeout":
            return selected({
                "human_required": False,
                "blocker_class": "contract_bug",
                "blocker_summary": parsed["automation_blocker_summary"],
                "required_human_inputs": (),
                "access_attempts": (),
            }, "no_closeout")
    if result.log_path and not result.dry_run and (
        result.process_pid is not None
        or result.started_at is not None
        or result.finished_at is not None
        or result.heartbeat_summary is not None
    ):
        log_path = Path(result.log_path)
        if not log_path.exists():
            return selected({
                "human_required": False,
                "blocker_class": "repeated_verification_failure",
                "blocker_summary": (
                    f"{_executor_display_name(executor)} live launch for {phase} exited without the required durable output log."
                ),
                "required_human_inputs": (),
                "access_attempts": (),
            }, "missing_log")
        if log_path.stat().st_size == 0 and not result.output.strip():
            return selected({
                "human_required": False,
                "blocker_class": "repeated_verification_failure",
                "blocker_summary": (
                    f"{_executor_display_name(executor)} live launch for {phase} produced a zero-byte durable output log and no reducible child output."
                ),
                "required_human_inputs": (),
                "access_attempts": (),
            }, "zero_byte_log")
    return None


# JEVHOST GAPS §3.1: the acceptance verdict of each zero-exit launch-contract reason, as
# captured by ``_launch_contract_blocker(reason_out=...)``. Stalled and timed-out runs are
# infrastructure. ``quality`` is used only where the check judged the run's own output: the
# child exited without the closeout its output must carry, or the host-created log (opened
# before spawn, ``launcher.launch``) received no byte and the captured output is empty. An
# interrupt, a cleanup that left the child alive, and a missing host-owned log judge the
# host, not the run, so they report nothing.
_LAUNCH_CONTRACT_ACCEPTANCE = {
    "stalled": "infrastructure",
    "timed_out": "infrastructure",
    "interrupted": None,
    "cleanup_left_child": None,
    "no_closeout": "quality",
    "missing_log": None,
    "zero_byte_log": "quality",
}


# A diagnostic-only action: listed in ``reconcile.DIAGNOSTIC_EVENT_ACTIONS``.
ACCEPTANCE_HOOK_FAILED_ACTION = "jevdrill_acceptance_hook_failed"


def _append_acceptance_hook_failure(repo: Path, roadmap: Path, phase: str, failure: dict[str, object]) -> None:
    """Log a failed acceptance observer as a metadata-only diagnostic (GAPS §3.1).

    The record carries no status, blocker, closeout or transition, and its action is in
    ``reconcile.DIAGNOSTIC_EVENT_ACTIONS``, so it can never restate or roll back phase state.
    """
    append_payload(repo, {
        "timestamp": utc_now(),
        "repo": str(repo),
        "roadmap": str(roadmap),
        "phase": phase,
        "action": ACCEPTANCE_HOOK_FAILED_ACTION,
        "schema_version": 2,
        "metadata": {"jevdrill_acceptance_hook_failed": failure},
    }, roadmap=roadmap)


def _deliver_acceptance(integration: object | None, result: LaunchResult, verdict: str | None) -> dict[str, object] | None:
    """Send one acceptance verdict for an entered launch to ``integration`` (GAPS §3.1).

    ``verdict`` is ``"passed"``, a failure class, or ``None`` for no report. Nothing is sent
    without an integration, a verdict, or a launch result that carries its execution run.
    An exception from the observer is caught and returned as a metadata-only record, so the
    caller can log it without changing the phase classification.
    """
    if integration is None or verdict is None or result.dry_run:
        return None
    execution_run = result.jevdrill_execution_run
    run_id = execution_run.get("execution_run_id") if isinstance(execution_run, dict) else None
    if not run_id:
        return None
    passed = verdict == "passed"
    try:
        notify_acceptance(integration, str(run_id), passed=passed, failure_class=None if passed else verdict)
    except Exception as exc:  # noqa: BLE001 - the observer must never change the classification
        return {"execution_run_id": str(run_id), "verdict": verdict, "error_type": type(exc).__name__}
    return None


# Provider failure phrases only (agent-harness#795). The scanned output also holds usage events,
# CLI help and the child's own text, so bare words such as "usage", "auth" or "account" prove
# nothing. A phrase may also start right after an escaped newline inside a JSON string.
_ACCOUNT_OR_BILLING_FAILURE_RE = re.compile(
    r"(?:\b|(?<=\\[nrt]))(?:"
    # login
    r"not (?:logged|signed) in(?:to)?|(?:please|must|need to|have to) (?:log ?in|sign in|re-?authenticate)|"
    r"(?:log|sign) in (?:again|to continue)|(?:login|sign-in) (?:is )?(?:required|expired|failed)|"
    r"run [`'\"]*(?:/login|(?:codex|claude|gemini|grok|opencode)(?: auth)? login)|"
    # authentication
    r"(?:provider)?auth(?:entication)?[ _]?(?:error|failed|failure|required|expired)|"
    r"not authenticated|failed to authenticate|401 unauthorized|please set an auth method|"
    r"(?:code(?: =|:)(?: 401)?|status\": ?\"|401) ?unauthenticated|invalid_grant|"
    r"authentication (?:has )?timed out|verify your account (?:in your browser )?to continue|"
    r"oauth authentication is currently not allowed|oauth token does not meet scope|"
    r"(?:invalid|incorrect) api key|api key not valid|token (?:has )?(?:been )?(?:expired|revoked)|"
    # quota, rate and usage limits
    r"insufficient_quota|(?:429,? |status\": ?\")resource_exhausted|"
    r"(?:(?:stop_reason|model|gemini_enterprise_user)_)?quota[ _](?:has been |was )?(?:exceeded|exhausted|reached)|"
    r"(?:exceeded|exhausted) your (?:current )?quota|429 too many requests|"
    r"(?:rate|usage)[ _]?limit[ _]?(?:has been |was )?(?:exceeded|reached|hit|error)|"
    r"(?:hit|reached|exceeded) (?:your (?:\S{1,30} ){1,4}?|the (?:rate|usage) )(?:limit|cap|budget)|"
    r"out of (?:extra usage|usage credits|credits|quota)|extra usage is required|"
    # billing and subscription
    r"billing[ _](?:error|issue|required|hard[ _]limit)|check your plan and billing|"
    r"credit balance is too low|insufficient credits|"
    r"subscription (?:is |has )?(?:required|expired|inactive)|no active subscription|"
    r"(?:account|organization) (?:is |has been )?(?:disabled|suspended|deactivated)"
    r")\b",
    re.IGNORECASE,
)


def _signal_name(signum: int) -> str:
    try:
        return signal.Signals(signum).name
    except ValueError:
        return f"signal {signum}"


def _plan_requires_a_bundle(plan: Path | None, stale_plan) -> bool:
    """``stale_plan``: a refused plan and its diagnostic. A plan with an unknown mode counts as requiring."""
    try:
        path = plan or (stale_plan[0] if stale_plan is not None else None)
        return path is not None and parse_pipeline_plan_metadata(path).required
    except ValueError:
        return True


def _replanned_for_a_bundle(repo: Path, phase: str, plan: Path | None, stale_plan, new_bundle) -> str | None:
    """What a person is told when a phase with a source bundle in its old plan is planned again."""
    if stale_plan is not None:
        plan, diagnostic = stale_plan
        reason = f"names a source bundle that cannot be used: {diagnostic.kind}. {diagnostic.message}."
    elif plan is not None and parse_pipeline_plan_metadata(plan).source_bundle:
        reason = "names a source bundle."
    else:
        return None
    return (
        f"{phase} is planned again. Its old plan {_repo_relative(repo, plan)} {reason} "
        + ("The new plan has no source bundle and requires none, because this run was given none."
           if new_bundle is None else "The new plan gets the source bundle of this run.")
    )


_IF_DIRTY = "If the working tree is dirty, commit or stash those files first, or add `--allow-dirty`."


def _after_a_bundle_stop(
    repo: Path, roadmap: Path, phase: str, diagnostic, *, reopen: bool = False, needed: bool = False
) -> str:
    """The ways on after a run refused the bundle that it was given.

    ``reopen``: the phase has no plan to repair, or was to be planned, so it must be reopened first.
    ``needed``: a run without a bundle would stop too."""
    again = f"run `{_reopen_command_text(repo, roadmap, phase)}` and then the phase again" if reopen else "run the phase again"
    if_dirty = f" {_IF_DIRTY}" if reopen else ""
    if diagnostic.kind == "mismatched_roadmap_sha256":
        return (
            f"Make the Pipeline source bundle again for {roadmap_repo_relative_path(repo, roadmap)}, then {again}. "
            f"Or, if the bundle is the right one, select its roadmap with `--roadmap`.{if_dirty}"
        )
    without = "" if needed else ", or leave it out if the run does not require one"
    return f"Repair the Pipeline source bundle{without}. Then {again}.{if_dirty}"


def _after_a_plan_bundle_stop(repo: Path, roadmap: Path, phase: str, plan: Path, diagnostic) -> str:
    """The ways on after a run refused the bundle that the phase plan names."""
    roadmap_ref = roadmap_repo_relative_path(repo, roadmap)
    run = f"phase-loop run --roadmap {shlex.quote(roadmap_ref)} --phase {phase}"
    text = (
        f"To plan {phase} again, run `{_reopen_command_text(repo, roadmap, phase)}`, then one of these with the other "
        f"options of this run. With a bundle made for {roadmap_ref}: `{run} --source-bundle \"<file>\" --force-replan`. Without a "
        f"bundle: `{run} --force-replan`; the new plan then has no source bundle and requires none, so leave out "
        "`--pipeline-mode pipeline_required`. "
        f"To keep {_repo_relative(repo, plan)}, make its Pipeline source bundle again for {roadmap_ref}, record the "
        "bundle's SHA-256 in the plan as `source_bundle_sha256` and the roadmap's as `roadmap_sha256`, and run the "
        "phase again."
    )
    if recorded := _overwritten_bundle_sha256(repo, plan):
        text += (
            " The bundle file is not the one that the plan was made with. If the roadmap and the protected sources are "
            f"unchanged, it is enough to put back the file with SHA-256 {recorded} and to run the phase again."
        )
    if diagnostic.kind == "mismatched_roadmap_sha256" and diagnostic.actual_sha256:
        text += " Or, if the bundle is the right one, select its roadmap with `--roadmap`."
    return f"{text} {_IF_DIRTY}"


def _overwritten_bundle_sha256(repo: Path, plan: Path) -> str | None:
    """The hash that the plan records for its bundle, if the file is gone or is another one now."""
    try:
        metadata = parse_pipeline_plan_metadata(plan)
        if not metadata.source_bundle or not metadata.source_bundle_sha256:
            return None
        bundle = _resolve_bundle_path(repo, metadata.source_bundle)
        same = bundle.is_file() and hashlib.sha256(bundle.read_bytes()).hexdigest() == metadata.source_bundle_sha256
    except (OSError, ValueError):
        return None
    return None if same else metadata.source_bundle_sha256


def _reopen_command_text(repo: Path, roadmap: Path, phase: str) -> str:
    roadmap_arg = shlex.quote(roadmap_repo_relative_path(repo, roadmap))
    return f"phase-loop reopen --roadmap {roadmap_arg} --phase {phase} --reason \"<why>\""


def _reopen_without_a_plan(repo: Path, roadmap: Path, phase: str) -> str:
    """How to clear a blocked phase that has no plan: a repair needs one, so no run can.

    The command names the roadmap: without it, `reopen` acts on the roadmap of the last run,
    which may have a phase of the same name.
    """
    return (
        f"{phase} has no plan, so another run cannot repair it. To plan it again, run "
        f"{_reopen_command(repo, roadmap, phase)}, then {_run_command(repo, roadmap, phase)}. {_IF_DIRTY}"
    )


def _way_on_after_an_install(phase: str) -> str:
    """The blocker stays until a person clears it, and dispatch skips the executor for a while."""
    return (
        f"Then run `phase-loop reopen --phase {phase} --reason \"<why>\"` and "
        "`phase-loop run --reset-capability` with the same options as before (or with the other executor)."
    )


def _missing_cli_blocker(result: LaunchResult) -> dict[str, object] | None:
    """The blocker of a launch whose program was gone, the same as the preflight records."""
    if result.unavailable_reason != EXECUTOR_CLI_MISSING:
        return None
    return {
        "human_required": False,
        "blocker_class": "account_or_billing_setup",
        "blocker_summary": result.output,
        "required_human_inputs": (),
        "access_attempts": (),
    }


# Nothing is left running and nobody has to act first, so the next run may try again.
_AGENT_VIEW_RETRY_REASONS = frozenset({"agent_view_failed", "agent_view_launch_failed", "agent_view_preexisting_unknown"})


def _agent_view_blocker(result: LaunchResult, phase: str, *, next_step: str = "") -> dict[str, object] | None:
    """The blocker of a Claude Agent View launch that stopped, with the reason it gave.

    Most need a person: the folder is not trusted, or a session waits for input or may
    still be running, and another run would start a second one beside it. A session that
    was ended with ``claude stop`` gets no blocker, so the next run starts the phase again.
    """
    if not result.failed or result.claude_route != "claude_agent_view":
        return None
    lifecycle = next(
        (
            item
            for item in (result.claude_route_result or {}).get("artifacts", ())
            if isinstance(item, dict) and item.get("kind") == "claude_agent_view_lifecycle"
        ),
        {},
    )
    reason = lifecycle.get("blocker_reason")
    if reason is None and lifecycle.get("state") == "stopped":
        return None
    retry = reason in _AGENT_VIEW_RETRY_REASONS
    if retry and _ACCOUNT_OR_BILLING_FAILURE_RE.search(result.output):
        return None  # _executor_launch_failure_blocker names the account problem.
    summary = result.output.rstrip().rstrip(".") + "."
    if not retry:
        next_step = f'The phase stays blocked until you run `phase-loop reopen --phase {phase} --reason "<why>"`.'
    return {
        "human_required": not retry,
        "blocker_class": "repeated_verification_failure" if retry else "admin_approval",
        "blocker_summary": f"{summary} {next_step}".rstrip(),
        "required_human_inputs": () if retry else (summary,),
        "access_attempts": (),
    }


def _executor_launch_failure_blocker(
    executor: str, phase: str, output: str, *, returncode: int | None = None, next_step: str = ""
) -> dict[str, object] | None:
    if executor not in {"codex", "claude", "gemini", "grok", "opencode"}:
        return None
    if returncode is not None and returncode < 0:
        # A killed child is not an account problem, whatever it printed first. This is the
        # class _launch_contract_blocker uses for an interrupted launch.
        return {
            "human_required": False,
            "blocker_class": "repeated_verification_failure",
            "blocker_summary": (
                f"{_executor_display_name(executor)} live launch for {phase} was terminated by "
                f"{_signal_name(-returncode)} (return code {returncode}) before it finished."
                + (f" {next_step}" if next_step else "")
            ),
            "required_human_inputs": (),
            "access_attempts": (),
        }
    if not _ACCOUNT_OR_BILLING_FAILURE_RE.search(output):
        return None
    # Reuse the shared display-name helper (grok -> "Grok" via its capitalize
    # fallback) rather than a second executor-literal map that would KeyError on any
    # executor added to the membership set above (CR: caught grok crashing here).
    label = _executor_display_name(executor)
    return {
        "human_required": False,
        "blocker_class": "account_or_billing_setup",
        "blocker_summary": (
            f"{label} live launch for {phase} failed after metadata-only preflight and appears to require CLI auth, quota, or subscription attention."
        ),
        "required_human_inputs": (),
        "access_attempts": (),
    }


def _record_preflight_degradation(repo: Path, executor: str, phase: str, preflight: object) -> None:
    ttl_seconds = getattr(preflight, "suggested_ttl_seconds", None)
    blocker_class = getattr(preflight, "blocker_class", None)
    if ttl_seconds is None or not blocker_class:
        return
    record_degradation(
        repo,
        executor,
        str(blocker_class),
        phase,
        str(getattr(preflight, "blocker_summary", "") or ""),
        int(ttl_seconds),
        demoted_to=str(getattr(preflight, "demoted_to", None) or "proof_gated"),
    )


def _executor_display_name(executor: str) -> str:
    if executor == "opencode":
        return "Opencode"
    if executor == "command":
        return "Command adapter"
    return executor.capitalize()


def _terminal_verification_status(terminal_status: str, blocker: dict | None) -> str:
    if terminal_status == "unknown":
        return "failed"
    if blocker:
        return "blocked"
    if terminal_status == "complete":
        return "passed"
    return "not_run"


def _record_fleet_metrics_best_effort(
    repo: Path,
    roadmap: Path,
    *,
    phase: str,
    completed: bool,
    missing_gates: tuple[str, ...],
    produced_gates: tuple[str, ...],
) -> None:
    """CS-2.1 SA fleet-metric emission wrapper — never raises into the loop.

    Computes velocity/burn_down scope (total roadmap phases vs completed) from a
    fresh reconcile and appends the fleet-metric events to the sibling ledger.
    Any failure (missing roadmap, read error) is swallowed: this is additive
    observability and must not affect enforcement outcomes.
    """
    try:
        snapshot = reconcile(repo, roadmap)
        total_scope = len(parse_roadmap_phases(roadmap))
        # The hook fires mid-closeout — a fresh reconcile may not yet reflect this
        # phase's completion event. Union the just-completed phase into the set so
        # completed_count includes it regardless of append ordering (idempotent:
        # a no-op if reconcile already counted it). Without this, burn_down's
        # `remaining` would never reach 0 and velocity would always lag by one.
        completed_phases = {
            str(name).upper()
            for name, status in snapshot.phases.items()
            if status == "complete"
        }
        if completed:
            completed_phases.add(str(phase).upper())
        completed_count = len(completed_phases)
        record_phase_fleet_metrics(
            repo,
            phase=phase,
            completed=completed,
            total_scope=total_scope,
            completed_count=completed_count,
            missing_gates=missing_gates,
            produced_gates=produced_gates,
        )
    except Exception:  # pragma: no cover - defensive: observability is best-effort
        return


def _terminal_next_action(terminal_status: str, blocker: dict | None, dirty_summary: dict[str, object]) -> str:
    if blocker and blocker.get("blocker_summary"):
        return str(blocker["blocker_summary"])
    if dirty_summary.get("phase_owned_dirty"):
        return "Preserve the verified phase-owned output before rerunning the loop."
    if dirty_summary.get("dirty_paths"):
        return "Inspect the dirty path classification before rerunning the loop."
    if terminal_status == "planned":
        return "Execute the current phase when ready."
    if terminal_status == "complete":
        return "Continue to the next non-complete phase."
    if terminal_status == "blocked":
        return "Repair the recorded blocker before rerunning the loop."
    return "Inspect the final log and event ledger before resuming."


def _optional_automation_literal(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"none", "null"}:
        return None
    if text.startswith("<") and text.endswith(">") and "none" in text.lower():
        return None
    if text == "blocked_by_external_setup":
        return "admin_approval"
    if text == "blocked_by_implementation":
        return "repeated_verification_failure"
    return text


def _phase_status_literal(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text in PHASE_STATUSES else None


def _gitignored_paths(repo: Path, paths: list[str]) -> set[str]:
    """Return the subset of *paths* that git considers ignored.

    A regenerated gitignored artifact (deterministic codegen output, build caches)
    is declared-disposable, not tracked-work spillover, so it must never enter the
    closeout dirty set or block a start gate (issue #5: such paths were classified
    ``unowned`` -> ``dirty_worktree_conflict`` -> an infinite repair loop, because each
    repair turn re-ran the build and regenerated the same ignored output). ``git status
    --porcelain`` already excludes *untracked* ignored files, but a path that is tracked
    yet matches an ignore pattern still surfaces; ``git check-ignore`` catches both.
    """
    if not paths:
        return set()
    try:
        # --no-index: match against the ignore patterns regardless of whether a path
        # is currently tracked. Without it, check-ignore never reports a *tracked* file
        # as ignored — but the #5 case is exactly a tracked-then-ignored generated path
        # that the build regenerates, so it must be matched by pattern.
        proc = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "--no-index", "-z", "--stdin"],
            input="\0".join(paths),
            capture_output=True,
            text=True,
        )
    except Exception:
        return set()
    # check-ignore exit codes: 0 = at least one path matched, 1 = none matched,
    # >=128 = a real error (e.g. not a git repo) — only trust stdout on 0/1.
    if proc.returncode >= 128:
        return set()
    return {path for path in proc.stdout.split("\0") if path}


def _tracked_paths(repo: Path, paths: list[str] | tuple[str, ...] | set[str]) -> set[str] | None:
    """Return the subset of *paths* that are tracked in git's index/HEAD.

    Uses ``git ls-files`` (which lists only tracked files). A path is "tracked"
    iff it appears in the output.

    Returns ``None`` when the ``git ls-files`` probe itself FAILS (non-zero exit
    or an exception) — deliberately distinct from an empty set (probe succeeded,
    nothing tracked). Callers MUST fail closed on ``None`` (agent-harness#220
    round-4, codex): a transient probe failure that silently collapsed to an
    empty set would make a genuinely TRACKED file look untracked and be dropped
    as a disposable byproduct — the #215 data-loss class under a probe failure.
    """
    path_list = list(dict.fromkeys(paths))
    if not path_list:
        return set()
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), "ls-files", "-z"], stderr=subprocess.DEVNULL,
        )
    except Exception:
        return None
    tracked = {os.fsdecode(name) for name in out.split(b"\0")}
    return {p for p in path_list if p in tracked}


def _untracked_gitignored_paths(repo: Path, paths: list[str] | tuple[str, ...]) -> set[str]:
    """Disposable byproducts: paths that are BOTH untracked AND gitignored.

    agent-harness#186b: the executor's self-reported dirty set can over-report
    build byproducts (``build/``, ``*.egg-info/``, ``.phase-loop/``,
    ``.dev-skills/``) that the runtime's own ``git status`` would have hidden. Only
    an untracked-AND-ignored path is safe to drop from the closeout dirty set — a
    TRACKED file (even if ignored) is real committed work and is NEVER dropped
    (the #215 data-loss guard). If in doubt, keep it.
    """
    path_list = list(dict.fromkeys(paths))
    ignored = _gitignored_paths(repo, path_list)
    if not ignored:
        return set()
    # Fail closed on a bare-directory entry (agent-harness#220 round-4): a
    # collapsed "build/" reaches this filter only when `expand_dir_dirty_paths`
    # could NOT expand it to member files — i.e. git_ops `_dir_member_paths`'
    # subprocess probe failed and returned [] (git_ops.py:45). `git ls-files`
    # lists member FILES, never the bare-directory string, so string membership
    # can never prove the directory holds no modified tracked-then-ignored file.
    # Classifying it disposable would drop such a file (the #215 class under a
    # probe failure). Exclude bare dirs from the disposable set → they are kept
    # and block rather than being silently dropped.
    ignored_files = {p for p in ignored if not p.endswith("/")}
    if not ignored_files:
        return set()
    tracked = _tracked_paths(repo, ignored_files)
    if tracked is None:
        # The tracked-status probe failed; drop NOTHING (fail closed) so a
        # genuinely tracked file is never misclassified as a disposable byproduct.
        return set()
    return {p for p in ignored_files if p not in tracked}


def _dirty_paths(repo: Path) -> list[str]:
    try:
        return sorted(both_sides(read_git_status(repo)))
    except Exception:
        return []


def _worktree_clean_probe(repo: Path) -> bool | None:
    """Probe the worktree cleanliness, distinguishing failure from clean.

    Returns ``True`` when the tree is clean, ``False`` when it is dirty, and
    ``None`` when the git probe itself FAILED (non-zero exit or exception).
    Distinct from :func:`_dirty_paths`, which maps ANY git error to ``[]``
    (indistinguishable from "clean") — a fail-closed caller must tell "couldn't
    read the tree" apart from "genuinely clean" and never finalize on an
    unreadable probe (CR codex#2).
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    return not proc.stdout.strip()


def _detect_dirty_renames(repo: Path) -> dict[str, str]:
    """`{source: destination}` for every exact move in the dirty tree.

    A move is exact if the file at its new name has the blob that HEAD has at the
    old name. That covers a staged rename (`R src -> dst`), and a filesystem-only
    move that git did not pair (a deletion plus an untracked file). It is not
    similarity-based: a move that rewrites content is not returned, by design.
    Callers should add an explicit ownership declaration for that case.
    """
    try:
        return _exact_moves(repo, read_git_status(repo))
    except (OSError, subprocess.SubprocessError):
        return {}


def _exact_moves(repo: Path, entries: Sequence[GitStatusEntry]) -> dict[str, str]:
    """:func:`_detect_dirty_renames` for a status that was read. Raises if Git fails."""
    staged = [(entry.origin, entry.path) for entry in entries if entry.origin and "R" in entry.xy and "D" not in entry.xy]
    # A file that was staged under a new name and moved again was deleted at its first name.
    deleted = [entry.origin if entry.origin and "R" in entry.xy else entry.path for entry in entries if "D" in entry.xy]
    untracked = [entry.path for entry in entries if entry.xy == "??"]
    if not staged and not (deleted and untracked):
        return {}

    def git(*args: str, names: str | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            input=(names or "").encode("ascii"),
        ).stdout

    records = git("diff-index", "-z", "--no-renames", "--diff-filter=D", "HEAD").split(b"\0")
    head_blob = {os.fsdecode(name): record.split()[2].decode("ascii") for record, name in zip(records[::2], records[1::2])}
    new_names = [
        name for name in dict.fromkeys((*(new for _old, new in staged), *untracked))
        if (repo / name).is_file() and os.access(repo / name, os.R_OK)
    ]
    # One line per name: every name is quoted and escaped, as one can hold a line break.
    quoted = "".join(f'"{escaped_path_name(name)}"\n' for name in new_names)
    new_blob = dict(zip(new_names, git("hash-object", "--stdin-paths", names=quoted).decode("ascii").split()))

    moves = {old: new for old, new in staged if old in head_blob and head_blob[old] == new_blob.get(new)}
    candidates: dict[str, list[str]] = {}
    for name in untracked:
        if name in new_blob:
            candidates.setdefault(new_blob[name], []).append(name)
    for old in deleted:
        if matches := candidates.get(head_blob.get(old, "")):
            moves[old] = matches.pop(0)
    return moves


def _sources_of_owned_moves(repo: Path, ownership) -> set[str]:
    """The old names of the exact moves whose new name the plan owns. They count as owned."""
    return {src for src, dst in _detect_dirty_renames(repo).items() if ownership.matches_dirty_output(dst)}


def _classify_dirty_paths(
    repo: Path,
    roadmap: Path,
    plan: Path | None,
    pre_launch_dirty_paths: list[str],
    post_launch_dirty_paths: list[str],
    *,
    allow_pre_existing_phase_owned: bool = False,
    own_earlier_files: frozenset[str] = frozenset(),
    current_phase: str | None = None,
    terminal_summary: dict[str, object] | None = None,
    emit_runtime_relaxation_event: bool = False,
) -> dict[str, object]:
    ownership = parse_plan_ownership(repo, roadmap, plan)
    pre_launch = set(pre_launch_dirty_paths)
    expected_sibling_dirty = [
        path for path in post_launch_dirty_paths if current_phase and is_sibling_phase_plan_doc(path, roadmap, current_phase)
    ]
    expected_sibling_set = set(expected_sibling_dirty)
    names = live_path_names(post_launch_dirty_paths)
    previous_evidence = {names.get(path) for path in previous_phase_owned_dirty_paths(repo, current_phase)}
    previous_phase_owned = [
        path for path in post_launch_dirty_paths if path in previous_evidence and (not pre_launch or path in pre_launch)
    ]
    previous_phase_owned_set = set(previous_phase_owned)
    # Gitignored paths are the client repo's declared-disposable outputs (build/codegen
    # artifacts the verification step regenerates — `__pycache__/`, `.pytest_cache/`, …).
    # Compute this FIRST: a broad owned glob (e.g. `pkg/**`) matches them, but they must
    # NEVER be claimed as phase-owned. `git add` will not stage an ignored file, so an
    # "owned" gitignored path can never actually commit — it stays dirty and trips
    # dirty_worktree_conflict at closeout (any governed phase that runs pytest hits this;
    # agent-harness#186). Excluding them here routes them to `gitignored_dirty_paths` (the
    # disposable bucket) instead, regardless of how broad the owned glob is. (`--no-index`
    # so even *tracked*-then-ignored regenerated files match.)
    gitignored = _gitignored_paths(repo, post_launch_dirty_paths)
    # agent-harness#186b / #215: the gitignored exclusion belongs on the *unowned*
    # classification only (below), NOT on phase_owned. An OWNED gitignored path
    # must stay phase-owned so it commits — dropping it here is silent data loss
    # (#215, reverted). In production only TRACKED-then-ignored paths reach this
    # classifier (`git status --untracked-files=all` hides untracked-ignored), and
    # `git add` stages a tracked-then-ignored file fine — so keeping owned
    # gitignored paths here recovers real work without reintroducing the #186
    # loop (untracked-ignored build byproducts never appear in `post_launch_dirty_paths`
    # via git status; the fallback classifier handles the executor-self-report case).
    phase_owned = [
        path
        for path in post_launch_dirty_paths
        if path not in previous_phase_owned_set
        and ownership.matches_dirty_output(path)
    ]
    phase_owned_set = set(phase_owned)

    rename_map = _detect_dirty_renames(repo)
    rename_sources_promoted: list[str] = []
    for src, dst in rename_map.items():
        if src in phase_owned_set:
            continue
        if src not in post_launch_dirty_paths or src in gitignored:
            continue
        if dst in phase_owned_set or ownership.matches_dirty_output(dst):
            phase_owned.append(src)
            phase_owned_set.add(src)
            rename_sources_promoted.append(src)

    pre_existing = [
        path
        for path in post_launch_dirty_paths
        if path in pre_launch
        and path not in ownership.control_paths
        and path not in expected_sibling_set
        and path not in previous_phase_owned_set
        and not (allow_pre_existing_phase_owned and path in phase_owned_set)
        and path not in own_earlier_files
    ]
    # Issue #5: gitignored paths (computed above) must not count as un-owned spillover ->
    # dirty_worktree_conflict, which the next repair turn would re-trigger by re-running the
    # build (an infinite loop). They are also excluded from phase_owned above (#186), so they
    # surface ONLY in `gitignored_dirty_paths` — never committed, never a conflict.
    unowned = [
        path
        for path in post_launch_dirty_paths
        if path not in phase_owned_set
        and path not in previous_phase_owned_set
        and path not in expected_sibling_set
        and path not in gitignored
    ]
    runtime_relaxation = _runtime_relaxation_evidence(
        ownership.owned_patterns,
        post_launch_dirty_paths,
        unowned,
        terminal_summary,
    )
    if runtime_relaxation:
        for item in runtime_relaxation:
            path = item["path"]
            if path not in phase_owned_set:
                phase_owned.append(path)
                phase_owned_set.add(path)
        relaxed_paths = {item["path"] for item in runtime_relaxation}
        unowned = [path for path in unowned if path not in relaxed_paths]
        if emit_runtime_relaxation_event and current_phase:
            _append_runtime_relaxation_event(
                repo,
                roadmap,
                current_phase,
                declared_paths=ownership.owned_patterns,
                actual_paths=post_launch_dirty_paths,
                evidence=runtime_relaxation,
            )
    control_only_dirty = bool(post_launch_dirty_paths) and all(path in ownership.control_paths for path in post_launch_dirty_paths)
    closeout_safe_dirty = bool(post_launch_dirty_paths) and not pre_existing and not unowned
    return {
        "dirty_paths": post_launch_dirty_paths,
        "phase_owned_dirty_paths": phase_owned,
        "previous_phase_owned_paths": previous_phase_owned,
        "expected_sibling_dirty_paths": expected_sibling_dirty,
        "expected_sibling_dirty": bool(expected_sibling_dirty),
        "unowned_dirty_paths": unowned,
        "gitignored_dirty_paths": sorted(p for p in post_launch_dirty_paths if p in gitignored),
        "pre_existing_dirty_paths": pre_existing,
        "phase_owned_dirty": (ownership.valid or control_only_dirty) and closeout_safe_dirty,
        "ownership_errors": [] if control_only_dirty else list(ownership.errors),
        "rename_sources_promoted": rename_sources_promoted,
        "runtime_relaxation_evidence": runtime_relaxation,
    }


def _runtime_relaxation_evidence(
    declared_paths: tuple[str, ...],
    actual_paths: list[str],
    unowned_paths: list[str],
    terminal_summary: dict[str, object] | None,
) -> tuple[dict[str, str], ...]:
    if not unowned_paths or not trust_executor_evidence_enabled() or not terminal_summary:
        return ()
    if terminal_summary.get("phase_owned_dirty") is not True:
        return ()
    accepted = validate_phase_owned_evidence(
        declared_paths,
        tuple(actual_paths),
        terminal_summary.get("phase_owned_evidence"),
    )
    accepted_by_path = {item["path"]: item for item in accepted}
    return tuple(accepted_by_path[path] for path in unowned_paths if path in accepted_by_path)


def _append_runtime_relaxation_event(
    repo: Path,
    roadmap: Path,
    phase: str,
    *,
    declared_paths: tuple[str, ...],
    actual_paths: list[str],
    evidence: tuple[dict[str, str], ...],
) -> None:
    append_event(
        repo,
        LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action="runner.runtime_relaxation_invoked",
            status="executed",
            model="phase-loop-runtime",
            reasoning_effort="none",
            source="runner",
            metadata={
                "declared_paths": list(declared_paths),
                "actual_paths": list(actual_paths),
                "evidence": list(evidence),
            },
            **event_provenance(roadmap, phase),
        ),
    )


def _dirty_outcome(
    dirty_summary: dict[str, object], *, phase: str, blocked_summary: str
) -> tuple[str, dict | None]:
    if dirty_summary.get("phase_owned_dirty"):
        return "awaiting_phase_closeout", None

    details: list[str] = []
    if dirty_summary.get("pre_existing_dirty_paths"):
        details.append("pre-existing dirty paths: " + shown_paths(dirty_summary["pre_existing_dirty_paths"]))
    if dirty_summary.get("unowned_dirty_paths"):
        details.append("unowned dirty paths: " + shown_paths(dirty_summary["unowned_dirty_paths"]))
    if dirty_summary.get("ownership_errors"):
        details.append("ownership evidence failed closed: " + ", ".join(dirty_summary["ownership_errors"]))
    summary = blocked_summary if not details else f"{blocked_summary} ({'; '.join(details)})"
    required_inputs: list[str] = []
    if dirty_summary.get("pre_existing_dirty_paths"):
        required_inputs.append(
            "Review or isolate pre-existing dirty paths before rerunning the loop: "
            + shown_paths(dirty_summary["pre_existing_dirty_paths"])
        )
    if dirty_summary.get("unowned_dirty_paths"):
        required_inputs.append(
            "Review or isolate unowned dirty paths before rerunning the loop: "
            + shown_paths(dirty_summary["unowned_dirty_paths"])
        )
    if dirty_summary.get("ownership_errors"):
        required_inputs.append(
            "Repair the plan ownership contract before rerunning the loop: "
            + ", ".join(dirty_summary["ownership_errors"])
        )
    human_required = bool(dirty_summary.get("pre_existing_dirty_paths")) or (
        bool(dirty_summary.get("unowned_dirty_paths")) and not bool(dirty_summary.get("ownership_errors"))
    )
    if human_required and not dirty_summary.get("ownership_errors"):
        required_inputs[0] += (
            f". Commit them yourself, both sides of a rename together, or undo the change. {_reopen_step(phase)}"
        )
    return (
        "blocked",
        {
            "human_required": human_required,
            "blocker_class": "dirty_worktree_conflict",
            "blocker_summary": summary,
            "required_human_inputs": tuple(required_inputs)
            or ("Review the dirty path classification before rerunning the loop.",),
            "access_attempts": (),
        },
    )


def _closeout_lane_ir_blocker(repo: Path, roadmap: Path, phase: str) -> dict[str, object] | None:
    """OWNFIX #17: surface unresolved Lane IR diagnostics at closeout as a
    contract_bug naming the failing lane/diagnostic, instead of the misleading
    missing_phase_owned_dirty_paths refusal. Reuses the same parse + override path
    and the same lane_ir_diagnostics shape as the pre-launch reconcile._plan_blocker.
    """
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    if plan is None:
        return None
    from .plan_ir import parse_phase_plan_ir
    from .reconcile import _lane_ir_override

    lane_ir = parse_phase_plan_ir(plan)
    if not (lane_ir.lanes and lane_ir.diagnostics):
        return None
    override = _lane_ir_override(repo, roadmap, phase, plan)
    remaining = tuple(diagnostic for diagnostic in lane_ir.diagnostics if diagnostic.kind not in override)
    if not remaining:
        return None
    # #52: name each concrete diagnostic (kind@lane + message) and the plan file.
    # The tripping diagnostic is not always ownership (e.g. missing_producer_dependency,
    # malformed_dependencies), so avoid the misleading "lane ownership" wording.
    try:
        plan_rel: object = plan.relative_to(repo)
    except ValueError:
        plan_rel = plan
    detail = "; ".join(
        f"{d.kind}@{d.lane_id or 'plan'}"
        + (f" ({d.message})" if getattr(d, "message", None) else "")
        for d in remaining
    )
    return {
        "human_required": False,
        "blocker_class": "contract_bug",
        "blocker_summary": (
            f"Lane IR diagnostics failed closed for phase '{phase}' closeout ({plan_rel}): "
            f"{detail}. Fix the named lane(s) in the phase plan, then re-run closeout."
        ),
        "required_human_inputs": (),
        "access_attempts": (),
        "lane_ir_diagnostics": tuple(diagnostic.to_json() for diagnostic in remaining),
    }


def _similar_renames(repo: Path, entries: Sequence[GitStatusEntry], reported: Iterable[str]) -> list[tuple[str, str]]:
    """The renames with an edit that nobody staged, among the files that the phase reported. Git
    pairs a new file only if the index knows it, so a copy of the index does. Raises if Git fails."""
    reported = set(reported)
    new = [entry.path for entry in entries if entry.xy == "??" and entry.path in reported]
    if not new or not any("D" in entry.xy and entry.path in reported for entry in entries):
        return []
    with tempfile.TemporaryDirectory() as folder:
        index = Path(folder) / "index"
        shutil.copyfile(repo / _git_output(repo, "rev-parse", "--git-path", "index"), index)

        def git(*args: str, names: str = "") -> bytes:
            return subprocess.run(
                ["git", "-C", str(repo), "--literal-pathspecs", *args], check=True, input=names.encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, "GIT_INDEX_FILE": str(index)},
            ).stdout

        git("add", "--intent-to-add", "--pathspec-from-file=-", "--pathspec-file-nul", names="\0".join(new))
        names = [os.fsdecode(name) for name in git("diff", "--name-status", "-z", "-M", "--diff-filter=R", "HEAD").split(b"\0")]
    return [pair for pair in zip(names[1::3], names[2::3]) if reported.issuperset(pair)]


def _complete_renames(
    repo: Path, roadmap: Path, plan: Path | None, paths: tuple[str, ...], reported: Iterable[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``paths`` as the closeout can stage them, and the sides of their renames that the plan does
    not own. Reads the index as it is, before the closeout resets it. Raises if Git fails.

    ``paths`` can name one side of a rename only. The other side is added if the plan owns it, or
    if it is the old name of an exact move to a name that the plan owns. A deletion and a new file
    that are only similar are a rename here if the phase ``reported`` both. Else a person can have
    made one of them later."""
    entries = read_git_status(repo)
    # New names that are in the index only leave nothing to stage once it is reset.
    gone = {entry.path for entry in entries if entry.xy[0] in "ARC" and entry.xy[1] == "D"}
    moves = _exact_moves(repo, entries)
    pairs = [(entry.origin, entry.path) for entry in entries if entry.origin and "R" in entry.xy and "D" not in entry.xy]
    # Any two empty files are equal, so that alone does not say that one became the other.
    pairs += [(old, new) for old, new in moves.items() if (repo / new).stat().st_size]
    pairs += _similar_renames(repo, entries, {*paths, *reported})
    other_side = {side: other for old, new in pairs for side, other in ((old, new), (new, old))}
    kept = tuple(path for path in paths if path not in gone)
    missing = tuple(dict.fromkeys(other_side[path] for path in kept if other_side.get(path, path) not in paths))
    if not missing:
        return kept, ()
    ownership = parse_plan_ownership(repo, roadmap, plan)
    moved_away = {old for old, new in moves.items() if ownership.matches_dirty_output(new)}
    owned = tuple(path for path in missing if ownership.matches_dirty_output(path) or path in moved_away)
    return kept + owned, tuple(path for path in missing if path not in owned)


def _deletions_already_committed(repo: Path, paths: tuple[str, ...]) -> set[str]:
    """Names that are neither on disk nor in HEAD but were in an earlier commit: the deletion is
    committed. A name that was never committed is not one of them. The index must be that of HEAD."""
    tracked = _tracked_paths(repo, paths)
    if tracked is None:
        return set()
    return {
        path for path in paths
        if path not in tracked and not os.path.lexists(repo / path)
        and _run_git_closeout(repo, "log", "-1", "--format=%H", "HEAD", "--", path).stdout.strip()
    }


def _reopen_step(phase: str) -> str:
    return (
        f"Then run `phase-loop reopen --phase {phase} --reason \"<why>\"` (add `--allow-dirty` if files of the "
        "phase are still uncommitted) and `phase-loop run` with the same options as before."
    )


def _unowned_rename_inputs(repo: Path, phase: str, sides: tuple[str, ...]) -> tuple[str, ...]:
    by_hand = (
        "If the rename is wanted, commit both sides yourself: `git add -f -- <new-name>`, then "
        f"`git commit -m \"<message>\" -- <old-name> <new-name>`. {_reopen_step(phase)}"
    )
    # A reason never commits a secret, nor a file that Git ignores.
    if _gitignored_paths(repo, list(sides)) or any(
        classify_unowned_path(path).sensitivity_class == "secrets" for path in sides
    ):
        return (by_hand,)
    return (
        f"To commit both sides, run `phase-loop run --phase {phase} --closeout-allow-unowned \"<why>\"` with the "
        "same options as before.",
        by_hand,
    )


def _ignored_transfer_blocker(phase: str, handle, ignored_paths: tuple[str, ...]) -> dict[str, object]:
    """The parent cannot see these files, so only a person can say what becomes of them."""
    tree = shlex.quote(str(handle.worktree_path))
    return {
        "human_required": True,
        "blocker_class": "dirty_worktree_conflict",
        "blocker_summary": (
            f"Nothing of {phase} was handed over or committed, because Git ignores new file(s) of its work: "
            f"{shown_paths(ignored_paths)}. The work is kept in {tree} (branch {handle.temp_branch})."
        ),
        "required_human_inputs": (
            f"If the files belong in the repository, take the work over: `git -C {tree} add -A`, "
            f"`git -C {tree} commit -m \"<message>\"`, `git merge {handle.temp_branch}`. If not, correct the plan or "
            f"the ignore rules and commit that; the phase then runs again. {_reopen_step(phase)}",
        ),
        "access_attempts": (),
    }


def _recorded_closeout_unowned_remainder(repo: Path, phase: str) -> frozenset[str]:
    # #71 CR: an operator `--closeout-allow-unowned` reason attests to the unowned
    # remainder the PRIOR closeout recorded — not to arbitrary live worktree dirt. On
    # the break-glass rerun the reconciled blocked snapshot carries no dirty summary,
    # so the fallback re-derives from live git; scope that re-derive to THIS recorded
    # remainder so an unrelated edit the operator happens to have in the tree can never
    # be force-committed under a reason that named only the phase's remainder.
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        metadata = event.get("metadata")
        closeout = metadata.get("closeout") if isinstance(metadata, dict) else None
        if not isinstance(closeout, dict):
            continue
        recorded = closeout.get("unowned_dirty_paths") or closeout.get("closeout_unowned_remainder")
        if recorded:
            return frozenset(str(p) for p in recorded)
    return frozenset()


def _perform_phase_closeout(
    repo: Path,
    roadmap: Path,
    phase: str,
    snapshot: StateSnapshot,
    selection,
    *,
    action: str,
    closeout_mode: str,
    allow_unowned_reason: str | None = None,
    run_mode: str = "autonomous",
    failed_push: dict[str, object] | None = None,
    source_bundle_path: str | Path | None = None,
    pipeline_mode: str | None = None,
) -> tuple[str, LoopEvent]:
    """agent-harness#211: wrap the canonical closeout with the goal-coverage gate as the
    FINAL word. The gate must run AFTER the inner closeout decides the terminal status —
    injecting it early is overwritten by the downstream commit/no-op paths (CR codex round
    6). Every completion path (standard execute, delegated child, resume) funnels through
    here, so this covers the delegated/resume completions the post-launch site misses.
    Warn-default = behavioral no-op unless PHASE_LOOP_ACCEPTANCE_ENFORCE=block.

    The runner's own check comes first: work whose newest check failed is not committed, whatever
    the event says that recorded it as ready. A plan step finishes nothing, so it is exempt, but not
    if it holds work of a launch whose own check failed."""
    plan_step = snapshot.closeout_terminal_status == "planned"
    if (not plan_step or not _control_files_only(repo, roadmap, phase, snapshot)) and _last_check_failed(
        repo, roadmap, phase, of_last_launch=plan_step
    ):
        blocker = {
            "human_required": False,
            "blocker_class": "repeated_verification_failure",
            "blocker_summary": "Runner-owned verification failed, so the phase's files are not committed.",
            "required_human_inputs": (),
            "access_attempts": (),
        }
        return "blocked", LoopEvent(
            timestamp=utc_now(), repo=str(repo), roadmap=str(roadmap), phase=phase, action=action, status="blocked",
            model=selection.model, reasoning_effort=selection.effort, source=selection.source,
            override_reason=selection.override_reason, blocker=blocker,
            metadata={
                "closeout": {
                    "closeout_mode": closeout_mode, "verification_status": "blocked",
                    "closeout_action": "refused", "closeout_refusal_reason": "runner_verification_failed",
                },
                "terminal_summary": build_terminal_summary(
                    terminal_status="blocked", terminal_blocker=blocker, verification_status="blocked",
                    next_action=_terminal_next_action("blocked", blocker, {}),
                    dirty_paths=snapshot.dirty_paths, phase_owned_dirty=snapshot.phase_owned_dirty,
                    phase_owned_dirty_paths=snapshot.phase_owned_dirty_paths,
                    previous_phase_owned_paths=snapshot.previous_phase_owned_paths,
                    unowned_dirty_paths=snapshot.unowned_dirty_paths,
                    pre_existing_dirty_paths=snapshot.pre_existing_dirty_paths,
                ),
            },
            **event_provenance(roadmap, phase),
        )
    status, event = _perform_phase_closeout_impl(
        repo, roadmap, phase, snapshot, selection,
        action=action, closeout_mode=closeout_mode,
        allow_unowned_reason=allow_unowned_reason, run_mode=run_mode, failed_push=failed_push,
        source_bundle_path=source_bundle_path, pipeline_mode=pipeline_mode,
    )
    if status != "complete":
        return status, event
    evidence, blocker = _goal_coverage_closeout_gate(repo, roadmap, phase)
    if evidence is None and blocker is None:
        return status, event
    new_metadata = {**(event.metadata or {})}
    if evidence is not None:
        new_metadata["goal_coverage"] = evidence
    if blocker is not None:
        return "blocked", replace(
            event, status="blocked", blocker=blocker, metadata=new_metadata
        )
    return status, replace(event, metadata=new_metadata)


def _goal_coverage_closeout_gate(
    repo: Path, roadmap: Path, phase: str
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Resolve the phase's plan and run the goal-coverage re-check for a COMPLETE closeout.
    Returns (evidence, blocker). If the plan cannot be resolved (missing/manifest conflict)
    AND the phase opted into goal IDs, the closeout is un-auditable -> fails CLOSED under
    enforcement (CR codex round 6, #2); a non-opted-in phase with no resolvable plan skips."""
    from .goal_coverage import phase_declares_goal_ids

    enforce_block = os.environ.get("PHASE_LOOP_ACCEPTANCE_ENFORCE", "").strip().lower() == "block"
    try:
        plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    except Exception:
        plan = None
    if plan is None:
        # Under warn-default nothing blocks. Under enforce, fail CLOSED on any UNCERTAINTY
        # (CR codex/gemini round 7): a phase that opts into goal IDs — or whose opt-in
        # status cannot be determined (roadmap unreadable/malformed) — is un-auditable and
        # blocks; only a POSITIVELY-confirmed legacy phase skips.
        if not enforce_block:
            return None, None
        try:
            opted_in = phase_declares_goal_ids(roadmap, phase)
        except Exception:
            opted_in = True  # can't determine -> treat as un-auditable -> fail closed
        if not opted_in:
            return None, None
        print(
            "phase-loop: goal-coverage closeout gate — plan artifact unresolvable / opt-in "
            "undeterminable for an opted-in phase; failing closed under "
            "PHASE_LOOP_ACCEPTANCE_ENFORCE=block",
            file=sys.stderr,
        )
        return None, {
            "human_required": False,
            "blocker_class": "contract_bug",
            "blocker_summary": f"Goal-coverage un-auditable at closeout (plan artifact not resolvable for opted-in phase {phase}) under PHASE_LOOP_ACCEPTANCE_ENFORCE=block",
            "required_human_inputs": (),
            "access_attempts": (),
        }
    return _goal_coverage_closeout_outcome(repo, roadmap, plan, True)


def _perform_phase_closeout_impl(
    repo: Path,
    roadmap: Path,
    phase: str,
    snapshot: StateSnapshot,
    selection,
    *,
    action: str,
    closeout_mode: str,
    allow_unowned_reason: str | None = None,
    run_mode: str = "autonomous",
    failed_push: dict[str, object] | None = None,
    source_bundle_path: str | Path | None = None,
    pipeline_mode: str | None = None,
) -> tuple[str, LoopEvent]:
    """``failed_push``: the closeout of an earlier run (``_failed_closeout_push``). Its commit
    exists, so only the push is done again.

    ``source_bundle_path`` and ``pipeline_mode`` are those of the run. All commits of a phase are made
    here, after ``_refuse_a_commit_outside_the_limits``."""
    terminal_status = snapshot.closeout_terminal_status or "executed"
    verification_status = "passed" if terminal_status == "complete" else "not_run"
    metadata = {
        "closeout": {
            "closeout_mode": closeout_mode,
            "verification_status": verification_status,
        }
    }
    blocker = None
    status = terminal_status
    # The gated candidate SHA when a FAB object-gate advance occurs (CR round 8);
    # None on every non-FAB / noop / declined path. Defined at function scope so
    # the `closeout_mode == "push"` block can push it instead of ambient HEAD.
    fab_gated_sha = None
    # The immutable push COORDINATES (remote + destination ref) captured at GATE
    # time for the FAB path (CR round 9/10/11 / codex#4), so a concurrent HEAD
    # switch after gating can never re-derive the ref from ambient topology and
    # push the gated candidate to the wrong branch. Only the COORDINATES are
    # pinned here; the push ELIGIBILITY is judged post-advance and is BEHIND-ONLY
    # (non-fast-forward vs the PINNED remote-tracking ref — see
    # `_fab_pinned_push_eligibility`). There is deliberately NO "clean" check: a
    # `git status`-style clean test is inherently ambient (it reports the worktree
    # relative to *current* HEAD), so a concurrent switch would poison it, and it
    # is meaningless for the IMMUTABLE gated object we push. None on the non-FAB
    # path (fail-closed: a FAB candidate that advanced with no pinned coordinates
    # publishes NOTHING rather than falling through to the ambient-HEAD push).
    fab_push_coords = None

    def _closeout_event() -> LoopEvent:
        """The single canonical closeout LoopEvent builder, read at call time so
        every terminal (commit, no-op, guard-refused, governed-block, unowned
        remainder) emits the identical event shape — no duplicated constructor to
        drift when the schema changes (CR finding)."""
        return LoopEvent(
            timestamp=utc_now(),
            repo=str(repo),
            roadmap=str(roadmap),
            phase=phase,
            action=action,
            status=status,
            model=selection.model,
            reasoning_effort=selection.effort,
            source=selection.source,
            override_reason=selection.override_reason,
            blocker=blocker,
            metadata=metadata,
            **event_provenance(roadmap, phase),
        )

    if failed_push is not None:
        status, blocker, metadata["closeout"] = _push_closeout_again(repo, phase, failed_push)
        return status, _closeout_event()
    push_failure: dict[str, object] | None = None

    # An event of an earlier version, or a child that copied Git's output, can hold the escaped
    # spelling of a name (agent-harness#2834).
    names = live_path_names(_dirty_paths(repo))
    snapshot = replace(snapshot, **{
        field: tuple(names.get(path, path) for path in getattr(snapshot, field))
        for field in ("dirty_paths", "phase_owned_dirty_paths", "previous_phase_owned_paths")
    })

    # CR gemini#5/#1: expand collapsed owned directories on the TRUSTED path too
    # (not only the fallback), so a collapsed owned dir's TRACKED members are
    # force-added (`-f`) rather than plain-added and spuriously failing on a
    # tracked-then-ignored member (#215 false block on the trusted path). File
    # entries pass through unchanged. `-f` stays scoped to proven-tracked members.
    closeout_dirty_paths = tuple(
        expand_dir_dirty_paths(
            repo,
            tuple(dict.fromkeys((*snapshot.phase_owned_dirty_paths, *snapshot.previous_phase_owned_paths))),
        )
    )
    # Fallback (regenesis v37 fix): when codex's classification left
    # phase_owned_dirty_paths empty but every dirty path matches the
    # active plan's owned-files glob, auto-classify as phase-owned and
    # proceed. Works around codex emitting empty phase_owned_dirty_paths
    # despite valid dirty_paths. Does NOT bypass the blocker if any dirty
    # path is NOT owned by the plan.
    unowned_remainder: tuple[str, ...] = ()
    soft_commit_paths: tuple[str, ...] = ()
    break_glass_commit_paths: tuple[str, ...] = ()
    # BREAKGLASS: a non-empty operator reason force-commits the source/ci/lockfile UNSAFE
    # remainder; an explicitly-empty reason ("") is an override attempt with no audit
    # trail (operator_override_missing_reason); None is "no override requested".
    break_glass_reason = allow_unowned_reason.strip() if allow_unowned_reason else None
    override_attempted_empty = allow_unowned_reason is not None and not break_glass_reason
    # BREAKGLASS/#71: on the "SL-1 rerun" break-through, the reconciled BLOCKED
    # snapshot carries no dirty summary (the blocking closeout event records the
    # remainder under `closeout` metadata, not `completion_dirty_worktree`, so
    # reconcile surfaces empty `dirty_paths`). Re-derive the remainder from LIVE
    # git ONLY when an operator reason is present, and SCOPE it to the remainder the
    # prior closeout actually recorded (the paths the operator's reason attests to),
    # intersected with what is still dirty — so an unrelated live edit can never be
    # force-committed under a reason that named only the phase's remainder. With no
    # reason this is a byte-identical no-op (`fallback_dirty_paths` is exactly
    # `snapshot.dirty_paths`).
    fallback_dirty_paths = snapshot.dirty_paths
    if break_glass_reason and not fallback_dirty_paths:
        attested_remainder = {names.get(p) for p in _recorded_closeout_unowned_remainder(repo, phase)}
        fallback_dirty_paths = tuple(p for p in _dirty_paths(repo) if p in attested_remainder)
    # agent-harness#218: an executor may self-report a COLLAPSED bare directory
    # (e.g. ``pkg/newmod/``) instead of its member files. A file-level owned glob
    # (``pkg/newmod/*.py``) never matches a bare-directory string, so the entry
    # would route to the unowned remainder and trip a spurious scope violation.
    # Expand any directory entry to file granularity before ownership matching.
    # File entries pass through unchanged, so this is a no-op for the git-derived
    # (already file-level) break-glass remainder above.
    fallback_dirty_paths = tuple(expand_dir_dirty_paths(repo, fallback_dirty_paths))
    # agent-harness#186b: drop disposable byproducts the executor over-reports —
    # paths that are BOTH untracked AND gitignored (build/, *.egg-info/,
    # .phase-loop/, .dev-skills/). The runtime's own `git status` hides these, but
    # the executor's self-report does not, and they were tripping a false
    # dirty_worktree_conflict even when verification passed (the EXTRACT failure).
    # A TRACKED file (even if ignored) is real work and is never dropped.
    fallback_disposable = _untracked_gitignored_paths(repo, fallback_dirty_paths)
    if fallback_disposable:
        fallback_dirty_paths = tuple(p for p in fallback_dirty_paths if p not in fallback_disposable)
        metadata["closeout"]["gitignored_dirty_paths"] = sorted(fallback_disposable)
    if (not snapshot.phase_owned_dirty or not closeout_dirty_paths) and fallback_dirty_paths:
        plan_for_fallback = find_plan_artifact(repo, phase, roadmap=roadmap)
        if plan_for_fallback is not None:
            ownership_for_fallback = parse_plan_ownership(repo, roadmap, plan_for_fallback)
            if ownership_for_fallback.valid:
                # OWNFIX #36-item1: partial-classify. The de6ce6f fallback was
                # all-or-nothing — a SINGLE unowned dirty path (e.g. a test the plan
                # under-enumerated, as reproduced from the real <fleet-stack> INVENTORY
                # run) defeated `all(...)` and blocked every verified-owned path.
                # Auto-classify the matching subset so verified owned work commits.
                # The old name of an exact move to an owned name counts as owned, as in _classify_dirty_paths.
                moved_away = _sources_of_owned_moves(repo, ownership_for_fallback)
                matched = tuple(
                    p for p in fallback_dirty_paths
                    if ownership_for_fallback.matches_dirty_output(p) or p in moved_away
                )
                matched_set = set(matched)
                remainder = tuple(p for p in fallback_dirty_paths if p not in matched_set)
                # GATE: split the beyond-ownership remainder by sensitivity class.
                # SAFE paths join the commit as a recorded `soft` exception; UNSAFE
                # paths carry forward to the human-required scope blocker below.
                safe_unowned = tuple(p for p in remainder if classify_unowned_path(p).safe)
                safe_set = set(safe_unowned)
                unsafe_unowned = tuple(p for p in remainder if p not in safe_set)
                # BREAKGLASS: with a non-empty operator reason, fold the UNSAFE remainder
                # into the commit as `break_glass` exceptions — EXCEPT `secrets`-class
                # paths, which are NEVER break-glassable and stay in the remainder so the
                # post-commit scope block still fires for them regardless of the reason.
                break_glass_unowned: tuple[str, ...] = ()
                if break_glass_reason:
                    break_glass_unowned = tuple(
                        p for p in unsafe_unowned
                        if classify_unowned_path(p).sensitivity_class != "secrets"
                    )
                    bg_set = set(break_glass_unowned)
                    unsafe_unowned = tuple(p for p in unsafe_unowned if p not in bg_set)
                commit_set = tuple(
                    dict.fromkeys(
                        (*matched, *safe_unowned, *break_glass_unowned, *snapshot.previous_phase_owned_paths)
                    )
                )
                if commit_set:
                    closeout_dirty_paths = commit_set
                    snapshot = replace(
                        snapshot,
                        phase_owned_dirty=True,
                        phase_owned_dirty_paths=tuple((*matched, *safe_unowned, *break_glass_unowned)),
                    )
                    metadata["closeout"]["closeout_dirty_paths_autoclassified"] = list(matched)
                    soft_commit_paths = safe_unowned
                    break_glass_commit_paths = break_glass_unowned
                    unowned_remainder = unsafe_unowned
                    if unsafe_unowned:
                        metadata["closeout"]["closeout_unowned_remainder"] = list(unsafe_unowned)
                elif (ownership_for_fallback.is_control_only or break_glass_reason) and unsafe_unowned:
                    # CLOSEOUT (#42 / IF-0-CLOSEOUT-1): a verified control/backfill
                    # phase owns no files, so there is no owned subset to commit
                    # (commit_set is empty) — yet it produced UNSAFE unowned dirt
                    # (e.g. source/data evidence). Record the remainder so the refuse
                    # branch surfaces the SAME typed, break-glassable
                    # closeout_scope_violation the partial-classify path uses, instead of
                    # the misleading missing_phase_owned_dirty_paths. By construction this
                    # branch has no SAFE dirt and no break-glass commit (either would make
                    # commit_set non-empty and divert to the `if` above); secrets are never
                    # folded into break_glass_unowned, so a secret stays in unsafe_unowned
                    # here and keeps blocking regardless of any reason.
                    #
                    # #71 CR (secret-only break-glass): the same must hold for a plan that
                    # DOES own files when the operator supplied a break-glass reason but the
                    # whole live remainder is secrets — commit_set is empty and the secret is
                    # (correctly) never break-glassed, so without this the refuse branch would
                    # fall through to a NON-human `dirty_worktree_conflict`, silently
                    # DOWNGRADING the sticky human-required `closeout_scope_violation` gate.
                    # Gating on `break_glass_reason` keeps the non-break-glass path
                    # (missing_phase_owned_dirty_paths for an all-unowned tree) byte-identical.
                    unowned_remainder = unsafe_unowned
                    metadata["closeout"]["closeout_unowned_remainder"] = list(unsafe_unowned)
    if not snapshot.phase_owned_dirty or not closeout_dirty_paths:
        # agent-harness#186b (EXTRACT): the executor over-reported disposable
        # byproducts (untracked+ignored build/, *.egg-info/, .phase-loop/) as its
        # only dirt. After filtering them (above) there is nothing left to commit,
        # the real working tree is clean (`git status` hides them), and
        # verification passed — so finalize as a no-op instead of a false
        # dirty_worktree_conflict. Strictly gated: only when disposables were the
        # thing filtered (`fallback_disposable`), the phase is `complete`, there is
        # no unowned remainder, and the live tree is genuinely clean — so every
        # other refuse path (real missing dirt, unowned spillover) is byte-identical.
        # CR codex#2: REQUIRE a genuinely-clean probe (True). A probe FAILURE
        # (None — git couldn't read the tree) must NOT read as clean and finalize;
        # it falls through to the block below. `_dirty_paths` is unsafe here (it
        # maps any git error to "[]" = clean).
        if (
            terminal_status == "complete"
            and fallback_disposable
            and not unowned_remainder
            and _worktree_clean_probe(repo) is True
        ):
            status = "complete"
            metadata["closeout"]["verification_status"] = "passed"
            metadata["closeout"].update(
                {
                    "closeout_action": "noop_disposable_only",
                    "closeout_commit": _git_output(repo, "rev-parse", "HEAD"),
                    "gitignored_dirty_paths": sorted(fallback_disposable),
                }
            )
            return status, _closeout_event()
        lanes_changed_nothing = (
            _worktree_clean_probe(repo) is True and _openshell_lanes_changed_nothing(repo, roadmap, phase)
        )
        if lanes_changed_nothing and _reopened_after_its_lanes_ran(repo, roadmap, phase):
            # The work was already in the commit that the lanes started from, for example after a
            # person corrected what a red check found.
            status = "complete"
            metadata["closeout"].update(
                {
                    "verification_status": "passed",
                    "closeout_action": "noop_lanes_unchanged",
                    "closeout_commit": _git_output(repo, "rev-parse", "HEAD"),
                }
            )
            if closeout_mode == "push" and (failure := _push_closeout_head(repo, metadata["closeout"])) is not None:
                metadata["closeout"].update({
                    "closeout_action": "push_refused", "closeout_push_ref": failure["push_ref"],
                    "closeout_refusal_reason": PUSH_FAILED_REASON,
                    "push_failure": {**failure, "status_after_push": status},
                })
                status, blocker = "blocked", _push_failed_blocker(phase, metadata["closeout"])
            return status, _closeout_event()
        status = "blocked"
        # OWNFIX #17: an invalid Lane IR is the real reason classification failed and
        # the fallback could not fire — surface that contract_bug (naming the lane /
        # diagnostic) rather than the misleading missing_phase_owned_dirty_paths.
        # Ordering invariant: an invalid plan never autoclassifies (the fallback above
        # requires ownership.valid), so this short-circuits before a clean refusal.
        lane_ir_blocker = _closeout_lane_ir_blocker(repo, roadmap, phase)
        if lane_ir_blocker is not None:
            blocker = lane_ir_blocker
            metadata["closeout"].update(
                {
                    "closeout_action": "refused",
                    "closeout_refusal_reason": "lane_ir_contract_bug",
                    "lane_ir_diagnostics": list(lane_ir_blocker["lane_ir_diagnostics"]),
                }
            )
        elif unowned_remainder:
            # CLOSEOUT (#42 / IF-0-CLOSEOUT-1): a verified control/backfill phase
            # owns no files and had no owned subset to commit, but produced UNSAFE
            # unowned dirt. Surface the SAME typed, break-glassable blocker the
            # partial-classify success path uses (runner ~6790) — not the misleading
            # missing_phase_owned_dirty_paths. The misconfigured-plan case never
            # reaches here: _closeout_lane_ir_blocker above already claimed it, and
            # the fallback that set unowned_remainder requires ownership.is_control_only
            # (hence ownership.valid).
            if override_attempted_empty:
                # BREAKGLASS backstop: override requested with no reason (CLI rejects
                # this pre-run_loop; this catches programmatic callers). Unsafe paths
                # are not force-committed without an audit trail.
                blocker = {
                    "human_required": True,
                    "blocker_class": "operator_override_missing_reason",
                    "blocker_summary": (
                        f"Break-glass override requested for {len(unowned_remainder)} unowned "
                        f"path(s) but no operator reason was supplied: {shown_paths(unowned_remainder)}"
                    ),
                    "required_human_inputs": (
                        "Rerun closeout with a non-empty --closeout-allow-unowned reason.",
                    ),
                    "access_attempts": (),
                }
                metadata["closeout"].update(
                    {
                        "closeout_action": "refused",
                        "closeout_refusal_reason": "operator_override_missing_reason",
                        "unowned_dirty_paths": list(unowned_remainder),
                    }
                )
            else:
                blocker = {
                    "human_required": True,
                    "blocker_class": "closeout_scope_violation",
                    "blocker_summary": (
                        f"Verified control/backfill phase owns no files; "
                        f"{len(unowned_remainder)} verified dirty path(s) are outside the plan's "
                        f"owned files and need an ownership declaration or break-glass: "
                        f"{shown_paths(unowned_remainder)}"
                    ),
                    "required_human_inputs": _unowned_remainder_inputs(phase, unowned_remainder),
                    "access_attempts": (),
                }
                metadata["closeout"].update(
                    {
                        "closeout_action": "refused",
                        "closeout_refusal_reason": "unowned_dirty_remainder",
                        "unowned_dirty_paths": list(unowned_remainder),
                    }
                )
        else:
            blocker = {
                "human_required": False,
                "blocker_class": "dirty_worktree_conflict",
                "blocker_summary": "Trusted phase-owned dirty paths are missing for closeout." + (
                    " The lanes finished in OpenShell, but no changed file came back. If the work was not done, find out "
                    "why first; a file that Git ignores never comes back. Then, or if the work is already in a commit, "
                    f"run {_reopen_command(repo, roadmap, phase)} and the phase again. All lanes then run once more, "
                    "and if they change nothing, the phase closes without a commit of its own."
                    if lanes_changed_nothing else ""
                ),
                "required_human_inputs": ("Inspect dirty path classification before rerunning closeout.",),
                "access_attempts": (),
            }
            metadata["closeout"].update(
                {
                    "closeout_action": "refused",
                    "closeout_refusal_reason": "missing_phase_owned_dirty_paths",
                }
            )
    else:
        commit_action = _closeout_commit_action(action, terminal_status)
        plan = find_plan_artifact(repo, phase, roadmap=roadmap)
        commit_message = _closeout_commit_message(
            repo,
            phase,
            action=commit_action,
            terminal_status=terminal_status,
            plan=plan,
            coauthor_trailers=_closeout_coauthor_trailers(repo, roadmap, phase),
            continuation=bool(snapshot.previous_phase_owned_paths),
        )
        # SECURITY (#71 CR): ISOLATE the index to exactly the accepted closeout paths
        # before staging + review + commit. Reset the index to HEAD first so any file
        # the operator/executor pre-staged (e.g. a `.env`/secret the fallback
        # deliberately excluded, or an unrelated edit) is UNSTAGED — its worktree copy
        # is untouched. The governed panel then reviews, and the pathspec-less commit
        # below then commits, the EXACT isolated staged index: "reviewed == committed"
        # by construction, and nothing outside `closeout_dirty_paths` can ever land.
        # Renames are read BEFORE that: an ignored new name is in the status only while it is staged.
        try:
            closeout_dirty_paths, unowned_sides = _complete_renames(
                repo, roadmap, plan, closeout_dirty_paths, (*snapshot.dirty_paths, *fallback_dirty_paths)
            )
        except (OSError, subprocess.SubprocessError) as error:
            # Without the renames, one half of one could be committed.
            status, blocker = _commit_failure_closeout(
                metadata, stage="rename_check", returncode=getattr(error, "returncode", 1), stderr=str(error)
            )
            return status, _closeout_event()
        if break_glass_reason:
            # The reason is for what the report or the earlier closeout named, and never for a secret.
            named = {*snapshot.dirty_paths, *map(names.get, _recorded_closeout_unowned_remainder(repo, phase))}
            ignored = _gitignored_paths(repo, list(unowned_sides))  # a closeout never adds an ignored file
            approved = tuple(
                p for p in unowned_sides
                if p in named and p not in ignored and classify_unowned_path(p).sensitivity_class != "secrets"
            )
            closeout_dirty_paths += approved
            break_glass_commit_paths += approved
            unowned_sides = tuple(p for p in unowned_sides if p not in approved)
        if unowned_sides:
            # Half of a rename is not a change that anyone made: commit nothing.
            unowned_remainder = tuple(dict.fromkeys((*unowned_remainder, *unowned_sides)))
            metadata["closeout"].update(
                {
                    "closeout_action": "refused",
                    "closeout_refusal_reason": "unowned_dirty_remainder",
                    "closeout_unowned_remainder": list(unowned_remainder),
                    "unowned_dirty_paths": list(unowned_remainder),
                }
            )
            blocker = {
                "human_required": True,
                "blocker_class": "closeout_scope_violation",
                "blocker_summary": (
                    f"Nothing was committed: {len(unowned_sides)} side(s) of a rename are outside the plan's owned "
                    f"files and need a person: {shown_paths(unowned_sides)}"
                ),
                "required_human_inputs": _unowned_rename_inputs(repo, phase, unowned_sides),
                "access_attempts": (),
            }
            status = "blocked"
            return status, _closeout_event()
        reset_result = _run_git_closeout(repo, "reset", "--quiet", "HEAD")
        if reset_result.returncode != 0:
            # Fail-CLOSED (CR): if index isolation itself fails, do NOT proceed to a
            # commit that could still carry pre-staged content — surface it as a commit
            # failure rather than committing an un-isolated index.
            status, blocker = _commit_failure_closeout(
                metadata,
                stage="index_isolation",
                returncode=reset_result.returncode,
                stderr=reset_result.stderr or reset_result.stdout,
            )
            return status, _closeout_event()
        committed_deletions = _deletions_already_committed(repo, closeout_dirty_paths)
        closeout_dirty_paths = tuple(path for path in closeout_dirty_paths if path not in committed_deletions)
        # agent-harness#186b: force-add ONLY the TRACKED members of the vetted set.
        # `git add` of an explicitly-named path matching a .gitignore pattern exits
        # non-zero (ignore advice) EVEN when the file is tracked — yet it stages it;
        # that spurious non-zero was mis-read as a commit failure and dropped a
        # tracked-then-ignored OWNED file (#215 data loss). `-f` on the tracked
        # subset stages it cleanly. Untracked paths get a PLAIN add, so an
        # untracked+ignored path an executor wrongly reports as phase-owned still
        # errors -> fail-closed block (never force-committed into history — e.g. a
        # gitignored secret). On the trusted path the fallback disposable filter is
        # skipped, so keeping `-f` scoped to tracked members preserves that
        # fail-closed guarantee locally rather than relying on an upstream invariant.
        # Index isolation above still guarantees only these paths are staged.
        # agent-harness#220 round-4: on a probe failure `_tracked_paths` returns
        # None — fail closed by treating nothing as tracked, so every path goes to
        # a PLAIN add. A genuinely tracked-then-ignored file then fails the plain
        # add (ignore advice) -> add_failure -> block, rather than being force-
        # committed or dropped.
        tracked_probe = _tracked_paths(repo, closeout_dirty_paths)
        tracked_closeout = tracked_probe if tracked_probe is not None else set()
        force_paths = tuple(p for p in closeout_dirty_paths if p in tracked_closeout)
        plain_paths = tuple(p for p in closeout_dirty_paths if p not in tracked_closeout)
        add_failure = None
        if force_paths:
            forced = _run_git_closeout(repo, "add", "-f", "--", *force_paths)
            if forced.returncode != 0:
                add_failure = forced
        if add_failure is None and plain_paths:
            plained = _run_git_closeout(repo, "add", "--", *plain_paths)
            if plained.returncode != 0:
                add_failure = plained
        if add_failure is not None:
            status, blocker = _commit_failure_closeout(
                metadata,
                stage="add",
                returncode=add_failure.returncode,
                stderr=add_failure.stderr or add_failure.stdout,
            )
        elif terminal_status in {"complete", "planned"} and _closeout_nothing_staged(repo, closeout_dirty_paths):
            # Issue #6: the phase's verified work is already on the base branch (committed
            # out-of-band, e.g. via a merged PR), so nothing is staged. `git commit` would
            # exit non-zero and be mistaken for a commit failure, leaving the phase
            # un-finalized and re-dispatched forever. Finalize as a no-op — the verified work
            # is present; advance the phase, pinning closeout_summary to THIS phase via HEAD.
            # Checked BEFORE the default-branch guard: a no-op commits nothing, so that guard
            # (which only refuses real commits to the pipeline default branch) does not apply.
            # Gated strictly on terminal_status == "complete" (== verification_status "passed"
            # per the derivation at the top of this function) so a blocked / failed / not-yet-
            # verified phase is never silently finalized as complete. A plan step stays ``planned``.
            commit = _git_output(repo, "rev-parse", "HEAD")
            # FAB (Consiliency/agent-harness#191) piece 2: no resume re-gate is
            # needed here. Object-gating (below) advances the branch ref IFF the
            # FAB hard gate passed, so a FAB commit that reaches HEAD was already
            # gated; a blocked/crashed attempt never advanced the ref (the
            # candidate stayed an unreferenced object) and thus never reaches this
            # noop path. This branch is unchanged from the non-FAB behavior.
            status = terminal_status
            metadata["closeout"]["verification_status"] = verification_status
            metadata["closeout"].update(
                {
                    "closeout_action": "noop_already_committed",
                    "closeout_commit": commit,
                }
            )
        else:
            guard_blocker = _refuse_pipeline_default_branch_commit(repo)
            if guard_blocker is not None:
                status = "blocked"
                blocker = guard_blocker
                metadata["closeout"].update(
                    {
                        "closeout_action": "commit_refused",
                        "verification_status": "blocked",
                        "closeout_refusal_reason": "pipeline_default_branch_commit",
                    }
                )
            else:
                def _refuse_non_publishable_identity() -> tuple[str, LoopEvent] | None:
                    nonlocal status, blocker
                    identity_check = _check_closeout_git_identity(repo)
                    metadata["closeout"]["git_identity"] = identity_check.to_metadata()
                    if closeout_mode == "push" and not identity_check.allowed_for_publish:
                        status = "blocked"
                        blocker = {
                            "human_required": True,
                            "blocker_class": "account_or_billing_setup",
                            "blocker_summary": identity_check.diagnostic
                            or "Non-publishable Git identity configured for publish-enabled closeout.",
                            "required_human_inputs": (
                                'git config user.name "<Your Name>"',
                                'git config user.email "<your-verified-email>"',
                            ),
                        }
                        metadata["closeout"].update(
                            {
                                "closeout_action": "commit_refused",
                                "verification_status": "blocked",
                                "closeout_refusal_reason": "non_publishable_git_identity",
                            }
                        )
                        _run_git_closeout(repo, "reset", "--quiet", "HEAD", "--", *closeout_dirty_paths)
                        return status, _closeout_event()
                    return None

                _identity_refusal = _refuse_non_publishable_identity()
                if _identity_refusal is not None:
                    return _identity_refusal
                # model-routing-v2: governed pre-merge gate — relocated HERE, after
                # `git add` staged the owned paths and BEFORE the commit, so the panel
                # reviews the EXACT staged index (`git diff --cached`) that is about to
                # be committed (advisor-panel reconciliation: "reviewed == committed"
                # by construction). Autonomous is a literal no-op (run_mode guard); a
                # block returns a non-human review_gate_block and does NOT commit. The
                # nothing-staged no-op finalize (issue #6) is handled above and never
                # reaches here, so the gate never blocks a legitimate empty commit.
                # Capture the exact staged tree the panel is about to review so the
                # commit can prove it is byte-identical (below).
                reviewed_tree = _git_output(repo, "write-tree")
                try:
                    before_the_commit = _git_output(repo, "rev-parse", "HEAD")
                    outside = _refuse_a_commit_outside_the_limits(
                        repo, roadmap, phase, reviewed_tree, plan_step=terminal_status == "planned",
                        source_bundle_path=source_bundle_path, pipeline_mode=pipeline_mode,
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    status, blocker = _commit_failure_closeout(
                        metadata, stage="write_limits", returncode=getattr(error, "returncode", 1), stderr=str(error))
                    return status, _closeout_event()
                if outside is not None:
                    status = "blocked"
                    blocker, ways_on = outside
                    metadata["closeout"].update({
                        "closeout_action": "commit_refused", "verification_status": "blocked",
                        "closeout_refusal_reason": "pipeline_write_boundary",
                    })
                    metadata["terminal_summary"] = build_terminal_summary(
                        terminal_status="blocked", terminal_blocker=blocker, verification_status="blocked",
                        next_action=ways_on or str(blocker["blocker_summary"]),
                        dirty_paths=snapshot.dirty_paths, phase_owned_dirty=snapshot.phase_owned_dirty,
                        phase_owned_dirty_paths=snapshot.phase_owned_dirty_paths,
                        previous_phase_owned_paths=snapshot.previous_phase_owned_paths,
                        unowned_dirty_paths=snapshot.unowned_dirty_paths,
                        pre_existing_dirty_paths=snapshot.pre_existing_dirty_paths,
                    )
                    _run_git_closeout(repo, "reset", "--quiet", "HEAD", "--", *closeout_dirty_paths)
                    return status, _closeout_event()
                # The commit the reviewed tree is judged against. Read only for a governed
                # review, so the autonomous path is unchanged.
                reviewed_base = (
                    _git_output(repo, "rev-parse", "HEAD") if run_mode == "governed" else None
                )
                # FAB (Consiliency/agent-harness#191) piece 2: scope this closeout
                # to FAB only when the flag is on. Byte-neutral otherwise — no
                # run_id, no capture, no producer, no import reached.
                fab_run_id = None
                fab_reviewed_base_sha = None
                if _fab_closeout_enabled():
                    fab_reviewed_base_sha = _git_output(repo, "rev-parse", "HEAD")
                    fab_run_id = f"fab-{reviewed_tree}"
                _governed = _governed_premerge_review(
                    repo, roadmap, phase, plan, terminal_status,
                    closeout_dirty_paths, snapshot.terminal_summary, run_mode,
                    fab_run_id=fab_run_id, reviewed_base=reviewed_base, reviewed_tree=reviewed_tree,
                )
                if _governed is not None:
                    status = "blocked"
                    blocker, _gov_meta = _governed
                    metadata["closeout"].update(_gov_meta)
                    # CR #3: the owned paths were `git add`-staged before this gate;
                    # on a governed block, UNSTAGE them so a later out-of-loop / manual
                    # `git commit` (no pathspec) can't land the panel-rejected changes.
                    # The worktree files are untouched — only the index is reset to HEAD.
                    _run_git_closeout(repo, "reset", "--quiet", "HEAD", "--", *closeout_dirty_paths)
                    # CR #9: emit via the single shared builder (no duplicated event
                    # constructor). The early return SKIPS the commit — a block must
                    # not commit — but reuses the canonical event shape.
                    return status, _closeout_event()
                # reviewed == committed (CR): if anything (a hook, a concurrent
                # process) changed the staged index during the review window, the tree
                # hash will differ — refuse to commit unreviewed bytes rather than land
                # them. In the autonomous no-op-review path this is trivially equal.
                if _git_output(repo, "write-tree") != reviewed_tree:
                    status, blocker = _commit_failure_closeout(
                        metadata,
                        stage="index_drift_after_review",
                        returncode=1,
                        stderr="staged index changed between governed review and commit",
                    )
                    return status, _closeout_event()
                if reviewed_base is not None and _git_output(repo, "rev-parse", "HEAD") != reviewed_base:
                    # The same tree on another base is a different change.
                    status, blocker = _commit_failure_closeout(
                        metadata,
                        stage="base_drift_after_review",
                        returncode=1,
                        stderr="HEAD moved between governed review and commit",
                    )
                    return status, _closeout_event()
                # Re-verify Git identity immediately before commit-tree/commit so
                # any identity mutation during advisor/reviewer fan-out is caught
                # before creating an unattributable commit (Consiliency/agent-harness#401).
                _identity_refusal = _refuse_non_publishable_identity()
                if _identity_refusal is not None:
                    return _identity_refusal
                fab_wrote_provenance = False
                # `terminal_status != "planned"` (CR round 6 review): a plan-doc
                # closeout never captures FAB seats and must take the byte-identical
                # non-FAB `git commit` path — never route a planned commit through
                # commit-tree/update-ref (which would skip hooks/signing).
                if (
                    fab_run_id is not None
                    and fab_reviewed_base_sha is not None
                    and terminal_status != "planned"
                    and not _fab_pre_commit_control_active(repo)
                ):
                    # FAB (Consiliency/agent-harness#191) piece 2 — OBJECT-GATING
                    # (CR round 6): gate the candidate commit OBJECT before
                    # advancing any ref. Create it with `commit-tree` (no ref/
                    # index/worktree change, no hooks → reviewed==committed is
                    # structural), run the dedicated hard gate against it, and
                    # advance the branch ref ONLY on a gate PASS/decline — never on
                    # a hard-gate BLOCK or crash. The ref advances IFF the gate
                    # passed, so a crash before the atomic update-ref leaves HEAD
                    # unchanged and the candidate an unreferenced object (retry
                    # re-reviews clean; no orphaned reachable commit). This replaces
                    # the whole post-commit crash-safety machinery. Object-gating is
                    # used ONLY when there is no pre-commit hook / required signing
                    # to skip (`_fab_pre_commit_control_active`); otherwise FAB
                    # DECLINES to the non-FAB `git commit` path below (team-lead
                    # decision — never silently skip a blocking check-hook).
                    #
                    # Capture ONLY the immutable push COORDINATES NOW (pre-advance,
                    # pre-any-concurrent-switch), so the gated candidate is later
                    # pushed to THIS remote+ref — never one re-derived from post-gate
                    # ambient topology (CR round 9/10 #4). Eligibility is NOT captured
                    # here: pre-gate the worktree is still dirty so it would always
                    # refuse (the round-9 bug); it is judged fresh post-advance. The
                    # resolver returns remote/push_ref even for a dirty worktree.
                    if closeout_mode == "push":
                        _coords = resolve_closeout_push_target(repo, collect_git_topology(repo))
                        if _coords.get("remote") and _coords.get("push_ref"):
                            fab_push_coords = {"remote": _coords["remote"], "push_ref": _coords["push_ref"]}
                    fab_kind, commit_result, fab_wrote_provenance, fab_gated_sha = _fab_object_gate_commit(
                        repo,
                        fab_run_id=fab_run_id,
                        reviewed_tree=reviewed_tree,
                        parent_sha=fab_reviewed_base_sha,
                        commit_message=commit_message,
                        closeout_dirty_paths=closeout_dirty_paths,
                        metadata=metadata,
                    )
                    if fab_kind == "blocked":
                        # Hard-gate BLOCK or crash: the ref was NOT advanced.
                        status = "blocked"
                        blocker = metadata["closeout"].pop("_fab_blocker")
                        _run_git_closeout(repo, "reset", "--quiet", "HEAD", "--", *closeout_dirty_paths)
                        return status, _closeout_event()
                    if fab_kind == "declined":
                        # Honest non-FAB decline (or detached HEAD): DO NOT publish
                        # the commit-tree object. Revalidate Git identity before the
                        # fallback `git commit -F -` so a config mutation during FAB
                        # cannot land an unchecked commit (Consiliency/agent-harness#401).
                        _identity_refusal = _refuse_non_publishable_identity()
                        if _identity_refusal is not None:
                            return _identity_refusal
                        commit_result = _run_git_closeout(repo, "commit", "-F", "-", input_text=commit_message)
                    # else "advanced"/"failed": commit_result is set.
                else:
                    # Non-FAB (byte-for-byte unchanged): commit the STAGED index
                    # (pathspec-less), which the index-isolation above narrowed to
                    # exactly the reviewed closeout paths. A pathspec commit
                    # (`git commit -- <paths>`) would re-read the WORKING TREE and
                    # could land bytes different from the reviewed staged index.
                    commit_result = _run_git_closeout(repo, "commit", "-F", "-", input_text=commit_message)
                if commit_result.returncode != 0:
                    status, blocker = _commit_failure_closeout(
                        metadata,
                        stage="commit",
                        returncode=commit_result.returncode,
                        stderr=commit_result.stderr or commit_result.stdout,
                    )
                elif fab_gated_sha is None and (added := _files_added_to_the_commit(
                    repo, roadmap, phase, before_the_commit, reviewed_tree, plan_step=terminal_status == "planned",
                    source_bundle_path=source_bundle_path, pipeline_mode=pipeline_mode,
                )) is not None:
                    # The commit stays: a hook may have pushed it, or somebody may have gone on from it.
                    status = "blocked"
                    blocker, held_back = added
                    if closeout_mode == "push":
                        blocker["blocker_summary"] = (
                            f"{blocker['blocker_summary']} If the phase then has nothing new to commit, push the "
                            "branch yourself.")
                    metadata["closeout"].update({
                        "closeout_action": "commit_refused", "verification_status": "blocked",
                        "closeout_refusal_reason": "pipeline_write_boundary", **held_back,
                    })
                    return status, _closeout_event()
                else:
                    # For a FAB object-gate advance, record the GATED candidate SHA
                    # — never re-resolve ambient HEAD (a concurrent branch switch to
                    # another branch at expected_old could otherwise make us record
                    # the wrong, un-gated SHA — CR round 8 / codex#4).
                    commit = fab_gated_sha or _git_output(repo, "rev-parse", "HEAD")
                    status = "planned" if terminal_status == "planned" else "complete"
                    metadata["closeout"]["verification_status"] = "not_run" if status == "planned" else "passed"
                    metadata["closeout"].update(
                        {
                            "closeout_action": "commit",
                            "closeout_commit": commit,
                        }
                    )
                    # FAB (Consiliency/agent-harness#191) piece 2: the object-gate
                    # above already ran the dedicated hard gate against this exact
                    # commit BEFORE advancing the ref and durably wrote provenance on
                    # a PASS. Just record it here.
                    if fab_wrote_provenance:
                        metadata["closeout"]["fab_run_id"] = fab_run_id
                    # GATE: record SAFE beyond-ownership paths that were soft-committed
                    # as visible `soft` CloseoutExceptions (one per sensitivity class),
                    # never folded into a clean pass. BREAKGLASS: source/ci/lockfile UNSAFE
                    # paths force-committed under an operator reason are recorded as
                    # `break_glass` exceptions carrying that reason, sharing the same tally
                    # (distinguished by exception_kind). verification_status stays passed.
                    if soft_commit_paths or break_glass_commit_paths:
                        recorded: list[dict] = []
                        if soft_commit_paths:
                            by_class: dict[str, list[str]] = {}
                            for path in soft_commit_paths:
                                by_class.setdefault(classify_unowned_path(path).sensitivity_class, []).append(path)
                            recorded.extend(
                                CloseoutException(
                                    paths=tuple(paths),
                                    exception_kind="soft",
                                    sensitivity_class=sensitivity_class,
                                    reason=None,
                                    verification_status="passed",
                                ).to_json()
                                for sensitivity_class, paths in by_class.items()
                            )
                        if break_glass_commit_paths:
                            bg_by_class: dict[str, list[str]] = {}
                            for path in break_glass_commit_paths:
                                bg_by_class.setdefault(classify_unowned_path(path).sensitivity_class, []).append(path)
                            recorded.extend(
                                CloseoutException(
                                    paths=tuple(paths),
                                    exception_kind="break_glass",
                                    sensitivity_class=sensitivity_class,
                                    reason=break_glass_reason,
                                    verification_status="passed",
                                ).to_json()
                                for sensitivity_class, paths in bg_by_class.items()
                            )
                        metadata["closeout"].setdefault(CLOSEOUT_EXCEPTIONS_METADATA_KEY, []).extend(recorded)
                        all_exceptions = metadata["closeout"][CLOSEOUT_EXCEPTIONS_METADATA_KEY]
                        tally: dict[str, int] = {}
                        for exc in all_exceptions:
                            tally[exc["exception_kind"]] = tally.get(exc["exception_kind"], 0) + len(exc["paths"])
                        metadata["closeout"]["closeout_exception_tally"] = tally
                    if roadmap_closeout_evidence_audit_enabled(roadmap):
                        try:
                            audit = audit_closeout_evidence(commit, phase, repo)
                        except Exception as exc:
                            status, blocker = _commit_failure_closeout(
                                metadata,
                                stage="audit",
                                returncode=1,
                                stderr=str(exc),
                                blocker_class="repeated_verification_failure",
                            )
                        else:
                            total_claims = len(audit.matched_claims) + len(audit.unmatched_claims)
                            metadata["closeout"]["closeout_evidence_audit"] = {
                                "audit_status": audit.audit_status,
                                "matched_claim_count": len(audit.matched_claims),
                                "unmatched_claim_count": len(audit.unmatched_claims),
                                "total_claim_count": total_claims,
                            }
                            if audit.audit_status == "drift_detected":
                                status = "blocked"
                                metadata["closeout"]["verification_status"] = "blocked"
                                blocker = {
                                    "human_required": False,
                                    "blocker_class": "closeout_evidence_drift",
                                    "blocker_summary": (
                                        f"{len(audit.unmatched_claims)} of {total_claims} "
                                        "closeout claims have no matching files in the closeout diff"
                                    ),
                                    "required_human_inputs": (),
                                    "access_attempts": (),
                                }
        if closeout_mode == "push":
            if fab_gated_sha is not None:
                # FAB candidate advanced → the FAB push path, PERIOD (CR round 11 —
                # codex+gemini). SELECTION depends SOLELY on whether a FAB
                # candidate advanced; it NEVER falls through to the non-FAB
                # ambient-HEAD push, which after a concurrent switch would publish
                # an un-gated commit while the gated candidate stays unpublished.
                if fab_push_coords is None:
                    # No pinned push target (the gated branch had no upstream, or
                    # the resolver returned no coordinates at gate time). FAIL
                    # CLOSED: push NOTHING. The local gated advance stands — the
                    # closeout completes with the commit local + unpushed, the
                    # correct "no push target" outcome. Never push ambient HEAD.
                    metadata["closeout"].update(
                        {"closeout_action": "push_refused", "closeout_refusal_reason": "missing_push_target"}
                    )
                else:
                    remote, push_ref = fab_push_coords["remote"], fab_push_coords["push_ref"]
                    # ELIGIBILITY is judged against the PINNED target ONLY (never
                    # ambient topology): the pushed source is the immutable gated
                    # object, so the only refusal is a non-fast-forward vs the
                    # pinned remote ref. No `collect_git_topology()` of the
                    # (possibly switched-to) ambient HEAD enters this path.
                    eligibility = _fab_pinned_push_eligibility(
                        repo, remote=str(remote), push_ref=str(push_ref), candidate_sha=fab_gated_sha
                    )
                    if eligibility.get("allowed") and (
                            held := _commits_held_back(repo, fab_gated_sha, remote, push_ref)):
                        push_failure = {"remote": remote, "push_ref": push_ref, "source": "gated_commit",
                                        "refusal_reason": COMMIT_HELD_BACK_REASON, "held_back": held}
                    elif eligibility.get("allowed"):
                        returncode = _push_closeout(repo, remote, fab_gated_sha, push_ref)
                        if returncode:
                            push_failure = {"remote": remote, "push_ref": push_ref, "source": "gated_commit",
                                            "returncode": returncode}
                        else:
                            metadata["closeout"].update(
                                {"closeout_action": "push", "closeout_push_ref": f"{remote} {push_ref}"}
                            )
                    else:
                        metadata["closeout"].update(
                            {
                                "closeout_action": "push_refused",
                                "closeout_push_ref": push_ref,
                                "closeout_refusal_reason": eligibility.get("refusal_reason"),
                            }
                        )
            else:
                # Non-FAB path — byte-for-byte unchanged: resolve fresh, push HEAD.
                push_failure = _push_closeout_head(repo, metadata["closeout"])
    if push_failure is not None:
        metadata["closeout"]["push_failure"] = push_failure
        if metadata["closeout"].get("closeout_commit"):
            metadata["closeout"].update({
                "closeout_action": "push_refused",
                "closeout_push_ref": push_failure["push_ref"],
                "closeout_refusal_reason": PUSH_FAILED_REASON,
            })
    # OWNFIX #36-item1: if the owned subset committed cleanly but a genuinely-unowned
    # remainder exists, surface it loudly AFTER preserving the owned work. Only fires on
    # commit success (status complete/planned) so it never overrides an earlier block
    # (commit failure, audit drift, lane-IR). The remainder cannot be auto-resolved
    # until the plan declares it or GATE's classifier lands, so it is human_required —
    # the autonomous loop then stops cleanly (runner.py ~1438) instead of spinning.
    # Verification genuinely passed; this block is about scope, not verification.
    if unowned_remainder and status in ("complete", "planned"):
        status = "blocked"
        if override_attempted_empty:
            # BREAKGLASS defensive backstop: an override was requested with no reason
            # (the CLI rejects this pre-run_loop; this catches programmatic callers).
            # The unsafe paths are NOT force-committed without an audit trail.
            blocker = {
                "human_required": True,
                "blocker_class": "operator_override_missing_reason",
                "blocker_summary": (
                    f"Break-glass override requested for {len(unowned_remainder)} unowned "
                    f"path(s) but no operator reason was supplied: {shown_paths(unowned_remainder)}"
                ),
                "required_human_inputs": (
                    "Rerun closeout with a non-empty --closeout-allow-unowned reason.",
                ),
                "access_attempts": (),
            }
            metadata["closeout"].update(
                {
                    "closeout_refusal_reason": "operator_override_missing_reason",
                    "unowned_dirty_paths": list(unowned_remainder),
                }
            )
        else:
            blocker = {
                "human_required": True,
                "blocker_class": "closeout_scope_violation",
                "blocker_summary": (
                    f"Committed {len(closeout_dirty_paths)} phase-owned path(s); "
                    f"{len(unowned_remainder)} verified dirty path(s) are outside the plan's "
                    f"owned files and need an ownership declaration or break-glass: "
                    f"{shown_paths(unowned_remainder)}"
                ),
                "required_human_inputs": _unowned_remainder_inputs(phase, unowned_remainder),
                "access_attempts": (),
            }
            metadata["closeout"].update(
                {
                    "closeout_refusal_reason": "unowned_dirty_remainder",
                    "unowned_dirty_paths": list(unowned_remainder),
                }
            )
    if push_failure is not None and status in ("complete", "planned"):
        push_failure["status_after_push"] = status
        status, blocker = "blocked", _push_failed_blocker(phase, metadata["closeout"])
    return status, _closeout_event()


def _unowned_remainder_inputs(phase: str, paths: tuple[str, ...]) -> tuple[str, ...]:
    """What a person can do about files that the closeout held back. Break-glass never commits the
    `secrets` class, so for those files it is not offered."""
    secrets = [path for path in paths if classify_unowned_path(path).sensitivity_class == "secrets"]
    inputs = []
    if len(secrets) < len(paths):
        inputs.append("Declare the path(s) in the phase plan's owned files, or rerun closeout with break-glass.")
    if secrets:
        inputs.append(
            f"Break-glass does not commit files with the name of a credential file: {', '.join(secrets)}. If such a "
            "file holds a secret, remove it or add it to .gitignore. If it holds none, commit it by hand. When the "
            f"working tree is clean, record the phase: phase-loop reconcile --phase {phase} --verification-status passed"
        )
    return tuple(inputs)


def _closeout_commit_action(action: str, terminal_status: str) -> str:
    if action in {"plan", "execute", "repair", "review", "roadmap", "maintain-skills"}:
        return action
    return "plan" if terminal_status == "planned" else "execute"


def _closeout_commit_message(
    repo: Path,
    phase: str,
    *,
    action: str,
    terminal_status: str,
    plan: Path | None,
    coauthor_trailers: tuple[str, ...] = (),
    continuation: bool = False,
) -> str:
    prefix = "phase-loop continuation" if continuation else f"phase-loop {action}"
    lines = [f"{prefix}: {phase}", ""]
    if plan is not None and plan.exists():
        lines.append(f"Plan: {_repo_relative(repo, plan)}")
    lines.extend(
        [
            f"Terminal-Status: {terminal_status}",
            "Closeout-Commit: pending",
        ]
    )
    if phase.upper() == "CAC":
        lines.append("Fixes #8 Fixes #10")
    if continuation:
        lines.append("Refs #10")
    if coauthor_trailers:
        lines.append("")
        lines.extend(coauthor_trailers)
    return "\n".join(lines).rstrip() + "\n"


def _closeout_coauthor_trailers(repo: Path, roadmap: Path, phase: str) -> tuple[str, ...]:
    trailers: list[str] = []
    provenance = event_provenance(roadmap, phase)
    for event in reversed(read_events(repo)):
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        if str(event.get("roadmap_sha256") or "") != provenance.get("roadmap_sha256"):
            continue
        metadata = event.get("metadata")
        if not isinstance(metadata, dict):
            continue
        child = metadata.get("child_automation")
        if isinstance(child, dict):
            _collect_coauthor_trailers(child, trailers)
        terminal = metadata.get("terminal_summary")
        if isinstance(terminal, dict):
            _collect_coauthor_trailers(terminal, trailers)
        if trailers:
            break
    return tuple(dict.fromkeys(trailers))


def _collect_coauthor_trailers(payload: dict[str, object], trailers: list[str]) -> None:
    for key in ("co_authored_by", "coauthored_by", "coauthor_trailers", "co_authored_by_trailers"):
        _append_valid_coauthor_values(payload.get(key), trailers)
    native = payload.get("native_closeout_payload")
    if isinstance(native, dict):
        _collect_coauthor_trailers(native, trailers)
    raw = payload.get("raw_output_excerpt")
    if isinstance(raw, str):
        for line in raw.splitlines():
            _append_valid_coauthor_values(line.strip(), trailers)


def _append_valid_coauthor_values(value: object, trailers: list[str]) -> None:
    values = value if isinstance(value, (list, tuple)) else (value,)
    for item in values:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if re.fullmatch(r"Co-Authored-By: [^<>\n]+ <[^<>\s]+@[^<>\s]+>", text):
            trailers.append(text)


def _run_git_closeout(repo: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    # What follows ``--`` is a file name, never a pattern. Only then: Git hands the option to hooks.
    literal = ("--literal-pathspecs",) if "--" in args else ()
    encoding = None
    if literal and args[0] in {"add", "reset"} and args[-1] != "--":
        # A command line has a length limit, so the names go through stdin.
        end = args.index("--")
        input_text, encoding = "\0".join(args[end + 1:]), "utf-8"
        args = (*args[:end], "--pathspec-from-file=-", "--pathspec-file-nul")
    return subprocess.run(
        ["git", "-C", str(repo), *literal, *args],
        input=input_text,
        text=True,
        encoding=encoding,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _check_closeout_git_identity(repo: Path):
    """Resolve effective Git author/committer identity in the closeout repo (Consiliency/agent-harness#401)."""
    from .git_identity import check_git_commit_identity

    def _run(args: Sequence[str]) -> tuple[int, str, str]:
        proc = _run_git_closeout(repo, *args)
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    return check_git_commit_identity(_run)


def _push_closeout_head(repo: Path, closeout: dict[str, object]) -> dict[str, object] | None:
    """Push HEAD to the resolved target. Returns the record of a push that Git refused."""
    decision = resolve_closeout_push_target(repo, collect_git_topology(repo))
    if not decision.get("allowed"):
        closeout.update(
            {
                "closeout_action": "push_refused",
                "closeout_push_ref": decision.get("push_ref"),
                "closeout_refusal_reason": decision.get("refusal_reason"),
            }
        )
    elif held := _commits_held_back(repo, "HEAD", decision["remote"], decision["push_ref"]):
        return {"remote": decision["remote"], "push_ref": decision["push_ref"],
                "source": "head", "refusal_reason": COMMIT_HELD_BACK_REASON, "held_back": held}
    elif returncode := _push_closeout(repo, decision["remote"], "HEAD", decision["push_ref"]):
        return {"remote": decision["remote"], "push_ref": decision["push_ref"],
                "source": "head", "returncode": returncode}
    else:
        closeout.update(
            {
                "closeout_action": "push",
                "closeout_push_ref": f"{decision['remote']} {decision['push_ref']}",
            }
        )
    return None


def _closeout_nothing_staged(repo: Path, paths: tuple[str, ...] = ()) -> bool:
    """True when there is nothing staged to commit for the closeout ``paths`` (they
    match HEAD).

    Used by closeout to distinguish "the phase's verified work is already on the base
    branch" (a successful no-op finalize, issue #6) from a real commit failure. A `git`
    error counts as something staged.

    Scoped to the closeout ``paths`` (CR): the closeout stages only these paths onto
    an isolated index, so this no-op check asks "are the CLOSEOUT paths already
    committed" specifically. (With index isolation the whole-index check would agree,
    but scoping keeps the no-op decision correct and independent of that isolation.)
    """
    staged = subprocess.run(
        ["git", "-C", str(repo), "diff", "--cached", "--name-only", "--no-renames", "-z"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    names = {os.fsdecode(name) for name in staged.stdout.split(b"\0") if name}
    return staged.returncode == 0 and not (names.intersection(paths) if paths else names)


def _commit_failure_closeout(
    metadata: dict[str, object],
    *,
    stage: str,
    returncode: int,
    stderr: str,
    blocker_class: str = "dirty_worktree_conflict",
) -> tuple[str, dict[str, object]]:
    closeout = metadata.setdefault("closeout", {})
    if isinstance(closeout, dict):
        closeout["closeout_action"] = "commit_failed"
        closeout["verification_status"] = "blocked"
        closeout["commit_failure"] = {
            "stage": stage,
            "returncode": returncode,
            "stderr_excerpt": _redacted_stderr_excerpt(stderr),
        }
    return (
        "awaiting_phase_closeout",
        {
            "human_required": False,
            "blocker_class": blocker_class,
            "blocker_summary": f"Commit closeout failed during {stage}; inspect commit_failure metadata before rerunning closeout.",
            "required_human_inputs": (),
            "access_attempts": (),
        },
    )


def _redacted_stderr_excerpt(text: str, max_chars: int = 500) -> str:
    # The shared redaction pipeline, the same one the review-leg details use.
    redacted = redact_text(text or "")
    redacted = " ".join(redacted.split())
    if len(redacted) > max_chars:
        return redacted[: max_chars - 3] + "..."
    return redacted


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _git_output(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


class _null_context:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        return False


# NOTE: there is deliberately no live `apply_fix` for the governed pre-merge gate.
# The honest contract today: the gate REVIEWS the pre-merge bundle and BLOCKS on a
# real `block` finding (a non-human `review_gate_block`, surfaced in the run-end
# summary). The earlier closure re-rendered the SAME bundle from the unchanged tree
# — a no-op that, given an identical bundle, burned `max_rounds` re-reviews before
# blocking anyway (code-review finding, verified). Passing `apply_fix=None` makes
# the loop terminate on the FIRST block instead. The executor-driven repair
# re-dispatch (fold the panel's findings into a repair launch, then re-review) is
# the documented remaining model-routing-v2 thread; the loop already supports an
# injected `apply_fix` and is exercised by the e2e/live tests with one.


_DISPATCH_ACTIONS = frozenset({"execute", "repair"})
# Work units that carry out the plan, whatever action their caller names.
_PLAN_EXECUTING_UNITS = frozenset({"lane_execute", "phase_reducer", "repair"})


def _planning_review_needed(repo, roadmap, alias, plan) -> tuple[bool, str | None]:
    """Whether this execution needs the planning gate, and the plan digest it is about.

    Only a recorded approval of the exact plan skips the review. Earlier dispatches do not
    matter: they cannot establish which plan was approved.
    """
    digest = plan_sha256(plan)
    try:
        approved = _read_approved_plan(repo, roadmap, alias)
    except ReviewHold:
        return True, digest
    return digest is None or digest != approved, digest


_APPROVAL_READ_LOCK = threading.Lock()
_APPROVAL_READ_RETRIES = 4
_APPROVAL_READ_WAIT_S = 0.05


def _read_approved_plan(repo, roadmap, phase) -> str | None:
    """``approved_plan_sha256`` for callers that may overlap. A read takes the review record's
    exclusive lock without waiting, so two lanes of one phase reading at once would hold each
    other. Reads in this process take turns; another process gets a short, bounded wait. A
    review in progress outlasts it, and its hold stands."""
    with _APPROVAL_READ_LOCK:
        for _retry in range(_APPROVAL_READ_RETRIES):
            try:
                return approved_plan_sha256(repo, roadmap, phase)
            except ReviewHold:
                time.sleep(_APPROVAL_READ_WAIT_S)
        return approved_plan_sha256(repo, roadmap, phase)


_DIRECT_PLANNING_REMEDY = (
    "Run this phase with the governed run loop so its planning gate approves this exact plan, "
    "then launch it again."
)


def _dispatch_substitution_hold(action, repo, prepared_action, prepared_repo):
    if action == prepared_action and prepared_repo is not None and Path(repo) == Path(prepared_repo):
        return None
    return governed_hold(
        "governed_plan_changed", "host preparation replaced the selected action or execution repository",
    )


def _direct_request_hold(repo, roadmap, phase, plan, action, request, *, unit_kind=None):
    if not (action in _DISPATCH_ACTIONS or request.action in _DISPATCH_ACTIONS or unit_kind in _PLAN_EXECUTING_UNITS):
        return None
    return _dispatch_substitution_hold(action, repo, request.action, request.repo) or _direct_launch_plan_hold(
        repo, roadmap, phase, selected=plan, effective=request.plan,
    )


def _plan_substitution_hold(selected, effective):
    """Hold when host preparation names a plan other than the one the runner selected. The
    path itself must match: a copy with equal bytes is not the file the later checks read."""
    if (Path(selected) if selected else None) == (Path(effective) if effective else None):
        return None
    return governed_hold(
        "governed_plan_changed", "host preparation replaced the plan the runner selected",
    )


def _direct_launch_plan_hold(repo, roadmap, phase, *, selected, effective):
    """The planning check for a route that cannot run the planning gate: a direct lane or a
    delegated child. ``None`` means the plan the launch request names is byte for byte the
    phase's last approved plan. Otherwise a typed hold: a recorded dispatch or work unit is
    no approval, and no review is started here."""
    if (held := _plan_substitution_hold(selected, effective)) is not None:
        return held
    # The child runs in ``repo``, so a relative plan is read from there.
    digest = plan_sha256(Path(repo) / effective) if effective else None
    if digest is None:
        return governed_hold("governed_plan_unusable", "the phase has no readable plan to launch")
    try:
        approved = _read_approved_plan(repo, roadmap, phase)
    except ReviewHold as unreadable:
        return unreadable.result
    if approved is None:
        return governed_hold(
            "governed_review_record_unavailable", "no planning approval is recorded for this phase",
        )
    if approved != digest:
        return governed_hold(
            "governed_plan_changed", "the plan to launch is not the exact plan that was approved",
        )
    return None


def _phase_author_vendors(repo, alias) -> AuthorVendors:
    """The review vendors of EVERY model that authored this phase's work — all
    excluded from the reviewer pool (reviewer≠author).

    Derived from the dispatch events' top-level ``selected_executor`` (the
    post-rotation/fallback/pinning resolved executor), NOT a reverse-engineered
    guess off the configured model. The prior single-vendor version filtered on
    ``action in (execute/repair/plan)`` — but dispatch events log ``action='run'``
    (the verb lives in ``metadata.dispatch_decision.action``), so the
    filter never matched and it fell through to the configured model, defeating
    reviewer≠author. We drop the filter and take the UNION across all the phase's
    dispatch events: under rotation/repair more than one vendor can author a phase
    (codex executes, claude repairs) and EVERY author must be excluded. An empty
    set means the author is unknown → the gate fails closed (advisor-panel
    reconciliation, verified).

    agent-harness#2051: returns typed ``AuthorVendors``, not a bare set. A routed executor
    (Pi) is not a vendor. Governed runs refuse to select it
    (``governed_review.governed_executor_refusal``), so a Pi record here comes from an
    autonomous run or older history: with no provider record it is an author overlap;
    a marked or invalid record holds ``author_provider_unknown`` (see
    ``governed_review.author_vendors_for_dispatch_events``). OpenCode runs models of any
    vendor: its author vendor is that of the recorded model, and a missing or unknown model
    holds the same way.
    """
    target = str(alias).upper()
    return author_vendors_for_dispatch_events(
        event for event in read_events(repo)
        if isinstance(event, dict) and str(event.get("phase", "")).upper() == target
    )


def _governed_planning_gate(
    repo, roadmap, alias, plan, snapshot, selection, action, expected_plan_sha256: str | None = None,
):
    """Governed plan-stage gate (model-routing-v2 P3). Reviews the plan doc before an
    execute or repair dispatch that needs it, through the authorized board. Returns
    ``None`` to proceed to execute, or ``(status, LoopEvent)`` with a non-human
    ``review_gate_block`` when the plan is held. A plan that is missing, unreadable, empty or
    different from ``expected_plan_sha256`` is held, never waved through."""
    try:
        artifact = Path(plan).read_bytes().decode("utf-8")
    except (OSError, UnicodeError, TypeError):
        artifact = ""  # the bound request names the exact defect
    result = run_review_round(
        PlanReview(
            repo=Path(repo), roadmap=roadmap, phase=alias, plan=plan,
            expected_sha256=expected_plan_sha256,
        ),
        artifact=artifact,
        author_vendors=_phase_author_vendors(repo, alias),
        run_mode="governed",
    )
    if result.promoted:
        return None
    return _planning_hold(repo, roadmap, alias, selection, action, result)


def _governed_plan_changed(repo, roadmap, alias, plan, selection, action, expected: str | None):
    """Hold when the plan about to be executed is not the exact plan that was approved."""
    if expected is None or plan_sha256(plan) == expected:
        return None
    return _planning_hold(repo, roadmap, alias, selection, action, governed_hold(
        "governed_plan_changed",
        "the plan the executor would read is not the exact plan that was approved",
    ))


def _planning_hold_blocker(alias, result) -> dict[str, object]:
    return {
        "human_required": False,
        "blocker_class": "review_gate_block",
        "blocker_summary": f"Governed planning gate held {alias}: {result.reason or 'unresolved block'}",
        "required_human_inputs": (),
        "access_attempts": (),
    }


def _planning_hold_metadata(result) -> dict[str, object]:
    return {"reason": result.reason, "degraded": result.degraded,
            "findings": [f.to_json() for f in result.findings]}


def _planning_hold(repo, roadmap, alias, selection, action, result):
    blocker = _planning_hold_blocker(alias, result)
    event = LoopEvent(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap),
        phase=alias,
        action=action,
        status="blocked",
        model=selection.model,
        reasoning_effort=selection.effort,
        source=selection.source,
        override_reason=selection.override_reason,
        blocker=blocker,
        metadata={"governed_planning": _planning_hold_metadata(result)},
        **event_provenance(roadmap, alias),
    )
    return ("blocked", event)


def _fab_closeout_enabled() -> bool:
    """True iff FAB producer wiring is active (``PHASE_LOOP_FAB`` on). Isolated
    so the byte-neutral default path never imports the FAB stack."""
    from .governed_premerge import fab_promotion_enabled

    return fab_promotion_enabled()


def _fab_resolve_base_ref_name(repo) -> str | None:
    """Best-effort resolve the PR base branch name (e.g. ``main``) from
    ``origin/HEAD``. Returns ``None`` when it cannot be resolved — the FAB
    producer then declines to write provenance (fail-closed, no honest
    merge-base)."""
    out = _git_output_or_empty(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if not out:
        return None
    name = out.strip()
    prefix = "origin/"
    return name[len(prefix):] if name.startswith(prefix) else name


def _fab_closeout_producer(
    repo, *, fab_run_id, reviewed_base_sha, reviewed_tree, committed_head, closeout_dirty_paths,
    fab_epoch=1, origin="origin",
):
    """Run the FAB piece-2 post-commit producer transaction (honesty gate →
    build → write provenance → dedicated hard gate). Returns the
    ``fab_producer.ProducerOutcome``, or ``None`` when the base ref cannot be
    resolved (declines to write provenance — never blocks on that alone). Only
    reached when ``PHASE_LOOP_FAB`` is on (caller-gated). ``origin`` is the git
    remote the honesty gate fetches from (production ``"origin"``; a test may
    point it at a local bare remote)."""
    from . import fab_producer

    base_ref_name = _fab_resolve_base_ref_name(repo)
    if base_ref_name is None:
        return None
    return fab_producer.finalize_and_gate(
        repo,
        fab_run_id,
        epoch=fab_epoch,
        reviewed_base_sha=reviewed_base_sha,
        reviewed_tree=reviewed_tree,
        committed_head_sha=committed_head,
        closeout_dirty_paths=closeout_dirty_paths,
        base_ref_name=base_ref_name,
        origin=origin,
    )


def _fab_commit_tree(repo, *, tree: str, parent: str, message: str) -> str | None:
    """Create the candidate commit as a git OBJECT (`git commit-tree`) WITHOUT
    advancing any ref/index/worktree (CR round 6 object-gating). Returns the
    candidate SHA, or ``None`` on failure. commit-tree does NOT run pre-commit
    hooks — which is the point: no hook can mutate the tree after the seats
    reviewed it, so reviewed == committed is STRUCTURAL for the FAB path (a
    deliberate, documented behavior difference for FAB-on closeouts)."""
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "commit-tree", tree, "-p", parent],
            input=message, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def _fab_pinned_push_eligibility(repo, *, remote: str, push_ref: str, candidate_sha: str) -> dict[str, object]:
    """FAB push eligibility judged against the PINNED coordinates ONLY (CR round
    11 — codex+gemini). No ambient HEAD/branch/upstream is consulted, so a
    concurrent HEAD switch after the gate advance cannot false-allow or
    false-refuse this push. Because the pushed source is the IMMUTABLE gated
    object (`candidate_sha`), a `git status`-style "clean" check has no pinned
    meaning here (it reports the worktree relative to *current* HEAD — pure
    ambient topology). The only reason to refuse is a non-fast-forward against the
    pinned remote branch: the remote-tracking ref holds commits the gated
    candidate does not contain."""
    branch = push_ref
    if branch.startswith("refs/heads/"):
        branch = branch[len("refs/heads/") :]
    tracking = f"{remote}/{branch}"
    tip = _git_output_or_empty(repo, "rev-parse", "--verify", "--quiet", tracking)
    if not tip:
        # No known remote-tracking ref for the pinned target → nothing to be
        # behind (a first publish of this branch). A real non-fast-forward would
        # still be rejected by the remote itself, never publishing ambient HEAD.
        return {"allowed": True}
    behind = _git_output_or_empty(repo, "rev-list", "--count", f"{candidate_sha}..{tracking}")
    try:
        if int(behind or "0") > 0:
            return {"allowed": False, "refusal_reason": "behind_upstream"}
    except ValueError:
        return {"allowed": False, "refusal_reason": "behind_upstream_uncertain"}
    return {"allowed": True}


def _push_closeout(repo: Path, remote: object, source: str, push_ref: object) -> int:
    """Push and return Git's exit code. What Git or the remote prints is not kept: it can name
    a URL with a login."""
    try:
        _git(repo, "push", str(remote), f"{source}:{push_ref}")
    except subprocess.CalledProcessError as exc:
        return exc.returncode or 1
    return 0


def _committed_but(phase: str, closeout: dict[str, object]) -> str:
    """How every stop for a failed push begins."""
    return f"{phase} is verified and committed as {str(closeout['closeout_commit'])[:12]}, but "


def _push_failed_blocker(phase: str, closeout: dict[str, object]) -> dict[str, object]:
    failure = closeout["push_failure"]
    assert isinstance(failure, dict)
    commit = str(closeout["closeout_commit"])[:12]
    gated = failure["source"] == "gated_commit"
    why = (
        f"`git push` to `{failure['remote']} {failure['push_ref']}` failed with exit code {failure['returncode']}"
        if failure.get("returncode") else f"the push was refused ({failure.get('refusal_reason')})"
    )
    if failure.get("refusal_reason") == "closeout_commit_not_in_branch":
        inputs = (
            f"The branch contains neither {commit} nor a rebased copy with the same patch. Restore the commit "
            "and run `phase-loop run` again.",
            f"If a new commit replaces it, verify and push that one, then run `phase-loop reconcile --phase {phase} "
            "--closeout-commit <sha> --verification-status passed`.",
        )
    elif failure.get("refusal_reason") == COMMIT_HELD_BACK_REASON:
        held = failure.get("held_back") or ()
        why += "".join(
            f"; commit {item['commit'][:12]} of phase {item['phase']} in {item['roadmap']} waits for a person" for item in held)
        inputs = (
            *(f"The write limits of phase {item['phase']} do not allow a file of commit {item['commit']}, or they are "
              f"unknown. Keep the commit or take it out of the branch, for example with `git revert`. Then run "
              f"`{item['command']}`, also if that roadmap has changed or its file is gone." for item in held),
            "A rebase, a squash or a new commit message does not replace the decision. The push also waits if the commit "
            "is no longer in the branch, but one of its files is neither as before the commit nor as on the remote branch.",
            f"Then run `phase-loop run` again: it pushes and finishes {phase}.",
        )
    elif gated:
        inputs = (
            "Run the push by hand to see the cause. If the remote branch has moved, fetch and merge it and push the merge.",
            f"Then run `phase-loop run` again: it pushes {commit}, or finds it on the remote branch, and finishes {phase}.",
            f"If another commit replaces {commit} (a rebase, an amended message or a squash), verify and push that one, "
            f"then run `phase-loop reconcile --phase {phase} --closeout-commit <sha> --verification-status passed`.",
        )
    else:
        inputs = (
            "Run the push by hand to see the cause. If the remote branch has moved, fetch it and merge or rebase onto it.",
            f"Then run `phase-loop run` again: it pushes the branch and finishes {phase}.",
        )
    first = {
        "post_commit_dirty_worktree": "Commit, move or ignore the uncommitted files, then run `phase-loop run` again.",
        "missing_push_target": (
            "Check out the phase's branch if HEAD is detached. If the branch has no upstream, push it with "
            "`git push -u <remote> <branch>`. Then run `phase-loop run` again."
        ),
        "other_local_commits": (
            f"The branch has other local commits after {commit}, and the next run pushes them too. Move those that "
            "are to stay local to another branch first."
        ),
    }.get(str(failure.get("refusal_reason")))
    if first:
        inputs = (first, *inputs)
    return {
        "human_required": True,
        "blocker_class": PUSH_FAILED_BLOCKER_CLASS,
        "blocker_summary": (
            f"{_committed_but(phase, closeout)}{why}. The phase is not complete until "
            "the commit is pushed."
        ),
        "required_human_inputs": inputs,
        "access_attempts": (),
    }


def _stopped_for_its_push(phase: str, failed_push: dict[str, object] | None, snapshot: StateSnapshot) -> bool:
    """The phase is stopped for this ``_failed_closeout_push``, not for something newer. The class does not
    tell: a newer stop can have it too. ``snapshot`` holds the phase's own blocker."""
    return failed_push is not None and str(snapshot.blocker_summary).startswith(_committed_but(phase, failed_push))


def _failed_closeout_push(repo: Path, roadmap: Path, phase: str) -> dict[str, object] | None:
    """The phase's newest closeout, if its commit still waits for a push that failed."""
    for event in reversed(read_events(repo)):
        if (
            str(event.get("phase", "")).upper() != phase.upper()
            or not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
        ):
            continue
        if event.get("action") == "phase_reopen" or event.get("status") == "complete":
            return None
        if closeout := _closeout_of(event):
            return closeout if _push_has_failed(closeout) else None
    return None


def _closeout_of(event: dict) -> dict[str, object]:
    metadata = event.get("metadata")
    closeout = metadata.get("closeout") if isinstance(metadata, dict) else None
    return closeout if isinstance(closeout, dict) else {}


def _push_has_failed(closeout: dict[str, object]) -> bool:
    return (
        closeout.get("closeout_refusal_reason") == PUSH_FAILED_REASON
        and bool(closeout.get("closeout_commit")) and isinstance(closeout.get("push_failure"), dict)
    )


def _commit_left_behind(repo: Path, roadmap: Path, phase: str) -> dict[str, object] | None:
    """The phase's newest closeout with a commit, if its push failed, also if the phase was started again
    since then. ``None`` if the branch no longer has that commit, or a branch of the remote has it.
    A "noop" closeout names HEAD but neither commits nor pushes, so it settles nothing."""
    closeout = next((
        found for event in reversed(read_events(repo))
        if str(event.get("phase", "")).upper() == phase.upper()
        and (found := _closeout_of(event)).get("closeout_commit")
        and not str(found.get("closeout_action")).startswith("noop")
        and roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]
    ), {})
    if not _push_has_failed(closeout) or (commit := _commit_in_head(repo, str(closeout["closeout_commit"]))) is None:
        return None
    failure = closeout["push_failure"]
    if not _has_local_commits(repo, failure.get("remote"), commit):
        return None
    return {**closeout, "push_failure": {**failure, "status_after_push": "complete", "only_its_commit": True}}


def _has_local_commits(repo: Path, remote: object, *revisions: str) -> bool:
    """Whether ``revisions`` lead to a commit that no branch of ``remote`` has, as of the last fetch."""
    found = _run_git_closeout(repo, "rev-list", "--max-count=1", *revisions, "--not", f"--remotes={remote}")
    return found.returncode != 0 or bool(found.stdout.strip())


def _commit_in_head(repo: Path, commit: str, head: str = "HEAD") -> str | None:
    """``commit`` if ``head`` contains it, else the commit of ``head`` that a rebase made of it. A
    rebase that changed the patch itself gives ``None``."""
    if _run_git_closeout(repo, "merge-base", "--is-ancestor", commit, head).returncode == 0:
        return commit
    same = _git_output_or_empty(
        repo, "rev-list", "--cherry-mark", "--right-only", "--no-merges", f"{commit}...{head}", f"^{commit}^",
    ).splitlines()
    return next((line[1:] for line in same if line.startswith("=")), None)


def _push_closeout_again(
    repo: Path, phase: str, earlier: dict[str, object]
) -> tuple[str, dict[str, object] | None, dict[str, object]]:
    """Push the commit of an ``earlier`` closeout. Returns (status, blocker, closeout)."""
    commit = str(earlier["closeout_commit"])
    before = earlier["push_failure"]
    assert isinstance(before, dict)
    remote, push_ref = before.get("remote"), before.get("push_ref")
    failure = {key: value for key, value in before.items()
               if key not in {"returncode", "refusal_reason", "only_its_commit", "held_back"}}
    refusal: object = None
    held: list[dict[str, str]] = []
    returncode = 0
    if before.get("source") == "gated_commit":
        # Only the gated commit is pushed. A merge that a person made of it is theirs to push.
        tracking = f"{remote}/{str(push_ref).removeprefix('refs/heads/')}"
        if _run_git_closeout(repo, "merge-base", "--is-ancestor", commit, tracking).returncode != 0:
            decision = _fab_pinned_push_eligibility(
                repo, remote=str(remote), push_ref=str(push_ref), candidate_sha=commit)
            refusal = None if decision.get("allowed") else decision.get("refusal_reason")
            if refusal is None and (held := _commits_held_back(repo, commit, remote, push_ref)):
                refusal = COMMIT_HELD_BACK_REASON
            if refusal is None:
                returncode = _push_closeout(repo, remote, commit, push_ref)
    elif (present := _commit_in_head(repo, commit)) is None:
        refusal = "closeout_commit_not_in_branch"
    else:
        commit = present
        decision = resolve_closeout_push_target(repo, collect_git_topology(repo))
        remote, push_ref = decision.get("remote") or remote, decision.get("push_ref") or push_ref
        refusal = None if decision.get("allowed") else decision.get("refusal_reason")
        if refusal is None and (held := _commits_held_back(repo, "HEAD", remote, push_ref)):
            refusal = COMMIT_HELD_BACK_REASON
        if refusal is None and before.get("only_its_commit") and _has_local_commits(repo, remote, "HEAD", f"^{commit}"):
            refusal = "other_local_commits"
        if refusal is None:
            returncode = _push_closeout(repo, remote, "HEAD", push_ref)
    closeout = {key: value for key, value in earlier.items() if key not in {"closeout_refusal_reason", "push_failure"}}
    closeout["closeout_commit"] = commit
    if refusal is None and returncode == 0:
        closeout.update({
            "closeout_action": "push", "closeout_push_ref": f"{remote} {push_ref}", "pushed_after_failure": True,
        })
        return str(before.get("status_after_push") or "complete"), None, closeout
    failure.update({"remote": remote, "push_ref": push_ref})
    failure.update({"returncode": returncode} if returncode else {"refusal_reason": refusal})
    failure.update({"held_back": held} if held else {})
    closeout.update({
        "closeout_action": "push_refused", "closeout_push_ref": push_ref,
        "closeout_refusal_reason": PUSH_FAILED_REASON, "push_failure": failure,
    })
    return "blocked", _push_failed_blocker(phase, closeout), closeout


def _fab_advance_ref(repo, new_sha: str, *, ref: str, expected_old: str) -> bool:
    """Atomically advance the CONCRETE ref `ref` (a `refs/heads/<branch>` resolved
    at GATE time, never symbolic `HEAD` re-resolved later — CR round 7 / codex#3,
    else a concurrent branch switch to another branch sitting at `expected_old`
    would advance the WRONG branch) to `new_sha` via `git update-ref`, ONLY if it
    still points at `expected_old`. Called AFTER the gate passed and provenance is
    durably written, so the ref advances IFF the gate passed. A crash before it
    leaves HEAD unchanged + the candidate an unreferenced object, so a retry
    re-reviews from scratch. Returns False on any failure (concurrent advance /
    git error)."""
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "update-ref", ref, new_sha, expected_old],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


#: The commit-time hooks `git commit` runs that `git commit-tree` bypasses (CR
#: round 7 / codex#7): a blocking `pre-commit` check (secret-scanner, formatter),
#: a `commit-msg` validator, and `prepare-commit-msg`. If any is configured, FAB
#: declines to the hook-running `git commit` path.
_FAB_COMMIT_HOOKS = ("pre-commit", "commit-msg", "prepare-commit-msg")


def _fab_pre_commit_control_active(repo) -> bool:
    """True iff `git commit` would run a commit-time CONTROL — a configured
    `pre-commit`/`commit-msg`/`prepare-commit-msg` hook (a blocking check, a
    formatter, a message validator) — or SIGN the commit, i.e. something
    `git commit-tree` cannot replicate. When True, the FAB path DECLINES to the
    normal `git commit -F -` (which runs the hook / signs) and produces NO
    provenance for that closeout (the pre-FAB path exactly) — object-gating is
    used only when there is genuinely nothing to skip.

    Fail-closed on uncertainty (return True): never assume "no hook / not signed"
    and silently skip a control we could not rule out (team-lead decision, CR
    round 6/7/8). Covers the effective `core.hooksPath` (so husky's `.husky/` and
    the framework `.git/hooks/*` shims are seen) and `commit.gpgsign` parsed with
    git's OWN canonical boolean parser (`--type=bool`) — so a VALUELESS
    `[commit] gpgsign` key (valid git syntax meaning TRUE, which a raw `--get`
    returns as empty) is correctly read as required signing, and a malformed
    boolean value — which real `git commit` rejects — fails closed."""
    # Required signing: git's canonical boolean parse. rc==0 → "true"/"false";
    # rc==1 → key unset; any other rc → malformed value → fail-closed decline.
    try:
        sign = subprocess.run(
            ["git", "-C", str(repo), "config", "--type=bool", "--get", "commit.gpgsign"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return True  # cannot probe signing → fail closed
    if sign.returncode == 0:
        if sign.stdout.strip().lower() == "true":
            return True  # required signing (incl. a valueless [commit] gpgsign key)
    elif sign.returncode != 1:
        return True  # not "unset" (rc 1) → a malformed boolean value → fail closed
    hooks_path = _git_output_or_empty(repo, "rev-parse", "--git-path", "hooks").strip()
    if not hooks_path:
        return True  # cannot resolve the effective hooks dir → fail closed
    hooks_dir = Path(hooks_path)
    if not hooks_dir.is_absolute():
        hooks_dir = Path(repo) / hooks_dir
    for hook_name in _FAB_COMMIT_HOOKS:
        hook = hooks_dir / hook_name
        try:
            # A configured hook is an EXECUTABLE file (git's shipped `*.sample`
            # hooks are deliberately non-executable and are ignored).
            if hook.is_file() and os.access(hook, os.X_OK):
                return True
        except OSError:
            return True  # stat failure → fail closed
    return False


def _fab_object_gate_commit(
    repo, *, fab_run_id, reviewed_tree, parent_sha, commit_message, closeout_dirty_paths, metadata
):
    """FAB object-gating (CR round 6/7). Create the candidate commit as an object,
    run the dedicated hard gate against THAT exact object, and advance the branch
    ref ONLY on a gate PASS — never on a hard-gate BLOCK, crash, or honest decline.

    Returns ``(kind, commit_result, fab_wrote_provenance, gated_sha)`` where
    ``kind`` is:
      * ``"blocked"`` — hard-gate BLOCK / crash. Ref NOT advanced (candidate stays
        an unreferenced object); the caller reads ``metadata['closeout']
        ['_fab_blocker']`` and blocks.
      * ``"declined"`` — an honest non-FAB decline (multi-commit / unresolved base
        / incomplete representation / autonomous), OR a detached HEAD. NO
        provenance; the caller falls back to the normal `git commit -F -` (which
        runs hooks / signs) — a commit-tree object must NEVER publish a declined
        closeout (CR round 7 / codex#1).
      * ``"advanced"`` — the gate PASSED: provenance is durably written, the
        CONCRETE branch ref (resolved at gate time) is advanced to the exact gated
        SHA (``gated_sha``). The caller MUST record/push ``gated_sha`` (not ambient
        HEAD, which a concurrent branch switch could change — CR round 8 / codex#4).
      * ``"failed"`` — commit-tree / update-ref failure (``commit_result.returncode
        != 0``; the caller's normal commit-failure path).

    Crash-safety collapses to "durably write provenance, THEN advance the ref": a
    crash before `_fab_advance_ref` leaves HEAD unchanged, so nothing un-gated is
    ever reachable."""
    # Resolve the CONCRETE branch ref NOW (CR round 7 / codex#3), so the CAS binds
    # the branch this closeout is on, not a symbolic HEAD re-resolved after gating.
    target_ref = _git_output_or_empty(repo, "symbolic-ref", "-q", "HEAD").strip()
    if not target_ref:
        return "declined", None, False, None  # detached HEAD → fall back to `git commit`
    candidate = _fab_commit_tree(repo, tree=reviewed_tree, parent=parent_sha, message=commit_message)
    if candidate is None:
        return "failed", subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="git commit-tree failed"), False, None
    try:
        outcome = _fab_closeout_producer(
            repo,
            fab_run_id=fab_run_id,
            reviewed_base_sha=parent_sha,
            reviewed_tree=reviewed_tree,
            committed_head=candidate,
            closeout_dirty_paths=closeout_dirty_paths,
        )
        crashed = False
    except Exception as exc:  # noqa: BLE001 - fail-closed
        outcome, crashed = None, True
        metadata["closeout"]["fab_gate"] = {"blocked": True, "reason": f"producer_crashed:{exc}"}
    if crashed or (outcome is not None and outcome.blocked):
        reason = (
            outcome.block_reason if outcome is not None else None
        ) or "FAB hard gate did not pass / crashed"
        metadata["closeout"].update(
            {
                "closeout_action": "review_gate_block",
                "verification_status": "blocked",
                "fab_gate": metadata["closeout"].get("fab_gate") or {"blocked": True, "reason": reason},
            }
        )
        metadata["closeout"]["_fab_blocker"] = {
            "human_required": False,
            "blocker_class": "review_gate_block",
            "blocker_summary": reason,
            "required_human_inputs": (),
        }
        return "blocked", None, False, None  # ref NOT advanced
    if outcome is None or not outcome.wrote_provenance:
        # Honest DECLINE (no provenance): the commit-tree object must NOT publish
        # it. Fall back to the hook-running `git commit` path (CR round 7 #1).
        return "declined", None, False, None
    # PASS → provenance is durably written; advance the concrete ref atomically.
    if not _fab_advance_ref(repo, candidate, ref=target_ref, expected_old=parent_sha):
        return (
            "failed",
            subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="git update-ref failed after FAB gate pass"),
            False,
            None,
        )
    return "advanced", subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""), True, candidate


def _governed_premerge_review(
    repo, roadmap, alias, plan, terminal_status, closeout_dirty_paths, terminal_summary, run_mode,
    *, fab_run_id: str | None = None, fab_epoch: int = 1,
    reviewed_base: str | None = None, reviewed_tree: str | None = None,
):
    """Governed pre-merge review, run INSIDE ``_perform_phase_closeout`` — AFTER
    ``git add`` stages the owned paths and BEFORE the commit is finalized.

    Reviews the EXACT staged index (``git diff --cached`` over the paths being
    committed), so "what the panel reviews" == "what gets committed" by
    construction. Returns ``None`` to proceed to the commit, or a
    ``(blocker, metadata)`` tuple carrying a non-human ``review_gate_block`` when
    the review did not converge (the caller blocks instead of committing).

    Autonomous is a literal no-op (outer ``run_mode`` guard). Implementation
    closeouts only — a plan-doc closeout is the planning gate's job (P3).

    ``reviewed_base``/``reviewed_tree`` pin the commit and staged tree under review; the
    round holds unless the diff, the bundle and the seat tree are all exactly that pair.

    ``fab_run_id`` (FAB Consiliency/agent-harness#191 piece 2; default ``None`` —
    byte-neutral): when the caller has scoped this closeout to FAB (flag on), the
    passing panel's REAL per-seat outcomes are captured AT INVOCATION here (the
    anti-tautology anchor — never synthesized from the review return value) via
    ``fab_producer.capture_review_at_invocation``, keyed by the trusted
    ``fab_run_id``. Byte-neutral when ``None`` (no capture, no import reached).
    """
    if run_mode != "governed" or terminal_status == "planned" or not closeout_dirty_paths:
        return None
    diff_text = staged_index_diff(repo, closeout_dirty_paths)
    if diff_text == "(staged diff unavailable)":
        blocker = {
            "human_required": False,
            "blocker_class": "review_gate_block",
            "blocker_summary": f"Governed pre-merge review held {alias}: staged diff unavailable",
            "required_human_inputs": (),
            "access_attempts": (),
        }
        metadata = {
            "closeout_action": "review_gate_block",
            "verification_status": "blocked",
            "governed_premerge": {
                "rounds": 0,
                "reason": "staged_diff_unavailable",
                "degraded": True,
                "findings": [],
            },
        }
        return blocker, metadata
    bundle = render_governed_bundle(
        phase_alias=alias,
        terminal=dict(terminal_summary or {}),
        plan_path=plan,
        diff_text=diff_text,
    )
    result = governed_premerge_for_run(
        artifact=bundle,
        author_executor="",  # unused: author_vendors carries the real authorship set
        author_vendors=_phase_author_vendors(repo, alias),
        run_mode="governed",
        apply_fix=None,  # review+block; the executor-driven re-dispatch is a documented thread
        available_legs=available_panel_legs(),
        repo_dir=repo,
        review_round=CloseoutReview(
            repo=Path(repo), roadmap=roadmap, phase=alias, plan=plan,
            base=reviewed_base or "", tree=reviewed_tree or "",
            paths=tuple(closeout_dirty_paths), diff_text=diff_text,
        ),
        # fab_promotion_check intentionally omitted (stays None): this gates a
        # LOCAL commit, not a live PR — see governed_premerge_for_run's
        # docstring. The real per-PR FAB re-assertion lives at
        # train_runner._live_merge_pr.
    )
    if result.mergeable:
        if fab_run_id is not None and result.panel is not None:
            # FAB piece 2: capture the REAL passing panel at invocation.
            from .fab_producer import capture_review_at_invocation

            capture_review_at_invocation(
                repo, fab_run_id, result.panel, epoch=fab_epoch, reviewed_bundle_text=bundle,
                reviewed_diff_text=diff_text, closeout_dirty_paths=closeout_dirty_paths,
            )
        return None
    blocker = dict(result.terminal_blocker or {})
    blocker.setdefault("human_required", False)
    blocker.setdefault("blocker_class", "review_gate_block")
    blocker.setdefault("blocker_summary", f"Governed pre-merge review held {alias}: {result.reason or 'unresolved block'}")
    blocker.setdefault("required_human_inputs", ())
    blocker.setdefault("access_attempts", ())
    metadata = {
        "closeout_action": "review_gate_block",
        "verification_status": "blocked",
        "governed_premerge": {
            "rounds": result.rounds,
            "reason": result.reason,
            "degraded": result.degraded,
            # Surface the panel findings so the run-end summary names WHY the merge
            # was held — the operator otherwise saw only "blocked" with no detail.
            "findings": [f.to_json() for f in result.findings],
        },
    }
    return blocker, metadata


def governed_premerge_for_run(
    *,
    artifact: str,
    author_executor: str,
    run_mode: str,
    author_vendors: "AuthorVendors | Iterable[str] | None" = None,
    apply_fix=None,
    available_legs=None,
    invoke=None,
    repo_dir=None,
    max_rounds: int = DEFAULT_MAX_REVIEW_ROUNDS,
    max_concurrency: int | None = None,
    fab_promotion_check: FabPromotionCheck | None = None,
    fab_equivalent_fn=fab_equivalent,
    review_round=None,
):
    """Runner-level entry to the governed pre-merge loop (model-routing-v1 P3).

    Autonomous-safe: when `run_mode != "governed"` this is a literal no-op
    (`run_governed_premerge_loop` returns `mergeable=True, ran=False` without
    spawning a panel). Governed runs get the bounded review→fix→re-review loop
    with a non-human terminal. Kept out of the dense dispatch loop (the
    cross-phase dirty start-gate is live); callers invoke it at a pre-merge
    boundary. The full executor-driven `apply_fix` threading is the remaining
    integration; the loop/ladder behaviors are unit-tested in isolation.

    ``fab_promotion_check`` (default ``None`` — byte-for-byte unchanged;
    FAB Consiliency/agent-harness#191 activation milestone, piece 1) is
    forwarded straight through to `run_governed_premerge_loop`, which
    branches on ``is None`` regardless of any env var. This function's own
    caller, `_governed_premerge_review`, always passes `None`: it gates a
    LOCAL phase-closeout `git commit` (see `_perform_phase_closeout_impl`),
    not a live GitHub PR — there is no live PR base/head to re-assert
    against at that call site (`fab_gate`'s module docstring, resolved
    ambiguity #5, documents this same scope split for the closeout
    validator). The FAB promotion re-assertion for a REAL PR merge is fully
    covered at `train_runner._live_merge_pr` instead (the only call site
    that issues a real ``gh pr merge``). This parameter exists so the
    capability is wired end-to-end and testable in isolation, not because
    the production caller uses it today.

    ``review_round`` is the bound request (``review_rounds``) a production caller reviews.
    An explicit ``invoke`` replaces it. With neither, the authorized board gate holds before
    any launch, because nothing names the candidate's repository.
    """
    if invoke is None and review_round is not None:
        invoke = functools.partial(run_review_round, review_round)
    kwargs = dict(
        artifact=artifact,
        author_executor=author_executor,
        run_mode=run_mode,
        author_vendors=author_vendors,
        apply_fix=apply_fix,
        available_legs=available_legs,
        repo_dir=repo_dir,
        max_rounds=max_rounds,
        max_concurrency=max_concurrency,
        fab_promotion_check=fab_promotion_check,
        fab_equivalent_fn=fab_equivalent_fn,
    )
    if invoke is not None:
        kwargs["invoke"] = invoke
    return run_governed_premerge_loop(**kwargs)


def _emit_review_findings_summary(repo: Path, *, since: int = 0) -> None:
    """Print an aggregated review-findings summary for this run to stderr.

    Autonomy-first gates default to `warn`: findings are recorded per-closeout and
    the loop continues, so a human bounding the run (`--max-phases`) needs them
    rolled up. `since` is the ledger length at run start, so only events appended
    during this invocation are summarized (not the whole persisted ledger).
    Operator-facing diagnostics go to stderr; never break a run.
    """
    try:
        events = read_events(repo)
        if since:
            events = events[since:]
        summary = summarize_run(events)  # review findings + governed panel verdicts
        if summary:
            print(summary, file=sys.stderr)
    except Exception:
        pass


def _write_state_and_handoff(
    repo: Path,
    roadmap: Path,
    snapshot: StateSnapshot,
    *,
    action: str,
    results: list[LaunchResult],
    output_path: str | Path | None = None,
    override_phase: str | None = None,
    source_bundle_path: str | Path | None = None,
    pipeline_mode: str | None = None,
    preserve_disk_work_units: bool = True,
    write_handoff: bool = True,
) -> None:
    recent_metrics = read_work_unit_metrics(repo, limit=50)
    if preserve_disk_work_units and not snapshot.work_units:
        snapshot = preserve_same_roadmap_work_units(repo, snapshot, roadmap=roadmap)
    latest_work_unit = snapshot.latest_work_unit
    if snapshot.work_units and latest_work_unit is None:
        latest_work_unit = max(
            snapshot.work_units.values(),
            key=lambda item: str(item.get("updated_at") or ""),
        )
    elif not snapshot.work_units:
        latest_work_unit = None
    snapshot = replace(
        snapshot,
        latest_metric=recent_metrics[-1] if recent_metrics else snapshot.latest_metric,
        metrics_summary=summarize_work_unit_metrics(recent_metrics) if recent_metrics else snapshot.metrics_summary,
        latest_work_unit=latest_work_unit,
    )
    write_state(repo, snapshot)
    if write_handoff:
        write_tui_handoff(repo, roadmap, snapshot, action=action, results=results, mode="product")
    if output_path:
        _write_deterministic_closeout(
            repo,
            roadmap,
            snapshot,
            Path(output_path),
            override_phase=override_phase,
            source_bundle_path=source_bundle_path,
            pipeline_mode=pipeline_mode,
        )


def _write_deterministic_closeout(
    repo: Path,
    roadmap: Path,
    snapshot: StateSnapshot,
    output_path: Path,
    override_phase: str | None = None,
    source_bundle_path: str | Path | None = None,
    pipeline_mode: str | None = None,
) -> None:
    import json

    phase = override_phase or snapshot.current_phase
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    stale_plan = _stale_pipeline_plan_candidate(repo, roadmap, phase) if phase and plan is None else None
    if stale_plan is not None:
        plan = stale_plan[0]
    bundle_path = source_bundle_path or os.environ.get("PHASE_LOOP_SOURCE_BUNDLE")
    effective_pipeline_mode = pipeline_mode or os.environ.get("PHASE_LOOP_PIPELINE_MODE")

    source_bundle = None
    diagnostic = None
    blocker = None
    if phase:
        if stale_plan is not None:
            diagnostic = stale_plan[1]
            blocker = pipeline_execution_blocker(diagnostic)
        elif plan is not None:
            diagnostic = pipeline_execution_plan_diagnostic(repo, plan, phase=phase, roadmap=roadmap)
            if diagnostic is not None:
                blocker = pipeline_execution_blocker(diagnostic)
        if diagnostic is None:
            try:
                if bundle_path or effective_pipeline_mode:
                    source_bundle = load_phase_source_bundle(
                        repo,
                        bundle_path,
                        phase=phase,
                        roadmap=roadmap,
                        pipeline_mode=effective_pipeline_mode,
                    )
                elif plan is not None:
                    source_bundle = load_execution_phase_source_bundle(repo, plan, phase=phase, roadmap=roadmap)
            except Exception:
                source_bundle = None

    terminal_summary = snapshot.terminal_summary if not override_phase or override_phase == snapshot.current_phase else None
    existing_closeout = (
        terminal_summary.get("phase_loop_closeout")
        if isinstance(terminal_summary, dict) and isinstance(terminal_summary.get("phase_loop_closeout"), dict)
        else None
    )
    if existing_closeout is not None and phase_loop_closeout_diagnostic(existing_closeout) is None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(existing_closeout, indent=2, sort_keys=True, allow_nan=False), encoding="utf-8")
        return
    if blocker is not None:
        terminal_summary = build_terminal_summary(
            terminal_status="blocked",
            terminal_blocker=blocker,
            verification_status="blocked",
            next_action=_after_a_plan_bundle_stop(repo, roadmap, phase, plan, diagnostic),
        )

    changed_paths = (
        tuple(dict.fromkeys((*snapshot.phase_owned_dirty_paths, *snapshot.previous_phase_owned_paths)))
        if not override_phase or override_phase == snapshot.current_phase
        else ()
    )
    if not changed_paths and plan is not None:
        dirty_summary = _classify_dirty_paths(repo, roadmap, plan, [], _dirty_paths(repo), current_phase=phase)
        changed_paths = tuple(
            dict.fromkeys(
                (
                    *dirty_summary.get("phase_owned_dirty_paths", ()),
                    *dirty_summary.get("previous_phase_owned_paths", ()),
                )
            )
        )

    docs_freshness = scan_docs_freshness(repo, plan_path=plan, changed_paths=changed_paths)
    consiliency_gates = scan_consiliency_gates(repo)
    closeout = build_phase_loop_closeout(
        phase_alias=phase or "UNKNOWN",
        plan_path=plan or "",
        source_bundle=source_bundle,
        plan_metadata=parse_pipeline_plan_metadata(plan) if plan is not None else None,
        pipeline_diagnostic=diagnostic,
        terminal_summary=terminal_summary,
        blocker=blocker or {},
        changed_paths=changed_paths,
        docs_freshness=docs_freshness,
        consiliency_gates=consiliency_gates,
        repo_root=str(repo),
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(closeout, indent=2, sort_keys=True, allow_nan=False), encoding="utf-8")
