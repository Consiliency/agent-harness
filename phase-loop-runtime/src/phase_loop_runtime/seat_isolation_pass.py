"""Host-local publication and consumption of verified isolation passes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
import hashlib
import json
import re
import time
from pathlib import Path

from . import seat_jail
from .seat_isolation_boundary import VerifiedBoundary
from . import seat_jail_autoqualify
from .seat_isolation_probe import PROBE_DEADLINE_S
from .seat_jail_qualification import QualificationError
from .seat_qualification_ledger import _atomic_write_private_json

PASS_SCHEMA = "seat_isolation_pass.v1"
EVIDENCE_SCHEMA = "seat_isolation_evidence.v1"


class BoundaryUnavailable(QualificationError):
    def __init__(self, reason: str):
        super().__init__(f"seat jail qualification unavailable ({reason})")
        self.reason = reason
        self.code = f"seat_jail_qualification_{reason}"


def preflight(verify, projection, *, deadline_at=None, force=False) -> ValidatedPass:
    """Qualify with the exact projection held by this caller."""
    from .seat_isolation_probe import _PROBE_DEADLINE_AT, qualify_boundary

    def qualify(expected):
        probe_deadline = time.monotonic() + PROBE_DEADLINE_S
        if deadline_at is not None and probe_deadline > deadline_at:
            raise BoundaryUnavailable("deadline_insufficient")
        token = _PROBE_DEADLINE_AT.set(probe_deadline)
        try:
            result = qualify_boundary(expected, projection=projection)
            if time.monotonic() >= probe_deadline:
                raise TimeoutError("isolation qualification deadline expired")
            return result
        finally:
            _PROBE_DEADLINE_AT.reset(token)

    return ensure_boundary_pass(verify, qualify=qualify, deadline_at=deadline_at, force=force)


ValidatedPass = tuple[dict[str, object], VerifiedBoundary]


def require_launch_binding(
    qualified: ValidatedPass, verify: Callable[[], VerifiedBoundary],
) -> dict[str, object]:
    """Re-establish the exact binding while the launch's admission is held."""
    record, previous = qualified
    if verify() != previous or record.get("boundary_digest") != previous.boundary.digest:
        raise QualificationError("isolation pass binding changed before launch")
    return record


def _store() -> Path:
    return seat_jail.state_home() / "phase-loop" / "seat-isolation-passes"


def _directories(store: Path | None = None) -> tuple[Path, ...]:
    store = store if store is not None else _store()
    return store.parent.parent, store.parent, store


def _read(path: Path, cap: int) -> bytes | None:
    return seat_jail._read_private_file(path.parent, path.name, cap)


def read_pass(live: VerifiedBoundary, *, store: Path | None = None) -> dict[str, object] | None:
    """Return the pass only when the private record and its evidence agree."""
    store = store if store is not None else _store()
    if any(seat_jail.pass_store_dir_problem(path) for path in _directories(store)):
        return None
    digest = live.boundary.digest
    record = seat_jail._parse_json(_read(store / f"{digest}.json", seat_jail._PASS_RECORD_CAP))
    if not isinstance(record, dict) or any(record.get(field) != value for field, value in (
        ("schema", PASS_SCHEMA), ("boundary_digest", digest), ("result", "pass"),
    )):
        return None
    evidence_sha = record.get("evidence_sha256")
    if not isinstance(evidence_sha, str) or not re.fullmatch("[0-9a-f]{64}", evidence_sha):
        return None
    raw = _read(store / f"{evidence_sha}.evidence.json", seat_jail._PASS_EVIDENCE_CAP)
    if raw is None or hashlib.sha256(raw).hexdigest() != evidence_sha:
        return None
    evidence = seat_jail._parse_json(raw)
    if not isinstance(evidence, dict) or any(evidence.get(field) != value for field, value in (
        ("schema", EVIDENCE_SCHEMA), ("boundary", asdict(live.boundary)), ("result", "pass"),
    )):
        return None
    return record


def cached_boundary_failure(live: VerifiedBoundary) -> str | None:
    """Read the preflight's boundary failure cache. A valid pass takes precedence."""
    store = _store()
    if any(seat_jail.pass_store_dir_problem(path) for path in _directories(store)):
        return None
    reason = seat_jail_autoqualify.cached_failure(
        live.boundary.digest, now=time.time(), retry_after_s=seat_jail_autoqualify.retry_s(),
        store=store,
    )
    return reason if reason is not None and read_pass(live, store=store) is None else None


def _publish(store: Path, measured: VerifiedBoundary, probe: dict[str, object]) -> dict[str, object]:
    if any(seat_jail.pass_store_dir_problem(path) for path in _directories(store)):
        raise BoundaryUnavailable("store_unsafe")
    evidence = {
        "schema": EVIDENCE_SCHEMA, "boundary": asdict(measured.boundary), "result": "pass",
        "projection_digest": measured.projection_digest, "probe": probe,
    }
    # Use the writer's exact byte encoding to address the evidence. A retry
    # commits the record only after the complete evidence is durable.
    raw = (json.dumps(evidence, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > seat_jail._PASS_EVIDENCE_CAP:
        raise QualificationError("isolation evidence exceeds store limit")
    evidence_sha = hashlib.sha256(raw).hexdigest()
    _atomic_write_private_json(store / f"{evidence_sha}.evidence.json", evidence)
    record = {
        "schema": PASS_SCHEMA, "boundary_digest": measured.boundary.digest,
        "result": "pass", "evidence_sha256": evidence_sha,
    }
    _atomic_write_private_json(store / f"{measured.boundary.digest}.json", record)
    return record


def ensure_boundary_pass(
    verify: Callable[[], VerifiedBoundary],
    *,
    qualify: Callable[[VerifiedBoundary], tuple[VerifiedBoundary, dict[str, object]]],
    lock_wait_s: float = PROBE_DEADLINE_S,
    force: bool = False,
    deadline_at: float | None = None,
) -> ValidatedPass:
    """Return the pass and exact live binding after admission and verification.

    V2 records remain readable by historical callers. Their evidence does not
    attest this probe contract or the complete exercised boundary.
    """
    def check_deadline():
        if deadline_at is not None and time.monotonic() >= deadline_at:
            raise BoundaryUnavailable("timeout")

    live = verify()
    store = _store()
    existing = read_pass(live, store=store)
    if existing is not None:
        seat_jail_autoqualify._remember(
            str(store / live.boundary.digest),
            seat_jail_autoqualify.Outcome(seat_jail_autoqualify.QUALIFIED),
        )
        return existing, live
    for path in _directories(store):
        try:
            if seat_jail.pass_store_dir_problem(path) == "missing":
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise BoundaryUnavailable("store_unsafe") from exc
        if seat_jail.pass_store_dir_problem(path):
            raise BoundaryUnavailable("store_unsafe")

    def verdict(_):
        return read_pass(live, store=store) is not None, "missing"

    def attempt(_):
        if verify() != live:
            raise BoundaryUnavailable("binding_changed")
        if deadline_at is not None and time.monotonic() >= deadline_at:
            raise BoundaryUnavailable("deadline_insufficient")
        measured, evidence = qualify(live)
        if measured != live or verify() != measured:
            raise BoundaryUnavailable("binding_changed")
        if evidence.get("result") != "pass":
            raise QualificationError("isolation qualification did not pass")
        check_deadline()
        return _publish(store, measured, evidence)

    outcome = seat_jail_autoqualify.ensure_qualified(
        live.boundary.leg, boundary_digest=live.boundary.digest, store=store,
        verdict=verdict, qualify=attempt, lock_wait_s=lock_wait_s, force=force,
        lock_deadline_at=deadline_at,
    )
    if not outcome.qualified:
        raise BoundaryUnavailable(outcome.reason or "error")
    record = read_pass(live, store=store)
    if record is None or verify() != live:
        raise BoundaryUnavailable("binding_changed")
    return record, live
