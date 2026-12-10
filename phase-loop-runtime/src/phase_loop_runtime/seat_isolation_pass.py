"""Boundary pass publication and read-only migration from keyed v2 evidence."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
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


@dataclass(frozen=True)
class LegacyBoundaryProof:
    """Trusted reconstruction of the inputs exercised by a specific v2 run."""

    exercised: VerifiedBoundary
    evidence_sha256: str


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


def _publish(measured: VerifiedBoundary, proof: dict[str, object]) -> dict[str, object]:
    for path in _directories():
        path.mkdir(mode=0o700, exist_ok=True)
        if seat_jail.pass_store_dir_problem(path):
            raise QualificationError("isolation pass store unavailable")
    evidence = {
        "schema": EVIDENCE_SCHEMA, "boundary": asdict(measured.boundary), "result": "pass",
        "projection_digest": measured.projection_digest, **proof,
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


def _legacy_evidence(live: VerifiedBoundary, proof: LegacyBoundaryProof) -> str | None:
    retained = proof.exercised
    if retained.boundary != live.boundary or retained.legacy_layout != live.legacy_layout:
        return None
    try:
        passed, _, evidence_sha = seat_jail._evaluate_pass_record(
            retained.legacy_key(), root=None, layout=None, host=None,
        )
    except (OSError, ValueError, TypeError):
        return None
    return evidence_sha if passed and evidence_sha == proof.evidence_sha256 else None


def ensure_boundary_pass(
    verify: Callable[[], VerifiedBoundary],
    *,
    qualify: Callable[[VerifiedBoundary], tuple[VerifiedBoundary, dict[str, object]]],
    retained: LegacyBoundaryProof | None = None,
) -> dict[str, object]:
    """Reuse or publish a pass under the first-use lock.

    The caller supplies live admission and boundary verification. A retained boundary
    must be reconstructed from trusted inputs for the actual legacy probe,
    including its exact projection, host capabilities and probe source. A v2
    record alone does not provide those inputs. The driver returns the observed
    binding and its probe evidence.
    """
    live = verify()
    existing = read_pass(live)
    if existing is not None:
        return existing
    for path in _directories():
        if seat_jail.pass_store_dir_problem(path) not in {None, "missing"}:
            raise QualificationError("isolation pass store unavailable")
    with qualification_lock():
        live = verify()
        existing = read_pass(live)
        if existing is not None:
            return existing
        if retained is not None:
            evidence_sha = _legacy_evidence(live, retained)
            if evidence_sha is not None:
                return _publish(retained.exercised, {"legacy_evidence_sha256": evidence_sha})
        measured, evidence = qualify(live)
        if measured != live or evidence.get("result") != "pass" or verify() != measured:
            raise QualificationError("isolation qualification did not pass for the expected binding")
        return _publish(measured, {"probe": evidence})
