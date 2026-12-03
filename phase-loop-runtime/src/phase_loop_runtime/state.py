from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import replace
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

from .git_topology import attach_git_topology
from .models import EPOCH_UTC_ISO, StateSnapshot, WorkUnitState, utc_now
from .provenance import snapshot_provenance, work_unit_provenance
from .roadmap_authority import assert_roadmap_authorized
from .runtime_paths import (
    ensure_phase_loop_excluded,
    normalize_roadmap_path,
    phase_loop_state_file,
    phase_loop_state_read_file,
    work_unit_roadmap_matches,
)


def state_path(repo: Path) -> Path:
    return phase_loop_state_file(repo)


def state_read_path(repo: Path) -> Path:
    return phase_loop_state_read_file(repo)


def write_state(repo: Path, snapshot: StateSnapshot) -> None:
    from .runtime_paths import mkdir_non_group_writable

    assert_roadmap_authorized(repo, snapshot.roadmap)
    ensure_phase_loop_excluded(repo)
    snapshot = attach_git_topology(repo, snapshot)
    path = state_path(repo)
    mkdir_non_group_writable(path.parent, mode=0o755)
    fd, temp_name = tempfile.mkstemp(prefix="state.", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(snapshot.to_json(), handle, indent=2, sort_keys=True, allow_nan=False)
            handle.write("\n")
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def load_state(repo: Path) -> StateSnapshot | None:
    path = state_read_path(repo)
    if not path.exists():
        return None
    data = _loads_strict(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("phase-loop state must be a JSON object")
    phases = data.get("phases", {})
    if not isinstance(phases, dict):
        raise ValueError("phase-loop state phases must be a JSON object")
    schema_version = data.get("schema_version", 1)
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError("phase-loop state schema_version must be an integer")
    work_units = _valid_work_unit_records(data.get("work_units", {}))
    latest_work_unit = data.get("latest_work_unit")
    if isinstance(latest_work_unit, dict):
        try:
            latest_work_unit = WorkUnitState.from_json(
                latest_work_unit,
                default_timestamp=EPOCH_UTC_ISO,
            ).to_json()
        except (KeyError, TypeError, ValueError):
            latest_work_unit = None
    else:
        latest_work_unit = None
    return StateSnapshot(
        timestamp=data["timestamp"],
        repo=data["repo"],
        roadmap=data["roadmap"],
        phases=phases,
        current_phase=data.get("current_phase"),
        last_action=data.get("last_action"),
        model=data.get("model"),
        reasoning_effort=data.get("reasoning_effort"),
        source=data.get("source"),
        override_reason=data.get("override_reason"),
        human_required=data.get("human_required", False),
        blocker_class=data.get("blocker_class"),
        blocker_summary=data.get("blocker_summary"),
        required_human_inputs=tuple(data.get("required_human_inputs", ())),
        access_attempts=tuple(data.get("access_attempts", ())),
        dirty_paths=tuple(data.get("dirty_paths", ())),
        phase_owned_dirty_paths=tuple(data.get("phase_owned_dirty_paths", ())),
        previous_phase_owned_paths=tuple(data.get("previous_phase_owned_paths", ())),
        unowned_dirty_paths=tuple(data.get("unowned_dirty_paths", ())),
        pre_existing_dirty_paths=tuple(data.get("pre_existing_dirty_paths", ())),
        phase_owned_dirty=data.get("phase_owned_dirty", False),
        terminal_summary=data.get("terminal_summary"),
        latest_metric=data.get("latest_metric"),
        metrics_summary=data.get("metrics_summary"),
        closeout_terminal_status=data.get("closeout_terminal_status"),
        closeout_summary=data.get("closeout_summary"),
        work_units=work_units,
        latest_work_unit=latest_work_unit,
        schema_version=schema_version,
        roadmap_sha256=data.get("roadmap_sha256"),
        phase_sha256=data.get("phase_sha256", {}),
        ledger_warnings=tuple(data.get("ledger_warnings", ())),
        git_topology=data.get("git_topology"),
    )


def _valid_work_unit_records(raw: object) -> dict[str, dict]:
    if not isinstance(raw, dict):
        return {}
    records: dict[str, dict] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        try:
            state = WorkUnitState.from_json(value, default_timestamp=EPOCH_UTC_ISO)
        except (KeyError, TypeError, ValueError):
            continue
        records[str(key)] = state.to_json()
    return records


def load_work_unit_state(
    repo: Path,
    *,
    roadmap: Path | str | None = None,
) -> dict[str, WorkUnitState]:
    snapshot = load_state(repo)
    if snapshot is None:
        return {}
    if roadmap is not None and not work_unit_roadmap_matches(
        snapshot.repo,
        snapshot.roadmap,
        repo,
        roadmap,
    )[0]:
        return {}
    records: dict[str, WorkUnitState] = {}
    for key, value in snapshot.work_units.items():
        if not isinstance(value, dict):
            continue
        try:
            state = WorkUnitState.from_json(value, default_timestamp=EPOCH_UTC_ISO)
        except (KeyError, TypeError, ValueError):
            continue
        records[state.work_unit_id or str(key)] = state
    return records


def preserve_same_roadmap_work_units(
    repo: Path,
    snapshot: StateSnapshot,
    *,
    roadmap: Path | str | None = None,
) -> StateSnapshot:
    """Preserve same-roadmap persisted work units on phase-only/error StateSnapshot writes.

    Only applies when ``snapshot.work_units`` is empty; authoritative reconciled snapshots
    must pass their own projection without calling this helper. Normalizes both stored
    and target roadmap paths via ``work_unit_roadmap_matches`` and fails closed on blank
    or mismatched roadmaps.
    """
    if snapshot.work_units:
        return snapshot
    target_roadmap = roadmap if roadmap is not None else snapshot.roadmap
    target_path = normalize_roadmap_path(repo, target_roadmap)
    if target_path is None:
        return snapshot
    existing = load_state(repo)
    if existing is None or not existing.work_units:
        return snapshot
    if not work_unit_roadmap_matches(existing.repo, existing.roadmap, repo, target_path)[0]:
        return snapshot
    return replace(
        snapshot,
        work_units=dict(existing.work_units),
        latest_work_unit=existing.latest_work_unit,
    )


def write_work_unit_state(
    repo: Path,
    state: WorkUnitState,
    *,
    roadmap: Path | None = None,
    plan: Path | None = None,
    stamp_provenance: bool = True,
) -> StateSnapshot:
    snapshot = load_state(repo)
    resolved_roadmap = normalize_roadmap_path(repo, roadmap) if roadmap is not None else None
    if resolved_roadmap is not None and snapshot is not None:
        if not work_unit_roadmap_matches(snapshot.repo, snapshot.roadmap, repo, resolved_roadmap)[0]:
            snapshot = None
    effective_roadmap = resolved_roadmap or (
        normalize_roadmap_path(repo, snapshot.roadmap) if snapshot is not None else None
    )
    if stamp_provenance and effective_roadmap is not None and effective_roadmap.is_file():
        computed = work_unit_provenance(repo, effective_roadmap, state.identity.phase, plan=plan)
        updates: dict[str, object] = {}
        if state.roadmap_sha256 is None and "roadmap_sha256" in computed:
            updates["roadmap_sha256"] = computed["roadmap_sha256"]
        if state.phase_sha256 is None and "phase_sha256" in computed:
            updates["phase_sha256"] = computed["phase_sha256"]
        if state.plan_sha256 is None and "plan_sha256" in computed:
            updates["plan_sha256"] = computed["plan_sha256"]
        if state.provenance_status is None and (
            updates.get("phase_sha256") or state.phase_sha256 or updates.get("plan_sha256") or state.plan_sha256
        ):
            updates["provenance_status"] = "verified"
        if updates:
            state = replace(state, **updates)
    work_units = dict(snapshot.work_units) if snapshot else {}
    work_units[state.work_unit_id] = state.to_json()
    phases = dict(snapshot.phases) if snapshot else {}
    snap_roadmap_sha = snapshot.roadmap_sha256 if snapshot else None
    snap_phase_sha = dict(snapshot.phase_sha256) if snapshot else {}
    if effective_roadmap is not None and effective_roadmap.is_file() and (snap_roadmap_sha is None or not snap_phase_sha):
        prov = snapshot_provenance(effective_roadmap)
        if snap_roadmap_sha is None:
            snap_roadmap_sha = prov.get("roadmap_sha256")
        if not snap_phase_sha:
            snap_phase_sha = dict(prov.get("phase_sha256") or {})
    snapshot = StateSnapshot(
        timestamp=utc_now(),
        repo=str(repo),
        roadmap=str(roadmap if roadmap is not None else (snapshot.roadmap if snapshot else "")),
        phases=phases,
        current_phase=snapshot.current_phase if snapshot else state.identity.phase,
        last_action=snapshot.last_action if snapshot else "work_unit",
        human_required=snapshot.human_required if snapshot else False,
        blocker_class=snapshot.blocker_class if snapshot else None,
        blocker_summary=snapshot.blocker_summary if snapshot else None,
        required_human_inputs=snapshot.required_human_inputs if snapshot else (),
        access_attempts=snapshot.access_attempts if snapshot else (),
        dirty_paths=snapshot.dirty_paths if snapshot else (),
        phase_owned_dirty_paths=snapshot.phase_owned_dirty_paths if snapshot else (),
        previous_phase_owned_paths=snapshot.previous_phase_owned_paths if snapshot else (),
        unowned_dirty_paths=snapshot.unowned_dirty_paths if snapshot else (),
        pre_existing_dirty_paths=snapshot.pre_existing_dirty_paths if snapshot else (),
        phase_owned_dirty=snapshot.phase_owned_dirty if snapshot else False,
        terminal_summary=snapshot.terminal_summary if snapshot else None,
        latest_metric=snapshot.latest_metric if snapshot else None,
        metrics_summary=snapshot.metrics_summary if snapshot else None,
        closeout_terminal_status=snapshot.closeout_terminal_status if snapshot else None,
        closeout_summary=snapshot.closeout_summary if snapshot else None,
        work_units=work_units,
        latest_work_unit=state.to_json(),
        schema_version=snapshot.schema_version if snapshot else 2,
        roadmap_sha256=snap_roadmap_sha,
        phase_sha256=snap_phase_sha,
        ledger_warnings=snapshot.ledger_warnings if snapshot else (),
        git_topology=snapshot.git_topology if snapshot else None,
    )
    write_state(repo, snapshot)
    return snapshot
