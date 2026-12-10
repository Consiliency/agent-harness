"""Host-local publication and consumption of verified isolation passes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
import hashlib
import json
import re
from pathlib import Path

from . import seat_jail
from .seat_isolation_boundary import VerifiedBoundary
from .seat_jail_autoqualify import qualification_lock
from .seat_jail_qualification import QualificationError
from .seat_qualification_ledger import _atomic_write_private_json

PASS_SCHEMA = "seat_isolation_pass.v1"
EVIDENCE_SCHEMA = "seat_isolation_evidence.v1"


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


def _directories() -> tuple[Path, ...]:
    store = _store()
    return seat_jail.state_home(), store.parent, store


def _read(path: Path, cap: int) -> bytes | None:
    return seat_jail._read_private_file(path.parent, path.name, cap)


def read_pass(live: VerifiedBoundary) -> dict[str, object] | None:
    """Return the pass only when the private record and its evidence agree."""
    if any(seat_jail.pass_store_dir_problem(path) for path in _directories()):
        return None
    digest = live.boundary.digest
    store = _store()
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


def _publish(measured: VerifiedBoundary, probe: dict[str, object]) -> dict[str, object]:
    for path in _directories():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if seat_jail.pass_store_dir_problem(path):
            raise QualificationError("isolation pass store unavailable")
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
    store = _store()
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
) -> ValidatedPass:
    """Return the pass and exact live binding after admission and verification.

    V2 records remain readable by historical callers. Their evidence does not
    attest this probe contract or the complete exercised boundary.
    """
    live = verify()
    existing = read_pass(live)
    if existing is not None:
        return existing, live
    for path in _directories():
        if seat_jail.pass_store_dir_problem(path) not in {None, "missing"}:
            raise QualificationError("isolation pass store unavailable")
    seat_jail.state_home().mkdir(mode=0o700, parents=True, exist_ok=True)
    with qualification_lock():
        live = verify()
        existing = read_pass(live)
        if existing is not None:
            return existing, live
        measured, evidence = qualify(live)
        if measured != live or evidence.get("result") != "pass" or verify() != measured:
            raise QualificationError("isolation qualification did not pass for the expected binding")
        return _publish(measured, evidence), measured
