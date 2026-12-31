from __future__ import annotations

import re
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .classifier import classify_all
from .closeout_classifier import classify_unowned_path
from .discovery import (
    PLAN_RE,
    _phase_manifest_disabled,
    _phase_manifest_entries,
    find_plan_artifact,
    manifest_plan_artifact,
    parse_automation_status,
    plan_matches_roadmap,
    plan_metadata,
    roadmap_repo_relative_path,
)
from .events import read_events
from .handoff import push_failed
from .pi_plan_publication import PendingPublication, Publication, require_settled
from .models import (
    BLOCKER_CLASSES,
    EPOCH_UTC_ISO,
    STICKY_BLOCKER_CLASSES,
    WORK_UNIT_STATUSES,
    StateSnapshot,
    WorkUnitIdentity,
    WorkUnitState,
    utc_now,
)
from .pipeline_adapter.branch_ops import REFUSE_DEFAULT_BRANCH_COMMIT_PREFIX
from .runtime_paths import normalize_roadmap_path, roadmap_paths_match, work_unit_roadmap_matches
from .provenance import (
    file_sha256,
    phase_provenance_map,
    phase_sha256,
    provenance_mismatch_reason,
    roadmap_sha256,
    snapshot_provenance,
    status_provenance_matches,
    work_unit_provenance_status,
)
from .state import load_state


RECONCILE_EVENT_STATUSES = {
    "complete",
    "blocked",
    "unknown",
    "executed",
    "awaiting_phase_closeout",
    "executing",
    "planned",
    "unplanned",
}

# Diagnostic-only ledger actions: they record that something happened and carry no phase
# state, so reconciliation and its latest-event recovery scans never read them.
DIAGNOSTIC_EVENT_ACTIONS = frozenset({"jevdrill_acceptance_hook_failed", "run_scratch_resolved", "held_commit_released"})

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_WORK_UNIT_STATUS_RANK: dict[str, int] = {
    "planned": 0,
    "pending": 1,
    "running": 2,
    "awaiting-closeout": 3,
    "blocked": 4,
    "skipped": 4,
    "complete": 4,
    "superseded": 5,
}
_WORK_UNIT_STAGE_LAUNCH = 0
_WORK_UNIT_STAGE_CLOSEOUT = 1
_WORK_UNIT_STAGE_SUPERSEDE = 2


def _is_work_unit_event(raw_event: object) -> bool:
    if not isinstance(raw_event, dict):
        return False
    return raw_event.get("event_kind") == "work_unit" or raw_event.get("action") == "work_unit"


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timestamp_sort_key(raw: object) -> tuple[int, datetime]:
    parsed = _parse_iso_utc(raw)
    if parsed is None:
        return (0, _EPOCH_UTC)
    return (1, parsed)


def _work_unit_status_stage(status: str) -> int:
    if status == "superseded":
        return _WORK_UNIT_STAGE_SUPERSEDE
    if status in {"complete", "blocked", "skipped"}:
        return _WORK_UNIT_STAGE_CLOSEOUT
    return _WORK_UNIT_STAGE_LAUNCH


def _work_unit_event_stage(event_type: str, status: str) -> int:
    if event_type == "supersede" or status == "superseded":
        return _WORK_UNIT_STAGE_SUPERSEDE
    if event_type == "closeout" or status in {"complete", "blocked", "skipped"}:
        return _WORK_UNIT_STAGE_CLOSEOUT
    return _WORK_UNIT_STAGE_LAUNCH


def _non_empty_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _find_phase_plan_for_work_unit_provenance(
    repo: Path,
    phase: str,
    roadmap: Path,
) -> Path | None:
    """Locate the phase plan file for work-unit provenance checks.

    Uses ``find_plan_artifact`` first; if an unrelated phase edit bumped the whole-roadmap
    ``roadmap_sha256`` frontmatter check while this phase's own block and plan file are
    unchanged, mirrors manifest, exact-filename, and glob discovery while verifying
    ``(phase_loop_plan_version, roadmap, phase)`` frontmatter on disk so terminal work
    units still compare against the real plan bytes (failing closed if deleted or edited).
    """
    direct = find_plan_artifact(repo, phase, roadmap=roadmap)
    if direct is not None:
        return direct
    phase_upper = phase.upper()
    expected_roadmap_rel = roadmap_repo_relative_path(repo, roadmap)

    def _frontmatter_matches(candidate: Path) -> bool:
        meta = plan_metadata(candidate)
        return (
            meta.get("phase_loop_plan_version") == "1"
            and meta.get("phase", "").upper() == phase_upper
            and meta.get("roadmap") == expected_roadmap_rel
        )

    if not _phase_manifest_disabled():
        manifest_candidates: list[tuple[object, Path]] = []
        for entry in _phase_manifest_entries(repo):
            if str(entry.phase_alias or "").upper() != phase_upper:
                continue
            if entry.status == "orphaned":
                continue
            roadmap_ref = entry.roadmap_ref.file if entry.roadmap_ref else None
            if roadmap_ref != expected_roadmap_rel:
                continue
            plan_candidate = repo / entry.file
            if not plan_candidate.is_file():
                return None
            if _frontmatter_matches(plan_candidate):
                manifest_candidates.append((entry.updated_at, plan_candidate.resolve()))
        if manifest_candidates:
            manifest_candidates.sort(key=lambda item: str(item[0]))
            return manifest_candidates[-1][1]

    m = re.fullmatch(r"phase-plans-(v[\w.-]+)\.md", roadmap.name)
    if m:
        version = m.group(1)
        expected = repo / "plans" / f"phase-plan-{version}-{phase}.md"
        if expected.is_file() and _frontmatter_matches(expected):
            return expected.resolve()

    plans_dir = repo / "plans"
    if not plans_dir.is_dir():
        return None
    for candidate in sorted(plans_dir.glob("phase-plan-v*-*.md")):
        if _frontmatter_matches(candidate):
            return candidate.resolve()
    return None


def _reconcile_work_units(
    repo: Path,
    roadmap: Path,
    snapshot: StateSnapshot | None,
    matching_work_unit_events: list[dict],
    *,
    same_roadmap: bool,
    current_roadmap_sha: str,
    current_phase_sha: dict[str, str],
    ledger_warnings: list[dict],
) -> tuple[dict[str, dict], dict | None]:
    """Preserve validated typed work units and fold genuine append-only work-unit events.

    Enforces ``work_unit_provenance_status`` identically to scheduling selectors so stale
    attempts from edited phases/plans are rejected fail-closed, while legacy records
    lacking per-unit digests remain visible without promoting simulated previews or
    inferring lane completion from phase prose.
    """
    plan_sha_cache: dict[str, str | None] = {}

    def _current_plan_sha(phase_alias: str) -> str | None:
        key = phase_alias.upper()
        if key not in plan_sha_cache:
            plan_path = _find_phase_plan_for_work_unit_provenance(repo, key, roadmap)
            plan_sha_cache[key] = file_sha256(plan_path)
        return plan_sha_cache[key]

    snapshot_records: dict[str, WorkUnitState] = {}
    snapshot_latest_id: str | None = None
    if snapshot is not None and same_roadmap:
        for _key, raw_value in snapshot.work_units.items():
            if not isinstance(raw_value, dict):
                continue
            try:
                rec = WorkUnitState.from_json(raw_value, default_timestamp=EPOCH_UTC_ISO)
            except (KeyError, TypeError, ValueError):
                continue
            phase_key = rec.identity.phase.upper()
            snap_phase_sha = snapshot.phase_sha256.get(phase_key) if isinstance(snapshot.phase_sha256, dict) else None
            accepted, prov_detail = work_unit_provenance_status(
                status=rec.status,
                entry_roadmap_sha=rec.roadmap_sha256,
                entry_phase_sha=rec.phase_sha256,
                entry_plan_sha=rec.plan_sha256,
                snapshot_phase_sha=snap_phase_sha,
                current_roadmap_sha=current_roadmap_sha,
                current_phase_sha=current_phase_sha.get(phase_key),
                current_plan_sha=_current_plan_sha(phase_key),
            )
            if not accepted:
                ledger_warnings.append(
                    _ledger_warning(
                        "work_unit",
                        phase_key,
                        rec.status,
                        f"work_unit_provenance_mismatch:{prov_detail}",
                    )
                )
                continue
            if prov_detail == "verified" and rec.provenance_status is None:
                rec = replace(rec, provenance_status="verified")
            elif prov_detail == "legacy_unprovenanced" and rec.provenance_status is None:
                rec = replace(rec, provenance_status="legacy_unprovenanced")
            snapshot_records[rec.work_unit_id] = rec
        if isinstance(snapshot.latest_work_unit, dict):
            try:
                latest_rec = WorkUnitState.from_json(
                    snapshot.latest_work_unit,
                    default_timestamp=EPOCH_UTC_ISO,
                )
            except (KeyError, TypeError, ValueError):
                latest_rec = None
            if latest_rec is not None and latest_rec.work_unit_id in snapshot_records:
                snapshot_latest_id = latest_rec.work_unit_id

    # Fold genuine append-only work-unit events in ledger order with stage precedence.
    event_folded: dict[str, dict[str, object]] = {}
    for order_idx, raw_event in enumerate(matching_work_unit_events):
        if not isinstance(raw_event, dict):
            continue
        wu_payload = raw_event.get("work_unit")
        if not isinstance(wu_payload, dict):
            meta = raw_event.get("metadata")
            wu_payload = meta.get("work_unit") if isinstance(meta, dict) else None
        if not isinstance(wu_payload, dict):
            continue
        try:
            identity = WorkUnitIdentity.from_json(wu_payload)
        except (KeyError, TypeError, ValueError):
            continue
        status = str(wu_payload.get("status") or raw_event.get("status") or "")
        if status not in WORK_UNIT_STATUSES:
            continue
        phase_key = identity.phase.upper()
        ev_roadmap_sha = _non_empty_str(raw_event.get("roadmap_sha256")) or _non_empty_str(wu_payload.get("roadmap_sha256"))
        ev_phase_sha = _non_empty_str(raw_event.get("phase_sha256")) or _non_empty_str(wu_payload.get("phase_sha256"))
        ev_plan_sha = _non_empty_str(raw_event.get("plan_sha256")) or _non_empty_str(wu_payload.get("plan_sha256"))

        wu_id = identity.work_unit_id
        acc = event_folded.get(wu_id)
        prior_state: WorkUnitState | None = acc["state"] if acc is not None else None  # type: ignore[assignment]
        effective_ev_roadmap = ev_roadmap_sha or (prior_state.roadmap_sha256 if prior_state else None)
        effective_ev_phase = ev_phase_sha or (prior_state.phase_sha256 if prior_state else None)
        effective_ev_plan = ev_plan_sha or (prior_state.plan_sha256 if prior_state else None)

        accepted, prov_detail = work_unit_provenance_status(
            status=status,
            entry_roadmap_sha=effective_ev_roadmap,
            entry_phase_sha=effective_ev_phase,
            entry_plan_sha=effective_ev_plan,
            current_roadmap_sha=current_roadmap_sha,
            current_phase_sha=current_phase_sha.get(phase_key),
            current_plan_sha=_current_plan_sha(phase_key),
        )
        if not accepted:
            ledger_warnings.append(
                _ledger_warning(
                    "work_unit",
                    phase_key,
                    status,
                    f"work_unit_provenance_mismatch:{prov_detail}",
                )
            )
            continue

        event_type = str(raw_event.get("event_type") or "status")
        ev_stage = _work_unit_event_stage(event_type, status)
        raw_ts = raw_event.get("timestamp") or wu_payload.get("updated_at")
        parsed_ts = _parse_iso_utc(raw_ts)
        if parsed_ts is not None:
            event_ts = str(raw_ts).strip()
        elif prior_state is not None:
            event_ts = prior_state.updated_at
        else:
            event_ts = EPOCH_UTC_ISO

        launch_meta = wu_payload.get("launch_metadata")
        launch_policy = (
            dict(launch_meta["policy"])
            if isinstance(launch_meta, dict) and isinstance(launch_meta.get("policy"), dict)
            else {}
        )
        direct_policy = dict(wu_payload["policy"]) if isinstance(wu_payload.get("policy"), dict) else {}
        ev_policy = direct_policy or launch_policy
        raw_artifacts = wu_payload.get("artifacts")
        if not isinstance(raw_artifacts, dict) and isinstance(launch_meta, dict):
            raw_artifacts = launch_meta.get("artifacts")
        ev_artifacts = (
            {str(k): str(v) for k, v in raw_artifacts.items() if _non_empty_str(v) is not None}
            if isinstance(raw_artifacts, dict)
            else {}
        )
        ev_heartbeat = _non_empty_str(wu_payload.get("heartbeat_path"))
        ev_terminal = _non_empty_str(wu_payload.get("terminal_summary_path"))
        if ev_heartbeat and "heartbeat" not in ev_artifacts:
            ev_artifacts["heartbeat"] = ev_heartbeat
        if ev_terminal and "terminal" not in ev_artifacts:
            ev_artifacts["terminal"] = ev_terminal
        if ev_heartbeat is None:
            ev_heartbeat = _non_empty_str(ev_artifacts.get("heartbeat"))
        if ev_terminal is None:
            ev_terminal = _non_empty_str(ev_artifacts.get("terminal"))
        ev_retry_of = _non_empty_str(wu_payload.get("retry_of"))
        ev_superseded_by = _non_empty_str(wu_payload.get("superseded_by"))
        has_closeout_key = "closeout_summary" in wu_payload and isinstance(wu_payload.get("closeout_summary"), dict)
        ev_closeout = dict(wu_payload["closeout_summary"]) if has_closeout_key else None
        ev_blocker = dict(wu_payload["blocker"]) if isinstance(wu_payload.get("blocker"), dict) else None

        if acc is None:
            created_raw = wu_payload.get("created_at")
            created_at = str(created_raw).strip() if _parse_iso_utc(created_raw) is not None else event_ts
            if event_type == "closeout":
                blocker = ev_blocker
                human_req = (
                    bool(ev_blocker.get("human_required", wu_payload.get("human_required", False)))
                    if ev_blocker is not None
                    else bool(wu_payload.get("human_required", False))
                )
            elif ev_blocker is not None:
                blocker = ev_blocker
                human_req = bool(ev_blocker.get("human_required", wu_payload.get("human_required", False)))
            else:
                blocker = None
                human_req = bool(wu_payload.get("human_required", False))
            state = WorkUnitState(
                identity=identity,
                status=status,
                created_at=created_at,
                updated_at=event_ts,
                policy=ev_policy,
                artifacts=ev_artifacts,
                heartbeat_path=ev_heartbeat,
                terminal_summary_path=ev_terminal,
                closeout_summary=ev_closeout if ev_closeout is not None else {},
                retry_of=ev_retry_of,
                superseded_by=ev_superseded_by,
                blocker=blocker,
                human_required=human_req,
                roadmap_sha256=effective_ev_roadmap,
                phase_sha256=effective_ev_phase,
                plan_sha256=effective_ev_plan,
                provenance_status="verified" if prov_detail == "verified" else None,
            )
            event_folded[wu_id] = {
                "state": state,
                "max_stage": ev_stage,
                "last_event_type": event_type,
                "last_order": order_idx,
                "has_explicit_closeout_summary": has_closeout_key,
                "prov_detail": prov_detail,
            }
            continue

        acc_max_stage = int(acc["max_stage"])  # type: ignore[arg-type]
        assert prior_state is not None
        if ev_stage < acc_max_stage:
            # Delayed earlier-stage event (e.g., launch arriving after closeout/supersede):
            # never regress lifecycle state; backfill only missing launch-only metadata.
            merged_created = prior_state.created_at
            if parsed_ts is not None and (
                _parse_iso_utc(prior_state.created_at) is None
                or parsed_ts < _parse_iso_utc(prior_state.created_at)  # type: ignore[operator]
            ):
                merged_created = event_ts
            merged_artifacts = {**ev_artifacts, **prior_state.artifacts}
            updated = replace(
                prior_state,
                created_at=merged_created,
                policy=prior_state.policy or ev_policy,
                artifacts=merged_artifacts,
                heartbeat_path=prior_state.heartbeat_path or ev_heartbeat,
                terminal_summary_path=prior_state.terminal_summary_path or ev_terminal,
                retry_of=prior_state.retry_of or ev_retry_of,
                roadmap_sha256=prior_state.roadmap_sha256 or ev_roadmap_sha,
                phase_sha256=prior_state.phase_sha256 or ev_phase_sha,
                plan_sha256=prior_state.plan_sha256 or ev_plan_sha,
                provenance_status=(
                    "verified"
                    if prov_detail == "verified" and prior_state.provenance_status is None
                    else prior_state.provenance_status
                ),
            )
            acc["state"] = updated
            if prov_detail == "verified":
                acc["prov_detail"] = "verified"
            continue

        # ev_stage >= acc_max_stage: apply exact writer semantics by event_type.
        merged_policy = ev_policy if ev_policy else prior_state.policy
        merged_artifacts = {**prior_state.artifacts, **ev_artifacts}
        merged_heartbeat = ev_heartbeat or prior_state.heartbeat_path
        merged_terminal = ev_terminal or prior_state.terminal_summary_path
        merged_retry_of = ev_retry_of or prior_state.retry_of
        merged_superseded_by = ev_superseded_by or prior_state.superseded_by
        merged_closeout = prior_state.closeout_summary
        has_explicit_summary = bool(acc["has_explicit_closeout_summary"])

        if event_type == "closeout":
            if has_closeout_key and ev_closeout is not None:
                merged_closeout = ev_closeout
                has_explicit_summary = True
            if ev_blocker is not None:
                merged_blocker = ev_blocker
                merged_human_req = bool(ev_blocker.get("human_required", wu_payload.get("human_required", False)))
            else:
                merged_blocker = None
                merged_human_req = bool(wu_payload.get("human_required", False))
        elif event_type == "supersede":
            merged_blocker = prior_state.blocker
            merged_human_req = prior_state.human_required
        elif event_type == "launch":
            if has_closeout_key and ev_closeout:
                merged_closeout = ev_closeout
                has_explicit_summary = True
            if ev_blocker is not None:
                merged_blocker = ev_blocker
                merged_human_req = bool(ev_blocker.get("human_required", wu_payload.get("human_required", False)))
            else:
                merged_blocker = None
                merged_human_req = False
        else:
            if has_closeout_key and ev_closeout is not None:
                merged_closeout = ev_closeout
                has_explicit_summary = True
            if ev_blocker is not None:
                merged_blocker = ev_blocker
                merged_human_req = bool(ev_blocker.get("human_required", wu_payload.get("human_required", False)))
            elif status in {"complete", "skipped"}:
                merged_blocker = None
                merged_human_req = False
            else:
                merged_blocker = prior_state.blocker
                merged_human_req = prior_state.human_required

        updated = replace(
            prior_state,
            status=status,
            updated_at=event_ts,
            policy=merged_policy,
            artifacts=merged_artifacts,
            heartbeat_path=merged_heartbeat,
            terminal_summary_path=merged_terminal,
            closeout_summary=merged_closeout,
            retry_of=merged_retry_of,
            superseded_by=merged_superseded_by,
            blocker=merged_blocker,
            human_required=merged_human_req,
            roadmap_sha256=effective_ev_roadmap,
            phase_sha256=effective_ev_phase,
            plan_sha256=effective_ev_plan,
            provenance_status="verified" if prov_detail == "verified" else prior_state.provenance_status,
        )
        acc["state"] = updated
        acc["max_stage"] = max(acc_max_stage, ev_stage)
        acc["last_event_type"] = event_type
        acc["last_order"] = order_idx
        acc["has_explicit_closeout_summary"] = has_explicit_summary
        if prov_detail == "verified":
            acc["prov_detail"] = "verified"

    # Merge snapshot_records and event_folded cleanly per work_unit_id.
    reconciled_states: dict[str, WorkUnitState] = {}
    meta_for_latest: dict[str, tuple[bool, int, int]] = {}
    ordered_ids = list(dict.fromkeys([*snapshot_records.keys(), *event_folded.keys()]))
    for insertion_idx, wu_id in enumerate(ordered_ids):
        snap_rec = snapshot_records.get(wu_id)
        ev_entry = event_folded.get(wu_id)
        if snap_rec is not None and ev_entry is None:
            reconciled_states[wu_id] = snap_rec
            meta_for_latest[wu_id] = (False, -1, insertion_idx)
            continue
        if snap_rec is None and ev_entry is not None:
            ev_rec: WorkUnitState = ev_entry["state"]  # type: ignore[assignment]
            ev_prov = str(ev_entry["prov_detail"])
            if ev_prov == "legacy_unprovenanced":
                ev_rec = replace(ev_rec, provenance_status="legacy_unprovenanced")
            reconciled_states[wu_id] = ev_rec
            meta_for_latest[wu_id] = (True, int(ev_entry["last_order"]), insertion_idx)  # type: ignore[arg-type]
            continue

        assert snap_rec is not None and ev_entry is not None
        ev_rec = ev_entry["state"]  # type: ignore[assignment]
        ev_max_stage = int(ev_entry["max_stage"])  # type: ignore[arg-type]
        ev_last_type = str(ev_entry["last_event_type"])
        ev_order = int(ev_entry["last_order"])  # type: ignore[arg-type]
        ev_has_summary = bool(ev_entry["has_explicit_closeout_summary"])

        lifecycle_matches = (
            ev_rec.status == snap_rec.status
            and ev_rec.superseded_by == snap_rec.superseded_by
            and ev_rec.blocker == snap_rec.blocker
            and ev_rec.human_required == snap_rec.human_required
            and (not ev_has_summary or ev_rec.closeout_summary == snap_rec.closeout_summary)
        )
        if lifecycle_matches:
            merged = snap_rec
            if (
                ev_rec.provenance_status == "verified"
                and snap_rec.provenance_status in {None, "legacy_unprovenanced"}
                and (snap_rec.phase_sha256 is None or snap_rec.plan_sha256 is None)
            ):
                merged = replace(
                    snap_rec,
                    roadmap_sha256=snap_rec.roadmap_sha256 or ev_rec.roadmap_sha256,
                    phase_sha256=snap_rec.phase_sha256 or ev_rec.phase_sha256,
                    plan_sha256=snap_rec.plan_sha256 or ev_rec.plan_sha256,
                    provenance_status="verified",
                )
            reconciled_states[wu_id] = merged
            meta_for_latest[wu_id] = (False, ev_order, insertion_idx)
            continue

        snap_stage = _work_unit_status_stage(snap_rec.status)
        if snap_stage > ev_max_stage:
            # Snapshot is already at a strictly later lifecycle stage than the ledger:
            # delayed earlier-stage event append cannot regress snapshot state.
            reconciled_states[wu_id] = snap_rec
            meta_for_latest[wu_id] = (False, ev_order, insertion_idx)
            continue

        ev_ts_key = _timestamp_sort_key(ev_rec.updated_at)
        snap_ts_key = _timestamp_sort_key(snap_rec.updated_at)
        should_advance = ev_ts_key > snap_ts_key or (
            ev_ts_key == snap_ts_key
            and (
                ev_last_type in {"closeout", "supersede"}
                or ev_max_stage > snap_stage
                or _WORK_UNIT_STATUS_RANK.get(ev_rec.status, 0) > _WORK_UNIT_STATUS_RANK.get(snap_rec.status, 0)
            )
        )
        if should_advance:
            merged_closeout = ev_rec.closeout_summary if ev_has_summary else snap_rec.closeout_summary
            ev_prov_detail = str(ev_entry["prov_detail"])
            merged_prov_status = (
                "verified"
                if ev_rec.provenance_status == "verified"
                else (
                    snap_rec.provenance_status
                    if snap_rec.provenance_status == "verified"
                    else (
                        "legacy_unprovenanced"
                        if ev_prov_detail == "legacy_unprovenanced"
                        else snap_rec.provenance_status
                    )
                )
            )
            merged = replace(
                snap_rec,
                status=ev_rec.status,
                updated_at=ev_rec.updated_at,
                policy=snap_rec.policy or ev_rec.policy,
                artifacts={**ev_rec.artifacts, **snap_rec.artifacts},
                heartbeat_path=ev_rec.heartbeat_path or snap_rec.heartbeat_path,
                terminal_summary_path=ev_rec.terminal_summary_path or snap_rec.terminal_summary_path,
                closeout_summary=merged_closeout,
                retry_of=ev_rec.retry_of or snap_rec.retry_of,
                superseded_by=ev_rec.superseded_by or snap_rec.superseded_by,
                blocker=ev_rec.blocker,
                human_required=ev_rec.human_required,
                roadmap_sha256=snap_rec.roadmap_sha256 or ev_rec.roadmap_sha256,
                phase_sha256=snap_rec.phase_sha256 or ev_rec.phase_sha256,
                plan_sha256=snap_rec.plan_sha256 or ev_rec.plan_sha256,
                provenance_status=merged_prov_status,
            )
            reconciled_states[wu_id] = merged
            meta_for_latest[wu_id] = (True, ev_order, insertion_idx)
        else:
            reconciled_states[wu_id] = snap_rec
            meta_for_latest[wu_id] = (False, ev_order, insertion_idx)

    for rec in reconciled_states.values():
        if rec.provenance_status == "legacy_unprovenanced":
            ledger_warnings.append(
                _ledger_warning(
                    "work_unit",
                    rec.identity.phase.upper(),
                    rec.status,
                    "work_unit_legacy_unprovenanced",
                )
            )
            break

    reconciled_map = {wu_id: state.to_json() for wu_id, state in reconciled_states.items()}
    if not reconciled_states:
        return reconciled_map, None

    latest_id = max(
        reconciled_states.keys(),
        key=lambda wu_id: (
            _timestamp_sort_key(reconciled_states[wu_id].updated_at),
            meta_for_latest[wu_id][1] if meta_for_latest[wu_id][0] else -1,
            1 if wu_id == snapshot_latest_id else 0,
            meta_for_latest[wu_id][1],
            meta_for_latest[wu_id][2],
        ),
    )
    return reconciled_map, reconciled_map[latest_id]


def trusted_work_unit_state_for_phase(
    repo: Path,
    phase: str,
    *,
    roadmap: Path | None = None,
    plan: Path | None = None,
) -> dict[str, WorkUnitState]:
    """Load persisted work units for ``phase`` filtered by roadmap and content provenance.

    Uses the exact same ``work_unit_roadmap_matches`` + ``work_unit_provenance_status``
    rules as ``reconcile()`` so scheduling and resume decisions reject stale or
    unprovenanced records even before any ``status``/``reconcile`` refresh runs.
    """
    snapshot = load_state(repo)
    if snapshot is None or not snapshot.work_units:
        return {}
    phase_upper = phase.upper()
    resolved_roadmap = normalize_roadmap_path(repo, roadmap) if roadmap is not None else None
    if resolved_roadmap is not None:
        if not work_unit_roadmap_matches(snapshot.repo, snapshot.roadmap, repo, resolved_roadmap)[0]:
            return {}
        effective_roadmap = resolved_roadmap
    else:
        effective_roadmap = None
        if isinstance(snapshot.roadmap, str) and snapshot.roadmap.strip():
            snap_repo = Path(snapshot.repo) if isinstance(snapshot.repo, str) and snapshot.repo.strip() else repo
            candidate = Path(snapshot.roadmap.strip())
            if not candidate.is_absolute():
                candidate = snap_repo / candidate
            if candidate.is_file():
                effective_roadmap = candidate
            else:
                rel_candidate = normalize_roadmap_path(repo, snapshot.roadmap)
                if rel_candidate is not None and rel_candidate.is_file():
                    effective_roadmap = rel_candidate

    current_roadmap_sha = (
        roadmap_sha256(effective_roadmap)
        if effective_roadmap is not None and effective_roadmap.is_file()
        else None
    )
    current_phase_sha_val = (
        phase_sha256(effective_roadmap, phase_upper)
        if effective_roadmap is not None and effective_roadmap.is_file()
        else None
    )
    resolved_plan = plan
    if resolved_plan is not None and not resolved_plan.is_absolute():
        resolved_plan = repo / resolved_plan
    if resolved_plan is None and effective_roadmap is not None and effective_roadmap.is_file():
        resolved_plan = _find_phase_plan_for_work_unit_provenance(repo, phase_upper, effective_roadmap)
    current_plan_sha = file_sha256(resolved_plan)
    snap_phase_sha = (
        snapshot.phase_sha256.get(phase_upper)
        if isinstance(snapshot.phase_sha256, dict)
        else None
    )

    trusted: dict[str, WorkUnitState] = {}
    for key, value in snapshot.work_units.items():
        if not isinstance(value, dict):
            continue
        try:
            rec = WorkUnitState.from_json(value, default_timestamp=EPOCH_UTC_ISO)
        except (KeyError, TypeError, ValueError):
            continue
        if rec.identity.phase.upper() != phase_upper:
            continue
        if rec.provenance_status == "legacy_unprovenanced":
            continue
        accepted, detail = work_unit_provenance_status(
            status=rec.status,
            entry_roadmap_sha=rec.roadmap_sha256,
            entry_phase_sha=rec.phase_sha256,
            entry_plan_sha=rec.plan_sha256,
            snapshot_phase_sha=snap_phase_sha,
            current_roadmap_sha=current_roadmap_sha,
            current_phase_sha=current_phase_sha_val,
            current_plan_sha=current_plan_sha,
        )
        if not accepted or detail == "legacy_unprovenanced":
            continue
        trusted[rec.work_unit_id or str(key)] = rec
    return trusted


def _reconcile_timestamp(repo: Path, roadmap: Path, *, read_only: bool) -> str:
    """Keep a read-only reconciliation a pure observation of repo-owned inputs."""
    if not read_only:
        return utc_now()
    observed = [roadmap]
    for relative in (".phase-loop/state.json", ".phase-loop/events.jsonl"):
        candidate = repo / relative
        if candidate.exists():
            observed.append(candidate)
    newest = max(path.stat().st_mtime for path in observed)
    return datetime.fromtimestamp(newest, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def reconcile(
    repo: Path, roadmap: Path, *, read_only: bool = False, blocker_for: str | None = None,
    _publication: Publication | None = None,
) -> StateSnapshot:
    """Rebuild the snapshot from the saved state and the event ledger.

    Each phase keeps its own blocker until an event of that phase changes it. The
    snapshot reports the current phase's blocker, dirty paths and summaries, or those of
    ``blocker_for`` when a caller acts on another phase. ``current_phase`` never changes,
    so do not save a snapshot read with ``blocker_for``.
    """
    observed_timestamp = _reconcile_timestamp(repo, roadmap, read_only=read_only)
    phases = classify_all(repo, roadmap)
    require_settled(repo, roadmap, owner=_publication if read_only else None)
    current_roadmap_sha = roadmap_sha256(roadmap)
    current_phase_sha = phase_provenance_map(roadmap)
    snapshot = load_state(repo)
    blockers: dict[str, dict] = {}
    restored_blocker_phase: str | None = None
    closeout_summary = None
    latest_closeout_summary = None
    latest_terminal_summary = None
    ledger_warnings: list[dict] = []
    ledger_duplicates_skipped: list[dict] = []
    seen_event_keys: set[tuple[object, ...]] = set()
    dirty_summary_by_phase: dict[str, dict[str, object]] = {}
    closeout_summary_by_phase: dict[str, dict[str, object]] = {}
    terminal_summary_by_phase: dict[str, dict[str, object]] = {}
    ledger_warnings.extend(_reconcile_plan_manifest(repo, roadmap, phases, read_only=read_only))
    relocation_warned = False
    same_roadmap = False
    matching_work_unit_events: list[dict] = []
    if snapshot:
        same_roadmap, _relocated = work_unit_roadmap_matches(snapshot.repo, snapshot.roadmap, repo, roadmap)
        if not same_roadmap:
            same_roadmap, _relocated = roadmap_paths_match(snapshot.repo, snapshot.roadmap, repo, roadmap)
        if same_roadmap and _relocated and not relocation_warned:
            # ah#85(C): persisted state came from a different (moved/renamed/copied) repo
            # root; we rebased it via repo-relative matching. Surface one informational
            # portability warning instead of silently replaying as all-unplanned.
            ledger_warnings.append(
                _ledger_warning("state", str(snapshot.current_phase or ""), "", "repo_relocated")
            )
            relocation_warned = True
        if same_roadmap:
            for phase, status in snapshot.phases.items():
                if phase not in phases:
                    continue
                if status == "unplanned":
                    continue
                entry_phase_sha = snapshot.phase_sha256.get(phase)
                current_sha = current_phase_sha.get(phase)
                if not status_provenance_matches(status, snapshot.roadmap_sha256, entry_phase_sha, current_roadmap_sha, current_sha):
                    reason = provenance_mismatch_reason(status, snapshot.roadmap_sha256, entry_phase_sha, current_roadmap_sha, current_sha)
                    warning = _ledger_warning("state", phase, status, reason)
                    warning.update(_amendment_drift_fields(status, reason, entry_phase_sha, current_sha))
                    ledger_warnings.append(warning)
                    continue
                if status == "planned" and find_plan_artifact(repo, phase, roadmap=roadmap) is None:
                    continue
                if status == "executing":
                    phases[phase] = "unknown" if _dirty(repo) else "executing"
                elif status in {"planned", "complete", "blocked", "unknown", "executed", "awaiting_phase_closeout"}:
                    phases[phase] = status
            if (
                snapshot.current_phase
                and snapshot.phases.get(snapshot.current_phase) in {"blocked", "awaiting_phase_closeout"}
                and status_provenance_matches(
                    snapshot.phases.get(snapshot.current_phase, "unknown"),
                    snapshot.roadmap_sha256,
                    snapshot.phase_sha256.get(snapshot.current_phase),
                    current_roadmap_sha,
                    current_phase_sha.get(snapshot.current_phase),
                )
            ):
                dirty_summary_by_phase[snapshot.current_phase] = {
                    "dirty_paths": list(snapshot.dirty_paths),
                    "phase_owned_dirty_paths": list(snapshot.phase_owned_dirty_paths),
                    "previous_phase_owned_paths": list(snapshot.previous_phase_owned_paths),
                    "unowned_dirty_paths": list(snapshot.unowned_dirty_paths),
                    "pre_existing_dirty_paths": list(snapshot.pre_existing_dirty_paths),
                    "phase_owned_dirty": snapshot.phase_owned_dirty,
                    "terminal_status": snapshot.closeout_terminal_status,
                }
                if snapshot.closeout_summary:
                    closeout_summary_by_phase[snapshot.current_phase] = dict(snapshot.closeout_summary)
                if snapshot.terminal_summary:
                    terminal_summary_by_phase[snapshot.current_phase] = dict(snapshot.terminal_summary)
        if same_roadmap and snapshot.human_required:
            restored_blocker_phase = _snapshot_blocker_phase(snapshot, current_roadmap_sha, current_phase_sha)
            if restored_blocker_phase:
                blockers[restored_blocker_phase] = {
                    "human_required": True,
                    "blocker_class": snapshot.blocker_class,
                    "blocker_summary": snapshot.blocker_summary,
                    "required_human_inputs": snapshot.required_human_inputs,
                    "access_attempts": snapshot.access_attempts,
                }
    pending_event_warnings: dict[str, list[dict]] = {}
    latest_untrusted_terminal_event: dict[str, dict] = {}
    legacy_executor_closeout_action_warned = False
    for raw_event in read_events(repo):
        if raw_event.get("action") in DIAGNOSTIC_EVENT_ACTIONS:
            continue
        if _is_work_unit_event(raw_event):
            wu_matches, wu_relocated = work_unit_roadmap_matches(
                raw_event.get("repo"),
                raw_event.get("roadmap"),
                repo,
                roadmap,
            )
            if wu_matches:
                if wu_relocated and not relocation_warned:
                    ledger_warnings.append(
                        _ledger_warning("event", str(raw_event.get("phase", "")).upper(), "", "repo_relocated")
                    )
                    relocation_warned = True
                matching_work_unit_events.append(raw_event)
            continue
        event = _normalize_automation_event(repo, roadmap, raw_event, current_roadmap_sha, current_phase_sha)
        event, normalized_legacy_executor_closeout = _normalize_legacy_executor_closeout_action(event)
        event_matches, event_relocated = roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)
        if not event_matches:
            continue
        if event_relocated and not relocation_warned:
            # ah#85(C): emit the single portability warning here too, so an events-only reconcile
            # (no snapshot in the copied `.phase-loop/`) still surfaces the relocation exactly once.
            ledger_warnings.append(
                _ledger_warning("event", str(event.get("phase", "")).upper(), "", "repo_relocated")
            )
            relocation_warned = True
        if normalized_legacy_executor_closeout and not legacy_executor_closeout_action_warned:
            ledger_warnings.append(
                _ledger_warning(
                    "event",
                    str(event.get("phase", "")).upper(),
                    str(event.get("status") or ""),
                    "legacy_executor_closeout_action_normalized",
                    raw_event=raw_event,
                )
            )
            legacy_executor_closeout_action_warned = True
        dedup_key = _event_dedup_key(event)
        if event.get("action") == "phase_reopen":
            seen_event_keys = {key for key in seen_event_keys if key[1] != dedup_key[1]}
        dedup_identity = _event_dedup_identity(event, dedup_key)
        if dedup_identity in seen_event_keys:
            ledger_duplicates_skipped.append(_ledger_duplicate_record(event, dedup_key))
            continue
        seen_event_keys.add(dedup_identity)
        phase = str(event.get("phase", "")).upper()
        status = event.get("status")
        if phase not in phases:
            ledger_warnings.append(_ledger_warning("event", phase, str(status or ""), "phase_missing", raw_event=event))
            continue
        if status not in RECONCILE_EVENT_STATUSES:
            ledger_warnings.append(_ledger_warning("event", phase, str(status or ""), "not_in_allowed_status_set", raw_event=event))
            continue
        if int(event.get("schema_version") or 1) < 2:
            ledger_warnings.append(_ledger_warning("event", phase, str(status), "legacy_pre_schema_v2", raw_event=event))
            continue
        if event.get("action") == "state_transition" and _state_transition_metadata(event) is None:
            ledger_warnings.append(_ledger_warning("event", phase, str(status), "malformed_state_transition", raw_event=event))
            continue
        if event.get("action") == "manual_recovery" and _manual_recovery_metadata(event) is None:
            ledger_warnings.append(_ledger_warning("event", phase, str(status), "malformed_manual_recovery", raw_event=event))
            continue
        if phases[phase] == "awaiting_phase_closeout" and _committed_a_plan_step(event):
            phases[phase] = "unplanned"
        if phase in phases and status in RECONCILE_EVENT_STATUSES:
            if not _event_status_provenance_matches(event, str(status), current_roadmap_sha, current_phase_sha.get(phase)):
                event_reason = provenance_mismatch_reason(
                    str(status),
                    event.get("roadmap_sha256"),
                    event.get("phase_sha256"),
                    current_roadmap_sha,
                    current_phase_sha.get(phase),
                )
                event_warning = _ledger_warning("event", phase, str(status), event_reason, raw_event=event)
                event_warning.update(
                    _amendment_drift_fields(
                        str(status), event_reason, event.get("phase_sha256"), current_phase_sha.get(phase)
                    )
                )
                pending_event_warnings.setdefault(phase, []).append(event_warning)
                if status in {"blocked", "unknown", "executed", "awaiting_phase_closeout"}:
                    latest_untrusted_terminal_event[phase] = event
                continue
            if status == "planned" and event.get("action") != "phase_reopen" and find_plan_artifact(repo, phase, roadmap=roadmap) is None:
                ledger_warnings.append(_ledger_warning("event", phase, str(status), "planned_without_plan_artifact", raw_event=event))
                continue
            latest_untrusted_terminal_event.pop(phase, None)
            pending_event_warnings.pop(phase, None)
            if phases.get(phase) == "blocked" and status in {"planned", "unplanned"} and not _planned_event_clears_blocker(event):
                ledger_warnings.append(_ledger_warning("event", phase, str(status), "blocker_supersession", raw_event=event))
                continue
            if (
                phases.get(phase) == "blocked"
                and _needs_person(blockers.get(phase, {}))
                and _event_refused_before_launch(event)
            ):
                # agent-harness#2743: nothing ran, so the phase still waits for a person.
                ledger_warnings.append(_ledger_warning("event", phase, str(status), "blocker_supersession", raw_event=event))
                continue
            closeout_summary = _event_closeout_summary(event)
            if _closeout_completed(status, closeout_summary):
                status = "complete"
            phases[phase] = status
            dirty_summary = _event_dirty_summary(event)
            if dirty_summary:
                dirty_summary_by_phase[phase] = dirty_summary
            elif status in {"planned", "unplanned", "complete", "executed", "unknown"}:
                dirty_summary_by_phase.pop(phase, None)
            if closeout_summary:
                closeout_summary_by_phase[phase] = closeout_summary
                latest_closeout_summary = {"phase": phase, **closeout_summary}
            elif status in {"planned", "unplanned", "unknown"}:
                closeout_summary_by_phase.pop(phase, None)
            terminal = _event_terminal_summary(event)
            if terminal and _event_terminal_summary_is_event_only(event, terminal):
                ledger_warnings.append(
                    _ledger_warning(
                        "event",
                        phase,
                        "dry_run",
                        "event_only_status",
                        raw_event=event,
                        value="dry_run",
                    )
                )
            elif terminal:
                terminal_summary_by_phase[phase] = terminal
                latest_terminal_summary = {"phase": phase, **terminal}
            elif _event_clears_terminal_summary(event, status):
                terminal_summary_by_phase.pop(phase, None)
                if latest_terminal_summary and latest_terminal_summary.get("phase") == phase:
                    latest_terminal_summary = None
            elif status in {"planned", "unplanned", "unknown"}:
                terminal_summary_by_phase.pop(phase, None)
            blocker = _event_blocker(event)
            preserve_human_blocker = (
                phase in blockers
                and blockers[phase]["human_required"]
                and restored_blocker_phase != phase
                and (
                    status == "executed"
                    or (status == "blocked" and _event_has_verified_dirty_closeout_recovery(event))
                )
            )
            keeps_blocker = status == "blocked" and (blocker or _event_only_repeats_status(event))
            if not preserve_human_blocker and not keeps_blocker:
                blockers.pop(phase, None)
        blocker = _event_blocker(event)
        if (
            blocker
            and phase in phases
            and (phases.get(phase) == "blocked" or (status == "executed" and _truthy(blocker.get("human_required"))))
            and _event_status_provenance_matches(event, str(status), current_roadmap_sha, current_phase_sha.get(phase))
        ):
            blockers[phase] = blocker
            if restored_blocker_phase == phase:
                restored_blocker_phase = None
    for warnings in pending_event_warnings.values():
        ledger_warnings.extend(warnings)
    for phase, event in latest_untrusted_terminal_event.items():
        if phases.get(phase) == "complete":
            phases[phase] = "unknown"
            ledger_warnings.append(
                _ledger_warning(
                    "event",
                    phase,
                    str(event.get("status")),
                    "newer_untrusted_terminal_event",
                )
            )
    replayed = dict(phases)

    def recorded(phase: str | None) -> dict[str, object]:
        """One phase's dirty paths and terminal summary, as snapshot fields. A phase that one
        of the passes below cleared has nothing left to report."""
        unchanged = phase is not None and phases.get(phase) == replayed.get(phase)
        dirty = dirty_summary_by_phase.get(phase, {}) if unchanged else {}
        terminal = terminal_summary_by_phase.get(phase) if unchanged else None
        return {
            **{key: tuple(dirty.get(key, ())) for key in _DIRTY_PATH_FIELDS},
            "phase_owned_dirty": bool(dirty.get("phase_owned_dirty", False)),
            "terminal_summary": {"phase": phase, **terminal} if terminal else None,
            "closeout_terminal_status": _optional_text(dirty.get("terminal_status"))
            or _optional_text((terminal or {}).get("terminal_status")),
            **(_committed_but_not_pushed(
                phase, terminal, closeout_summary_by_phase[phase], blockers[phase]) if waits_for_push(phase) else {}),
        }

    def waits_for_push(phase: str | None) -> bool:
        return phases.get(phase) == "blocked" and push_failed(
            blockers.get(phase, {}).get("blocker_class"), closeout_summary_by_phase.get(phase))

    def closeout_for(phase: str, latest: dict[str, object] | None) -> dict[str, object] | None:
        """The current phase's closeout summary, or the latest one when it has none."""
        summary = closeout_summary_by_phase.get(phase) or latest
        if not summary and phases.get(phase) == "awaiting_phase_closeout":
            summary = _default_closeout_summary(own["closeout_terminal_status"])
        return summary

    def report(result: StateSnapshot) -> StateSnapshot:
        named = (blocker_for or "").upper()
        if not named or named == result.current_phase:
            return result
        unchanged = phases.get(named) == replayed.get(named)
        return replace(
            result,
            **_phase_blocker(repo, roadmap, phases, named, blockers),
            **recorded(named),
            closeout_summary=closeout_summary_by_phase.get(named) if unchanged else None,
        )

    current = _current_phase(phases)
    own = recorded(current)
    if current:
        closeout_summary = closeout_for(current, latest_closeout_summary)
    else:
        if not phases or any(status != "complete" for status in phases.values()):
            own["terminal_summary"] = latest_terminal_summary
        closeout_summary = latest_closeout_summary
    blocker = _phase_blocker(repo, roadmap, phases, current, blockers)
    if (
        current
        and phases.get(current) == "blocked"
        and (not _needs_person(blocker) or _cleared_by_a_person(pending_event_warnings.get(current, ())))
        and _clean_planned_artifact_supersedes_blocker(repo, roadmap, current, pending_event_warnings.get(current, ()))
    ):
        phases[current] = "planned"
        ledger_warnings.append(_ledger_warning("plan", current, "planned", "clean_plan_superseded_nonhuman_blocker"))
        cleared_phase, current = current, _current_phase(phases)
        blocker = _phase_blocker(repo, roadmap, phases, current, blockers)
        own = recorded(current)
        if current and current != cleared_phase:
            closeout_summary = closeout_for(current, latest_closeout_summary)
    reconciled_work_units, reconciled_latest_work_unit = _reconcile_work_units(
        repo,
        roadmap,
        snapshot,
        matching_work_unit_events,
        same_roadmap=same_roadmap,
        current_roadmap_sha=current_roadmap_sha,
        current_phase_sha=current_phase_sha,
        ledger_warnings=ledger_warnings,
    )
    if current and phases.get(current) == "blocked" and not blocker["human_required"]:
        recovery_closeout = _clean_verified_dirty_closeout_recovery_supersedes_blocker(
            repo,
            roadmap,
            current,
            current_roadmap_sha,
            current_phase_sha,
        )
        if recovery_closeout is not None:
            repaired_phase = current
            phases[repaired_phase] = "complete"
            current = _current_phase(phases)
            blocker = _phase_blocker(repo, roadmap, phases, current, blockers)
            closeout = recovery_closeout.get("closeout_summary")
            if isinstance(closeout, dict) and closeout:
                closeout_summary = {"phase": repaired_phase, **closeout}
            own = recorded(current)
            if current:
                closeout_summary = closeout_for(current, closeout_summary)
            ledger_warnings.append(
                _ledger_warning("event", repaired_phase, "complete", "clean_verified_dirty_closeout_recovery_superseded_nonhuman_blocker")
            )
            return report(StateSnapshot(
                timestamp=observed_timestamp,
                repo=str(repo),
                roadmap=str(roadmap),
                phases=phases,
                current_phase=current,
                last_action="reconcile",
                **blocker,
                **own,
                closeout_summary=closeout_summary,
                work_units=reconciled_work_units,
                latest_work_unit=reconciled_latest_work_unit,
                ledger_warnings=tuple(ledger_warnings),
                ledger_duplicates_skipped=tuple(ledger_duplicates_skipped),
                **snapshot_provenance(roadmap),
            ))
        repair_closeout = _clean_manual_repair_complete_supersedes_blocker(
            repo,
            roadmap,
            current,
            current_roadmap_sha,
            current_phase_sha,
        )
        if repair_closeout is not None:
            repaired_phase = current
            phases[repaired_phase] = "complete"
            current = _current_phase(phases)
            blocker = _phase_blocker(repo, roadmap, phases, current, blockers)
            closeout = repair_closeout.get("closeout_summary")
            if isinstance(closeout, dict) and closeout:
                closeout_summary = {"phase": repaired_phase, **closeout}
            own = recorded(current)
            if current:
                closeout_summary = closeout_for(current, closeout_summary)
            ledger_warnings.append(
                _ledger_warning("event", repaired_phase, "complete", "clean_manual_repair_superseded_nonhuman_blocker")
            )
    # Self-clearing stale blocker pass (regenesis v37 fix).
    #
    # state.json (or the latest event) can hold a cached blocker whose
    # precondition was already resolved out-of-band (operator manually
    # created the pipeline branch, resolved the merge, etc.). Without
    # this pass reconcile would echo the stale blocker forever and the
    # runner would refuse to advance.
    #
    # Narrow scope, intentionally:
    #   - human_required=True blockers NEVER self-clear -- the operator
    #     tagged it and the runner does not second-guess that.
    #   - dirty_worktree_conflict is intentionally NOT covered here. The
    #     runner already emits "repair_precondition_cleared" state
    #     transitions for that class via a richer event-level mechanism
    #     (see test_phase_loop_repair_skipped_when_blocker_cleared);
    #     clearing it in reconcile would preempt that flow and break the
    #     audit trail.
    #   - Human-action classes (admin_approval, missing_secret,
    #     product_decision_missing, ...) default-deny -- they cannot be
    #     detected from repo state.
    if (
        current
        and phases.get(current) == "blocked"
        and blocker["blocker_class"]
        and not blocker["human_required"]
        and _blocker_precondition_cleared(
            repo, str(blocker["blocker_class"]), blocker_summary=str(blocker["blocker_summary"] or "")
        )
    ):
        cleared_class = str(blocker["blocker_class"])
        phases[current] = "planned" if find_plan_artifact(repo, current, roadmap=roadmap) else "unplanned"
        ledger_warnings.append(
            _ledger_warning(
                "blocker",
                current,
                phases[current],
                "blocker_precondition_self_cleared",
                value=cleared_class,
            )
        )
        cleared_phase, current = current, _current_phase(phases)
        blocker = _phase_blocker(repo, roadmap, phases, current, blockers)
        own = recorded(current)
        if current and current != cleared_phase:
            closeout_summary = closeout_for(current, latest_closeout_summary)
    return report(StateSnapshot(
        timestamp=observed_timestamp,
        repo=str(repo),
        roadmap=str(roadmap),
        phases=phases,
        current_phase=current,
        last_action="reconcile",
        **blocker,
        **own,
        closeout_summary=closeout_summary,
        work_units=reconciled_work_units,
        latest_work_unit=reconciled_latest_work_unit,
        ledger_warnings=tuple(ledger_warnings),
        ledger_duplicates_skipped=tuple(ledger_duplicates_skipped),
        **snapshot_provenance(roadmap),
    ))


def _manifest_file_phase_key(entry) -> tuple[str, str]:
    """#46: dedup identity for a manifest plan entry — normalized file path +
    upper-cased phase alias. Matches entries pointing at the same phase plan
    file/phase regardless of their (planner vs synthetic-import) slug, so
    reconcile does not re-add a duplicate imported row."""
    file_norm = str(getattr(entry, "file", "") or "").replace("\\", "/").strip().lower()
    phase_norm = str(getattr(entry, "phase_alias", "") or "").strip().upper()
    return (file_norm, phase_norm)


def _reconcile_plan_manifest(repo: Path, roadmap: Path, phases: dict[str, str], *, read_only: bool = False) -> list[dict]:
    from .discovery import _phase_manifest_disabled

    if _phase_manifest_disabled():
        return []
    if not (repo / "plans" / "manifest.json").exists():
        return []
    warnings: list[dict] = []
    try:
        from .plan_manifest import append_entry, import_existing_phase_plans, read_manifest, update_lifecycle
    except Exception as exc:
        return [_ledger_warning("manifest", "", "unknown", "manifest_import_unavailable", value=str(exc))]
    try:
        manifest = read_manifest(repo)
    except Exception as exc:
        return [_ledger_warning("manifest", "", "unknown", "manifest_read_failed", value=str(exc))]
    known_slugs = {entry.slug for entry in manifest.plans}
    # #46: also key by (normalized file, phase_alias) so an auto-import whose
    # SYNTHETIC slug differs from a committed planner entry (e.g. import slug
    # "v1-CORE" vs planner slug "phase-plan-v1-CORE") is not appended as a
    # duplicate when the same phase-plan file + phase alias is already present.
    # Dedup-by-slug-alone re-added a duplicate `imported` row (and, with it, a
    # punctuation-variant IF gate that the planner entry never contained).
    known_file_phase = {_manifest_file_phase_key(entry) for entry in manifest.plans}
    for entry in manifest.plans:
        if entry.type != "phase" or entry.status in {"orphaned", "completed", "failed"}:
            continue
        if not (repo / entry.file).exists():
            # #62: on a read-only path (status/handoff) the orphan detection is
            # still surfaced as a ledger warning, but the lifecycle transition is
            # NOT persisted — a read must never dirty plans/manifest.json.
            if not read_only:
                try:
                    update_lifecycle(
                        repo,
                        entry.slug,
                        "orphaned",
                        "phase-loop-reconcile",
                        {"reason": "manifest_plan_file_missing", "file": entry.file},
                    )
                except Exception as exc:
                    warnings.append(_ledger_warning("manifest", str(entry.phase_alias or ""), entry.status, "manifest_orphan_update_failed", value=str(exc)))
            warnings.append(_ledger_warning("manifest", str(entry.phase_alias or ""), "orphaned", "manifest_plan_file_missing", value=entry.file))
    try:
        imported = import_existing_phase_plans(repo)
    except Exception as exc:
        warnings.append(_ledger_warning("manifest", "", "unknown", "manifest_auto_import_scan_failed", value=str(exc)))
        return warnings
    for entry in imported.plans:
        if entry.slug in known_slugs:
            continue
        if _manifest_file_phase_key(entry) in known_file_phase:
            # #46: same phase-plan file + phase alias already represented by a
            # committed entry — do not append a second `imported` row.
            continue
        if entry.phase_alias and entry.phase_alias.upper() not in phases:
            continue
        if read_only:
            # #62: read-only status/reconcile must not persist auto-imports.
            # Track the entry in-memory so subsequent iterations dedup against
            # it exactly as the write path would, but skip the disk append.
            known_slugs.add(entry.slug)
            known_file_phase.add(_manifest_file_phase_key(entry))
            continue
        # The scan is repo-wide. Another roadmap can share a phase alias,
        # and its writer may have linked the plan since our initial check.
        if entry.roadmap_ref and entry.roadmap_ref.file:
            source = repo / entry.roadmap_ref.file
            try:
                require_settled(repo, source)
            except PendingPublication:
                if source.resolve() == roadmap.resolve():
                    raise
                continue
        try:
            append_entry(repo, entry)
            known_slugs.add(entry.slug)
            known_file_phase.add(_manifest_file_phase_key(entry))
        except Exception as exc:
            warnings.append(_ledger_warning("manifest", str(entry.phase_alias or ""), "imported", "manifest_auto_import_failed", value=str(exc)))
        else:
            pass
    for phase in phases:
        _manifest_plan, conflict = manifest_plan_artifact(repo, phase, roadmap=roadmap)
        if conflict:
            warnings.append(
                _ledger_warning(
                    "manifest",
                    str(conflict.get("phase") or phase),
                    str(conflict.get("status") or "unknown"),
                    str(conflict.get("reason") or "manifest_warning"),
                    value=conflict,
                )
            )
    return warnings


def _blocker_precondition_cleared(repo: Path, blocker_class: str, *, blocker_summary: str = "") -> bool:
    """True when the current repo/git state no longer satisfies the cached
    blocker's precondition. The runner should drop the cached blocker in
    that case.

    NOTE: ``dirty_worktree_conflict`` is intentionally NOT covered here.
    The runner emits a richer ``repair_precondition_cleared`` state
    transition for that class on its own (see
    test_phase_loop_repair_skipped_when_blocker_cleared). Clearing it in
    reconcile would preempt that flow and drop the audit trail.

    Default-deny: human-action classes (admin_approval, missing_secret,
    product_decision_missing, account_or_billing_setup, ...) and
    branch_sync_conflict variants we cannot reliably detect (e.g.
    ``base_ref_unavailable`` from release_guard) stay cached.
    """
    if blocker_class == "branch_sync_conflict":
        # Narrow to the BranchGov default-branch refusal variant -- the
        # v37 case. Identified by the blocker_summary text emitted in
        # pipeline_adapter.branch_ops.refuse_default_branch_commit.
        # release_guard's "base_ref_unavailable" variant and other
        # branch_sync_conflict producers stay cached.
        summary = blocker_summary or ""
        if REFUSE_DEFAULT_BRANCH_COMMIT_PREFIX not in summary:
            return False
        try:
            current_branch = subprocess.check_output(
                ["git", "-C", str(repo), "branch", "--show-current"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            return False
        if not current_branch:
            return False
        remote_head = ""
        try:
            remote_head = subprocess.check_output(
                ["git", "-C", str(repo), "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            remote_head = ""
        default_branch = remote_head.removeprefix("origin/") if remote_head.startswith("origin/") else ""
        if not default_branch:
            try:
                ls_remote = subprocess.check_output(
                    ["git", "-C", str(repo), "ls-remote", "--symref", "origin", "HEAD"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                ls_remote = ""
            for line in ls_remote.splitlines():
                if line.startswith("ref: refs/heads/"):
                    ref = line.split("\t", 1)[0].removeprefix("ref: refs/heads/").strip()
                    if ref:
                        default_branch = ref
                        break
        if not default_branch:
            # When the default branch cannot be discovered, default-deny
            # rather than risk clearing a stale blocker that may still
            # apply.
            return False
        return current_branch != default_branch
    if blocker_class == "merge_conflict":
        # Cached blocker was "merge in progress with conflicts". If
        # `git status --porcelain` no longer reports unmerged paths
        # (UU/AA/DD/UD/DU/AU/UA), the precondition is cleared.
        try:
            out = subprocess.check_output(
                ["git", "-C", str(repo), "status", "--porcelain"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            return False
        unmerged_prefixes = ("UU", "AA", "DD", "UD", "DU", "AU", "UA")
        return not any(line.startswith(unmerged_prefixes) for line in out.splitlines())
    # Default-deny: dirty_worktree_conflict (handled by runner mechanism),
    # human-action blocker classes (admin_approval, missing_secret,
    # product_decision_missing, account_or_billing_setup,
    # operator_override_missing_reason, etc.) and any unknown class do
    # NOT self-clear from repo state alone.
    return False


def _event_blocker(event: dict) -> dict:
    blocker = event.get("blocker")
    if isinstance(blocker, dict):
        return _normalize_blocker(blocker)
    if event.get("human_required") is not None or event.get("blocker_class") or event.get("blocker_summary"):
        return _normalize_blocker({
            "human_required": _truthy(event.get("human_required")),
            "blocker_class": event.get("blocker_class"),
            "blocker_summary": event.get("blocker_summary"),
            "required_human_inputs": event.get("required_human_inputs", ()),
            "access_attempts": event.get("access_attempts", ()),
        })
    return {}


def _plan_blocker(repo: Path, roadmap: Path, phase: str) -> dict:
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    if not plan:
        return {}
    from .plan_ir import parse_phase_plan_ir

    lane_ir = parse_phase_plan_ir(plan)
    if lane_ir.lanes and lane_ir.diagnostics:
        override = _lane_ir_override(repo, roadmap, phase, plan)
        remaining = tuple(diagnostic for diagnostic in lane_ir.diagnostics if diagnostic.kind not in override)
        if not remaining:
            return {}
        # #52: name the concrete failing diagnostic(s) and the plan file so the
        # repo-local repair can fix the plan instead of guessing. Previously the
        # summary was a generic "failed closed" string with no lane/kind/location,
        # forcing the operator to guess which lane tripped which contract rule.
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
                f"Lane IR diagnostics failed closed for phase '{phase}' ({plan_rel}): "
                f"{detail}. Fix the named lane(s) in the phase plan, then re-run."
            ),
            "required_human_inputs": (),
            "lane_ir_diagnostics": tuple(diagnostic.to_json() for diagnostic in remaining),
        }
    automation = parse_automation_status(plan.read_text(encoding="utf-8"))
    if automation.get("automation_status") != "blocked":
        return {}
    human_required = automation.get("automation_human_required")
    blocker_class = automation.get("automation_blocker_class")
    if blocker_class in {None, "", "none"}:
        blocker_class = None
    return {
        "human_required": _truthy(human_required),
        "blocker_class": blocker_class,
        "blocker_summary": automation.get("automation_blocker_summary"),
        "required_human_inputs": automation.get("automation_required_human_inputs", ()),
    }


def _lane_ir_override(repo: Path, roadmap: Path, phase: str, plan: Path) -> tuple[str, ...]:
    plan_path = plan.resolve()
    current_roadmap_sha = roadmap_sha256(roadmap)
    current_phase_sha = phase_sha256(roadmap, phase)
    override_kinds: tuple[str, ...] = ()
    for event in read_events(repo):
        if event.get("action") != "lane_ir_override":
            continue
        if event.get("roadmap_sha256") != current_roadmap_sha or event.get("phase_sha256") != current_phase_sha:
            continue
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        # ah#85(C): operator BREAKGLASS SL-2 attestations do NOT relocate. Unlike repo-own,
        # content-SHA-provenanced phase status, an operator authorization is bound to the repo
        # root it was granted in; a relocated `.phase-loop/` must NOT transfer it to a different
        # root (even with byte-identical roadmap content). Fail closed to the original path;
        # re-attestation is required in the new location.
        # ah#238: a missing/empty `repo` or `roadmap` field must NOT resolve to the current
        # working directory (`Path("").resolve()` == CWD). Reject those events explicitly,
        # BEFORE the Path(...) construction, so the fail-closed posture is CWD-independent —
        # never let an under-specified attestation spuriously match just because reconcile
        # happens to be invoked from the repo root.
        event_repo_raw = event.get("repo")
        event_roadmap_raw = event.get("roadmap")
        if not event_repo_raw or not event_roadmap_raw:
            continue
        # ah#238 (codex CR follow-up): a non-empty RELATIVE path (e.g. repo=".") is just as
        # CWD-dependent as an empty one — Path(".").resolve() still resolves against the
        # CURRENT working directory, not the original grant site. Normal writers always store
        # absolute paths (LoopEvent.repo/roadmap are str(Path) of absolute paths), so reject
        # any event whose repo/roadmap is not an absolute path string, CWD-independently,
        # BEFORE the Path(...).resolve() construction below.
        # ah#238 (codex CR re-follow-up): check is_absolute() on the RAW string — never
        # expanduser() first, or a relative "~/repo" would expand to an absolute path under
        # the CURRENT user's $HOME and spuriously pass, rebinding the authorization through
        # $HOME rather than rejecting it as the relative path it is. A leading "~" path is
        # relative here, full stop. expanduser() is also dropped from resolution below:
        # normal writers store fully-resolved absolute paths, so no tilde expansion is ever
        # needed for a legitimate event, and Path("~baduser").expanduser() can raise
        # RuntimeError for a nonexistent user — guard the whole construction so a malformed
        # event is rejected, not a reconciliation crash.
        try:
            if not (
                Path(str(event_repo_raw)).is_absolute()
                and Path(str(event_roadmap_raw)).is_absolute()
            ):
                continue
            event_repo = Path(str(event_repo_raw)).resolve()
            event_roadmap = Path(str(event_roadmap_raw)).resolve()
        except (OSError, ValueError, RuntimeError, TypeError):
            continue
        # Bind to the ORIGINAL repo ROOT (compare repo AND roadmap): a shared/external roadmap
        # path must not transfer the authorization to a different repo root.
        if event_repo != repo.resolve() or event_roadmap != roadmap.resolve():
            continue
        metadata = event.get("metadata")
        payload = metadata.get("runner.lane_ir_override_invoked") if isinstance(metadata, dict) else None
        if not isinstance(payload, dict):
            continue
        if not str(payload.get("operator_reason") or "").strip():
            continue
        event_plan = payload.get("plan_path")
        if event_plan:
            try:
                # ah#238 (codex CR follow-up): apply the SAME raw-string is_absolute() check
                # used for repo/roadmap above to plan_path — a relative plan_path (e.g.
                # "plans/x.md") is just as CWD-dependent, and a "~/x.md" plan_path would
                # rebind through the current user's $HOME rather than being rejected as
                # relative. Check on the RAW string, BEFORE expanduser()/resolve(), so a
                # leading "~" is treated as relative here, full stop.
                if not Path(str(event_plan)).is_absolute():
                    continue
                # Defense-in-depth (same crash class as the repo/roadmap guard above):
                # expanduser() can raise RuntimeError for a "~baduser"-style plan_path, and
                # ValueError for an otherwise-well-typed string containing an embedded null
                # byte (e.g. plan_path: " "), which Path.resolve() rejects at the OS layer.
                # TypeError is included in case a malformed event ever smuggles a non-str/
                # non-PathLike JSON value (list/dict/etc.) into this field. Any of these must
                # SKIP the event (fail closed), never crash reconciliation.
                if Path(str(event_plan)).expanduser().resolve() != plan_path:
                    continue
            except (OSError, ValueError, RuntimeError, TypeError):
                continue
        kinds = payload.get("diagnostic_kinds_overridden")
        if not isinstance(kinds, list):
            continue
        override_kinds = tuple(str(kind) for kind in kinds if kind)
    return override_kinds


def _closeout_allow_unowned_attested(repo: Path, roadmap: Path, phase: str) -> bool:
    """BREAKGLASS SL-2: True when a non-stale ``closeout_allow_unowned`` operator
    attestation is recorded for this exact phase content. Scoping mirrors
    ``_lane_ir_override``: roadmap_sha256 + phase_sha256 (content-bound freshness) +
    phase + roadmap path + non-empty operator_reason. A stale attestation (content
    drifted since it was written) no longer matches and does NOT authorize a later
    closeout.
    """
    current_roadmap_sha = roadmap_sha256(roadmap)
    current_phase_sha = phase_sha256(roadmap, phase)
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    plan_path = plan.resolve() if plan else None
    for event in read_events(repo):
        if event.get("action") != "closeout_allow_unowned":
            continue
        if event.get("roadmap_sha256") != current_roadmap_sha or event.get("phase_sha256") != current_phase_sha:
            continue
        if str(event.get("phase", "")).upper() != phase.upper():
            continue
        # ah#85(C): operator BREAKGLASS SL-2 attestations do NOT relocate (see _lane_ir_override).
        # An `closeout_allow_unowned` authorization is bound to the repo root it was granted in;
        # a relocated `.phase-loop/` must NOT transfer it to a different root. Fail closed to the
        # original path; re-attestation is required in the new location.
        # ah#238: a missing/empty `repo` or `roadmap` field must NOT resolve to the current
        # working directory (`Path("").resolve()` == CWD). Reject those events explicitly,
        # BEFORE the Path(...) construction, so the fail-closed posture is CWD-independent —
        # never let an under-specified attestation spuriously match just because reconcile
        # happens to be invoked from the repo root.
        event_repo_raw = event.get("repo")
        event_roadmap_raw = event.get("roadmap")
        if not event_repo_raw or not event_roadmap_raw:
            continue
        # ah#238 (codex CR follow-up): a non-empty RELATIVE path (e.g. repo=".") is just as
        # CWD-dependent as an empty one — Path(".").resolve() still resolves against the
        # CURRENT working directory, not the original grant site. Normal writers always store
        # absolute paths (LoopEvent.repo/roadmap are str(Path) of absolute paths), so reject
        # any event whose repo/roadmap is not an absolute path string, CWD-independently,
        # BEFORE the Path(...).resolve() construction below.
        # ah#238 (codex CR re-follow-up): check is_absolute() on the RAW string — never
        # expanduser() first, or a relative "~/repo" would expand to an absolute path under
        # the CURRENT user's $HOME and spuriously pass, rebinding the authorization through
        # $HOME rather than rejecting it as the relative path it is. A leading "~" path is
        # relative here, full stop. expanduser() is also dropped from resolution below:
        # normal writers store fully-resolved absolute paths, so no tilde expansion is ever
        # needed for a legitimate event, and Path("~baduser").expanduser() can raise
        # RuntimeError for a nonexistent user — guard the whole construction so a malformed
        # event is rejected, not a reconciliation crash.
        try:
            if not (
                Path(str(event_repo_raw)).is_absolute()
                and Path(str(event_roadmap_raw)).is_absolute()
            ):
                continue
            event_repo = Path(str(event_repo_raw)).resolve()
            event_roadmap = Path(str(event_roadmap_raw)).resolve()
        except (OSError, ValueError, RuntimeError, TypeError):
            continue
        # Bind to the ORIGINAL repo ROOT (compare repo AND roadmap): a shared/external roadmap
        # path must not transfer the authorization to a different repo root.
        if event_repo != repo.resolve() or event_roadmap != roadmap.resolve():
            continue
        metadata = event.get("metadata")
        payload = metadata.get("runner.closeout_allow_unowned_invoked") if isinstance(metadata, dict) else None
        if not isinstance(payload, dict):
            continue
        if not str(payload.get("operator_reason") or "").strip():
            continue
        event_plan = payload.get("plan_path")
        # ah#238 (codex CR residual-bypass follow-up): the RAW-string is_absolute()
        # rejection below must run whenever the EVENT carries a plan_path value, fully
        # INDEPENDENT of whether the CALLER discovered a current plan (`plan_path is not
        # None`, i.e. `find_plan_artifact` found something for this phase). The previous
        # `if event_plan and plan_path is not None:` gated the absoluteness check on the
        # current-plan branch, so when reconcile ran with NO discovered current plan (the
        # production recovery caller has no plan-existence precondition), a relative or
        # tilde EVENT plan_path skipped validation entirely and fell through to
        # `return True` below — a forged event could grant BREAKGLASS SL-2 just by
        # omitting a real plan artifact. Split the check: absoluteness is unconditional;
        # the resolved-path MATCH against the current plan only applies when a current
        # plan actually exists to compare against.
        if event_plan:
            try:
                # ah#238 (codex CR follow-up): apply the SAME raw-string is_absolute() check
                # used for repo/roadmap above to plan_path — a relative plan_path (e.g.
                # "plans/x.md") is just as CWD-dependent, and a "~/x.md" plan_path would
                # rebind through the current user's $HOME rather than being rejected as
                # relative. Check on the RAW string, BEFORE expanduser()/resolve(), so a
                # leading "~" is treated as relative here, full stop.
                if not Path(str(event_plan)).is_absolute():
                    continue
                # Defense-in-depth (same crash class as the repo/roadmap guard above):
                # expanduser() can raise RuntimeError for a "~baduser"-style plan_path, and
                # ValueError for an otherwise-well-typed string containing an embedded null
                # byte (e.g. plan_path: " "), which Path.resolve() rejects at the OS layer.
                # TypeError is included in case a malformed event ever smuggles a non-str/
                # non-PathLike JSON value (list/dict/etc.) into this field. Any of these must
                # SKIP the event (fail closed), never crash reconciliation.
                resolved_event_plan = Path(str(event_plan)).expanduser().resolve()
            except (OSError, ValueError, RuntimeError, TypeError):
                continue
            if plan_path is not None and resolved_event_plan != plan_path:
                continue
        return True
    return False


def _cleared_by_a_person(warnings: list[dict] | tuple[dict, ...]) -> bool:
    """The last thing recorded about the phase's blocker is ``reopen`` or ``reconcile --to-status
    planned``. ``warnings`` are the phase's events since its last trusted one, set aside because
    the roadmap changed. A blocker does not lose its trust that way, so it would come back."""
    for warning in reversed(warnings):
        if warning.get("status") == "blocked":
            return False
        if warning.get("action") in {"phase_reopen", "manual_recovery"}:
            return True
    return False


def _clean_planned_artifact_supersedes_blocker(repo: Path, roadmap: Path, phase: str, warnings: list[dict] | tuple[dict, ...]) -> bool:
    if not any(warning.get("source") == "event" and warning.get("status") == "planned" for warning in warnings):
        return False
    if _dirty_except_plan_manifest(repo):
        return False
    plan = find_plan_artifact(repo, phase, roadmap=roadmap)
    if not plan:
        return False
    try:
        automation = parse_automation_status(plan.read_text(encoding="utf-8"))
    except OSError:
        return False
    return automation.get("automation_status") == "planned"


def _dirty_except_plan_manifest(repo: Path) -> bool:
    try:
        lines = subprocess.check_output(["git", "-C", str(repo), "status", "--short"], text=True).splitlines()
    except Exception:
        return False
    return any(line[3:] != "plans/manifest.json" for line in lines if len(line) > 3)


def _clean_manual_repair_complete_supersedes_blocker(
    repo: Path,
    roadmap: Path,
    phase: str,
    current_roadmap_sha: str,
    current_phase_sha: dict[str, str],
) -> dict[str, object] | None:
    if _dirty(repo):
        return None
    complete_event: dict | None = None
    stale_blocked_after_complete = False
    for raw_event in read_events(repo):
        if raw_event.get("action") in DIAGNOSTIC_EVENT_ACTIONS or _is_work_unit_event(raw_event):
            continue
        event = _normalize_automation_event(repo, roadmap, raw_event, current_roadmap_sha, current_phase_sha)
        if not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]:
            continue
        event_phase = str(event.get("phase", "")).upper()
        status = event.get("status")
        if event_phase != phase:
            continue
        if not status_provenance_matches(
            str(status),
            event.get("roadmap_sha256"),
            event.get("phase_sha256"),
            current_roadmap_sha,
            current_phase_sha.get(phase),
        ):
            continue
        if status == "complete" and event.get("action") == "manual_repair" and _planned_event_clears_blocker(event):
            complete_event = event
            stale_blocked_after_complete = False
            continue
        if complete_event and status == "blocked" and _supersedable_nonhuman_repair_blocker(_event_blocker(event)):
            stale_blocked_after_complete = True
    if not complete_event or not stale_blocked_after_complete:
        return None
    return {
        "terminal_summary": _event_terminal_summary(complete_event),
        "closeout_summary": _event_closeout_summary(complete_event),
    }


def _clean_verified_dirty_closeout_recovery_supersedes_blocker(
    repo: Path,
    roadmap: Path,
    phase: str,
    current_roadmap_sha: str,
    current_phase_sha: dict[str, str],
) -> dict[str, object] | None:
    if _dirty(repo):
        return None
    latest_event: dict | None = None
    for raw_event in read_events(repo):
        if raw_event.get("action") in DIAGNOSTIC_EVENT_ACTIONS or _is_work_unit_event(raw_event):
            continue
        event = _normalize_automation_event(repo, roadmap, raw_event, current_roadmap_sha, current_phase_sha)
        if not roadmap_paths_match(event.get("repo"), event.get("roadmap"), repo, roadmap)[0]:
            continue
        # BREAKGLASS SL-2: operator attestation events are not closeout/terminal events;
        # they must not shadow the verified-dirty-closeout recovery event as latest_event.
        if event.get("action") == "closeout_allow_unowned":
            continue
        event_phase = str(event.get("phase", "")).upper()
        status = event.get("status")
        if event_phase != phase:
            continue
        if not status_provenance_matches(
            str(status),
            event.get("roadmap_sha256"),
            event.get("phase_sha256"),
            current_roadmap_sha,
            current_phase_sha.get(phase),
        ):
            continue
        latest_event = event
    if latest_event is None:
        return None
    metadata = latest_event.get("metadata")
    if not isinstance(metadata, dict):
        return None
    dirty = metadata.get("completion_dirty_worktree")
    if not isinstance(dirty, dict):
        return None
    if dirty.get("reason") != "verified_dirty_closeout_recovery":
        return None
    unowned = tuple(dirty.get("unowned_dirty_paths") or ())
    if unowned:
        # BREAKGLASS SL-2 (reconcile parity): a recorded operator attestation lifts the
        # unowned-remainder bail — EXCEPT secrets, which are never break-glassable. The
        # repo is already clean here (the closeout committed; the top-of-function _dirty
        # guard is the real secrets backstop since SL-1 never commits a secret, leaving
        # the worktree dirty); the explicit secrets check is defense-in-depth.
        if not _closeout_allow_unowned_attested(repo, roadmap, phase):
            return None
        if any(classify_unowned_path(p).sensitivity_class == "secrets" for p in unowned):
            return None
    closeout_summary = _event_closeout_summary(latest_event)
    if not closeout_summary.get("closeout_commit"):
        return None
    terminal_summary = _event_terminal_summary(latest_event)
    if terminal_summary.get("verification_status") != "passed":
        return None
    return {
        "terminal_summary": terminal_summary,
        "closeout_summary": closeout_summary,
        "auto_recovery": True,
    }


def _event_has_verified_dirty_closeout_recovery(event: dict) -> bool:
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return False
    dirty = metadata.get("completion_dirty_worktree")
    return isinstance(dirty, dict) and dirty.get("reason") == "verified_dirty_closeout_recovery"


def _supersedable_nonhuman_repair_blocker(blocker: dict) -> bool:
    if not blocker or _truthy(blocker.get("human_required")):
        return False
    summary = str(blocker.get("blocker_summary") or "")
    blocker_class = blocker.get("blocker_class")
    if blocker_class == "repeated_verification_failure":
        return (
            "did not emit a valid shared automation closeout" in summary
            or "blocked outcome without the shared blocker metadata" in summary
        )
    if blocker_class == "dirty_worktree_conflict":
        return "left dirty paths that are not closeout-safe" in summary
    return False


def _dirty(repo: Path) -> bool:
    try:
        return bool(subprocess.check_output(["git", "-C", str(repo), "status", "--short"], text=True).strip())
    except Exception:
        return False


def detect_downstream_plan_staleness(repo: Path, roadmap: Path, completed_phase: str) -> tuple[dict[str, object], ...]:
    from .discovery import parse_frontmatter, parse_roadmap_phases

    aliases = [str(alias).upper() for alias in parse_roadmap_phases(roadmap)]
    current_roadmap_sha = roadmap_sha256(roadmap)
    current_phase_sha = phase_provenance_map(roadmap)
    try:
        start = aliases.index(completed_phase.upper()) + 1
    except ValueError:
        start = 0
    stale: list[dict[str, object]] = []
    for alias in aliases[start:]:
        for plan in sorted((repo / "plans").glob("phase-plan-v*-*.md")):
            match = PLAN_RE.search(plan.name)
            if not match or match.group(2).upper() != alias:
                continue
            metadata = parse_frontmatter(plan.read_text(encoding="utf-8"))
            reasons: list[str] = []
            if metadata.get("roadmap_sha256") != current_roadmap_sha:
                reasons.append("roadmap_sha256")
            plan_phase_sha = metadata.get("phase_sha256")
            if plan_phase_sha and plan_phase_sha != current_phase_sha.get(alias):
                reasons.append("phase_sha256")
            if reasons:
                stale.append({"phase": alias, "plan": str(plan), "reasons": tuple(reasons)})
    return tuple(stale)


def invalidate_stale_downstream_plans(repo: Path, roadmap: Path, completed_phase: str) -> dict[str, object]:
    stale = detect_downstream_plan_staleness(repo, roadmap, completed_phase)
    if not stale:
        return {"status": "unchanged", "stale_plans": ()}
    next_phase = str(stale[0]["phase"])
    return {
        "status": "planning_required",
        "blocker_class": "gold_record_amendment",
        "next_skill": "codex-plan-phase",
        "next_command": f"codex-plan-phase {roadmap} {next_phase}",
        "stale_plans": stale,
    }


def _ledger_warning(
    source: str,
    phase: str,
    status: str,
    reason: str,
    *,
    raw_event: dict | None = None,
    value: object | None = None,
) -> dict:
    return _ledger_warning_record(source, phase, status, reason, raw_event=raw_event, value=value)


def _amendment_drift_fields(
    status: str,
    reason: str,
    entry_phase_sha: str | None,
    current_phase_sha: str | None,
) -> dict[str, object]:
    """#85: distinguish "a roadmap amendment changed a COMPLETED phase's hashes"
    from "this phase was genuinely never planned".

    When a phase's own roadmap block is amended in-flight its ``phase_sha256``
    drifts, and — by the completion-invalidation invariant that
    ``test_phase_block_edit_invalidates_complete_phase`` locks — the stored
    completion is (correctly) no longer trusted, so the phase falls back to
    ``unplanned``. That reclassification is right, but silent: the operator can't
    tell it apart from a phase that never had any state. Stamp the
    provenance-mismatch warning for a drifted terminal completion with a
    repairable ``gold_record_amendment`` marker (the same vocabulary
    ``invalidate_stale_downstream_plans`` uses for downstream plans) that names
    the drifted vs current hash, so ``status`` can surface a repairable signal.

    A genuinely-unplanned phase carries no ``complete``/``executed`` state or
    event here, so it never receives the marker — that asymmetry is exactly the
    "distinguish" the issue asks for."""
    if reason != "phase_mismatch" or status not in {"complete", "executed"}:
        return {}
    return {
        # `diagnostic_class`, NOT `blocker_class`: this is a warning-only marker on a
        # ledger warning, never a snapshot blocker — nothing elevates it into
        # `snapshot.blocker_class`/`human_required`. Using the real blocker key here
        # would mislead consumers/tools that scan any non-null `blocker_class` (CR:
        # codex/grok/agy). The `gold_record_amendment` VALUE reuses the same
        # vocabulary `invalidate_stale_downstream_plans` stamps for downstream plans.
        "diagnostic_class": "gold_record_amendment",
        "repairable": True,
        "amendment_drift": {
            "phase_status": status,
            "entry_phase_sha256": entry_phase_sha,
            "current_phase_sha256": current_phase_sha,
        },
        "repair_hint": (
            # A phase-hash mismatch is amendment-SHAPED but not proof of an amendment
            # (it could also be a tampered/hand-edited ledger); frame it as drift, not
            # a confirmed amendment (CR: codex).
            "Provenance drift (amendment-shaped): this completed phase's section hash "
            "no longer matches the roadmap. If a roadmap amendment changed it, restore "
            "the amended completed-phase wording or re-attest the completion against the "
            "amended roadmap, then rerun reconcile."
        ),
    }


def _ledger_warning_record(
    source: str,
    phase: str,
    status: str,
    reason: str,
    *,
    raw_event: dict | None = None,
    value: object | None = None,
) -> dict:
    warning = {
        "source": source,
        "phase": phase,
        "status": status,
        "reason": reason,
        "canonical_reason": _canonical_ledger_reason(reason),
        "value": value,
    }
    if raw_event is not None:
        warning["timestamp"] = _optional_text(raw_event.get("timestamp"))
        warning["action"] = _optional_text(raw_event.get("action"))
        warning["raw_event_summary"] = _raw_event_summary(raw_event)
    return {key: value for key, value in warning.items() if value is not None}


def _event_dedup_key(event: dict) -> tuple[object, ...]:
    phase = str(event.get("phase", "")).upper()
    automation_status = _event_automation_status(event)
    blocker_class = _event_blocker_class(event)
    return (
        _optional_text(event.get("timestamp")),
        phase,
        _optional_text(event.get("action")),
        _optional_text(event.get("status")),
        automation_status,
        blocker_class,
    )


def _event_content_signature(event: dict) -> tuple[object, ...]:
    """Stable content signature drawn from the executor's terminal_summary.

    DEF-4: the runner emits two events with identical (timestamp, phase,
    action, status, automation_status, blocker_class) keys during a single
    blocked-execute call — one carrying an empty terminal_summary, the other
    carrying the executor's dirty_paths / phase_owned_dirty_paths /
    produced_if_gates. Without a content signature they share a dedup
    identity; the first event wins and the rich one is silently dropped,
    leaving the snapshot's dirty_paths empty and the closeout auto-classifier
    unable to fire.

    Including the content signature in the dedup identity lets both events
    survive reconcile. The reducer's existing overwrite-on-non-empty +
    no-pop-on-blocked semantics then naturally surface the rich event's data.

    True byte-identical duplicates still collapse: their content signatures
    match exactly. The regression guard for that is intentional — replayed
    ledgers (e.g. after restoring `events.jsonl.bak-*`) must not double-count.
    """
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return ()
    summary = metadata.get("terminal_summary")
    if not isinstance(summary, dict):
        return ()
    return (
        tuple(sorted(str(p) for p in (summary.get("dirty_paths") or ()))),
        tuple(sorted(str(p) for p in (summary.get("phase_owned_dirty_paths") or ()))),
        tuple(sorted(str(g) for g in (summary.get("produced_if_gates") or ()))),
        _optional_text(summary.get("terminal_status")),
        _optional_text(summary.get("verification_status")),
    )


def _committed_a_plan_step(event: dict) -> bool:
    """Nothing waits for a commit after this, also if the plan does not count any more, for example
    because the roadmap was amended. The phase is then planned again."""
    return event.get("status") == "planned" and bool(_event_closeout_summary(event).get("closeout_commit"))


def _event_dedup_identity(event: dict, dedup_key: tuple[object, ...]) -> tuple[object, ...]:
    return (
        *dedup_key,
        _optional_text(event.get("roadmap_sha256")),
        _optional_text(event.get("phase_sha256")),
        event.get("schema_version"),
        _event_content_signature(event),
        # The commit of a plan step can come in the same second as another ``planned`` event.
        _event_closeout_summary(event).get("closeout_commit") if event.get("status") == "planned" else None,
    )


def _ledger_duplicate_record(event: dict, dedup_key: tuple[object, ...]) -> dict:
    timestamp, phase, action, status, automation_status, blocker_class = dedup_key
    duplicate_key = {
        "timestamp": timestamp,
        "phase": phase,
        "action": action,
        "status": status,
        "automation_status": automation_status,
        "blocker_class": blocker_class,
    }
    return {
        "phase": phase,
        "timestamp": timestamp,
        "action": action,
        "status": status,
        "automation_status": automation_status,
        "blocker_class": blocker_class,
        "duplicate_key": {key: value for key, value in duplicate_key.items() if value is not None},
        "raw_event_summary": _raw_event_summary(event),
    }


def _event_status_provenance_matches(
    event: dict,
    status: str,
    current_roadmap_sha: str,
    current_phase_sha: str | None,
) -> bool:
    if event.get("action") == "manual_recovery" and status == "unplanned":
        status = "planned"
    return status_provenance_matches(
        status,
        event.get("roadmap_sha256"),
        event.get("phase_sha256"),
        current_roadmap_sha,
        current_phase_sha,
    )


def _event_automation_status(event: dict) -> str | None:
    value = _optional_text(event.get("automation_status"))
    if value:
        return value
    automation = event.get("automation")
    if isinstance(automation, dict):
        value = _optional_text(automation.get("status") or automation.get("automation_status"))
        if value:
            return value
    metadata = event.get("metadata")
    if isinstance(metadata, dict):
        child_automation = metadata.get("child_automation")
        if isinstance(child_automation, dict):
            value = _optional_text(child_automation.get("automation_status") or child_automation.get("status"))
            if value:
                return value
        closeout = metadata.get("closeout")
        if isinstance(closeout, dict):
            value = _optional_text(closeout.get("status") or closeout.get("terminal_status"))
            if value:
                return value
        terminal = metadata.get("terminal_summary")
        if isinstance(terminal, dict):
            value = _optional_text(terminal.get("terminal_status"))
            if value:
                return value
    return None


def _event_blocker_class(event: dict) -> str | None:
    blocker = _event_blocker(event)
    value = _optional_text(blocker.get("blocker_class")) if blocker else None
    if value:
        return value
    value = _optional_text(event.get("blocker_class"))
    if value:
        return _normalize_blocker_class(value)
    automation = event.get("automation")
    if isinstance(automation, dict):
        value = _optional_text(automation.get("blocker_class") or automation.get("automation_blocker_class"))
        if value:
            return _normalize_blocker_class(value)
    metadata = event.get("metadata")
    if isinstance(metadata, dict):
        child_automation = metadata.get("child_automation")
        if isinstance(child_automation, dict):
            value = _optional_text(
                child_automation.get("automation_blocker_class") or child_automation.get("blocker_class")
            )
            if value:
                return _normalize_blocker_class(value)
        terminal = metadata.get("terminal_summary")
        if isinstance(terminal, dict):
            terminal_blocker = terminal.get("terminal_blocker")
            if isinstance(terminal_blocker, dict):
                value = _optional_text(terminal_blocker.get("blocker_class"))
                if value:
                    return _normalize_blocker_class(value)
    return None


def _canonical_ledger_reason(reason: str) -> str:
    if reason in {
        "phase_missing",
        "not_in_allowed_status_set",
        "legacy_pre_schema_v2",
        "planned_without_plan_artifact",
        "blocker_supersession",
        "event_only_status",
        "malformed_state_transition",
        "malformed_manual_recovery",
        "legacy_executor_closeout_action_normalized",
    }:
        return reason
    return "provenance_mismatch"


def _raw_event_summary(event: dict) -> dict[str, object]:
    summary = {
        "schema_version": event.get("schema_version"),
        "source": event.get("source"),
        "phase": event.get("phase"),
        "action": event.get("action"),
        "status": event.get("status"),
        "timestamp": event.get("timestamp"),
        "roadmap_sha256_present": bool(event.get("roadmap_sha256")),
        "phase_sha256_present": bool(event.get("phase_sha256")),
    }
    transition = _state_transition_metadata(event)
    if transition is not None:
        summary["state_transition"] = transition
    return {key: value for key, value in summary.items() if value not in (None, "")}


def _normalize_automation_event(repo: Path, roadmap: Path, event: dict, current_roadmap_sha: str, current_phase_sha: dict[str, str]) -> dict:
    if event.get("phase") or not isinstance(event.get("automation"), dict):
        return event

    automation = event["automation"]
    status = automation.get("status")
    artifact = automation.get("artifact")
    if status not in RECONCILE_EVENT_STATUSES or not artifact:
        return event

    # ah#238 (comprehensive follow-up): `artifact` is an untrusted ledger event field
    # (event["automation"]["artifact"]), reachable from the MAIN reconcile() event loop for
    # every event — not just the BREAKGLASS SL-2 gates. A malformed value (embedded null
    # byte -> ValueError, "~baduser" -> RuntimeError, unreadable path -> OSError, or a
    # non-str/non-PathLike JSON type slipping past str() -> TypeError) must not crash
    # reconciliation; treat it as "does not normalize" and fall through to the raw event.
    try:
        artifact_value = Path(str(artifact)).expanduser()
        artifact_path = (
            artifact_value.resolve()
            if artifact_value.is_absolute()
            else (repo.resolve() / artifact_value).resolve()
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        return event
    try:
        artifact_path.relative_to(repo.resolve())
    except ValueError:
        return event
    match = PLAN_RE.search(artifact_path.name)
    if not match or not artifact_path.exists():
        return event
    phase = match.group(2).upper()
    if not plan_matches_roadmap(repo, artifact_path, roadmap, phase):
        return event

    normalized = dict(event)
    normalized.update(
        {
            "repo": str(repo),
            "roadmap": str(roadmap),
            "phase": phase,
            "action": event.get("action", "automation"),
            "status": status,
            "source": event.get("source", "manual"),
            "schema_version": 2,
            "roadmap_sha256": current_roadmap_sha,
            "phase_sha256": current_phase_sha.get(phase),
        }
    )
    blocker = _normalize_blocker(
        {
            "human_required": _truthy(automation.get("human_required")),
            "blocker_class": automation.get("blocker_class"),
            "blocker_summary": automation.get("blocker_summary"),
            "required_human_inputs": automation.get("required_human_inputs", ()),
        }
    )
    if blocker:
        normalized["blocker"] = blocker
    return normalized


def _normalize_legacy_executor_closeout_action(event: dict) -> tuple[dict, bool]:
    metadata = event.get("metadata")
    if event.get("action") != "run" or not isinstance(metadata, dict):
        return event, False
    if not isinstance(metadata.get("executor_closeout_event"), dict):
        return event, False
    normalized = dict(event)
    normalized["action"] = "executor.closeout"
    return normalized, True


def _normalize_blocker(raw: dict) -> dict:
    human_required = _truthy(raw.get("human_required"))
    blocker_class = _normalize_blocker_class(_optional_text(raw.get("blocker_class")))
    blocker_summary = _optional_text(raw.get("blocker_summary"))
    required_human_inputs = tuple(raw.get("required_human_inputs") or ())
    access_attempts = tuple(raw.get("access_attempts") or ())
    if not human_required and not blocker_class and not blocker_summary and not required_human_inputs and not access_attempts:
        return {}
    return {
        "human_required": human_required,
        "blocker_class": blocker_class,
        "blocker_summary": blocker_summary,
        "required_human_inputs": required_human_inputs,
        "access_attempts": access_attempts,
    }


def _normalize_blocker_class(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text in BLOCKER_CLASSES:
        return text
    aliases = {
        "operator_auth_required": "account_or_billing_setup",
        "blocked_operator_unavailable": "account_or_billing_setup",
        "interactive_auth_required": "account_or_billing_setup",
        "blocked_by_external_setup": "admin_approval",
        "blocked_by_implementation": "repeated_verification_failure",
    }
    return aliases.get(text, "repeated_verification_failure")


def _event_dirty_summary(event: dict) -> dict[str, object]:
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    for key in ("completion_dirty_worktree", "plan_dirty_worktree", "incomplete_execute_dirty_worktree"):
        value = metadata.get(key)
        if isinstance(value, dict) and "dirty_paths" in value:
            return {
                "dirty_paths": list(value.get("dirty_paths", ())),
                "phase_owned_dirty_paths": list(value.get("phase_owned_dirty_paths", ())),
                "previous_phase_owned_paths": list(value.get("previous_phase_owned_paths", ())),
                "unowned_dirty_paths": list(value.get("unowned_dirty_paths", ())),
                "pre_existing_dirty_paths": list(value.get("pre_existing_dirty_paths", ())),
                "phase_owned_dirty": bool(value.get("phase_owned_dirty", False)),
                "terminal_status": value.get("terminal_status"),
            }
    # Fallback: executor's terminal_summary carries dirty_paths directly when
    # the runner hasn't (yet) wrapped them into the completion_dirty_worktree /
    # plan_dirty_worktree / incomplete_execute_dirty_worktree shapes. Without
    # this read, the closeout fallback at runner.py:6207 sees empty
    # snapshot.dirty_paths and refuses, even though the executor accurately
    # reported its phase-owned output. Skip dry-run summaries so the
    # event_only_status warning path stays intact.
    terminal_summary = metadata.get("terminal_summary")
    # Only fall back when the executor actually reported dirty work AND it's
    # not a dry-run. Empty-dirty terminal_summaries from closeout-refused
    # follow-up events would otherwise overwrite the prior executor report.
    if (
        isinstance(terminal_summary, dict)
        and terminal_summary.get("dirty_paths")
        and terminal_summary.get("terminal_status") != "dry_run"
        and not metadata.get("dry_run_only")
    ):
        return {
            "dirty_paths": list(terminal_summary.get("dirty_paths", ())),
            "phase_owned_dirty_paths": list(terminal_summary.get("phase_owned_dirty_paths", ())),
            "previous_phase_owned_paths": list(terminal_summary.get("previous_phase_owned_paths", ())),
            "unowned_dirty_paths": list(terminal_summary.get("unowned_dirty_paths", ())),
            "pre_existing_dirty_paths": list(terminal_summary.get("pre_existing_dirty_paths", ())),
            "phase_owned_dirty": bool(terminal_summary.get("phase_owned_dirty", False)),
            "terminal_status": terminal_summary.get("terminal_status"),
        }
    return {}


def _event_closeout_summary(event: dict) -> dict[str, object]:
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    closeout = metadata.get("closeout")
    if not isinstance(closeout, dict):
        manual_repair = metadata.get("manual_repair")
        closeout = manual_repair if isinstance(manual_repair, dict) and manual_repair.get("closeout_commit") else None
    if not isinstance(closeout, dict):
        return {}
    summary = {
        "closeout_mode": _optional_text(closeout.get("closeout_mode")) or ("commit" if closeout.get("closeout_commit") else None),
        "closeout_action": _optional_text(closeout.get("closeout_action")) or ("commit" if closeout.get("closeout_commit") else None),
        "closeout_commit": _optional_text(closeout.get("closeout_commit")),
        "closeout_push_ref": _optional_text(closeout.get("closeout_push_ref")),
        "closeout_refusal_reason": _optional_text(closeout.get("closeout_refusal_reason")),
        "verification_status": _optional_text(closeout.get("verification_status")) or ("passed" if closeout.get("closeout_commit") else None),
        # ah#90: surface recovery-evidence provenance at the status boundary so consumers can tell
        # a tracked-closeout recovery apart from a runner verification pass.
        "evidence_provenance": _optional_text(closeout.get("evidence_provenance")),
        # FAB (Consiliency/agent-harness#191 piece 3a): surface the producer's
        # fab_run_id so the train coordinator can PLUMB it (never recompute from the
        # head) and bind it in the durable admission ledger. Absent on every non-FAB
        # closeout (the producer sets it only on a FAB object-gate advance), so the
        # None-filter below keeps a non-FAB summary byte-for-byte unchanged.
        "fab_run_id": _optional_text(closeout.get("fab_run_id")),
    }
    return {key: value for key, value in summary.items() if value is not None}


def _closeout_completed(status: object, closeout: dict[str, object]) -> bool:
    if status == "complete":
        return True
    if status == "blocked":
        return False
    if status == "planned":
        return False
    if closeout.get("verification_status") in {"blocked", "failed"}:
        return False
    action = closeout.get("closeout_action")
    commit = closeout.get("closeout_commit")
    return bool(commit and action in {"commit", "push", "push_refused"})


def _event_terminal_summary(event: dict) -> dict[str, object]:
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    terminal = metadata.get("terminal_summary")
    if not isinstance(terminal, dict):
        return {}
    summary = {
        "terminal_status": _optional_text(terminal.get("terminal_status")),
        "terminal_blocker": terminal.get("terminal_blocker"),
        "verification_status": _optional_text(terminal.get("verification_status")),
        "next_action": _optional_text(terminal.get("next_action")),
        "dirty_paths": list(terminal.get("dirty_paths", ())),
        "phase_owned_dirty": bool(terminal.get("phase_owned_dirty", False)),
        "phase_owned_dirty_paths": list(terminal.get("phase_owned_dirty_paths", ())),
        "previous_phase_owned_paths": list(terminal.get("previous_phase_owned_paths", ())),
        "unowned_dirty_paths": list(terminal.get("unowned_dirty_paths", ())),
        "pre_existing_dirty_paths": list(terminal.get("pre_existing_dirty_paths", ())),
        "artifact_paths": dict(terminal.get("artifact_paths", {})) if isinstance(terminal.get("artifact_paths"), dict) else {},
    }
    return {key: value for key, value in summary.items() if value is not None}


def _event_only_repeats_status(event: dict) -> bool:
    """A note the runner writes with the phase's status at that moment: an operator stop,
    a coordinator step, the ``--max-phases`` hint or a dry run. It is not an outcome of the
    phase, so ``blocked`` with no blocker does not mean the blocker is gone."""
    action = str(event.get("action") or "")
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    return (
        action == "operator_halt"
        or action.startswith("coordinator.")
        or "max_phases_hint" in metadata
        or metadata.get("dry_run_only") is True
    )


def _event_refused_before_launch(event: dict) -> bool:
    """A blocked event that only says a run could not start: another phase's dirty files, a
    second runner, a maintenance loop, invalid rotation options or unfinished lane recovery.
    The runner writes these before it looks at the phase's own blocker. Lanes that ran and
    then failed give the same lane reason, but that event has a terminal summary."""
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}

    def reason(key: str) -> object:
        return metadata[key].get("reason") if isinstance(metadata.get(key), dict) else None

    return event.get("status") == "blocked" and (
        event.get("action") == "start_gate_refused"
        or "dispatch_lock" in metadata
        or "active_loop" in metadata
        or reason("rotation") == "invalid_rotation_options"
        or (reason("lane_scheduler") == "lane_recovery_required" and "terminal_summary" not in metadata)
    )


def _event_terminal_summary_is_event_only(event: dict, terminal: dict[str, object]) -> bool:
    if terminal.get("terminal_status") != "dry_run":
        return False
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return False
    if metadata.get("dry_run_only") is True:
        return True
    launch = metadata.get("launch")
    return isinstance(launch, dict) and (launch.get("dry_run") is True or launch.get("dry_run_only") is True)


def _default_closeout_summary(terminal_status: object) -> dict[str, object]:
    verification_status = "passed" if terminal_status == "complete" else "not_run"
    return {
        "closeout_mode": "manual",
        "closeout_action": "awaiting_phase_closeout",
        "verification_status": verification_status,
    }


def _planned_event_clears_blocker(event: dict) -> bool:
    transition = _state_transition_metadata(event)
    if transition is not None and event.get("status") in {"planned", "executing"}:
        return transition.get("reason") == "repair_precondition_cleared"
    recovery = _manual_recovery_metadata(event)
    if recovery is not None and event.get("status") in {"planned", "unplanned"}:
        return bool(recovery.get("clears_blocker"))
    # phase_reopen is explicit operator intent to re-dispatch from a stuck
    # status (typed event with --reason); always clears any prior blocker.
    if event.get("action") == "phase_reopen" and event.get("status") == "planned":
        return True
    # agent-harness#2824: the plan's commit is pushed now; only that push blocked the phase.
    closeout = metadata.get("closeout") if isinstance(metadata := event.get("metadata"), dict) else None
    if isinstance(closeout, dict) and closeout.get("pushed_after_failure") is True:
        return True
    if event.get("action") != "manual_repair":
        return False
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return False
    manual_repair = metadata.get("manual_repair")
    if isinstance(manual_repair, dict):
        return bool(manual_repair.get("clears_blocker"))
    return bool(metadata.get("clears_blocker"))


def _manual_recovery_metadata(event: dict) -> dict[str, object] | None:
    if event.get("action") != "manual_recovery":
        return None
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return None
    recovery = metadata.get("manual_recovery")
    if not isinstance(recovery, dict):
        return None
    required = ("from", "to", "reason", "trigger")
    if any(not _optional_text(recovery.get(key)) for key in required):
        return None
    if recovery.get("from") != "blocked":
        return None
    if recovery.get("to") not in {"planned", "unplanned"}:
        return None
    if recovery.get("to") != event.get("status"):
        return None
    if recovery.get("trigger") != "cli":
        return None
    if recovery.get("verification_status") != "not_run":
        return None
    if not recovery.get("clears_blocker"):
        return None
    return recovery


def _state_transition_metadata(event: dict) -> dict[str, object] | None:
    if event.get("action") != "state_transition":
        return None
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return None
    transition = metadata.get("state_transition")
    if not isinstance(transition, dict):
        return None
    required = ("from", "to", "reason", "trigger")
    if any(not _optional_text(transition.get(key)) for key in required):
        return None
    return transition


def _event_clears_terminal_summary(event: dict, status: object) -> bool:
    if _manual_recovery_metadata(event) is not None and status in {"planned", "unplanned"}:
        return True
    if event.get("action") == "phase_reopen" and status == "planned":
        return True
    if event.get("action") == "manual_repair":
        metadata = event.get("metadata")
        if isinstance(metadata, dict):
            manual_repair = metadata.get("manual_repair")
            if isinstance(manual_repair, dict) and manual_repair.get("clears_blocker") and status in {"complete", "planned"}:
                return True
            if metadata.get("clears_blocker") and status in {"complete", "planned"}:
                return True
    if status != "complete":
        return False
    return event.get("action") in {"execute", "run", "manual"}


def _optional_text(value: object) -> object | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lower() in {"", "none", "null"}:
            return None
        if stripped.startswith("<") and stripped.endswith(">") and "none" in stripped.lower():
            return None
        return stripped
    return value


def _snapshot_blocker_phase(
    snapshot: StateSnapshot, current_roadmap_sha: str, current_phase_sha: dict[str, str]
) -> str | None:
    """The blocked phase a saved snapshot's blocker belongs to, or None if it is stale.

    A snapshot reports its current phase's blocker. If that phase is not blocked there,
    the first trusted blocked phase takes it, so a saved human stop is not lost.
    """
    trusted = [
        phase
        for phase, status in snapshot.phases.items()
        if status == "blocked"
        and status_provenance_matches(status, snapshot.roadmap_sha256, snapshot.phase_sha256.get(phase), current_roadmap_sha, current_phase_sha.get(phase))
    ]
    if snapshot.phases.get(snapshot.current_phase) == "blocked":
        return snapshot.current_phase if snapshot.current_phase in trusted else None
    return trusted[0] if trusted else None


def _needs_person(blocker: dict) -> bool:
    """The flag says so, or the class is one that only a person can clear. The runner
    records a failed sign-in without the flag (agent-harness#2785)."""
    return _truthy(blocker.get("human_required")) or blocker.get("blocker_class") in STICKY_BLOCKER_CLASSES


_DIRTY_PATH_FIELDS = (
    "dirty_paths", "phase_owned_dirty_paths", "previous_phase_owned_paths", "unowned_dirty_paths",
    "pre_existing_dirty_paths",
)


def _committed_but_not_pushed(
    phase: str, terminal: dict[str, object] | None, closeout: dict[str, object], blocker: dict
) -> dict[str, object]:
    """agent-harness#2824: the snapshot fields of a phase whose push failed. What its launch
    recorded as dirty is committed since, and the way on is the blocker's own first step."""
    clean = {**{key: () for key in _DIRTY_PATH_FIELDS}, "phase_owned_dirty": False}
    return {
        **clean,
        "terminal_summary": {
            "verification_status": closeout.get("verification_status"), **(terminal or {}), "phase": phase, **clean,
            "terminal_status": "blocked",
            "terminal_blocker": {key: blocker.get(key) for key in ("human_required", "blocker_class", "blocker_summary")},
            "next_action": next(iter(blocker.get("required_human_inputs") or ()), None),
        },
    }


def _phase_blocker(
    repo: Path, roadmap: Path, phases: dict[str, str], phase: str | None, blockers: dict[str, dict]
) -> dict:
    """One phase's blocker as the snapshot's five blocker fields, empty when the phase
    is not stopped. A blocker in the phase's plan replaces a recorded one, unless only the
    recorded one needs a person."""
    status = phases.get(phase) if phase else None
    recorded = blockers.get(phase, {}) if status in {"blocked", "executed"} else {}
    blocker = recorded
    if status == "blocked" and not recorded.get("human_required"):
        in_plan = _plan_blocker(repo, roadmap, phase)
        if in_plan and (_needs_person(in_plan) or not _needs_person(recorded)):
            blocker = in_plan
    return {
        "human_required": _truthy(blocker.get("human_required")),
        "blocker_class": blocker.get("blocker_class"),
        "blocker_summary": blocker.get("blocker_summary"),
        "required_human_inputs": tuple(blocker.get("required_human_inputs", ())),
        "access_attempts": tuple(recorded.get("access_attempts", ())),
    }


def _current_phase(phases: dict[str, str]) -> str | None:
    for preferred_status in ("blocked", "awaiting_phase_closeout", "unknown", "executing", "executed", "planned", "unplanned"):
        for phase, status in phases.items():
            if status == preferred_status:
                return phase
    return None


def _truthy(value: object) -> bool:
    return value is True or str(value).lower() == "true"


def pending_run_scratch_for_phase(
    repo: Path,
    phase: str,
    *,
    roadmap: Path | None = None,
) -> dict[str, object] | None:
    """Return the latest unresolved persisted ``run_scratch`` metadata for ``phase``.

    Replays ``.phase-loop/events.jsonl`` strictly for ``phase`` (and for ``roadmap``
    when provided, via :func:`roadmap_paths_match`, so roadmaps in the same repo
    sharing a phase alias never collide). Failed closeout retries that emit ordinary
    events leave the pending scratch intact; only a ``run_scratch_resolved``
    diagnostic event carrying the matching ``scratch_token`` clears it (or a newer
    ``run_scratch`` replaces it).
    """
    from .run_scratch import RunScratchHandle

    target_phase = str(phase or "").strip().upper()
    if not target_phase:
        return None
    pending: dict[str, object] | None = None
    for raw_event in read_events(repo):
        if not isinstance(raw_event, dict):
            continue
        if roadmap is not None and not roadmap_paths_match(
            raw_event.get("repo"), raw_event.get("roadmap"), repo, roadmap
        )[0]:
            continue
        event_phase = str(raw_event.get("phase") or "").strip().upper()
        if event_phase != target_phase:
            continue
        metadata = raw_event.get("metadata")
        if not isinstance(metadata, dict):
            continue
        if raw_event.get("action") == "run_scratch_resolved":
            resolved_token = metadata.get("scratch_token")
            if (
                pending is not None
                and isinstance(resolved_token, str)
                and resolved_token
                and pending.get("scratch_token") == resolved_token
            ):
                pending = None
            continue
        raw_scratch = metadata.get("run_scratch")
        if isinstance(raw_scratch, dict) and RunScratchHandle.from_metadata(repo, raw_scratch) is not None:
            pending = dict(raw_scratch)
    return pending
