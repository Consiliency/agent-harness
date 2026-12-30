"""Pure, read-only display helpers for ``train-status --train FILE --json``.

The export is additive: the six legacy row keys are built by the CLI unchanged
and this module only appends fields derived from the parsed roadmap and the
last-wins ledger fold. Nothing here reads or writes files, consults a remote,
or decides approval; review evidence on the ``_train_review_`` sentinel is
reported as train-scoped history, never as a decision about current heads.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .train_ledger import LedgerRecord
from .train_roadmap import TrainNode, TrainRoadmap

TRAIN_STATUS_SCHEMA = "1"

#: Mirrors ``train_runner._TRAIN_REVIEW_NODE_ID`` (guarded by a test) without
#: importing the runner into this display-only module.
TRAIN_REVIEW_NODE_ID = "_train_review_"

#: Records whose ``head_sha`` is the admitted draft head (train_runner writes it
#: on ``pr_open`` admission/readmission and carries it onto ``merged``).
_ADMITTED_HEAD_STATUSES = frozenset({"pr_open", "merged"})

# Canonical HTTPS GitHub pull URL only. Explicit ASCII classes and a bounded
# digit run keep the match total: no userinfo, port, bracket authority, params,
# query, fragment, whitespace or controls, and int() never sees >18 digits.
_PR_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]{0,17})/?"
)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def pr_number(url: object) -> Optional[int]:
    """Return the pull number of a canonical GitHub pull URL, else ``None``."""
    if not isinstance(url, str):
        return None
    match = _PR_URL_RE.fullmatch(url)
    if match is None:
        return None
    _owner, repo, number = match.groups()
    if repo.strip(".") == "":  # "." / ".." / "..." are path dot-segments, not repos
        return None
    return int(number)


def _nonblank(value: object) -> Optional[str]:
    return value if isinstance(value, str) and value.strip() else None


def direct_dependencies(roadmap: TrainRoadmap) -> Dict[str, List[str]]:
    """Map every declared node ID to its direct upstream IDs (first-seen, deduplicated)."""
    deps: Dict[str, List[str]] = {node.node_id: [] for node in roadmap.nodes}
    for edge in roadmap.edges:
        upstream_ids = deps.setdefault(edge.downstream.node_id, [])
        if edge.upstream.node_id not in upstream_ids:
            upstream_ids.append(edge.upstream.node_id)
    return deps


def row_extension(
    node_id: str,
    rec: Optional[LedgerRecord],
    node: Optional[TrainNode],
    depends_on: Optional[List[str]],
) -> Dict[str, Any]:
    """Additive per-row fields, appended after the six legacy keys."""
    is_sentinel = node_id == TRAIN_REVIEW_NODE_ID
    if is_sentinel:
        kind = "train_review"
    elif node is not None:
        kind = "node"
    else:
        kind = "ledger_only"
    declared = node if kind == "node" else None
    evidence = None if is_sentinel else rec
    admitted = None
    if evidence is not None and evidence.status in _ADMITTED_HEAD_STATUSES:
        admitted = _nonblank(evidence.head_sha)
    return {
        "kind": kind,
        "repo": declared.repo if declared else None,
        "plan_path": declared.roadmap if declared else None,
        "mode": declared.mode if declared else None,
        "depends_on": list(depends_on or []) if declared else None,
        "ledger_status": evidence.status if evidence is not None else None,
        "admitted_head_sha": admitted,
        "pr_number": pr_number(evidence.pr_url) if evidence is not None else None,
    }


def review_summary(rec: Optional[LedgerRecord]) -> Optional[Dict[str, Any]]:
    """Historical train-level review evidence from the sentinel, or ``None``.

    Never evaluated against current heads: a readmission can leave the last
    recorded packet stale, and no floor, quorum or approval is inferred here.
    """
    if rec is None:
        return None
    packet = rec.review_packet_sha256
    reviewers = rec.usable_reviewers
    return {
        "ledger_node_id": TRAIN_REVIEW_NODE_ID,
        "scope": "train",
        "recorded_status": rec.status,
        "evaluated_against_current_heads": False,
        "review_packet_sha256": packet if isinstance(packet, str) and _SHA256_RE.fullmatch(packet) else None,
        "usable_reviewers": reviewers if type(reviewers) is int and reviewers >= 0 else None,
        "review_policy_version": _nonblank(rec.review_policy_version),
        "recorded_at": _nonblank(rec.ts),
    }


def train_fields(
    *,
    train_file: str,
    train_id: str,
    roadmap_parsed: bool,
    review_rec: Optional[LedgerRecord],
) -> Dict[str, Any]:
    """Top-level fields appended after ``ledger_path`` and ``nodes``."""
    return {
        "train_status_schema": TRAIN_STATUS_SCHEMA,
        "train_id": train_id,
        "roadmap_path": train_file,
        "roadmap_status": "parsed" if roadmap_parsed else "unparseable",
        "review": review_summary(review_rec),
    }
