from __future__ import annotations

import json
import math
import os
from dataclasses import replace
from pathlib import Path
from typing import Mapping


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

from .git_topology import attach_git_topology, collect_git_topology
from .models import (
    DISPATCH_NO_START_METADATA_KEY,
    EXECUTORS,
    LANE_WAVE_SUMMARY_METADATA_KEY,
    ROUTED_EXECUTORS,
    ROUTED_PROVIDER_REQUIRED_EVENT_KEY,
    LoopEvent,
    WorkUnitEventMetadata,
)
from .roadmap_authority import assert_roadmap_authorized
from .runtime_paths import ensure_phase_loop_excluded, phase_loop_event_file, phase_loop_event_read_files


def event_path(repo: Path) -> Path:
    return phase_loop_event_file(repo)


def event_read_paths(repo: Path) -> tuple[Path, ...]:
    return phase_loop_event_read_files(repo)


def append_event(repo: Path, event: LoopEvent) -> None:
    event = _event_with_closeout_metadata(event)
    event = attach_git_topology(repo, event)
    append_payload(
        repo,
        event.to_json(),
        roadmap=event.roadmap,
    )


# --- agent-harness#2051: authoring-dispatch evidence ------------------------------------
# The writer (``append_payload``) and the governed-review reader
# (``governed_review.author_vendors_for_dispatch_events``) share these predicates, so
# an event is marked exactly when the reader will count it as authoring work.


def _work_unit_launch_metadata(event: Mapping) -> Mapping | None:
    """``launch_metadata`` of a work-unit LAUNCH record (``launch_work_unit_attempt`` via
    ``append_work_unit_event``), or ``None`` for any other event. Closeout data and
    executor output never reach this field."""
    if (
        event.get("event_kind") != "work_unit"
        or event.get("event_type") != "launch"
        or event.get("source") != "work_unit_ledger"
    ):
        return None
    work_unit = event.get("work_unit")
    launch = work_unit.get("launch_metadata") if isinstance(work_unit, Mapping) else None
    return launch if isinstance(launch, Mapping) else None


def _work_unit_launch_policy(event: Mapping) -> Mapping | None:
    launch = _work_unit_launch_metadata(event)
    policy = launch.get("policy") if launch is not None else None
    return policy if isinstance(policy, Mapping) else None


# Runner-owned metadata of pre-launch refusals written before ``dispatch_no_start``
# existed. Each is recognised only on a blocked event with no launch result.
_HISTORICAL_PREFLIGHT_KEYS = ("verification_preflight", "goal_coverage_preflight",
                              "auth_preflight_result", "dispatch_hints")


def _historical_no_start(event: Mapping, metadata: Mapping) -> bool:
    """Older runner records that started no worker, recognised from positive
    runner-owned evidence plus the absence of a launch result."""
    if "launch" in metadata:
        return False
    spec = metadata.get("launch_spec")
    if isinstance(spec, Mapping) and spec.get("available") is False:
        return True  # launch spec unavailable
    # Work-unit mode: the phase summary of a previewed work-unit launch.
    latest = metadata.get("latest_work_unit")
    latest_policy = latest.get("policy") if isinstance(latest, Mapping) else None
    if (metadata.get("work_unit_mode") is True and isinstance(latest_policy, Mapping)
            and latest_policy.get("dry_run") is True):
        return True
    # Concurrent lane scheduler preview: the planned aggregate of a ready wave.
    lanes = metadata.get("lane_scheduler")
    if (event.get("status") == "planned" and isinstance(lanes, Mapping)
            and lanes.get("reason") == "ready" and "decision" in lanes):
        return True
    if event.get("status") != "blocked":
        return False
    execution_policy = metadata.get("execution_policy")
    guard = metadata.get("guard")
    return (
        any(key in metadata for key in _HISTORICAL_PREFLIGHT_KEYS)
        or (isinstance(execution_policy, Mapping) and "blocked_reason" in execution_policy)
        or guard == "release_dispatch"
    )


def is_selection_only_dispatch(event: Mapping) -> bool:
    """True for an event that names a selected executor but started no worker; it keeps
    the selection for diagnostics and is not authorship. Recognised only from
    runner-owned fields:

    - ``metadata.dispatch_no_start`` (a preflight or release refusal) or
      ``metadata.dry_run_only`` (a preview);
    - a concurrent lane-wave summary (``metadata.lane_wave_summary``) or a placed
      lane's launch event (``worker_start: at_handoff``): their authorship is on the
      per-lane launch events and the placed lanes' handoff records;
    - a work-unit launch whose runner policy has ``dry_run``, or whose launch metadata
      says the placement handoff is still ``pending`` (the handoff record carries the
      authorship once a worker may have started);
    - older records with positive no-start evidence and no launch result
      (``_historical_no_start``).
    """
    metadata = event.get("metadata")
    if isinstance(metadata, Mapping):
        no_start = metadata.get(DISPATCH_NO_START_METADATA_KEY)
        if (isinstance(no_start, str) and no_start) or metadata.get("dry_run_only") is True:
            return True
        if metadata.get(LANE_WAVE_SUMMARY_METADATA_KEY) is True:
            return True
        lanes = metadata.get("lane_scheduler")
        if isinstance(lanes, Mapping) and "lane_id" in lanes and lanes.get("worker_start") == "at_handoff":
            return True  # a placed lane: its handoff record carries the authorship
        if _historical_no_start(event, metadata):
            return True
    launch = _work_unit_launch_metadata(event)
    if launch is None:
        return False
    policy = launch.get("policy")
    return launch.get("handoff") == "pending" or (
        isinstance(policy, Mapping) and policy.get("dry_run") is True
    )


def legacy_work_unit_launch_executor(event: Mapping) -> str | None:
    """The runner-selected executor of a work-unit launch record written before launch
    records carried a top-level ``selected_executor``: read from the launch policy only,
    never from closeout data or executor output. ``None`` for a preview or another event."""
    if "selected_executor" in event or is_selection_only_dispatch(event):
        return None
    policy = _work_unit_launch_policy(event)
    executor = policy.get("executor") if policy is not None else None
    if isinstance(executor, str) and executor.lower() in EXECUTORS:
        return executor.lower()
    return None


def _with_routed_provider_marker(payload: dict) -> dict:
    """Cutover marker: a routed-lane (Pi) AUTHORING dispatch written from here on must
    carry a ``routed_provider``. A preview or a known pre-launch refusal is not marked
    (``is_selection_only_dispatch``). Governed review holds on a marked event without a
    usable record and records an unmarked older one as an author overlap."""
    executor = payload.get("selected_executor")
    if (
        isinstance(executor, str)
        and executor.lower() in ROUTED_EXECUTORS
        and not is_selection_only_dispatch(payload)
    ):
        payload[ROUTED_PROVIDER_REQUIRED_EVENT_KEY] = True
    return payload


def append_work_unit_event(
    repo: Path,
    event: WorkUnitEventMetadata,
    *,
    roadmap: Path | None = None,
    plan: Path | None = None,
    roadmap_sha256: str | None = None,
    phase_sha256: str | None = None,
    plan_sha256: str | None = None,
    stamp_provenance: bool = True,
) -> None:
    authorized_roadmap = assert_roadmap_authorized(repo, roadmap)
    effective_roadmap = roadmap or authorized_roadmap
    payload = event.to_json()
    closeout = _extract_work_unit_closeout(payload)
    if closeout is not None:
        payload["metadata"] = _pipeline_metadata(closeout)
    provenance_fields: dict[str, str] = {}
    if stamp_provenance and effective_roadmap is not None:
        from .provenance import work_unit_provenance

        provenance_fields.update(
            work_unit_provenance(
                repo,
                Path(effective_roadmap),
                event.identity.phase,
                plan=plan,
            )
        )
    if roadmap_sha256 is not None:
        provenance_fields["roadmap_sha256"] = roadmap_sha256
    if phase_sha256 is not None:
        provenance_fields["phase_sha256"] = phase_sha256
    if plan_sha256 is not None:
        provenance_fields["plan_sha256"] = plan_sha256
    payload.update(
        {
            "repo": str(repo),
            "roadmap": str(effective_roadmap or ""),
            "phase": event.identity.phase,
            "action": "work_unit",
            "status": event.status,
            "source": "work_unit_ledger",
            "schema_version": 2,
            "git_topology": collect_git_topology(repo),
            **provenance_fields,
        }
    )
    append_payload(repo, payload, roadmap=effective_roadmap)


def append_payload(
    repo: Path,
    payload: dict,
    *,
    roadmap: str | Path | None,
    active_ledger: bool = False,
) -> None:
    """Append one event. ``active_ledger`` (agent-harness#2051) appends to the ledger the
    reader currently replays (``event_read_paths``), so a diagnostic record in a
    workspace that only has the legacy ledger extends that history instead of starting
    a canonical file that would hide it."""
    from .runtime_paths import mkdir_non_group_writable

    assert_roadmap_authorized(repo, roadmap)
    ensure_phase_loop_excluded(repo)
    path = event_read_paths(repo)[0] if active_ledger else event_path(repo)
    mkdir_non_group_writable(path.parent, mode=0o755)
    # agent-harness#2051: the one shared write boundary for dispatch and work-unit events.
    _append_jsonl(path, _with_routed_provider_marker(dict(payload)))


def _append_jsonl(path: Path, payload: dict) -> None:
    encoded = (json.dumps(payload, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)


def read_events(repo: Path) -> list[dict]:
    events: list[dict] = []
    for path in event_read_paths(repo):
        if not path.exists():
            continue
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                _check_json_depth(line)
                event = json.loads(
                    line,
                    object_pairs_hook=_strict_object_pairs,
                    parse_constant=_reject_non_finite_constant,
                )
                if not isinstance(event, dict):
                    raise ValueError("event JSONL line must decode to an object")
                event.setdefault("schema_version", 1)
                events.append(event)
    return events


def read_work_unit_events(repo: Path, work_unit_id: str | None = None) -> list[dict]:
    records: list[dict] = []
    for event in read_events(repo):
        if event.get("event_kind") != "work_unit":
            continue
        work_unit = event.get("work_unit")
        if not isinstance(work_unit, dict):
            metadata = event.get("metadata")
            work_unit = metadata.get("work_unit") if isinstance(metadata, dict) else None
        if not isinstance(work_unit, dict):
            continue
        if work_unit_id is not None and work_unit.get("work_unit_id") != work_unit_id:
            continue
        records.append(event)
    return records


def _event_with_closeout_metadata(event: LoopEvent) -> LoopEvent:
    metadata = dict(event.metadata or {})
    closeout = _extract_closeout(metadata)
    if closeout is None:
        return event
    metadata.update(_pipeline_metadata(closeout))
    return replace(event, metadata=metadata)


def _extract_closeout(metadata: dict) -> dict | None:
    from .closeout import phase_loop_closeout_diagnostic

    closeout = metadata.get("phase_loop_closeout")
    if not isinstance(closeout, dict):
        terminal = metadata.get("terminal_summary")
        closeout = terminal.get("phase_loop_closeout") if isinstance(terminal, dict) else None
    if isinstance(closeout, dict) and phase_loop_closeout_diagnostic(closeout) is None:
        return closeout
    return None


def _extract_work_unit_closeout(payload: dict) -> dict | None:
    from .closeout import phase_loop_closeout_diagnostic

    work_unit = payload.get("work_unit")
    if not isinstance(work_unit, dict):
        return None
    closeout_summary = work_unit.get("closeout_summary")
    closeout = closeout_summary.get("phase_loop_closeout") if isinstance(closeout_summary, dict) else None
    if isinstance(closeout, dict) and phase_loop_closeout_diagnostic(closeout) is None:
        return closeout
    return None


def _pipeline_metadata(closeout: dict) -> dict:
    source_bundle = closeout.get("source_bundle") if isinstance(closeout.get("source_bundle"), dict) else {}
    artifacts = closeout.get("artifacts") if isinstance(closeout.get("artifacts"), dict) else {}
    verification = closeout.get("verification") if isinstance(closeout.get("verification"), dict) else {}
    blocker = closeout.get("blocker") if isinstance(closeout.get("blocker"), dict) else {}
    impact = closeout.get("source_truth_impact") if isinstance(closeout.get("source_truth_impact"), dict) else {}
    return {
        "phase_loop_closeout": closeout,
        "phase_alias": closeout.get("phase_alias") or closeout.get("phase"),
        "pipeline_phase_id": source_bundle.get("phase_id") or closeout.get("pipeline_phase_id"),
        "source_bundle_path": source_bundle.get("path") or closeout.get("source_bundle_path"),
        "source_bundle_sha256": source_bundle.get("sha256") or closeout.get("source_bundle_sha256"),
        "pipeline_mode": source_bundle.get("pipeline_mode"),
        "verification_status": verification.get("status") or closeout.get("verification_status"),
        "changed_paths": artifacts.get("changed_paths") or closeout.get("changed_paths") or [],
        "evidence_refs": artifacts.get("evidence_refs") or closeout.get("evidence_refs") or [],
        "blocker_class": blocker.get("blocker_class"),
        "source_truth_impact": impact,
        "canonical_refresh_recommended": impact.get("canonical_refresh_recommended", False),
        "canonical_refresh_reason_codes": impact.get("canonical_refresh_reason_codes") or [],
        "changed_path_boundaries": impact.get("changed_path_boundaries") or [],
        "changed_path_categories": sorted(
            {
                str(item.get("category"))
                for item in impact.get("changed_path_boundaries") or []
                if isinstance(item, dict) and item.get("category")
            }
        ),
    }
