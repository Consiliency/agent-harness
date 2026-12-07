"""v13 LANEEXEC SL-4: Phase-loop writable lane placement site.

Routes writable ``lane_execute`` work units through LaneExec when operator
``lane_placement == "enabled"`` and keeps the legacy local launch path byte-identical
while ``lane_placement == "disabled"`` (shipped default).

Key invariants (v13 LANEEXEC contract ``x-client-routes``, ``x-activation.lane_placement``,
binding §6 E2-3, errata-5 §9):

* Executor resolution happens BEFORE any reservation or shim launch.
* Writable ``lane_execute`` units whose resolved executor is ``pi`` discover the single
  enabled ``agent-harness`` endpoint in the Pi subagent ``placement.json`` and launch the
  existing Pi executor with ``PI_SANDBOX_PLACEMENT=<endpoint>`` on the child environment
  only (zero ``os.environ`` mutation, zero ``pi-runner`` reservations by phase-loop).
* Writable ``lane_execute`` units whose resolved executor is ``claude``, ``codex``, or
  ``opencode`` reserve ``agent-harness`` / ``implementation`` through the one
  :class:`~phase_loop_runtime.sandbox_placement.PlacementLifecycle`, re-check operator
  configuration and executor/provider binding after reserve, build the verified
  :class:`~phase_loop_runtime.launch_service.LaneContext` via :func:`lane_context`, and
  invoke ``LaunchService.launch_lane`` through the one :func:`build_launch_service`.
* Non-writable work-unit kinds (reducer, review, verify, closeout) and unsupported
  executors never reach a reservation or shim launch.
* Every typed refusal releases any held reservation using a fresh ``threading.Event``
  and never falls back to an unplaced local launch.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path


_MAX_JSON_DEPTH = 128


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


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


def _loads_strict(raw: bytes | str) -> object:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
import re
import secrets
import stat
import threading
from typing import Any, Callable, Mapping, Sequence

from . import launch_lifetime
from . import launch_process_contract as launch_contract
from . import launch_routes
from . import launch_settings
from . import placement_process_contract as placement_contract
from . import plan_ir
from . import provenance as provenance_mod
from . import sandbox_policy
from .launch_service import LaneContext, LaneUnits, build_launch_service
from .models import HarnessLaneAssignment, WorkUnitState
from .sandbox_placement import LifecycleError, PlacementLifecycle
from .state import load_work_unit_state

__all__ = [
    "DEFAULT_LANE_POLICY_VECTOR",
    "DEFAULT_LANE_TIMEOUT_SECONDS",
    "DEFAULT_LANE_TTL_S",
    "LANE_EXECUTOR_PROVIDERS",
    "MIN_LANE_TTL_S",
    "SUPPORTED_LANE_EXECUTORS",
    "LaneContextError",
    "LaneLaunchOutcome",
    "capture_lane_scheduler_context",
    "discover_pi_placement_endpoint",
    "lane_context",
    "lane_placement_mode",
    "place_lane",
    "resolve_lane_placement_config",
]

SUPPORTED_LANE_EXECUTORS: frozenset[str] = frozenset({"pi", "claude", "codex", "opencode"})
LANE_EXECUTOR_PROVIDERS: Mapping[str, tuple[str, ...]] = {
    "claude": ("anthropic",),
    "codex": ("openai",),
    "opencode": ("opencode",),
}
DEFAULT_LANE_POLICY_VECTOR = "minimal-with-app"
DEFAULT_LANE_TTL_S = 120
MIN_LANE_TTL_S = 45
MAX_LANE_TTL_S = 3600
DEFAULT_LANE_TIMEOUT_SECONDS = 60
MAX_LANE_TIMEOUT_SECONDS = 3600
_MAX_INLINE_INSTRUCTIONS_BYTES = 32768
_MAX_PLACEMENT_JSON_BYTES = 65536
_HEX64 = re.compile(r"[0-9a-f]{64}")
_ENDPOINT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class LaneContextError(ValueError):
    """Missing, tampered, or mismatched scheduler lane context (refuses admission)."""

    def __init__(self, reason: str, *, diagnostic: str = "launch_input_unbound") -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = "sandbox_launch_admission_refused"
        self.diagnostic = diagnostic


@dataclass(frozen=True)
class LaneLaunchOutcome:
    """Typed result returned by :func:`place_lane`."""

    status: str
    route: str
    code: str | None = None
    reason: str | None = None
    admission_diagnostic: str | None = None
    executor: str | None = None
    client: str | None = None
    reservation_id: str | None = None
    request_id: str | None = None
    attempt_id: str | None = None
    scratch_path: str | None = None
    tree_path: str | None = None
    endpoint: str | None = None
    released: bool | None = None
    launch_result: object | None = None
    launch_response: object | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "status": self.status,
            "route": self.route,
            "code": self.code,
            "reason": self.reason,
            "admission_diagnostic": self.admission_diagnostic,
            "executor": self.executor,
            "client": self.client,
            "reservation_id": self.reservation_id,
            "request_id": self.request_id,
            "attempt_id": self.attempt_id,
            "scratch_path": self.scratch_path,
            "tree_path": self.tree_path,
            "endpoint": self.endpoint,
            "released": self.released,
        }


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_sha256(value: Mapping[str, Any]) -> str:
    return _sha256_hex(placement_contract.canonical_bytes(dict(value)))


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _normalize_repo_locator(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/"):
        raise LaneContextError("invalid_repo_relative_locator")
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise LaneContextError("invalid_repo_relative_locator")
    if any(ord(ch) < 32 or ch in ":\\\x7f" for ch in cleaned):
        raise LaneContextError("invalid_repo_relative_locator")
    return "/".join(parts)


def _decode_universal_newlines(raw: bytes) -> str:
    return io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", newline=None).read()


def _phase_sha256_from_text(roadmap_text: str, phase: str) -> str | None:
    matches = list(provenance_mod.PHASE_HEADING_RE.finditer(roadmap_text))
    target = phase.upper()
    for index, match in enumerate(matches):
        alias = match.group(1).strip().upper()
        if alias == target:
            end = matches[index + 1].start() if index + 1 < len(matches) else len(roadmap_text)
            block = roadmap_text[match.start() : end]
            return _sha256_hex(block.encode("utf-8"))
    return None


def _parse_execution_policy_from_text(plan_path: Path, plan_text: str):
    """Parse plan execution policy solely from already-captured ``plan_text`` (no second read)."""
    from . import discovery

    section_match = discovery.EXECUTION_POLICY_SECTION_RE.search(plan_text)
    if not section_match:
        return discovery.ExecutionPolicyDocument(source="plan")
    body = section_match.group("body")
    body_offset = section_match.start("body")
    rules = []
    for match in discovery.EXECUTION_POLICY_LINE_RE.finditer(body):
        selector = match.group("selector").strip()
        raw_value = match.group("value").strip()
        if not selector or not raw_value:
            continue
        try:
            assignments = discovery._execution_policy_assignments(raw_value)
            rules.append(discovery._execution_policy_rule(selector, assignments, source="plan"))
        except ValueError as exc:
            raw_line = plan_text[match.start() + body_offset : match.end() + body_offset]
            line_number = plan_text.count("\n", 0, match.start() + body_offset) + 1
            return discovery.ExecutionPolicyDocument(
                rules=(),
                source="plan",
                parse_error=discovery.ExecutionPolicyParseError(
                    path=str(plan_path),
                    line_number=line_number,
                    raw_line=raw_line.strip(),
                    detail=str(exc),
                ),
            )
    return discovery.ExecutionPolicyDocument(rules=tuple(rules), source="plan")


def _parse_plan_lanes_from_text(
    plan_path: Path, plan_text: str
) -> tuple[tuple[plan_ir.PhasePlanLane, ...], tuple[object, ...]]:
    """Parse and validate lane IR solely from already-captured ``plan_text`` (no second read)."""
    from . import discovery
    from .models import LaneIRDiagnostic

    metadata = discovery.parse_frontmatter(plan_text)
    diagnostics: list[LaneIRDiagnostic] = []
    if "merge_policy" in metadata:
        try:
            from .pipeline_adapter.merge_policy import parse as parse_merge_policy

            parse_merge_policy(metadata)
        except Exception as exc:
            diagnostics.append(
                LaneIRDiagnostic(
                    kind="unsupported_lane_policy",
                    message=f"invalid merge_policy frontmatter: {exc}",
                    blocker_class="contract_bug",
                )
            )
    execution_policy = _parse_execution_policy_from_text(plan_path, plan_text)
    if execution_policy.parse_error is not None:
        diagnostics.append(
            LaneIRDiagnostic(
                kind="unsupported_lane_policy",
                message=execution_policy.parse_error.detail,
                blocker_class="contract_bug",
            )
        )
    lane_index = plan_ir._parse_lane_index(plan_text)
    sections = plan_ir.parse_lane_sections(plan_text)
    if not sections:
        diagnostics.append(
            LaneIRDiagnostic(
                kind="missing_lane_sections",
                message="phase plan does not contain lane sections",
            )
        )
    lanes: list[plan_ir.PhasePlanLane] = []
    seen_lane_ids: set[str] = set()
    for lane_id, heading, body in sections:
        index_data = lane_index.get(lane_id, {})
        lane_diags, lane = plan_ir._parse_lane(
            plan_path, lane_id, heading, body, index_data, execution_policy
        )
        diagnostics.extend(lane_diags)
        if lane.lane_id in seen_lane_ids:
            diagnostics.append(
                LaneIRDiagnostic(
                    kind="duplicate_lane_id",
                    lane_id=lane.lane_id,
                    message=f"duplicate lane section {lane.lane_id}",
                )
            )
        seen_lane_ids.add(lane.lane_id)
        lanes.append(lane)
    diagnostics.extend(plan_ir.validate_lane_ir(lanes))
    return tuple(lanes), tuple(diagnostics)


def resolve_lane_placement_config(
    *,
    config_root: Path | None = None,
    seat_caps_sha256: str | None = None,
) -> tuple[sandbox_policy.PlacementClientConfig, launch_settings.LaunchSettings]:
    """Load the ``agent-harness`` placement client config and decode its ``launch`` settings."""
    caps_digest = seat_caps_sha256
    if caps_digest is None:
        from . import seat_resource_caps

        try:
            caps_digest = seat_resource_caps.caps_sha256(seat_resource_caps.load_caps())
        except Exception:
            caps_digest = sandbox_policy.SEAT_CAPS_UNAVAILABLE_SHA256
    cfg = sandbox_policy.load_placement_client_config(
        "agent-harness",
        config_root=config_root,
        seat_caps_sha256=caps_digest,
    )
    settings = launch_settings.decode_launch_settings(cfg, config_root=config_root)
    return cfg, settings


def lane_placement_mode(*, config_root: Path | None = None) -> str:
    """Return ``"disabled"`` or ``"enabled"`` from operator ``agent-harness.json``."""
    _cfg, settings = resolve_lane_placement_config(config_root=config_root)
    return settings.lane_placement


def _canonical_repository_identity(repo: Path) -> tuple[str, str]:
    """Return ``(crosswalk_ref, head_commit)`` for ``repo`` without spawning directly."""
    from .convergence.broker.live import _git_out, repository_snapshot

    snap = repository_snapshot(repo)
    crosswalk_ref = _canonical_sha256(
        {
            "schema": "CanonicalRepositoryIdentity.v1",
            "git_common_dir": str(snap.common_dir),
            "git_object_format": snap.object_format,
        }
    )
    try:
        head_commit = _git_out(repo, "rev-parse", "HEAD").strip()
    except Exception:
        head_commit = ""
    return crosswalk_ref, head_commit


def capture_lane_scheduler_context(
    *,
    repo: Path,
    roadmap: Path,
    plan: Path,
    assignment: HarnessLaneAssignment,
    work_unit_id: str,
    executor: str,
) -> tuple[dict[str, object], dict[str, str], tuple[str, ...]]:
    """Capture single-read provenance, verified dependency attempts, and immutable
    scheduler context for one writable ``lane_execute`` attempt.

    Reads ``roadmap`` and ``plan`` bytes ONCE each so provenance digests and parsed
    lane IR cannot mix revisions across reads.

    Returns ``(scheduler_context, provenance_digests, selected_neighbor_unit_ids)``.
    """
    if assignment.work_unit_kind != "lane_execute":
        raise LaneContextError("work_unit_kind_not_lane_execute")

    resolved_roadmap = roadmap if roadmap.is_absolute() else repo / roadmap
    resolved_plan = plan if plan.is_absolute() else repo / plan
    try:
        roadmap_bytes = resolved_roadmap.read_bytes()
        plan_bytes = resolved_plan.read_bytes()
    except OSError as exc:
        raise LaneContextError("provenance_source_unreadable") from exc

    roadmap_digest = _sha256_hex(roadmap_bytes)
    roadmap_text = _decode_universal_newlines(roadmap_bytes)
    phase_upper = assignment.phase.upper()
    phase_digest = _phase_sha256_from_text(roadmap_text, phase_upper)
    plan_digest = _sha256_hex(plan_bytes)
    if not phase_digest:
        raise LaneContextError("phase_block_missing")

    plan_text = _decode_universal_newlines(plan_bytes)
    parsed_lanes, plan_diagnostics = _parse_plan_lanes_from_text(resolved_plan, plan_text)
    if plan_diagnostics:
        raise LaneContextError("plan_ir_invalid")
    lane_by_id = {lane.lane_id: lane for lane in parsed_lanes}
    normalized_lane_id = plan_ir._normalize_lane_id(assignment.lane_id)
    parsed_lane = lane_by_id.get(normalized_lane_id)
    if parsed_lane is None:
        raise LaneContextError("plan_lane_missing")
    if not parsed_lane.owned_files:
        raise LaneContextError("plan_lane_readonly_or_unowned")
    derived_kind = (
        parsed_lane.execution_policy.work_unit_kind
        if parsed_lane.execution_policy and parsed_lane.execution_policy.work_unit_kind
        else ("phase_reducer" if parsed_lane.reducer_kind != "none" or not parsed_lane.owned_files else "lane_execute")
    )
    if derived_kind != "lane_execute":
        raise LaneContextError("plan_lane_work_unit_kind_not_lane_execute")

    raw_locators = assignment.owned_files
    if not raw_locators:
        raise LaneContextError("owned_files_empty")
    plan_locators = tuple(_normalize_repo_locator(p) for p in parsed_lane.owned_files)
    assign_locators = tuple(_normalize_repo_locator(p) for p in raw_locators)
    if set(assign_locators) != set(plan_locators):
        raise LaneContextError("owned_files_mismatch_plan")
    locators = tuple(sorted(set(assign_locators)))

    depends_on = frozenset(parsed_lane.depends_on)
    existing_units = load_work_unit_state(repo, roadmap=resolved_roadmap)
    selected_neighbors: list[str] = []
    if depends_on:
        for wu in existing_units.values():
            if (
                wu.identity.phase.upper() == phase_upper
                and wu.identity.lane_id in depends_on
                and wu.provenance_status == "verified"
                and wu.roadmap_sha256 == roadmap_digest
                and wu.phase_sha256 == phase_digest
                and wu.plan_sha256 == plan_digest
                and wu.work_unit_id != work_unit_id
            ):
                selected_neighbors.append(wu.work_unit_id)
    neighbor_ids = tuple(sorted(set(selected_neighbors)))

    try:
        crosswalk_ref, head_commit = _canonical_repository_identity(repo)
    except Exception as exc:
        raise LaneContextError("repository_identity_unavailable") from exc

    snapshot_ref = _canonical_sha256(
        {
            "schema": "LanePlacementSnapshotRef.v1",
            "roadmap_sha256": roadmap_digest,
            "phase_sha256": phase_digest,
            "plan_sha256": plan_digest,
            "head_commit": head_commit,
        }
    )

    obligation_digests: list[str] = []
    assignment_payload: dict[str, object] = {
        "schema": "LaneAssignmentContext.v1",
        "phase": phase_upper,
        "lane_id": assignment.lane_id,
        "work_unit_kind": assignment.work_unit_kind,
        "target_unit_ids": [work_unit_id],
        "readonly_neighbor_unit_ids": list(neighbor_ids),
        "executor": executor,
        "roadmap_sha256": roadmap_digest,
        "phase_sha256": phase_digest,
        "plan_sha256": plan_digest,
        "repo_relative_locators": list(locators),
        "snapshot_ref": snapshot_ref,
        "crosswalk_ref": crosswalk_ref,
        "obligation_definition_digests": obligation_digests,
    }
    assignment_digest = _canonical_sha256(assignment_payload)

    context_body: dict[str, object] = {
        "schema": "LaneSchedulerContext.v1",
        "phase": phase_upper,
        "lane_id": assignment.lane_id,
        "work_unit_kind": assignment.work_unit_kind,
        "executor": executor,
        "assignment_digest": assignment_digest,
        "target_unit_ids": [work_unit_id],
        "readonly_neighbor_unit_ids": list(neighbor_ids),
        "snapshot_ref": snapshot_ref,
        "crosswalk_ref": crosswalk_ref,
        "repo_relative_locators": list(locators),
        "obligation_definition_digests": obligation_digests,
        "roadmap_sha256": roadmap_digest,
        "phase_sha256": phase_digest,
        "plan_sha256": plan_digest,
    }
    context_sha256 = _canonical_sha256(context_body)
    scheduler_context = {**context_body, "context_sha256": context_sha256}
    provenance_digests = {
        "roadmap_sha256": roadmap_digest,
        "phase_sha256": phase_digest,
        "plan_sha256": plan_digest,
    }
    return scheduler_context, provenance_digests, neighbor_ids


def lane_context(
    unit: WorkUnitState,
    *,
    expected_neighbor_unit_ids: Sequence[str] | None = None,
) -> LaneContext:
    """Build the immutable :class:`LaneContext` for a verified scheduler ``WorkUnitState``.

    Refuses absent, tampered, unprovenanced, or mismatched scheduler context with
    :class:`LaneContextError`.
    """
    if not isinstance(unit, WorkUnitState):
        raise LaneContextError("unit_not_work_unit_state")
    if unit.identity.kind != "lane_execute":
        raise LaneContextError("unit_kind_not_lane_execute")
    if unit.provenance_status != "verified":
        raise LaneContextError("unit_provenance_unverified")
    if not (
        _is_hex64(unit.roadmap_sha256)
        and _is_hex64(unit.phase_sha256)
        and _is_hex64(unit.plan_sha256)
    ):
        raise LaneContextError("unit_provenance_digests_missing")

    policy = unit.policy if isinstance(unit.policy, Mapping) else None
    if not policy:
        raise LaneContextError("unit_policy_missing")

    raw_ctx = policy.get("scheduler_context")
    if not isinstance(raw_ctx, Mapping):
        raise LaneContextError("scheduler_context_missing")

    claimed_sha = raw_ctx.get("context_sha256")
    if not _is_hex64(claimed_sha):
        raise LaneContextError("scheduler_context_digest_missing")
    body = {k: v for k, v in raw_ctx.items() if k != "context_sha256"}
    if _canonical_sha256(body) != claimed_sha:
        raise LaneContextError("scheduler_context_tampered")

    if raw_ctx.get("schema") != "LaneSchedulerContext.v1":
        raise LaneContextError("scheduler_context_schema_invalid")
    if (
        raw_ctx.get("phase") != unit.identity.phase.upper()
        or raw_ctx.get("lane_id") != unit.identity.lane_id
        or raw_ctx.get("work_unit_kind") != "lane_execute"
    ):
        raise LaneContextError("scheduler_context_identity_mismatch")

    if (
        raw_ctx.get("roadmap_sha256") != unit.roadmap_sha256
        or raw_ctx.get("phase_sha256") != unit.phase_sha256
        or raw_ctx.get("plan_sha256") != unit.plan_sha256
    ):
        raise LaneContextError("scheduler_context_provenance_mismatch")

    executor = policy.get("executor")
    if not isinstance(executor, str) or raw_ctx.get("executor") != executor:
        raise LaneContextError("scheduler_context_executor_mismatch")

    target_unit_ids = raw_ctx.get("target_unit_ids")
    if not isinstance(target_unit_ids, list) or target_unit_ids != [unit.work_unit_id]:
        raise LaneContextError("scheduler_context_target_mismatch")

    neighbor_ids = raw_ctx.get("readonly_neighbor_unit_ids")
    if not isinstance(neighbor_ids, list) or not all(isinstance(x, str) and x for x in neighbor_ids):
        raise LaneContextError("scheduler_context_neighbors_invalid")
    if neighbor_ids != sorted(set(neighbor_ids)):
        raise LaneContextError("scheduler_context_neighbors_not_canonical")
    mirrored = policy.get("scheduler_selected_neighbor_unit_ids")
    if not isinstance(mirrored, list) or mirrored != neighbor_ids:
        raise LaneContextError("scheduler_selected_neighbors_mismatch")
    if expected_neighbor_unit_ids is not None:
        expected_canonical = sorted(set(expected_neighbor_unit_ids))
        if neighbor_ids != expected_canonical:
            raise LaneContextError("expected_neighbor_unit_ids_mismatch")

    # Authoritative obligation_definition_digests must be explicitly present and empty in v1.
    if "obligation_definition_digests" not in raw_ctx:
        raise LaneContextError("obligation_definition_digests_missing")
    raw_obligations = raw_ctx["obligation_definition_digests"]
    if not isinstance(raw_obligations, list) or raw_obligations != []:
        raise LaneContextError("obligation_definition_digests_invalid")

    raw_locators = raw_ctx.get("repo_relative_locators")
    if not isinstance(raw_locators, list) or not raw_locators:
        raise LaneContextError("repo_relative_locators_missing")
    if not all(isinstance(p, str) for p in raw_locators):
        raise LaneContextError("repo_relative_locators_invalid")
    locators = tuple(_normalize_repo_locator(p) for p in raw_locators)
    if list(locators) != sorted(set(locators)):
        raise LaneContextError("repo_relative_locators_not_canonical")

    assignment_json = policy.get("harness_lane_assignment")
    if not isinstance(assignment_json, Mapping):
        raise LaneContextError("harness_lane_assignment_missing")
    assigned_files = assignment_json.get("owned_files")
    if not isinstance(assigned_files, list) or not assigned_files:
        raise LaneContextError("harness_lane_assignment_owned_files_missing")
    normalized_assigned = tuple(sorted({_normalize_repo_locator(str(p)) for p in assigned_files}))
    if locators != normalized_assigned:
        raise LaneContextError("owned_files_mismatch_assignment")

    snapshot_ref = raw_ctx.get("snapshot_ref")
    crosswalk_ref = raw_ctx.get("crosswalk_ref")
    assignment_digest = raw_ctx.get("assignment_digest")
    if not (_is_hex64(snapshot_ref) and _is_hex64(crosswalk_ref) and _is_hex64(assignment_digest)):
        raise LaneContextError("scheduler_context_digests_invalid")

    expected_assignment_digest = _canonical_sha256(
        {
            "schema": "LaneAssignmentContext.v1",
            "phase": unit.identity.phase.upper(),
            "lane_id": unit.identity.lane_id,
            "work_unit_kind": "lane_execute",
            "target_unit_ids": list(target_unit_ids),
            "readonly_neighbor_unit_ids": list(neighbor_ids),
            "executor": executor,
            "roadmap_sha256": unit.roadmap_sha256,
            "phase_sha256": unit.phase_sha256,
            "plan_sha256": unit.plan_sha256,
            "repo_relative_locators": list(locators),
            "snapshot_ref": snapshot_ref,
            "crosswalk_ref": crosswalk_ref,
            "obligation_definition_digests": [],
        }
    )
    if assignment_digest != expected_assignment_digest:
        raise LaneContextError("assignment_digest_mismatch")

    try:
        units = LaneUnits(
            target_unit_ids=tuple(target_unit_ids),
            readonly_neighbor_unit_ids=tuple(neighbor_ids),
            snapshot_ref=str(snapshot_ref),
            crosswalk_ref=str(crosswalk_ref),
        )
        return LaneContext(
            assignment_digest=str(assignment_digest),
            units=units,
            repo_relative_locators=locators,
            definition_digests=(),
        )
    except ValueError as exc:
        raise LaneContextError("invalid_lane_context_record") from exc


def discover_pi_placement_endpoint(*, agent_dir: Path | None = None) -> str:
    """Discover the single enabled ``agent-harness`` endpoint from Pi subagent
    ``<agent_dir>/extensions/subagent/placement.json``.

    Opens the file with ``O_NOFOLLOW`` and verifies regular file type, version 1, and
    uniqueness; fails closed on missing, symlinked, malformed, disabled, or ambiguous config.
    """
    if agent_dir is not None:
        base_dir = Path(agent_dir)
    else:
        env_dir = os.environ.get("PI_CODING_AGENT_DIR", "").strip()
        base_dir = Path(env_dir) if env_dir else (Path.home() / ".pi" / "agent")

    parts = ("extensions", "subagent", "placement.json")
    cur = base_dir
    for seg in parts[:-1]:
        cur = cur / seg
        try:
            st_dir = os.lstat(cur)
        except OSError as exc:
            raise ValueError("pi_placement_config_missing") from exc
        if not stat.S_ISDIR(st_dir.st_mode):
            raise ValueError("pi_placement_config_unsafe")

    target_path = cur / parts[-1]
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(target_path, flags)
    except OSError as exc:
        raise ValueError("pi_placement_config_unreadable") from exc
    try:
        st_file = os.fstat(fd)
        if not stat.S_ISREG(st_file.st_mode):
            raise ValueError("pi_placement_config_not_regular_file")
        raw = os.read(fd, _MAX_PLACEMENT_JSON_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _MAX_PLACEMENT_JSON_BYTES:
        raise ValueError("pi_placement_config_too_large")
    try:
        doc = _loads_strict(raw)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("pi_placement_config_invalid_json") from exc

    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc.get("version") != 1:
        raise ValueError("pi_placement_config_version_invalid")
    endpoints = doc.get("endpoints")
    if not isinstance(endpoints, dict):
        raise ValueError("pi_placement_endpoints_invalid")

    matches: list[str] = []
    for name, entry in endpoints.items():
        if not isinstance(name, str) or name == "local" or not _ENDPOINT_NAME.fullmatch(name):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("engine") == "agent-harness" and entry.get("enabled") is True:
            matches.append(name)

    if len(matches) == 0:
        raise ValueError("pi_placement_endpoint_missing_or_disabled")
    if len(matches) > 1:
        raise ValueError("pi_placement_endpoint_ambiguous")
    return matches[0]


def _default_lifecycle(client: str, config_root: Path | None = None) -> PlacementLifecycle:
    if config_root is not None:
        return PlacementLifecycle(client, config_root=config_root)
    return PlacementLifecycle(client)


def _select_implementation_image(
    settings: launch_settings.LaunchSettings,
    target_kind: str,
    explicit_image_digest: str | None,
) -> str | None:
    if explicit_image_digest is not None:
        if settings.image_allowed("implementation", target_kind, explicit_image_digest):
            return explicit_image_digest
        return None
    matches = [
        entry.image_digest
        for entry in settings.images
        if entry.workload == "implementation" and entry.target_kind == target_kind
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _select_target_for_implementation(
    cfg: sandbox_policy.PlacementClientConfig,
) -> sandbox_policy.PlacementTargetConfig | None:
    """Match ``PlacementLifecycle._targets``: require an explicit ``seat_route['implementation']``."""
    routed_name = cfg.seat_route.get("implementation")
    if routed_name is None:
        return None
    return cfg.target(routed_name)


def _select_implementation_template(
    settings: launch_settings.LaunchSettings,
    *,
    executor: str,
    target_kind: str,
    policy_vector: str,
    image_digest: str,
) -> launch_routes.RegisteredTemplate | None:
    """Apply the live ``launch_routes.select_template`` checks for ``implementation``."""
    template_id = f"implementation.{executor}.{target_kind}.v1"
    try:
        registry = launch_routes.register_templates(settings)
        registered = registry.templates.get(template_id)
        if registered is None:
            return None
        return launch_routes.select_template(
            registry,
            launch_contract.Command(
                template_id=template_id,
                template_sha256=registered.template_sha256,
            ),
            workload="implementation",
            target_kind=target_kind,
            policy_vector=policy_vector,
            action="execution",
            result_kind="patch",
            image_digest=image_digest,
        )
    except Exception:
        return None


def _release_reservation(
    lifecycle: PlacementLifecycle,
    reservation_json: Mapping[str, object],
) -> bool:
    """Release a held reservation using wire-exact ``ReleaseRequest`` and a fresh Event."""
    req_body = {
        "schema": "placement.release.request.v1",
        "request_id": f"lane-rel-{secrets.token_hex(12)}",
        "reservation": dict(reservation_json),
        "deadline_ms": 5000,
        "caller_context": {},
    }
    try:
        rel_req = placement_contract.decode_request(
            "release", placement_contract.canonical_bytes(req_body)
        )
        rel_resp = lifecycle.release(rel_req, cancelled=threading.Event())
        return getattr(rel_resp, "state", None) == "released"
    except Exception:
        return False


def place_lane(
    unit: WorkUnitState,
    executor: str,
    *,
    cancelled: threading.Event,
    repo: Path | None = None,
    spec: object | None = None,
    dry_run: bool = False,
    log_path: Path | None = None,
    lifecycle_factory: Callable[[str], PlacementLifecycle] | None = None,
    service_factory: Callable[..., Any] | None = None,
    pi_launcher: Callable[..., Any] | None = None,
    pi_agent_dir: Path | None = None,
    expected_neighbor_unit_ids: Sequence[str] | None = None,
    config_root: Path | None = None,
    ttl_s: int = DEFAULT_LANE_TTL_S,
    timeout_seconds: int = DEFAULT_LANE_TIMEOUT_SECONDS,
    instructions_text: str | None = None,
    policy_vector: str = DEFAULT_LANE_POLICY_VECTOR,
    image_digest: str | None = None,
    pre_exec: Callable[[], Any] | None = None,
    withhold: Callable[[bytes], bool] | None = None,
    on_launch_entered: Callable[[], None] | None = None,
    lease_authority: object | None = None,
) -> LaneLaunchOutcome:
    """Place one writable ``lane_execute`` work unit through LaneExec or the Pi shim."""
    if not isinstance(unit, WorkUnitState) or unit.identity.kind != "lane_execute":
        return LaneLaunchOutcome(
            status="refused",
            route="refused",
            code="sandbox_placement_workload_unsupported",
            reason="non_lane_execute_work_unit",
            executor=executor,
        )

    if executor not in SUPPORTED_LANE_EXECUTORS:
        return LaneLaunchOutcome(
            status="refused",
            route="refused",
            code="sandbox_placement_workload_unsupported",
            reason="unsupported_lane_executor",
            executor=executor,
        )

    from .governed_review import GovernedExecutorRefused, require_executor_allowed

    try:
        # agent-harness#2051: a governed run never places a routed lane executor.
        require_executor_allowed(executor, boundary="lane_placement")
    except GovernedExecutorRefused as exc:
        return LaneLaunchOutcome(
            status="refused",
            route="refused",
            code=exc.refusal.reason,
            reason=exc.refusal.summary,
            executor=executor,
        )

    try:
        ctx = lane_context(unit, expected_neighbor_unit_ids=expected_neighbor_unit_ids)
    except LaneContextError as exc:
        return LaneLaunchOutcome(
            status="refused",
            route="refused",
            code=exc.code,
            reason=exc.reason,
            admission_diagnostic=exc.diagnostic,
            executor=executor,
        )

    bound_executor = unit.policy.get("executor") if isinstance(unit.policy, Mapping) else None
    if bound_executor != executor:
        return LaneLaunchOutcome(
            status="refused",
            route="refused",
            code="sandbox_launch_input_mismatch",
            reason="executor_binding_mismatch",
            executor=executor,
        )

    if executor == "pi":
        if spec is None:
            return LaneLaunchOutcome(
                status="refused",
                route="pi_shim",
                code="sandbox_launch_input_mismatch",
                reason="pi_launch_spec_missing",
                executor="pi",
                client="agent-toolkit",
            )
        if getattr(spec, "executor", None) != "pi":
            return LaneLaunchOutcome(
                status="refused",
                route="pi_shim",
                code="sandbox_launch_input_mismatch",
                reason="pi_launch_spec_executor_mismatch",
                executor="pi",
                client="agent-toolkit",
            )
        try:
            endpoint = discover_pi_placement_endpoint(agent_dir=pi_agent_dir)
        except ValueError as exc:
            return LaneLaunchOutcome(
                status="refused",
                route="pi_shim",
                code="sandbox_launch_refused",
                reason=str(exc),
                executor="pi",
                client="agent-toolkit",
            )
        launcher_fn = pi_launcher
        if launcher_fn is None:
            from .launcher import launch_with_spec

            launcher_fn = launch_with_spec
        if on_launch_entered is not None:
            on_launch_entered()
        pi_kwargs: dict[str, Any] = {
            "dry_run": dry_run,
            "log_path": log_path,
            "extra_env": {"PI_SANDBOX_PLACEMENT": endpoint},
        }
        if lease_authority is not None:
            import inspect

            try:
                sig = inspect.signature(launcher_fn)
                accepts_lease = (
                    "lease_authority" in sig.parameters
                    or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                )
            except (TypeError, ValueError):
                accepts_lease = False
            if accepts_lease:
                pi_kwargs["lease_authority"] = lease_authority
        result = launcher_fn(spec, **pi_kwargs)
        return LaneLaunchOutcome(
            status="dispatched",
            route="pi_shim",
            executor="pi",
            client="agent-toolkit",
            endpoint=endpoint,
            launch_result=result,
        )

    # Non-Pi writable lane (claude / codex / opencode) -> agent-harness / implementation.
    if repo is None:
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_input_mismatch",
            reason="lane_repo_missing",
            executor=executor,
            client="agent-harness",
        )
    if type(ttl_s) is not int or ttl_s < MIN_LANE_TTL_S or ttl_s > MAX_LANE_TTL_S:
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_input_mismatch",
            reason="lane_ttl_out_of_range",
            executor=executor,
            client="agent-harness",
        )
    if (
        type(timeout_seconds) is not int
        or timeout_seconds < 1
        or timeout_seconds > MAX_LANE_TIMEOUT_SECONDS
    ):
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_input_mismatch",
            reason="lane_timeout_invalid",
            executor=executor,
            client="agent-harness",
        )

    expected_providers = LANE_EXECUTOR_PROVIDERS[executor]
    try:
        lifecycle = (
            lifecycle_factory("agent-harness")
            if lifecycle_factory is not None
            else _default_lifecycle("agent-harness", config_root=config_root)
        )
        cfg_before = lifecycle.config()
        settings_before = launch_settings.decode_launch_settings(
            cfg_before, config_root=getattr(lifecycle, "config_root", config_root)
        )
    except (sandbox_policy.PlacementConfigError, LifecycleError):
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_input_mismatch",
            reason="placement_config_invalid",
            executor=executor,
            client="agent-harness",
        )

    if settings_before.lane_placement != "enabled":
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_route_disabled",
            reason="lane_placement_disabled",
            executor=executor,
            client="agent-harness",
        )

    routed_target = _select_target_for_implementation(cfg_before)
    if routed_target is None:
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_placement_workload_unsupported",
            reason="no_implementation_target_configured",
            executor=executor,
            client="agent-harness",
        )
    target_kind_hint = routed_target.kind

    selected_image = _select_implementation_image(settings_before, target_kind_hint, image_digest)
    if selected_image is None:
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_image_refused",
            reason="implementation_image_unallowlisted",
            executor=executor,
            client="agent-harness",
        )

    if dry_run:
        # Read-only validation only: never reserve capacity or call launch_lane on dry_run.
        route_code = launch_routes.route_refusal(
            settings_before,
            client="agent-harness",
            workload="implementation",
            action="execution",
            result_kind="patch",
            target_kind=target_kind_hint,
        )
        if route_code is not None:
            return LaneLaunchOutcome(
                status="refused",
                route="laneexec",
                code=route_code,
                reason="route_refused",
                executor=executor,
                client="agent-harness",
            )
        for provider_name in expected_providers:
            provider = cfg_before.providers.get(provider_name)
            if (
                provider is None
                or "implementation" not in provider.workloads
                or policy_vector not in provider.policy_vectors
            ):
                return LaneLaunchOutcome(
                    status="refused",
                    route="laneexec",
                    code="sandbox_placement_provider_refused",
                    reason="provider_policy_vector_refused",
                    executor=executor,
                    client="agent-harness",
                )
        if target_kind_hint == "openshell" and not (
            set(expected_providers) <= routed_target.probe_receipt_providers
        ):
            return LaneLaunchOutcome(
                status="refused",
                route="laneexec",
                code="sandbox_placement_provider_refused",
                reason="openshell_probe_receipt_missing",
                executor=executor,
                client="agent-harness",
            )
        registered = _select_implementation_template(
            settings_before,
            executor=executor,
            target_kind=target_kind_hint,
            policy_vector=policy_vector,
            image_digest=selected_image,
        )
        if registered is None:
            return LaneLaunchOutcome(
                status="refused",
                route="laneexec",
                code=launch_routes.TEMPLATE_CODE,
                reason="template_refused",
                executor=executor,
                client="agent-harness",
            )
        maximum: int | None = None
        if target_kind_hint == "openshell":
            backend = None
            if routed_target.root is not None:
                try:
                    backend = lifecycle.backend_for(routed_target.root)
                except Exception:
                    backend = None
            if backend is None:
                return LaneLaunchOutcome(
                    status="refused",
                    route="laneexec",
                    code="sandbox_launch_lifetime_unbounded",
                    reason="openshell_backend_unavailable",
                    executor=executor,
                    client="agent-harness",
                )
            try:
                maximum = backend.declaration().max_lifetime_s
            except Exception:
                return LaneLaunchOutcome(
                    status="refused",
                    route="laneexec",
                    code="sandbox_launch_lifetime_unbounded",
                    reason="openshell_max_lifetime_unavailable",
                    executor=executor,
                    client="agent-harness",
                )
        if not launch_lifetime.budget_permits(
            ttl_s=ttl_s,
            maximum=maximum,
            snapshot_s=settings_before.snapshot_budget_s,
            timeout_s=timeout_seconds,
            return_s=settings_before.return_budget_s,
            template_timeout=registered.record["max_timeout_seconds"],
        ):
            return LaneLaunchOutcome(
                status="refused",
                route="laneexec",
                code="sandbox_launch_lifetime_unbounded",
                reason="lane_lifetime_budget_unbounded",
                executor=executor,
                client="agent-harness",
            )
        if instructions_text and len(instructions_text.encode("utf-8")) > _MAX_INLINE_INSTRUCTIONS_BYTES:
            return LaneLaunchOutcome(
                status="refused",
                route="laneexec",
                code="sandbox_launch_input_mismatch",
                reason="instructions_exceed_inline_limit",
                executor=executor,
                client="agent-harness",
            )
        return LaneLaunchOutcome(
            status="dispatched",
            route="laneexec",
            reason="dry_run",
            executor=executor,
            client="agent-harness",
            released=None,
        )

    reserve_body = {
        "schema": "placement.reserve.request.v1",
        "request_id": f"lane-rsv-{secrets.token_hex(12)}",
        "workload": "implementation",
        "ttl_s": ttl_s,
        "image_digest": selected_image,
        "policy_vector": policy_vector,
        "providers": list(expected_providers),
        "deadline_ms": 5000,
        "caller_context": {
            "phase": unit.identity.phase.upper(),
            "lane_id": unit.identity.lane_id,
            "work_unit_id": unit.work_unit_id,
            "executor": executor,
        },
    }
    try:
        reserve_req = placement_contract.decode_request(
            "reserve", placement_contract.canonical_bytes(reserve_body)
        )
        reserve_resp = lifecycle.reserve(reserve_req, cancelled=cancelled)
    except (placement_contract.ProtocolError, LifecycleError) as exc:
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code="sandbox_launch_refused",
            reason=str(getattr(exc, "code", "reserve_failed")),
            executor=executor,
            client="agent-harness",
        )

    if reserve_resp.outcome != "admitted" or reserve_resp.reservation is None:
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code=reserve_resp.code or "sandbox_launch_refused",
            reason=f"reserve_{reserve_resp.outcome}",
            executor=executor,
            client="agent-harness",
        )

    reservation = reserve_resp.reservation
    reservation_json = reservation.to_json()

    def _refuse_and_release(
        code: str,
        *,
        reason: str | None = None,
        admission_diagnostic: str | None = None,
        request_id: str | None = None,
        launch_response: object | None = None,
    ) -> LaneLaunchOutcome:
        released = _release_reservation(lifecycle, reservation_json)
        return LaneLaunchOutcome(
            status="refused",
            route="laneexec",
            code=code,
            reason=reason,
            admission_diagnostic=admission_diagnostic,
            executor=executor,
            client="agent-harness",
            reservation_id=reservation.reservation_id,
            request_id=request_id,
            released=released,
            launch_response=launch_response,
        )

    # Post-reserve drift check & request preparation: release held reservation on any pre-launch error.
    try:
        try:
            cfg_after = lifecycle.config()
            settings_after = launch_settings.decode_launch_settings(
                cfg_after, config_root=getattr(lifecycle, "config_root", config_root)
            )
        except (sandbox_policy.PlacementConfigError, LifecycleError):
            return _refuse_and_release("sandbox_launch_input_mismatch", reason="config_drift_invalid")

        if (
            cfg_after.canonical != cfg_before.canonical
            or cfg_after.config_sha256 != reservation.config_sha256
            or settings_after.lane_placement != "enabled"
            or unit.policy.get("executor") != executor
            or set(reservation.providers) != set(expected_providers)
            or reservation.workload != "implementation"
        ):
            return _refuse_and_release("sandbox_launch_input_mismatch", reason="post_reserve_drift")

        # Select executor-bound template: implementation.<executor>.<target.kind>.v1
        template_id = f"implementation.{executor}.{reservation.target.kind}.v1"
        registered = _select_implementation_template(
            settings_after,
            executor=executor,
            target_kind=reservation.target.kind,
            policy_vector=policy_vector,
            image_digest=selected_image,
        )
        if registered is None:
            return _refuse_and_release(launch_routes.TEMPLATE_CODE, reason="template_refused")

        if instructions_text:
            encoded_bytes = instructions_text.encode("utf-8")
            if len(encoded_bytes) > _MAX_INLINE_INSTRUCTIONS_BYTES:
                return _refuse_and_release(
                    "sandbox_launch_input_mismatch", reason="instructions_exceed_inline_limit"
                )
            instructions_wire: dict[str, object] = {
                "source": "inline",
                "base64": base64.b64encode(encoded_bytes).decode("ascii"),
            }
        else:
            instructions_wire = {"source": "none"}

        launch_request_id = f"lane-req-{secrets.token_hex(12)}"
        launch_body = {
            "schema": "placement.launch.request.v1",
            "request_id": launch_request_id,
            "reservation": reservation_json,
            "workload": "implementation",
            "image_digest": selected_image,
            "policy_vector": policy_vector,
            "providers": list(expected_providers),
            "command": {
                "template_id": template_id,
                "template_sha256": registered.template_sha256,
            },
            "action": "execution",
            "result_kind": "patch",
            "snapshot": {
                "root": str(repo.resolve()),
                "mode": "git",
                "masks": [],
                "mask_dirs": [],
                "cwd": ".",
            },
            "instructions": instructions_wire,
            "seed": None,
            "paths": None,
            "timeout_seconds": timeout_seconds,
            "caller_context": {
                "phase": unit.identity.phase.upper(),
                "lane_id": unit.identity.lane_id,
                "work_unit_id": unit.work_unit_id,
                "executor": executor,
            },
        }
        try:
            launch_req = launch_contract.decode_launch_request(
                "launch", placement_contract.canonical_bytes(launch_body)
            )
        except placement_contract.ProtocolError as exc:
            return _refuse_and_release(
                "sandbox_launch_input_mismatch",
                reason=f"launch_request_invalid_{exc.code}",
                request_id=launch_request_id,
            )

        try:
            svc = (
                service_factory("agent-harness", config=cfg_after, lifecycle=lifecycle)
                if service_factory is not None
                else build_launch_service("agent-harness", config=cfg_after, lifecycle=lifecycle)
            )
        except Exception:
            return _refuse_and_release(
                "sandbox_launch_refused",
                reason="launch_service_construction_failed",
                request_id=launch_request_id,
            )
    except Exception:
        _release_reservation(lifecycle, reservation_json)
        raise

    if on_launch_entered is not None:
        on_launch_entered()

    resp = svc.launch_lane(
        launch_req,
        lane_context=ctx,
        cancelled=cancelled,
        pre_exec=pre_exec,
        withhold=withhold,
    )
    if resp.state == "refused":
        return _refuse_and_release(
            resp.code or "sandbox_launch_refused",
            reason=resp.snapshot_reason or resp.seed_reason or resp.code,
            admission_diagnostic=resp.admission_diagnostic,
            request_id=resp.request_id,
            launch_response=resp,
        )
    if resp.state == "uncertain":
        # Do NOT falsely claim the worker stopped; preserve attempt identity & paths for reconciliation.
        return LaneLaunchOutcome(
            status="uncertain",
            route="laneexec",
            code=resp.code,
            reason="launch_uncertain",
            admission_diagnostic=resp.admission_diagnostic,
            executor=executor,
            client="agent-harness",
            reservation_id=reservation.reservation_id,
            request_id=resp.request_id,
            attempt_id=resp.attempt_id,
            scratch_path=resp.scratch_path,
            tree_path=resp.tree_path,
            released=False,
            launch_response=resp,
        )
    released = _release_reservation(lifecycle, reservation_json)
    term = getattr(resp, "termination", None)
    term_reason = getattr(term, "reason", None)
    worker_invocations = getattr(resp, "worker_invocations", None)
    if (
        term_reason in {"failed_to_start", "timed_out", "cancelled"}
        or worker_invocations == 0
        or resp.code is not None
    ):
        failure_reason = term_reason or resp.code or "launch_failed"
        failure_code = resp.code or f"sandbox_launch_{failure_reason}"
        return LaneLaunchOutcome(
            status="failed",
            route="laneexec",
            code=failure_code,
            reason=failure_reason,
            admission_diagnostic=resp.admission_diagnostic,
            executor=executor,
            client="agent-harness",
            reservation_id=reservation.reservation_id,
            request_id=resp.request_id,
            attempt_id=resp.attempt_id,
            scratch_path=resp.scratch_path,
            tree_path=resp.tree_path,
            released=released,
            launch_response=resp,
        )
    return LaneLaunchOutcome(
        status="dispatched",
        route="laneexec",
        code=resp.code,
        executor=executor,
        client="agent-harness",
        reservation_id=reservation.reservation_id,
        request_id=resp.request_id,
        attempt_id=resp.attempt_id,
        scratch_path=resp.scratch_path,
        tree_path=resp.tree_path,
        released=released,
        launch_response=resp,
    )
