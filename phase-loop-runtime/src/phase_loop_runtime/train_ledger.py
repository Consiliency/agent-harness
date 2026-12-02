"""Durable append-only train ledger.

Records per-node status transitions for a cross-repo release train.  State
lives **entirely outside any repo's ``.phase-loop/``** — it is coordinator-
owned.

Append and recovery model:
  - Appends use ``O_APPEND`` and ``_write_all`` retries partial writes. This is
    not a concurrent-writer transaction or a PIPE_BUF atomicity guarantee.
  - ``durable=True`` fsyncs the appended record; the default is fsync-free.
  - Before appending, a trailing fragment without a final newline is truncated
    and the repair is fsynced, so a new record cannot fuse with a torn tail.
  - The resume reader drops a malformed final line and raises on malformed
    interior lines. It folds valid records last-wins per node.

Record shape (one JSON object per line)::

    {
        "node_id":           "<repo>/<roadmap>",
        "status":            "pending|running|pr_open|approved|merged|blocked",
        "branch":            "<branch-name or null>",
        "pr_url":            "<PR URL or null>",
        "head_sha":          "<draft branch HEAD SHA or null>",
        "upstream_merge_sha": "<merged SHA or null — P4 only>",
        "merge_order":       <int or null>,
        "ts":                "<ISO-8601 UTC timestamp>"
    }

Current state = last-record-wins per ``node_id`` (fold over append log).
``pr_open`` records store the draft branch HEAD SHA in ``head_sha`` (set by P3).
``merged`` records carry the actual merge-commit SHA in ``upstream_merge_sha``
(set by P4 after the merge lands).  Do NOT put a draft head in
``upstream_merge_sha`` — that field is reserved for the real merged SHA so P4
can gate-on-merge without ambiguity.

Zero external deps (stdlib only).
"""

from __future__ import annotations

import datetime
import json
import math
import os
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple


# ---------------------------------------------------------------------------
# Status vocabulary (IF-0-P2-1)

VALID_STATUSES = frozenset(
    {"pending", "running", "pr_open", "approved", "merged", "blocked"}
)


EVENT_SCHEMA_VERSION = "1"
TRANSITION_MODEL_VERSION = "1"
INVALIDATION_MODEL_VERSION = "1"
_MAX_JSON_DEPTH = 128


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


def _loads_strict_json(raw: str) -> object:
    _check_json_depth(raw)
    return json.loads(
        raw,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )


class CoordinatorEventKind(str, Enum):
    """The append-only boundary represented by a coordinator event."""

    INTENT = "intent"
    OUTCOME = "outcome"


@dataclass(frozen=True)
class CoordinatorEvent:
    """Versioned, append-only coordinator event; intent and outcome never share a record."""

    kind: CoordinatorEventKind
    train_id: str
    node_id: str
    roadmap_path: str
    roadmap_digest: Optional[str]
    workspace_id: Optional[str]
    branch: Optional[str]
    base_ref: Optional[str]
    base_sha: Optional[str]
    head_sha: Optional[str]
    phase: Optional[str]
    action: str
    owned_paths: Tuple[str, ...] = ()
    executor: Optional[str] = None
    model: Optional[str] = None
    upstream_dep_shas: Tuple[str, ...] = ()
    verification_artifact: Optional[str] = None
    verification_digest: Optional[str] = None
    seat_outcomes: Tuple[str, ...] = ()
    pr_identity: Optional[str] = None
    merge_sha: Optional[str] = None
    release_identity: Optional[str] = None
    attempt_id: Optional[str] = None
    epoch: Optional[int] = None
    fence_token: Optional[str] = None
    approval_digest: Optional[str] = None
    expected_version_predicate: Optional[str] = None
    authority_domain_scope: Optional[str] = None
    idempotency_key: Optional[str] = None
    isolation_reason: Optional[str] = None
    timestamp: Optional[str] = None
    blocker_reason: Optional[str] = None
    event_schema_version: str = EVENT_SCHEMA_VERSION
    transition_model_version: str = TRANSITION_MODEL_VERSION
    invalidation_model_version: str = INVALIDATION_MODEL_VERSION

    def __post_init__(self) -> None:
        if not self.train_id or not self.node_id or not self.roadmap_path or not self.action:
            raise ValueError("coordinator events require train, node, roadmap, and action")
        if not all((self.event_schema_version, self.transition_model_version, self.invalidation_model_version)):
            raise ValueError("coordinator event version fields must be explicit")


class ConvergenceResultStatus(str, Enum):
    """Adapter-neutral convergence result statuses."""

    COMPLETED = "completed"
    VERIFIED = "verified"
    BLOCKED = "blocked"
    NEEDS_CLARIFICATION = "needs_clarification"
    DEGRADED = "degraded"
    FAILED = "failed"


@dataclass(frozen=True)
class ConvergenceResultEnvelope:
    """A result returned uniformly by coordinator adapters without runtime wiring."""

    status: ConvergenceResultStatus
    attempt_id: str
    detail: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.attempt_id:
            raise ValueError("result envelopes require an attempt_id")


# ---------------------------------------------------------------------------
# Record shape

@dataclass
class LedgerRecord:
    """One append to the train ledger."""

    node_id: str
    status: str
    branch: Optional[str] = None
    pr_url: Optional[str] = None
    head_sha: Optional[str] = None           # draft branch HEAD SHA (P3, pr_open records)
    upstream_merge_sha: Optional[str] = None  # merged-commit SHA (P4 only)
    merge_order: Optional[int] = None
    # FAB (Consiliency/agent-harness#191 piece 3a): the trusted fab_run_id bound to
    # this node AT ADMISSION time (the same append that records the admitted head),
    # so the merge-time re-gate (`_fab_promotion_gate_before_merge`) reads it from a
    # DURABLE coordinator record that survives resume — never a late head->run_id
    # lookup. `None` on every non-FAB node (flag off, or the producer wrote no
    # provenance); omitted from `to_dict` when `None` so flag-off ledgers stay
    # BYTE-FOR-BYTE unchanged.
    fab_run_id: Optional[str] = None
    # Consiliency/agent-harness#358: durable EVIDENCE that a train-review approval
    # met the usable-reviewer floor in force when it was written, so a resume can
    # DECIDE whether a persisted approval may still skip re-review
    # (`train_runner.already_approved`) instead of assuming it. `usable_reviewers`
    # is the ENFORCED field: on resume it is compared to the LIVE
    # `_MIN_USABLE_REVIEWERS`, so a floor raised later (e.g. #375) auto-invalidates a
    # stored count that no longer clears it — no snapshot of the old floor is kept.
    # `review_policy_version` is PROVENANCE for a forensic reader / the #375 review-
    # semantics migration (answers "under which regime was this approved") — recorded,
    # not itself a gate. Both are None on every non-review record AND on a pre-#358
    # approval (which is exactly why such an approval fails the resume evidence check
    # and is re-reviewed); omitted from `to_dict` when None so non-review / flag-off
    # ledgers stay BYTE-FOR-BYTE unchanged.
    usable_reviewers: Optional[int] = None
    review_policy_version: Optional[str] = None
    review_packet_sha256: Optional[str] = None
    ts: str = ""  # ISO-8601 UTC; auto-set on append if blank

    def __post_init__(self) -> None:
        if self.status not in VALID_STATUSES:
            raise ValueError(
                f"invalid ledger status {self.status!r}; "
                f"expected one of: {', '.join(sorted(VALID_STATUSES))}"
            )

    def to_dict(self) -> dict:
        # Omit the optional FAB / #358-evidence fields when unset so a non-FAB
        # (flag-off) or non-review ledger is byte-for-byte identical to a pre-piece-3
        # / pre-#358 ledger (the serialized JSON is `sort_keys=True`, so an absent key
        # changes nothing).
        _omit_when_none = ("fab_run_id", "usable_reviewers", "review_policy_version", "review_packet_sha256")
        return {
            k: v
            for k, v in asdict(self).items()
            if not (k in _omit_when_none and v is None)
        }


# ---------------------------------------------------------------------------
# Ledger path convention

def default_ledger_path(coordinator_dir: Path, train_name: str) -> Path:
    """Return the default ledger file path for a named train.

    The path is inside ``coordinator_dir`` which must **not** be under any
    repo's ``.phase-loop/``.
    """
    return coordinator_dir / f"train-{train_name}.ledger.jsonl"


# ---------------------------------------------------------------------------
# Append

def _repair_torn_trailing_line(path: Path) -> None:
    """Truncate a crash-torn (un-terminated, no trailing ``\\n``) partial last record
    before appending (3b-consumer CR round 3 B3). The tolerant reader DROPS a torn
    final line on READ, but an append writes new JSON directly onto the newline-less
    fragment, fusing them into a malformed NON-final record that later raises
    permanently — and hides the re-admission. Repairing the tail here makes an append
    after a torn write CONVERGE instead of compounding. No-op unless the file exists,
    is non-empty, and does NOT end in a newline (the only crash-torn shape).
    Append-only ⇒ a torn record is always the LAST line.

    A DELIBERATE parallel minimal copy of `fab_gate._truncate_torn_trailing_line`
    — NOT shared, because this module is stdlib-only, coordinator-owned infra and
    must not depend on `fab_gate` (that import would be a wrong architectural
    inversion). The two are independent; if this trust-root logic changes, change
    both. In steady state this is READ-ONLY (seek + one-byte read, no write/fsync);
    it only truncates+fsyncs on a genuinely torn tail (a post-crash condition), so a
    normal (non-FAB) append is byte- and durability-identical to merged main."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size == 0:
                return
            fh.seek(size - 1)
            if fh.read(1) == b"\n":
                return  # clean tail
            fh.seek(0)
            data = fh.read()
    except FileNotFoundError:
        return
    idx = data.rfind(b"\n")
    keep = idx + 1 if idx >= 0 else 0
    with open(path, "r+b") as fh:
        fh.truncate(keep)
        fh.flush()
        os.fsync(fh.fileno())


def _write_all(fd: int, data: bytes) -> None:
    """Write ALL of ``data`` to ``fd``, looping over partial writes (3b-consumer CR
    round 2 B3): a bare ``os.write`` may write fewer bytes than requested, and a
    partial trailing record would either fold the ledger to an OLD state or make the
    strict resume reader reject the file. The append is the re-admission COMMIT
    POINT — it must never report success on a truncated record."""
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:  # pragma: no cover - defensive; os.write raises rather than returns 0
            raise OSError("short write to train ledger (0 bytes); refusing to report a partial append")
        written += n


def append_record(path: Path, record: LedgerRecord, *, durable: bool = False) -> None:
    """Atomically append ``record`` to the ledger at ``path``.

    Uses ``O_APPEND`` with a fully-drained write (``_write_all``) so a partial
    ``os.write`` can never leave a truncated record.  The parent directory is
    created if absent.

    ``durable`` (default ``False`` — BYTE/behaviour-neutral for every non-FAB train
    append; 3b-consumer CR round 2 B6): when ``True`` the append is ``fsync``'d
    because it is the FAB re-admission COMMIT POINT — a crash must not lose the
    record that just advanced the admitted head to a gate-passed chain. Only
    ``_fab_delta_readmit`` passes ``durable=True``; every ordinary train append
    keeps merged-main's fsync-free posture so its latency/failure behaviour is
    unchanged.

    The caller is responsible for ensuring ``path`` is outside any repo's
    ``.phase-loop/`` directory.
    """
    if not record.ts:
        record = LedgerRecord(
            node_id=record.node_id,
            status=record.status,
            branch=record.branch,
            pr_url=record.pr_url,
            head_sha=record.head_sha,
            upstream_merge_sha=record.upstream_merge_sha,
            merge_order=record.merge_order,
            fab_run_id=record.fab_run_id,
            usable_reviewers=record.usable_reviewers,  # agent-harness#358: preserve floor evidence
            review_policy_version=record.review_policy_version,
            review_packet_sha256=record.review_packet_sha256,
            ts=_utc_now(),
        )
    _assert_not_phase_loop(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Repair a crash-torn trailing fragment BEFORE appending (B3) so a new record
    # never fuses onto a partial one into a permanently-unreadable mid-file line.
    _repair_torn_trailing_line(path)
    encoded = (json.dumps(record.to_dict(), sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
    try:
        _write_all(fd, encoded)
        if durable:
            os.fsync(fd)
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Resume reader (tolerant — drops malformed trailing line)

def read_ledger(path: Path) -> Dict[str, LedgerRecord]:
    """Read the ledger, returning the **current state** per node (last-wins fold).

    Tolerant resume reader:
    - An empty file returns ``{}``.
    - A malformed **final** line (crashed mid-write) is silently dropped.
    - A malformed line at any other position raises :exc:`ValueError` (unexpected
      corruption; don't silently paper over mid-file damage).
    """
    if not path.exists():
        return {}

    raw_lines = path.read_bytes().decode("utf-8").splitlines(keepends=True)
    non_empty = [ln for ln in raw_lines if ln.strip()]
    if not non_empty:
        return {}

    state: Dict[str, LedgerRecord] = {}
    for i, line in enumerate(non_empty):
        stripped = line.strip()
        is_last = i == len(non_empty) - 1
        try:
            obj = _loads_strict_json(stripped)
        except (ValueError, RecursionError) as exc:
            if is_last:
                # Tolerant: crashed mid-write — drop the trailing line
                break
            raise ValueError(
                f"malformed ledger line {i + 1} (not the final line — unexpected "
                f"corruption): {stripped!r}"
            ) from exc

        try:
            if not isinstance(obj, dict):
                raise ValueError("ledger record must be a JSON object")
            record = _dict_to_record(obj)
        except (KeyError, ValueError) as exc:
            if is_last:
                break
            raise ValueError(
                f"invalid ledger record at line {i + 1}: {exc}"
            ) from exc

        state[record.node_id] = record

    return state


def resume_state(path: Path) -> Dict[str, LedgerRecord]:
    """Alias for :func:`read_ledger` — returns the current per-node state."""
    return read_ledger(path)


# ---------------------------------------------------------------------------
# Helpers

def _dict_to_record(obj: dict) -> LedgerRecord:
    return LedgerRecord(
        node_id=obj["node_id"],
        status=obj["status"],
        branch=obj.get("branch"),
        pr_url=obj.get("pr_url"),
        head_sha=obj.get("head_sha"),
        upstream_merge_sha=obj.get("upstream_merge_sha"),
        merge_order=obj.get("merge_order"),
        fab_run_id=obj.get("fab_run_id"),
        usable_reviewers=obj.get("usable_reviewers"),  # agent-harness#358 floor evidence
        review_policy_version=obj.get("review_policy_version"),
        review_packet_sha256=obj.get("review_packet_sha256"),
        ts=obj.get("ts", ""),
    )


def normalize_legacy_ledger_record(record: LedgerRecord | Mapping[str, object]) -> CoordinatorEvent:
    """Map a pre-roadmap ledger record to an explicit outcome event without invented evidence."""
    legacy = record if isinstance(record, LedgerRecord) else _dict_to_record(dict(record))
    return CoordinatorEvent(
        kind=CoordinatorEventKind.OUTCOME,
        train_id="legacy-train",
        node_id=legacy.node_id,
        roadmap_path="unknown",
        roadmap_digest=None,
        workspace_id=None,
        branch=legacy.branch,
        base_ref=None,
        base_sha=None,
        head_sha=legacy.head_sha,
        phase=None,
        action="legacy_ledger_status",
        pr_identity=legacy.pr_url,
        merge_sha=legacy.upstream_merge_sha,
        timestamp=legacy.ts or None,
        blocker_reason="legacy_status:" + legacy.status if legacy.status == "blocked" else None,
    )


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _assert_not_phase_loop(path: Path) -> None:
    """Fail loud if the ledger path is inside any repo's ``.phase-loop/``."""
    parts = path.parts
    for part in parts:
        if part in {".phase-loop", "phase-loop"}:
            raise ValueError(
                f"train ledger path '{path}' is inside a '.phase-loop/' directory — "
                f"train state must never touch any repo's .phase-loop/; "
                f"use a coordinator-owned directory instead"
            )
