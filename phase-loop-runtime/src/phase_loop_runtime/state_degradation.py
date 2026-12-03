from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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

from .models import utc_now
from .runtime_paths import ensure_phase_loop_excluded, phase_loop_executor_degradation_file


DEMOTION_MODES = ("proof_gated", "manual_only")


@dataclass(frozen=True)
class ExecutorDegradationRecord:
    since: str
    ttl_seconds: int
    demoted_to: str
    reason: str
    source_phase: str
    blocker_summary: str

    def to_json(self) -> dict[str, object]:
        return {
            "blocker_summary": self.blocker_summary,
            "demoted_to": self.demoted_to,
            "reason": self.reason,
            "since": self.since,
            "source_phase": self.source_phase,
            "ttl_seconds": self.ttl_seconds,
        }

    @classmethod
    def from_json(cls, data: object) -> "ExecutorDegradationRecord":
        if not isinstance(data, dict):
            raise ValueError("degradation record must be an object")
        demoted_to = str(data["demoted_to"])
        if demoted_to not in DEMOTION_MODES:
            raise ValueError("invalid demotion mode")
        ttl_seconds = int(data["ttl_seconds"])
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be non-negative")
        since = str(data["since"])
        _parse_timestamp(since)
        return cls(
            since=since,
            ttl_seconds=ttl_seconds,
            demoted_to=demoted_to,
            reason=str(data["reason"]),
            source_phase=str(data["source_phase"]),
            blocker_summary=str(data["blocker_summary"]),
        )


def load_degradation(repo: Path) -> dict[str, ExecutorDegradationRecord]:
    path = phase_loop_executor_degradation_file(repo)
    if not path.exists():
        return {}
    try:
        data = _loads_strict(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    records: dict[str, ExecutorDegradationRecord] = {}
    for executor, value in data.items():
        try:
            records[str(executor)] = ExecutorDegradationRecord.from_json(value)
        except (KeyError, TypeError, ValueError):
            continue
    return records


def record_degradation(
    repo: Path,
    executor: str,
    reason: str,
    source_phase: str,
    blocker_summary: str,
    ttl_seconds: int,
    demoted_to: str = "proof_gated",
) -> None:
    if demoted_to not in DEMOTION_MODES:
        raise ValueError("invalid demotion mode")
    ensure_phase_loop_excluded(repo)
    records = load_degradation(repo)
    records[str(executor)] = ExecutorDegradationRecord(
        since=utc_now(),
        ttl_seconds=int(ttl_seconds),
        demoted_to=demoted_to,
        reason=str(reason),
        source_phase=str(source_phase),
        blocker_summary=str(blocker_summary),
    )
    _write_degradation(repo, records)


def clear(repo: Path) -> None:
    try:
        phase_loop_executor_degradation_file(repo).unlink()
    except FileNotFoundError:
        return


def active_degraded_executors(repo: Path, *, now: datetime | None = None) -> set[str]:
    current = now or datetime.now(timezone.utc)
    return {
        executor
        for executor, record in load_degradation(repo).items()
        if not _expired(record, current)
    }


def _write_degradation(repo: Path, records: dict[str, ExecutorDegradationRecord]) -> None:
    from .runtime_paths import mkdir_non_group_writable

    path = phase_loop_executor_degradation_file(repo)
    mkdir_non_group_writable(path.parent, mode=0o755)
    fd, temp_name = tempfile.mkstemp(prefix="executor-degradation.", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({key: records[key].to_json() for key in sorted(records)}, handle, indent=2, sort_keys=True, allow_nan=False)
            handle.write("\n")
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _expired(record: ExecutorDegradationRecord, now: datetime) -> bool:
    return _parse_timestamp(record.since) + timedelta(seconds=record.ttl_seconds) <= now


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
