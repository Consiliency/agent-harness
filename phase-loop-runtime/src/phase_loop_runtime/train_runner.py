"""Cross-repo release-train coordinator (P3 + P4).

P3: Serial draft-PR execution: topo-sort the train, preflight ALL repos, then
per node (in topo order): inject upstream draft ref via set_upstream_ref →
invoke the unchanged per-repo run_loop → publish a draft PR → append to ledger.

P4 (``_merge_phase_enabled=True``): After all draft PRs are open, hold for a
train-level governed review (one round, reusing ``run_governed_premerge_loop``).
On panel approval, merge sequentially in topo order.  Before merging each
downstream node, re-resolve its channel to the upstream MERGED SHA and re-verify
(the false-green killer — NEVER merge a downstream that was only green against
the draft ref).  Forward-only: a downstream failure does NOT revert merged
upstream nodes; use expand/contract upstream contracts to keep sequential merges
safe.

Safety invariants (enforced structurally, asserted in tests):
  1. **Zero-PRs-on-preflight-failure**: preflight runs on ALL repos before the
     per-node loop is entered.  If any check fails, ``run_train`` returns
     immediately with ``status="preflight_failed"`` and zero publish calls.
     Train-schema validation (T-A/B/C/D via ``validate_train_loud``) runs as
     part of this gate — a malformed train (e.g. a ``none``-channel dependency
     edge) opens zero PRs.
  2. **Draft-only** (P3): every ``publish_from_worktree`` call uses
     ``draft=True``.  P3 never merges.
  3. **Train state off .phase-loop/**: ledger_path is caller-supplied and must
     pass ``_assert_not_phase_loop``; the coordinator's train ledger stays outside repo
     ``.phase-loop/`` directories. Per-repo execution and re-verification use
     their own phase-loop state.
  4. **Resumable with upstream-change detection**: a partial run leaves prior
     nodes' draft PRs open and the failed node ``blocked`` in the ledger.
     Re-running re-reads both the ledger and live PR state; confirmed-open
     nodes are skipped unless an upstream changed (rebuilt this run, or its live
     head SHA diverged from the ledger — out-of-band push).  When an upstream
     changed and the downstream's PR is already open, the downstream is
     **blocked with a clear reason** (``upstream_changed_downstream_pr_open``)
     so the user can close the stale PR and re-run.
     NOTE: automatic downstream rebuild when an upstream changes requires an
     update-existing-PR primitive and is deferred to a future release.
  5. **Exception safety**: if inject or run_loop raises, the node is marked
     ``blocked`` in the ledger (never left stuck at ``running``).
  6. **Autonomy boundary** (P4): cross-repo merges are NEVER auto-merged.  In
     autonomous mode with ``_merge_phase_enabled=True`` the coordinator stops at
     ``status="drafts_open"`` so the operator can review and re-run with
     ``--governed``.  Only ``run_mode="governed"`` proceeds to review + merge.
  7. **False-green killer** (P4): before merging each downstream node,
     ``set_upstream_ref`` is called with the upstream MERGED SHA (not the draft
     SHA) and ``_reverify_fn`` re-verifies the downstream.  A downstream that
     was green only against the draft ref is blocked (``merge_halted``).
  8. **Idempotent resume** (P4): ledger ``merged`` records carry
     ``upstream_merge_sha`` (the real merge-commit SHA) plus ``branch``,
     ``pr_url``, and ``head_sha`` so the resumed run can skip already-merged
     nodes without double-merging and can still inject the correct draft SHA
     for any remaining downstream nodes.

All git/gh/run_loop/publish/review boundaries are injectable seams so the
module is fully testable without live network access.
"""
from __future__ import annotations

from .governed_review import GOVERNED_REVIEW_HOLD_REASONS
from .governed_premerge import (
    LoopResult,
    REVIEW_POLICY_VERSION,
    _MIN_USABLE_REVIEWERS,
)

import functools
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Set

from .convergence.broker.credsep import REPO_REDIRECT_KEYS, resolve_broker_repo_identity
from .convergence.contracts import DeltaReadmitAuthority, DeltaReadmitReceipt

from .convergence.fencing import run_train_generation_leases
from .cross_repo_channel import set_upstream_ref
from .publishing import PublishAuthorityPreimages
from .train_ledger import LedgerRecord, append_record, read_ledger
from .train_roadmap import TrainEdge, TrainNode, TrainRoadmap

# ---------------------------------------------------------------------------
# Types

ResolveWorkspace = Callable[[TrainNode], Path]
ResolveOwnedPaths = Callable[[TrainNode], Sequence[str]]

#: Default base branch a prebuilt node's committed work is measured against.
#: Matches ``_check_base_branch_exists``'s default so the ahead-check and the
#: existence-check agree on which ``origin/<base>`` to use.
_DEFAULT_BASE = "main"

FABPUB_RESUME_ORDERING_ANCHORS = (
    "before_default_clean_preflight_transaction_probe",
    "before_run_loop_publish_transaction_resume",
    "after_terminal_publish_before_unqualified_clean_recheck",
)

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


def _loads_strict_json_object(raw: str) -> dict[str, object]:
    _check_json_depth(raw)
    parsed = json.loads(
        raw,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )
    if not isinstance(parsed, dict):
        raise ValueError("expected JSON object")
    return parsed


@dataclass(frozen=True)
class CoordinatorRuntime:
    """Credential-free authority boundary required by converged train actions."""

    train_id: str
    coordinator_root: Path
    roadmap_path: str
    roadmap_digest: str
    workspace_id: str
    supported_event_version: str = "1"
    supported_transition_version: str = "1"
    supported_invalidation_version: str = "1"
    exact_state_probes: object | None = None
    broker_client: object | None = None


def _build_legacy_publish_admission(runtime: "CoordinatorRuntime", node, workspace: Path, owned_paths):
    raise PermissionError("legacy hardcoded-epoch publisher retired; use PreAdmissionEnvelope and admit_next")

    import hashlib

    from .convergence.fencing import FencedAdmissionFactory

    factory = FencedAdmissionFactory()
    base = subprocess.run(["git", "-C", str(workspace), "rev-parse", "HEAD"], capture_output=True, text=True)
    base_sha = base.stdout.strip() or ("0" * 40)
    # agent-harness#250 (cross-vendor CR, codex): owned_paths are surrogate-escaped
    # strings from os.fsdecode (see _prebuilt_owned_paths), which can carry lone
    # surrogates for an invalid-UTF-8 filename byte. A strict str.encode() raises
    # UnicodeEncodeError on those surrogates, aborting the LIVE publish path on an
    # owned path that git itself accepted. os.fsencode uses the same surrogateescape
    # policy as os.fsdecode, so it round-trips losslessly back to the original bytes
    # instead of raising. For ordinary ASCII/UTF-8 paths os.fsencode(s) == s.encode()
    # (utf-8), so existing digests for normal paths are byte-for-byte unchanged.
    owned_digest = hashlib.sha256(os.fsencode("\0".join(owned_paths))).hexdigest()
    approval = factory.approval(
        roadmap_digest=runtime.roadmap_digest,
        effective_code=owned_digest,
        base_sha=base_sha,
        dependency_shas=(),
        verification_plan_digest=runtime.roadmap_digest,
        verification_artifact_digest=owned_digest,
    )
    lease = factory.lease(train_id=runtime.train_id, node_id=node.node_id, action="publish", lease_epoch=1)
    return factory.create(
        lease=lease,
        approval=approval,
        expected_version_predicate="head == committed",
        authority_domain_scope=runtime.workspace_id or runtime.train_id,
    )


def _default_build_publish_authority(
    runtime: "CoordinatorRuntime", node, workspace: Path, owned_paths
):
    """Return only the pre-object authority needed by the FABPUB publisher."""
    import hashlib

    from .convergence.broker.live import canonical_repository_identity, is_git_repository
    identity = (
        canonical_repository_identity(workspace)
        if is_git_repository(workspace)
        else runtime.workspace_id or runtime.train_id
    )
    branch_result = subprocess.run(
        ["git", "-C", str(workspace), "branch", "--show-current"],
        capture_output=True,
        text=True,
    )
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else ""
    owned_digest = hashlib.sha256(os.fsencode("\0".join(sorted(owned_paths)))).hexdigest()
    authority = {
        "schema": "PublishEnvelopeAuthorityPreimage.v1",
        "train_id": runtime.train_id,
        "node_id": node.node_id,
        "action": "publish_committed_branch",
        "roadmap_digest": runtime.roadmap_digest,
        "effective_code_digest": owned_digest,
        "dependency_digest": hashlib.sha256(b"").hexdigest(),
        "verification_plan_digest": runtime.roadmap_digest,
        "expected_version_predicate": "head == committed",
        "authority_domain_scope": f"repository:{identity}",
        "operation_identity": f"publish:{branch or 'detached'}",
    }
    return PublishAuthorityPreimages(runtime.coordinator_root, authority)


def _node_publish_authority(runtime, node, workspace, owned_paths, nodes, resolve_workspace):
    return _default_build_publish_authority(runtime, node, workspace, owned_paths)


# ---------------------------------------------------------------------------
# Preflight check functions
# Each is a module-level function so tests can patch it individually.


def _check_gh_auth() -> Optional[str]:
    """Return an error string if gh auth is not valid, else None.

    Stubbable seam: ``patch("phase_loop_runtime.train_runner._check_gh_auth")``.
    """
    completed = subprocess.run(
        ["gh", "auth", "status"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if completed.returncode != 0:
        return f"gh auth status failed: {completed.stderr.strip() or 'not authenticated'}"
    return None


def _check_repo_clean(workspace: Path, node_id: str) -> Optional[str]:
    """Return an error string if the workspace has uncommitted changes, else None."""
    completed = subprocess.run(
        ["git", "-C", str(workspace), "status", "--short"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if completed.returncode != 0:
        return (
            f"[{node_id}] git status failed "
            f"(workspace may not be a git repo): {completed.stderr.strip()}"
        )
    if completed.stdout.strip():
        return f"[{node_id}] workspace '{workspace}' has uncommitted changes — preflight failed"
    return None


def _check_remote_reachable(workspace: Path, node_id: str, remote: str = "origin") -> Optional[str]:
    """Return an error string if the remote is not reachable, else None."""
    completed = subprocess.run(
        [
            "git", "-C", str(workspace), "ls-remote", "--exit-code",
            remote, "refs/heads/*",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        return (
            f"[{node_id}] remote '{remote}' is not reachable: "
            f"{completed.stderr.strip() or 'ls-remote failed'}"
        )
    return None


def _check_base_branch_exists(
    workspace: Path, node_id: str, base: str = "main"
) -> Optional[str]:
    """Return an error string if origin/<base> does not exist, else None."""
    completed = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--verify", f"origin/{base}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if completed.returncode != 0:
        return f"[{node_id}] base branch 'origin/{base}' does not exist"
    return None


def _check_branch_ahead_of_base(
    workspace: Path, node_id: str, base: str = _DEFAULT_BASE
) -> Optional[str]:
    """Return an error string if the branch is NOT strictly ahead of origin/<base>.

    A prebuilt node must carry committed work — a clean-but-not-ahead workspace
    has nothing to publish, which is a preflight error.  Uses the two-dot
    ``origin/<base>..HEAD`` count (commits on HEAD not on base).
    """
    completed = subprocess.run(
        ["git", "-C", str(workspace), "rev-list", "--count", f"origin/{base}..HEAD"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if completed.returncode != 0:
        return (
            f"[{node_id}] could not compute commits ahead of 'origin/{base}': "
            f"{completed.stderr.strip() or 'rev-list failed'}"
        )
    try:
        ahead = int(completed.stdout.strip() or "0")
    except ValueError:
        ahead = 0
    if ahead <= 0:
        return (
            f"[{node_id}] prebuilt node workspace '{workspace}' is clean but not "
            f"ahead of 'origin/{base}' — nothing to publish (a prebuilt node must "
            f"carry committed work)"
        )
    return None


def _workspace_head(workspace: Path) -> Optional[str]:
    """The workspace's HEAD commit, or None when it cannot be read."""
    completed = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--verify", "HEAD^{commit}"],
        capture_output=True, text=True, timeout=15,
    )
    if completed.returncode != 0:
        return None
    head = completed.stdout.strip()
    return head or None


def _is_ancestor(workspace: Path, ancestor: str, descendant: str) -> Optional[bool]:
    """True/False from `git merge-base --is-ancestor`; None when git could not decide."""
    completed = subprocess.run(
        ["git", "-C", str(workspace), "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True, text=True, timeout=15,
    )
    if completed.returncode == 0:
        return True
    if completed.returncode == 1:
        return False
    return None


def _prebuilt_refresh_decision(
    nid: str,
    workspace: Path,
    completed: Dict[str, object],
    *,
    in_out_of_band: bool,
    live_pr_head_sha_fn: Callable,
    workspace_head_fn: Callable,
    is_ancestor_fn: Callable,
):
    """Decide what resume does with a prebuilt node whose PR is already open.

    agent-harness#906. Returns ``"unchanged"`` (skip, today's behaviour), ``"advanced"``
    (fall through into the prebuilt publish arm: fresh admission at the new head), or a
    ``(reason, message)`` pair for a ``blocked`` return. Every refusal happens BEFORE any
    admission is minted:

    * ``remote_drift`` -- the live PR head differs from the broker-ADMITTED head. This
      is decided at OBSERVATION time, re-read here rather than trusted from Step 3.
      Between this read and the broker's push there is a window (plan D2): a divergent
      remote advance in it fails closed at the non-force exact-head push; a remote
      fast-forward in it is absorbed (plan D9: non-force by maintainer decision).
    * ``candidate_diverged`` -- HEAD is neither the admitted head nor its descendant; a
      non-force push could never land it, so no idempotency key is minted for it.
    """
    admitted = completed.get("admitted_head_sha")
    if not admitted:
        return ("missing_admitted_head_sha", f"{nid!r}: pr_open record carries no admitted head")
    branch = completed.get("branch")
    try:
        live = live_pr_head_sha_fn(workspace, branch)
    except Exception as exc:  # agent-harness#289 discipline: typed, never uncaught
        return ("live_pr_head_read_failed", f"{type(exc).__name__}: {exc}")
    if not live:
        # The refresh is about to push. A read that returned nothing is not "no drift";
        # it is an unobserved remote, and the coordinator does not publish over one.
        return (
            "live_pr_head_unavailable",
            f"{nid!r}: the live PR head could not be observed for branch {branch!r}; "
            "refusing to refresh over an unobserved remote",
        )
    if in_out_of_band or live != admitted:
        return (
            "remote_drift",
            f"{nid!r}: live PR head {live!r} differs from the admitted head {admitted!r}; "
            "the coordinator never publishes over an advance it did not admit",
        )
    head = workspace_head_fn(workspace)
    if not head:
        return ("workspace_head_unreadable", f"{nid!r}: could not read HEAD of {workspace}")
    if head == admitted:
        return "unchanged"
    ancestry = is_ancestor_fn(workspace, admitted, head)
    if ancestry is None:
        return ("ancestry_unreadable", f"{nid!r}: could not relate {admitted!r} to HEAD {head!r}")
    if not ancestry:
        return (
            "candidate_diverged",
            f"{nid!r}: HEAD {head!r} does not descend from the admitted head {admitted!r}; "
            "a non-force push cannot land it",
        )
    return "advanced"


def _sealed_publish_disposition(workspace: Path, transaction) -> str:
    """What the broker evidence store says about a SEALED publish transaction.

    agent-harness#906. The broker seals a transaction on every terminal class, so the
    sealed state alone says nothing about the outcome. Returns ``"complete"`` when the
    evidence replayed for the transaction's idempotency key is an observed effect or a
    proven no-effect (the attempt is over; a fresh publish may proceed), otherwise the
    reason it is not: ``"ambiguous"``, ``"no"`` (no record), or ``"unreadable"``.
    """
    try:
        from .convergence.broker.evidence import BrokerEvidenceStore
        from .convergence.broker.live import repository_broker_namespace
        from .convergence.contracts import BrokerVerb, publish_committed_branch_idempotency_key
        from .convergence.provider_contracts import TerminalOutcomeState

        base = publish_committed_branch_idempotency_key(
            transaction.canonical_repository_identity,
            transaction.branch,
            transaction.committed_head_sha,
        )
        # Same shape as `BrokerService._dedup_key`: `<verb>\0<base>`, verb from the enum so
        # a renamed verb cannot silently split the evidence namespace (PR #909 r1, claude).
        key = f"{BrokerVerb.PUBLISH_COMMITTED_BRANCH.value}\0{base}"
        record = BrokerEvidenceStore(repository_broker_namespace(workspace)).replay().get(key)
    except Exception:
        return "unreadable"
    if record is None:
        return "no"
    if record.state in (
        TerminalOutcomeState.EFFECT_TERMINAL_OBSERVED,
        TerminalOutcomeState.NO_EFFECT_TERMINAL_PROVEN,
    ):
        return "complete"
    if record.state is TerminalOutcomeState.OUTCOME_AMBIGUOUS_BLOCKED:
        return "ambiguous"
    return str(getattr(record.state, "value", record.state))


def _prebuilt_owned_paths(
    workspace: Path, base: str = _DEFAULT_BASE
) -> List[str]:
    """Return the paths a prebuilt branch changed vs origin/<base> (committed diff).

    Uses the three-dot ``origin/<base>...HEAD`` diff (changes on HEAD since the
    merge-base) so the published PR's owned-paths reflect exactly the committed
    work.  Stubbable seam: inject ``_prebuilt_owned_paths_fn`` into
    :func:`run_train`.

    agent-harness#250 (N1/N4): ``-z --no-renames``, NOT plain ``--name-only``, and this
    MUST stay byte-for-byte identical to the broker's own re-derivation in
    ``GitHubBrokerAdapter._branch_diff_paths`` (``convergence/broker/credsep.py``). ``-z``
    NUL-delimits output (no ``core.quotepath`` C-quoting, no newline-in-filename
    ambiguity); ``--no-renames`` reports a rename as an add + a delete instead of hiding
    the source under the destination, so a branch that renames an UNOWNED file into this
    node's owned tree still surfaces the unowned source path here (the broker's own
    coverage check then catches it). Changing this diff command without changing the
    broker's in lockstep desyncs the two derivations — a false owned-scope-exceeded reject
    that STICKS (the broker records a per-triple no-effect terminal that replays).

    agent-harness#250 (IF-0-BRK-1 byte-identity, cross-vendor CR): capture stdout as BYTES
    (no ``text=True``). ``text=True`` applies universal-newline decoding, which translates
    the raw bytes ``\\r`` AND ``\\r\\n`` into ``\\n`` at decode time — after which a NUL-split
    can no longer tell ``a\\r.py``, ``a\\r\\n.py``, and ``a\\n.py`` apart, collapsing three
    distinct valid git paths onto the same Python string. ``text=True`` also raises
    ``UnicodeDecodeError`` on a non-UTF-8 filename byte. Splitting the raw bytes on
    ``b"\\0"`` and decoding each element with ``os.fsdecode`` (surrogateescape) avoids both,
    and MUST stay identical to the broker's own ``_branch_diff_paths`` decode policy
    (``convergence/broker/credsep.py``) so the two sides never desync.
    """
    completed = subprocess.run(
        ["git", "-C", str(workspace), "diff", "--name-only", "-z", "--no-renames", f"origin/{base}...HEAD"],
        capture_output=True,
        timeout=30,
    )
    if completed.returncode != 0:
        # Fail CLOSED: a diff error must not yield an empty owned-paths scope that the
        # broker admission would approve while the push still publishes the real branch
        # (approved-nothing / published-something scope mismatch).  Raising blocks the node.
        stderr_text = os.fsdecode(completed.stderr).strip() if completed.stderr else ""
        raise RuntimeError(
            f"could not compute prebuilt owned paths vs 'origin/{base}': "
            f"{stderr_text or 'git diff failed'}"
        )
    owned = [os.fsdecode(p) for p in completed.stdout.split(b"\0") if p]
    if not owned:
        # A prebuilt node that is ahead-of-base yet has no net file changes has nothing
        # to publish — fail closed rather than admit an empty scope.
        raise RuntimeError(f"prebuilt branch has no committed changes vs 'origin/{base}' to publish")
    return owned


def _default_preflight(
    nodes: List[TrainNode],
    resolve_workspace: ResolveWorkspace,
    *,
    transaction_workspaces: frozenset[Path] = frozenset(),
    requires_gh_auth: bool = True,
) -> List[str]:
    """Run all preflight checks across all nodes; return list of errors (empty = pass).

    Checks (in order):
    1. ``gh auth status`` — once, globally.
    2. Per-repo: workspace clean (no uncommitted changes).
    3. Per-repo: remote ``origin`` is reachable.
    4. Per-repo: base branch ``origin/main`` exists.
    5. Prebuilt nodes only: the branch is strictly AHEAD of ``origin/main``
       (it carries the committed work).  A clean-but-not-ahead prebuilt node
       is a preflight error — nothing to publish.

    Execute-node checks (2–4) are unchanged; prebuilt adds check 5.

    A non-empty return means the entry gate is closed; zero PRs must be opened.
    """
    errors: List[str] = []

    # gh auth — once globally, before touching any repo
    if requires_gh_auth:
        auth_err = _check_gh_auth()
        if auth_err:
            errors.append(auth_err)

    for node in nodes:
        workspace = resolve_workspace(node)
        checks = [] if Path(workspace).resolve() in transaction_workspaces else [_check_repo_clean]
        checks.extend((_check_remote_reachable, _check_base_branch_exists))
        # Prebuilt nodes must additionally be strictly ahead of the base.
        if getattr(node, "mode", "execute") == "prebuilt":
            checks.append(_check_branch_ahead_of_base)
        for check_fn in checks:
            err = check_fn(workspace, node.node_id)
            if err:
                errors.append(err)

    return errors


# ---------------------------------------------------------------------------
# Repo-identity binding for gh calls (agent-harness#250 CR follow-up, defect 2)


def _gh_repo_binding(workspace: Path) -> "tuple[list[str], Optional[dict[str, str]]]":
    """Resolve how to bind a ``gh`` subprocess call in ``workspace`` to the repo the
    broker actually validated and pushed to, instead of letting ``gh`` fall back to
    cwd-based resolution.

    ``GH_REPO`` (if set in the calling environment) overrides ``gh``'s cwd-based repo
    selection.  The broker's own ``credsep.py`` already neutralizes this for its own
    calls (``BrokerEnvironmentBoundary`` strips ``GH_REPO`` for the broker role; every
    broker ``gh`` invocation also carries an explicit host-qualified ``--repo``).  The
    coordinator's merge/recovery ``gh pr view/ready/merge`` calls (and the
    ``_live_pr_head_sha``/``_live_pr_merged_sha`` recovery reads) previously relied on
    ``cwd`` alone — a stray ``GH_REPO`` in the environment could redirect them to a
    DIFFERENT repository than the one actually pushed to, letting a wrong-repo PR pass
    base/head checks and get recorded as this train node's merge.

    Returns ``(["--repo", "<host>/<owner>/<repo>"], <env with GH_REPO stripped>)``
    when the workspace's ``origin`` remote resolves to an allow-listed host — the
    explicit host-qualified ``--repo`` beats a stray ``GH_REPO``/``GH_HOST``/gh-config,
    mirroring credsep's own posture on the coordinator's merge side.  ``GH_REPO`` is
    ALSO stripped from the environment in this case (belt-and-suspenders, matching
    credsep's ``BrokerEnvironmentBoundary`` doing both at once) rather than relying
    solely on ``--repo``'s documented precedence.  Falls back to
    ``([], <env with GH_REPO stripped>)`` when the origin cannot be resolved (fail-closed
    default: with no explicit ``--repo`` to pin, ``GH_REPO`` is neutralized so cwd's own
    origin remains the authoritative selector instead of a stray redirect).
    """
    env = {k: v for k, v in os.environ.items() if k not in REPO_REDIRECT_KEYS}
    try:
        # `run=subprocess.run` is passed EXPLICITLY (not relying on
        # resolve_broker_repo_identity's own default, which is bound to credsep.py's
        # `subprocess.run` reference at import time) so a test/production monkeypatch of
        # THIS module's `subprocess.run` (the same seam every other gh/git call below
        # goes through) also governs the repo-identity resolution's git call.
        slug = resolve_broker_repo_identity(workspace, run=subprocess.run)
        return ["--repo", slug], env
    except Exception:
        return [], env


# ---------------------------------------------------------------------------
# Live PR state seams


def _live_pr_is_open(workspace: Path, branch: str) -> bool:
    """Return True if ``branch`` has an open PR on the remote.

    Stubbable seam for tests.  Uses ``_gh_pr_metadata`` from ``git_topology``
    (already reused by the P1 publish primitive for the same reason).
    """
    from .git_topology import _gh_pr_metadata

    meta = _gh_pr_metadata(workspace, branch)
    return bool(meta.get("pr_url"))


def _live_pr_head_sha(workspace: Path, branch: str) -> Optional[str]:
    """Return the live PR head commit SHA for ``branch``, or None if unavailable.

    Queries ``gh pr list`` (the same endpoint as ``_gh_pr_metadata``, which uses
    the proven ``--head <branch>`` flag) and extracts ``headRefOid`` — the commit
    SHA at the PR's head, which may differ from the ledger-recorded value if the
    branch was force-pushed since the last run.

    Uses ``gh pr list --head <branch>`` (not ``gh pr view``, which takes a PR
    number, not a branch ref).

    Stubbable seam: inject ``_live_pr_head_sha_fn`` into :func:`run_train`.

    agent-harness#250 (N7 CR follow-up, defect 2): bound to the broker-validated repo
    via an explicit ``--repo`` (or ``GH_REPO``-neutralized as a fail-closed fallback) —
    see :func:`_gh_repo_binding` — so a stray ``GH_REPO`` cannot redirect this recovery
    read to a different repository than the one actually pushed to.
    """
    repo_args, env_override = _gh_repo_binding(workspace)
    try:
        completed = subprocess.run(
            [
                "gh", "pr", "list",
                *repo_args,
                "--head", branch,
                "--state", "open",
                "--limit", "1",
                "--json", "headRefOid",
                "--jq", ".[0].headRefOid",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            cwd=str(workspace),
            env=env_override,
        )
        sha = completed.stdout.strip() if completed.returncode == 0 else ""
        return sha or None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# P4 merge seams — stubbed in tests; live implementations below.

#: Synthetic ledger node_id used to record the train-level review approval.
#: Not a real roadmap node — only stored in the coordinator ledger.
_TRAIN_REVIEW_NODE_ID: str = "_train_review_"


def _repo_slug_owner_repo(repo_args: Sequence[str]) -> Optional[str]:
    """Extract the ``<owner>/<repo>`` tail from ``_gh_repo_binding``'s
    ``["--repo", "<host>/<owner>/<repo>"]`` so a `gh api` path can be bound to
    the SAME broker-validated identity every sibling `gh pr` call uses. Returns
    ``None`` when no explicit `--repo` was resolvable (identity unbound)."""
    if len(repo_args) >= 2 and repo_args[0] == "--repo" and repo_args[1]:
        parts = [p for p in repo_args[1].split("/") if p]
        if len(parts) >= 2:
            return "/".join(parts[-2:])
    return None


def _fab_promotion_gate_before_merge(
    workspace: Path,
    run_id: Optional[str],
    *,
    live_base_ref_name: Optional[str],
    live_head_sha: Optional[str],
    fab_fetch_origin: str = "origin",
) -> Optional[str]:
    """FAB (Consiliency/agent-harness#191) design §4.4 promotion-time
    re-assertion, invoked directly by ``_live_merge_pr`` immediately before
    it issues ``gh pr merge`` — this is NOT reached through
    ``run_governed_premerge_loop``'s own ``fab_promotion_check`` override
    (that loop's two ``mergeable=True`` return points cover
    ``_default_train_review``'s train-level bundle review, a DIFFERENT call;
    see both functions' docstrings), so this is where a real single-PR merge
    gets covered.

    Byte-neutral / inert (returns ``None``, no git/gh call issued) unless
    BOTH: the opt-in ``PHASE_LOOP_FAB`` control is on
    (``governed_premerge.fab_promotion_enabled``), AND ``run_id`` is not
    ``None`` — ``run_id`` MUST be sourced by the caller from its own trusted
    runner/train-context bookkeeping (e.g. a future producer's
    ``completed_nodes[node_id]["fab_run_id"]``), never from PR/branch
    content. There are TWO inert branches — ``run_id is None`` (this node was
    never scoped to FAB) AND ``not fab_promotion_enabled()`` (the flag is OFF
    NOW, e.g. a flag-off RESUME of a run whose ledger persisted a `fab_run_id`
    from a prior flag-on admission — FAB stays DORMANT/byte-neutral). Callers
    on the FAB path therefore key on ``fab_active = run_id is not None and
    fab_promotion_enabled()``, never on ``run_id`` alone (#265 CR round 3).
    Mirrors ``fab_gate_validator``'s branch (i) (agent-harness#191 CR, F3's
    "run_id trust" doctrine).

    Once ``run_id`` IS present AND the flag is on, this fails CLOSED, never inert:

    * A present ``run_id`` is itself the FAB-scope marker (F3). If provenance
      cannot be read for it — ``fab_provenance.ProvenanceNotFound`` (missing,
      deleted, cleaned up, wrong workspace, or the write path silently
      failed/was skipped) or any other read/parse failure (oversize,
      malformed JSON, digest-mismatch/tamper — ``ProvenanceInvalid`` and
      subclasses, or an unexpected I/O error) — that is a BROKEN/incomplete
      FAB-scoped gate, not "this is a non-FAB merge", and refuses the merge.
      This intentionally matches ``fab_gate.py``'s own fail-closed contract
      at ``fab_gate_validator`` (~line 1014: ``run_id`` present +
      ``ProvenanceNotFound`` → BLOCK, plus its broader catch-all → BLOCK) —
      the promotion-time re-assertion and the Lane D closeout gate must agree
      on this contract; a ``PHASE_LOOP_FAB``-enabled merge that fell through
      to ``gh pr merge`` despite unreadable provenance for a trusted run_id
      would be a fail-open that contradicts the very gate it is meant to
      enforce.
    * An unresolvable live PR base/head, or a live-recomputed
      ``fab_canonical.equivalent()`` that is no longer ``EQUIVALENT``, also
      return a non-``None`` refusal reason string.

    Every fail-closed branch returns a refusal reason string (never raises)
    — the caller is responsible for turning that into a hard refusal
    (``_live_merge_pr`` raises ``RuntimeError``, matching its existing
    base/head TOCTOU guards).

    ``fab_fetch_origin`` (default ``"origin"`` — the production value,
    byte-neutral) is the git remote NAME `fab_canonical.equivalent()`
    fetches from for its live re-fetch; it is separate from repo-IDENTITY
    resolution, which always reads the remote literally named ``origin``
    regardless of this parameter (`credsep.resolve_git_origin_url`). Exposed
    only so tests can point the fetch at a real local bare repo while
    ``origin`` itself stays a github.com-shaped URL for identity resolution
    — the SAME two-remote fixture pattern `test_fab_canonical_b.py`/
    `test_fab_gate_d.py` already use, never a production behavior change."""
    from .governed_premerge import fab_promotion_enabled

    if run_id is None or not fab_promotion_enabled():
        return None

    from . import fab_gate
    from .fab_provenance import ProvenanceNotFound

    try:
        artifact = fab_gate.read_provenance(workspace, run_id)
    except ProvenanceNotFound as exc:
        # A trusted run_id is present — that IS the FAB-scope marker (F3).
        # "no provenance for a run scoped to FAB" means the write path
        # silently failed, was skipped, the artifact was deleted/cleaned up,
        # or it was written to the wrong workspace — never "this is a
        # non-FAB merge" (that is `run_id is None`, handled above). Refuse
        # the merge fail-closed here, matching `fab_gate.py`'s
        # `fab_gate_validator` contract at ~line 1014 (run_id present +
        # `ProvenanceNotFound` -> BLOCK, not inert) so the promotion-time
        # re-assertion and the Lane D closeout gate agree.
        return (
            f"fab-promotion-reassertion-unresolvable: run_id={run_id!r} — no FAB "
            "provenance could be read for this trusted run_id (fail-closed, "
            f"design §4.4, matches fab_gate.py's fail-closed contract): {exc}"
        )
    except Exception as exc:
        # Any other read/parse failure for a trusted, present run_id —
        # oversize, malformed JSON, digest-mismatch/tamper (`ProvenanceInvalid`
        # and subclasses other than `ProvenanceNotFound`), or an unexpected
        # I/O error — must fail CLOSED for the same reason as the
        # `ProvenanceNotFound` branch above: a present run_id is a FAB scope
        # marker, so a broken/unreadable artifact must never be treated as
        # "proceed to merge". Mirrors `fab_gate_validator`'s own catch-all
        # (~line 1030) that blocks on any unexpected composition error.
        return (
            f"fab-promotion-reassertion-unresolvable: run_id={run_id!r} — FAB "
            f"provenance could not be read (fail-closed, design §4.4): {exc}"
        )

    if live_base_ref_name is None or live_head_sha is None:
        # Fail closed: a FAB-scoped node whose live PR identity this function
        # cannot resolve must never merge silently.
        return (
            f"fab-promotion-reassertion-unresolvable: run_id={run_id!r} — the live "
            "PR base/head could not be read before merge (fail-closed, design §4.4)"
        )

    # design v4 Resolves #3 (activation piece 2, 2c) — the merge-time re-assertion
    # runs the FULL hard `compose_gate_status` (authenticity §6.3 round + seat
    # cross-check + unresolved-block findings + live equivalence — NOT just byte
    # equivalence), so a provenance-written-but-not-gate-passed (crash), tampered,
    # or incomplete artifact is caught AT MERGE and the head is rejected. This is
    # the AUTHORITATIVE decision (the closeout gate is advisory/early). It reads
    # the durable round record + seat ledger from the workspace run store keyed by
    # the trusted `run_id`, never the artifact — so no gate-pass at merge ⇒ no
    # merge, with no separate crash marker needed. Note `artifact` was read above
    # only to give the precise ProvenanceNotFound/unreadable refusal messages;
    # `compose_gate_status` re-reads from the same trusted run store.
    from .fab_provenance import GATE_STATUS_PASS

    try:
        gate_status = fab_gate.compose_gate_status(
            repo=workspace,
            run_id=run_id,
            live_base_ref_name=live_base_ref_name,
            live_head_sha=live_head_sha,
            origin=fab_fetch_origin,
        )
    except Exception as exc:
        return (
            f"fab-promotion-reassertion-unresolvable: run_id={run_id!r} — the FAB "
            f"merge-time hard gate could not be composed (fail-closed, design §4.4): {exc}"
        )
    if gate_status.status != GATE_STATUS_PASS:
        reason = gate_status.equivalence_verified.reason if gate_status.equivalence_verified else None
        return (
            f"fab-promotion-reassertion-failed: run_id={run_id!r} — the FAB merge-time "
            f"hard gate did not pass (status={gate_status.status}); reason={reason} — "
            "refusing to merge (non-human, agent-recoverable, design §4.4)"
        )
    return None


def _resolve_admission_fab_run_id(
    workspace: Path,
    admitted_head_sha: str,
    plumbed_run_id: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """FAB (Consiliency/agent-harness#191 piece 3a) — resolve+verify the
    ``fab_run_id`` to BIND to a node AT ADMISSION time. Returns
    ``(fab_run_id_to_bind, block_reason)``.

    Byte-neutral / inert (``(None, None)``) unless ``PHASE_LOOP_FAB`` is on AND
    the node closeout PLUMBED a ``fab_run_id`` (the producer sets one only on a
    FAB object-gate advance). ``plumbed_run_id`` is the run id the producer
    derived from the REVIEWED (staged) tree pre-commit and surfaced through the
    node's closeout summary — NEVER recomputed here from the admitted head's
    tree (the ``fab_run_id_for_reviewed_tree`` contract explicitly excludes a
    merge/admission-side head recompute) and NEVER discovered by scanning the
    run store for a provenance matching the head (that would be the item-6
    ambiguous head->run_id lookup). Binding the plumbed id kills that ambiguity
    by construction.

    Once a ``plumbed_run_id`` IS present it fails CLOSED, never silently
    status-quo:

      * provenance present AND ``candidate.head_sha == admitted_head_sha`` →
        ``(run_id, None)`` — bind it; the merge-time re-gate now runs for this
        node. (The head-match is what makes ANY plumb channel safe: a wrong id
        can only fail closed, never bind the wrong head. At merge,
        ``_live_merge_pr`` pins ``--match-head-commit`` to ``admitted_head_sha``,
        so ``live_head == admitted_head == candidate.head`` transitively — the
        bound run_id is provably for the head being merged. NOTE: piece 3b's
        re-admission MOVES ``admitted_head``, so this equality must be
        re-established there, not silently inherited.)
      * provenance present but ``candidate.head_sha != admitted_head_sha`` →
        ``(None, reason)`` — torn / ambiguous (two heads share the reviewed
        tree, or the wrong provenance) → BLOCK.
      * a plumbed (FAB-scoped) run_id whose provenance is missing / unreadable /
        tampered → ``(None, reason)`` → BLOCK (a producer that signalled FAB
        scope but left no readable artifact is broken, never "non-FAB")."""
    from .governed_premerge import fab_promotion_enabled

    if not fab_promotion_enabled() or not plumbed_run_id:
        return None, None

    from . import fab_gate
    from .fab_provenance import ProvenanceNotFound

    try:
        artifact = fab_gate.read_provenance(workspace, plumbed_run_id)
    except ProvenanceNotFound as exc:
        return None, (
            f"fab-admission-provenance-missing: run_id={plumbed_run_id!r} — the node closeout "
            f"plumbed a FAB run_id but no provenance is readable in the workspace run store "
            f"(fail-closed, agent-harness#191 piece 3a): {exc}"
        )
    except Exception as exc:  # noqa: BLE001 - fail-closed on any unreadable/tampered artifact
        return None, (
            f"fab-admission-provenance-unreadable: run_id={plumbed_run_id!r} — the plumbed FAB "
            f"provenance could not be read (fail-closed, agent-harness#191 piece 3a): {exc}"
        )

    # Compare the admitted head against the artifact's RESOLVED FINAL head, not
    # the candidate head verbatim (piece 3b): a re-admitted DELTA artifact still
    # has `candidate.head_sha == old_admitted` (the candidate round covers
    # base..old_admitted), while the newly-admitted head is the final delta
    # round's head. 3a's `candidate.head` check was the no-chain special case; a
    # delta chain's admitted head is `delta_chain[-1].delta_head_sha`. Reusing the
    # candidate-only check would false-BLOCK every successful re-admission. Still
    # fail-closed on mismatch (a torn / ambiguous re-admission).
    final_head = artifact.delta_chain[-1].delta_head_sha if artifact.delta_chain else artifact.candidate.head_sha
    if final_head != admitted_head_sha:
        return None, (
            f"fab-admission-head-mismatch: run_id={plumbed_run_id!r} — provenance resolved-final head "
            f"{final_head!r} != broker-admitted head {admitted_head_sha!r} "
            "(fail-closed, agent-harness#191 piece 3a/3b: torn / ambiguous admission)"
        )
    return plumbed_run_id, None


_DELTA_AUTHOR_VENDOR_MARKERS = {
    "claude": "claude", "anthropic": "claude", "opus": "claude", "sonnet": "claude",
    "haiku": "claude", "fable": "claude",
    "codex": "codex", "openai": "codex", "gpt": "codex",
    "gemini": "gemini", "google": "gemini",
    "grok": "grok", "xai": "grok",
}


def _delta_commit_author_vendors(workspace: Path, old_sha: str, new_sha: str) -> frozenset:
    """The vendors that AUTHORED the delta commit range ``old..new`` — scanned from
    every commit's author, committer, AND ``Co-authored-by`` trailers (3b-consumer
    CR B5). Unlike the historical dispatch-event union, this is bound to the ACTUAL
    delta commits, so a vendor that authored an OUT-OF-BAND advance (with NO local
    dispatch event) is still excluded from reviewing its own delta — closing the
    hole where a candidate authored by codex is advanced out-of-band by gemini and
    gemini then reviews its own delta. Empty when the range is not attributable to
    any known vendor (e.g. a human push); the caller unions this with the dispatch
    authors and lets `governed_premerge_for_run` fail closed on a genuinely unknown
    author, matching the candidate path.

    KNOWN LIMITATION (accepted for this milestone, agent-harness#191): this rests on
    SELF-DECLARED git author/committer/trailer identity, which is SPOOFABLE — an
    attacker can set the author to a vendor they are NOT, or to a non-vendor to evade
    exclusion. The reviewer≠author exclusion is therefore best-effort against honest
    misconfiguration / accidental self-review, NOT a defense against a motivated
    forger. The real fix (trusted / cryptographically-signed attribution) is out of
    scope here; this is disclosed, not silently assumed sound."""
    out = subprocess.run(
        # author + committer NAME AND EMAIL + Co-authored-by trailers (3b-consumer
        # CR round 2 B5): reading names alone missed a vendor that only appears in
        # the email (e.g. `codex@openai.com`), leaving the delta author unidentified.
        ["git", "-C", str(workspace), "log",
         "--format=%an%n%ae%n%cn%n%ce%n%(trailers:key=Co-authored-by,valueonly)", f"{old_sha}..{new_sha}"],
        capture_output=True, text=True,
    )
    if out.returncode != 0:
        return frozenset()
    text = out.stdout.lower()
    return frozenset(v for kw, v in _DELTA_AUTHOR_VENDOR_MARKERS.items() if kw in text)


def _paths_covered_by_owned(changed_paths, owned_paths) -> bool:
    """True iff EVERY changed path is a SUBSET of the node's owned scope — REUSING
    the broker's OWN admission predicate (`GitHubBrokerAdapter._covered_by_owned`)
    over the byte-exact ``-z`` changed paths (`enumerate_changed_paths`) it checked
    at admission, so the re-admission applies the IDENTICAL fence, not a parallel
    reimplementation (3b-consumer CR B4; ah#202/#251; goal-id-inc2 "a check that
    must AGREE with a runtime check must REUSE the runtime func"). ``owned_paths``
    empty / ``None`` ⇒ ``False``: the node's owned scope is not provably known
    (e.g. a snapshot-based train with no explicit resolver), so the delta's fencing
    is unestablished and the re-admission must fail closed rather than
    broker-admit an advance that may escape the node's owned scope."""
    from .convergence.broker.credsep import GitHubBrokerAdapter

    owned = tuple(owned_paths or ())
    if not owned:
        return False
    return all(GitHubBrokerAdapter._covered_by_owned(p, owned) for p in changed_paths)


# Delta-review refusals the train reports under their own reason (agent-harness#2051 for
# the routed-provider ones); any other refusal stays ``readmission_refused``.
_TYPED_DELTA_REFUSALS = GOVERNED_REVIEW_HOLD_REASONS | {
    "author_provider_unknown", "reviewer_provider_unknown",
    "unknown_author", "no_disjoint_reviewer", "no_usable_review", "below_reviewer_floor",
}


def _delta_review_refusal(review) -> dict:
    """The delta review's own refusal reason and remediation (its blocking finding)."""
    reason = getattr(review, "reason", None)
    findings = tuple(getattr(review, "findings", None) or ())
    detail = next((getattr(f, "reason", "") for f in findings
                   if getattr(f, "severity", None) == "block"), "") or (reason or "")
    return {"reason": reason, "detail": detail}


def _default_delta_review(
    workspace: Path, diff_text: str, author_vendors=frozenset(),
    *, base_sha: Optional[str] = None, head_sha: Optional[str] = None,
    train: Optional[str] = None, node_id: Optional[str] = None,
):
    """The production committed-range delta review — renders a governed bundle over
    the delta diff and runs the real cross-vendor panel (`governed_premerge_for_
    run`), excluding ``author_vendors`` from the review board (reviewer≠author, the
    set the caller computed from the ACTUAL delta commits ∪ dispatch history — CR
    B5). Returns a `LoopResult` (`mergeable` + the real `panel`). Injected as a seam
    so tests drive the handled branch without spawning CLIs. An empty
    ``author_vendors`` means the authorship is unknown → `governed_premerge_for_run`
    fails closed (no disjoint reviewer / unknown author), matching the candidate
    path's posture.

    The train binds ``base_sha`` (admitted) and ``head_sha`` (live). The review is over
    exactly that pair, from a private snapshot of the live commit: the workspace's own
    checkout is neither consulted nor changed. Without both, the authorized gate holds
    before any launch.

    ``train`` and ``node_id`` name the review's record and round count, so two trains, or two
    nodes that share a workspace, never share either."""
    from .governed_bundle import render_governed_bundle
    from .panel_invoker import available_panel_legs
    from .runner import governed_premerge_for_run

    bundle = render_governed_bundle(phase_alias="fab-delta", terminal={}, plan_path=None, diff_text=diff_text)
    from .governed_review import coerce_author_vendors
    from .review_rounds import DeltaReview

    review_round = None
    if base_sha and head_sha:
        review_round = DeltaReview(
            workspace=Path(workspace), base=base_sha, head=head_sha, diff_text=diff_text,
            **({"roadmap": train} if train else {}), **({"phase": node_id} if node_id else {}),
        )
    return governed_premerge_for_run(
        artifact=bundle,
        author_executor="",
        # agent-harness#2051: the typed evidence passes through; a plain set would drop
        # the routed lanes' provider state (and then hold, fail-closed).
        author_vendors=coerce_author_vendors(author_vendors),
        run_mode="governed",
        available_legs=available_panel_legs(),
        review_round=review_round,
    )


def _admitted_prefix(artifact, admitted_head_sha: str):
    """The (delta_chain prefix, epoch list) of the durable chain ending EXACTLY at
    `admitted_head_sha` — the known-good state the durable run store is scoped back
    to on every re-admission attempt (CR B2). Returns `(None, None)` when the
    admitted head is neither the candidate head nor any delta round's head (an
    inconsistent state → the caller falls through to the fail-closed guard)."""
    from .fab_gate import FAB_CANDIDATE_EPOCH

    if artifact.candidate.head_sha == admitted_head_sha:
        return (), [FAB_CANDIDATE_EPOCH]
    prefix = []
    epochs = [FAB_CANDIDATE_EPOCH]
    for d in artifact.delta_chain:
        prefix.append(d)
        epochs.append(d.epoch)
        if d.delta_head_sha == admitted_head_sha:
            return tuple(prefix), epochs
    return None, None


def _scope_run_to_admitted_prefix(workspace: Path, run_id: str, artifact, prefix_chain, prefix_epochs):
    """Recover the durable run store to the admitted-chain prefix — RE-ENTRANTLY (CR
    round 2 B2, round 3 B1/B2). ORDER MATTERS: (1) repair any crash-torn trailing
    seat-ledger line so the STRICT seat reader can run at all (round 3 B1 — a SIGKILL
    mid-append otherwise bricks every recovery); (2) remove the stale per-epoch round
    records + seat records NOT in `prefix_epochs` FIRST; (3) THEN overwrite the
    provenance to `(candidate + prefix_chain)`; (4) fsync.

    Removing stale epochs BEFORE rewriting provenance makes recovery re-entrant
    (round 3 B2): a crash between them leaves provenance still resolving PAST the
    admitted head, so `_admitted_prefix`/the caller re-detects the torn state and
    re-runs cleanly — never the inverse (admitted-looking provenance + stale
    finalized rounds that an early-return would skip forever, false-blocking the gate
    on epoch-set equality). `scope_run_to_epochs` is idempotent. Returns the recovered
    artifact."""
    from . import fab_gate, fab_producer, fab_provenance

    recovered = fab_provenance.ReviewProvenanceArtifact.build(
        repo=artifact.repo,
        base=artifact.base,
        boundary_manifest=artifact.boundary_manifest,
        candidate=artifact.candidate,
        seats=artifact.seats,
        findings=artifact.findings,
        material_digests=artifact.material_digests,
        delta_chain=tuple(prefix_chain),
    )
    fab_gate.repair_torn_seat_ledger_tail(workspace, run_id)
    fab_producer.scope_run_to_epochs(workspace, run_id, prefix_epochs)
    fab_provenance.write_provenance(workspace, run_id, recovered)
    fab_provenance.fsync_run_store_durable(workspace, run_id)
    return recovered


def _fab_recover_torn_to_admitted(workspace: Path, run_id: str, *, admitted_head_sha: str) -> None:
    """CR round 2 B1 — RESET-TO-ADMITTED recovery. The handled branch (which runs
    the unconditional scope-back) is gated on ``live != admitted``; so when the PR
    is reset BACK to the admitted head (``live == admitted``) after a crashed
    re-admission left a torn EXTENDED provenance, the handled branch is SKIPPED and
    the stale extended chain would make the merge-time FAB re-gate reject FOREVER
    (the durable chain resolves past the admitted head). Detect a torn extended
    provenance (resolved-final != admitted head) and scope the durable run store
    back to the admitted-chain prefix, so a reset-to-admitted converges. No-op when
    the provenance already resolves to the admitted head, or when the admitted head
    is not in the durable chain (left for the fail-closed guard). Does NOT touch the
    caller's in-memory admitted head — recovery stays at the admitted head; only the
    handled branch advances it.

    RE-ENTRANT (round 3 B1/B2): repairs a crash-torn seat-ledger tail before the
    strict reader runs, and when the provenance already resolves to the admitted head
    it STILL scopes epochs idempotently — never an early-return that would skip a
    prior crashed recovery's stale-epoch cleanup forever (which would false-block the
    gate on epoch-set equality)."""
    from . import fab_gate, fab_producer, fab_provenance

    # Repair a crash-torn seat-ledger tail BEFORE any strict read (round 3 B1).
    # Provenance + round records are written atomically (temp+replace) and cannot
    # tear; only the append-based seat ledger can.
    repaired = fab_gate.repair_torn_seat_ledger_tail(workspace, run_id)
    try:
        artifact = fab_gate.read_provenance(workspace, run_id)
    except Exception:  # noqa: BLE001 - no readable provenance → nothing to recover; guard handles it
        return
    prefix_chain, prefix_epochs = _admitted_prefix(artifact, admitted_head_sha)
    if prefix_chain is None:
        return  # admitted head not in the durable chain → leave for the guard
    resolved_final = (
        artifact.delta_chain[-1].delta_head_sha if artifact.delta_chain else artifact.candidate.head_sha
    )
    if resolved_final == admitted_head_sha:
        # Provenance already resolves to the admitted head. This recovery now runs
        # for EVERY FAB node before the merge re-gate (round 4 1b), so keep the clean
        # case CHEAP: only scope when there is actually torn/stale durable state that
        # would BRICK the strict re-gate — a just-repaired seat tail (`repaired`), or
        # STALE finalized ROUND RECORDS a prior crashed recovery left (`stale`, round
        # 3 B2 — these false-block the gate on epoch-set EQUALITY). Complete ORPHAN
        # out-of-chain SEAT lines (a crash after the epoch-N seat appends but before
        # finalize wrote the round record) are deliberately NOT a trigger: the gate
        # keys epoch-set equality on finalized ROUND RECORDS and only consults seats
        # for finalized epochs, so an epoch with no round record is never iterated and
        # its orphan seats are gate-HARMLESS (verified: compose_gate_status PASSes with
        # a complete orphan epoch-2 seat + expected manifest but no round record).
        # They are swept by the next shortcut attempt's scope_run_to_epochs anyway.
        # `round_record_epochs` counts any integer-suffixed round-record file
        # (a cheap superset of `fab_gate._durable_finalized_epochs` whenever
        # the gate returns an epoch set; non-integer suffixes are skipped here
        # and still fail closed at the gate), so an unfinalized extra file can
        # only safely over-trigger idempotent scoping.
        stale = fab_producer.round_record_epochs(workspace, run_id) - set(prefix_epochs)
        if repaired or stale:
            fab_producer.scope_run_to_epochs(workspace, run_id, prefix_epochs)
            fab_provenance.fsync_run_store_durable(workspace, run_id)
        return
    _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)


def _check_readmission_revocation(evidence_store=None) -> bool:
    if evidence_store is not None and getattr(evidence_store, "epoch_blocked", False):
        return True
    return False


def _train_revocation_store(workspace, record):
    """Resolve and replay the actual repository store without creating it."""
    from .governed_premerge import fab_promotion_enabled
    from .train_review_packet import PacketError
    if record.fab_run_id is None or not fab_promotion_enabled():
        return None
    from .convergence.broker.evidence import BrokerEvidenceStore
    from .convergence.broker.live import repository_broker_namespace
    try:
        namespace = repository_broker_namespace(workspace)
        if not namespace.is_dir():
            raise OSError("repository evidence namespace absent")
        store = BrokerEvidenceStore(namespace)
        if _check_readmission_revocation(store):
            raise PacketError("readmission_revoked: " + record.node_id)
        return store
    except PacketError:
        raise
    except Exception as exc:
        raise PacketError(f"revocation_store_unavailable: {record.node_id}: {exc}") from exc


def _commit_broker_readmitted_head(
    ledger_path: Path,
    record: LedgerRecord,
    receipt: DeltaReadmitReceipt,
    auth: DeltaReadmitAuthority | None = None,
) -> None:

    if not isinstance(receipt, DeltaReadmitReceipt):
        return
    if receipt.prior_head_sha == receipt.proposed_head_sha:
        return
    if record.head_sha != receipt.proposed_head_sha:
        return
    if auth is not None:
        if (
            receipt.repository != auth.repository
            or receipt.branch != auth.branch
            or receipt.prior_head_sha != auth.prior_head_sha
            or receipt.proposed_head_sha != auth.proposed_head_sha
            or receipt.attempt_identity != auth.attempt_identity
            or receipt.authority_digest != auth.authority_digest
        ):
            return
    append_record(
        ledger_path,
        LedgerRecord(
            node_id=record.node_id,
            status="pr_open",
            branch=record.branch,
            pr_url=record.pr_url,
            head_sha=record.head_sha,
            merge_order=record.merge_order,
            fab_run_id=record.fab_run_id,
        ),
        durable=True,
    )


_UNSET_BROKER = object()


def _fab_delta_readmit(
    workspace: Path,
    ledger_path: Path,
    *,
    node_id: str,
    run_id: str,
    branch: Optional[str],
    pr_url: Optional[str],
    merge_order: Optional[int],
    admitted_head_sha: str,
    live_head_sha: str,
    delta_review_fn: Callable,
    owned_paths: Optional[Sequence[str]] = None,
    fab_fetch_origin: str = "origin",
    broker_store=_UNSET_BROKER,
    evidence_store=None,
    coordinator_runtime=None,
    refusal_out: Optional[dict] = None,
) -> Optional[str]:
    """``refusal_out`` (agent-harness#2051), when given, receives ``reason`` and
    ``detail`` when the delta review itself refuses, so the train can report the real
    cause instead of a bare ``readmission_refused``."""

    from . import fab_gate, fab_producer, fab_provenance
    from .fab_provenance import REVIEW_SCOPE_DELTA_ONLY, ReviewScope

    if _check_readmission_revocation(evidence_store):
        return None

    import re as _re

    if not _re.fullmatch(r"[0-9a-fA-F]{7,64}", live_head_sha or ""):
        return None
    subprocess.run(
        ["git", "-C", str(workspace), "fetch", "--no-tags", fab_fetch_origin, live_head_sha],
        capture_output=True, text=True,
    )
    _present = subprocess.run(
        ["git", "-C", str(workspace), "cat-file", "-e", f"{live_head_sha}^{{commit}}"],
        capture_output=True, text=True,
    )
    if _present.returncode != 0:
        return None

    _rl = subprocess.run(
        ["git", "-C", str(workspace), "rev-list", "--count", f"{admitted_head_sha}..{live_head_sha}"],
        capture_output=True, text=True,
    )
    if _rl.returncode != 0 or _rl.stdout.strip() != "1":
        return None

    # 1. Read existing provenance
    try:
        artifact = fab_gate.read_provenance(workspace, run_id)
    except Exception:  # noqa: BLE001
        return None

    prefix_chain, prefix_epochs = _admitted_prefix(artifact, admitted_head_sha)
    if prefix_chain is None:
        return None

    from .fab_canonical import enumerate_changed_paths

    # 2. Scope run to admitted prefix
    if artifact.delta_chain:
        artifact = _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)

    resolved_final = (
        artifact.delta_chain[-1].delta_head_sha if artifact.delta_chain else artifact.candidate.head_sha
    )

    def _gate_passes() -> bool:
        try:
            return (
                fab_gate.compose_gate_status(
                    repo=workspace,
                    run_id=run_id,
                    live_base_ref_name=_DEFAULT_BASE,
                    live_head_sha=live_head_sha,
                    origin=fab_fetch_origin,
                ).status
                == fab_provenance.GATE_STATUS_PASS
            )
        except Exception:  # noqa: BLE001
            return False

    # 3. Review provenance extension & fsync (MUST happen BEFORE gate check and broker grant)
    if resolved_final != live_head_sha:
        base_sha = artifact.base.base_sha
        repo_slug = artifact.base.ref_identity.split("#", 1)[0]
        if artifact.delta_chain:
            parent_patch_digest = artifact.delta_chain[-1].resulting_head_digest
            parent_chain_digest = artifact.delta_chain[-1].chain_digest
            next_epoch = max([fab_gate.FAB_CANDIDATE_EPOCH, *(d.epoch for d in artifact.delta_chain)]) + 1
        else:
            parent_patch_digest = artifact.candidate.patch_digest
            parent_chain_digest = artifact.compute_c0()
            next_epoch = fab_gate.FAB_CANDIDATE_EPOCH + 1

        from .governed_bundle import committed_range_diff

        reviewed_diff = committed_range_diff(workspace, admitted_head_sha, live_head_sha)
        from .events import read_events
        from .governed_review import author_vendors_for_dispatch_events

        _delta_authors = _delta_commit_author_vendors(workspace, admitted_head_sha, live_head_sha)
        if not _delta_authors:
            if refusal_out is not None:
                refusal_out.update({
                    "reason": "unknown_author",
                    "detail": "no commit in the delta names a known author vendor, so no "
                              "reviewer is provably a different vendor; holding (non-human)",
                })
            return None
        # agent-harness#2051: this reads the whole workspace's history, so the cutover
        # matters here. A Pi selection marked ``routed_provider_required`` with no valid
        # provider record holds the delta review; an unmarked Pi selection predates the
        # contract and is recorded as an author overlap, never a hold. An OpenCode selection
        # whose recorded model is missing or unknown holds it too.
        _dispatch_authors = author_vendors_for_dispatch_events(read_events(workspace))
        author_vendors = _dispatch_authors.union(_delta_authors)
        review = delta_review_fn(workspace, reviewed_diff, author_vendors)
        if not getattr(review, "mergeable", False) or getattr(review, "panel", None) is None:
            if refusal_out is not None:
                refusal_out.update(_delta_review_refusal(review))
            return None

        try:
            fab_producer.capture_delta_review_at_invocation(
                workspace, run_id, review.panel, epoch=next_epoch, reviewed_diff_text=reviewed_diff
            )
            delta_record = fab_producer.build_and_finalize_delta_round(
                workspace, run_id,
                epoch=next_epoch, base_sha=base_sha, repo_slug=repo_slug,
                parent_head_sha=admitted_head_sha, parent_patch_digest=parent_patch_digest,
                parent_chain_digest=parent_chain_digest, delta_head_sha=live_head_sha,
                findings=(), review_scope=ReviewScope(mode=REVIEW_SCOPE_DELTA_ONLY),
                reviewed_diff_text=reviewed_diff,
            )
        except Exception:  # noqa: BLE001
            _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
            return None

        fab_producer.scope_run_to_epochs(
            workspace, run_id, [*prefix_epochs, next_epoch]
        )

        extended = fab_provenance.ReviewProvenanceArtifact.build(
            repo=artifact.repo,
            base=artifact.base,
            boundary_manifest=artifact.boundary_manifest,
            candidate=artifact.candidate,
            seats=artifact.seats,
            findings=artifact.findings,
            material_digests=artifact.material_digests,
            delta_chain=(*artifact.delta_chain, delta_record),
        )
        fab_provenance.write_provenance(workspace, run_id, extended)
        fab_provenance.fsync_run_store_durable(workspace, run_id)
    else:
        extended = artifact

    # 4. Gate PASS check
    if not _gate_passes():
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    # 5. Broker Grant Phase (Checkpoint root resolution & PublishTransaction cross-check)
    from .convergence.broker.live import (
        build_routing_broker_client,
        canonical_repository_identity,
    )
    from .convergence.contracts import DeltaReadmitAuthority, DeltaReadmitReceipt
    from .publishing import PublishTransactionStore

    if coordinator_runtime is not None and getattr(coordinator_runtime, "coordinator_root", None) is not None:
        ckpt_root = str(getattr(coordinator_runtime, "coordinator_root"))
    else:
        ckpt_root = str(ledger_path.parent / "coord")

    cpath = Path(ckpt_root)
    if not cpath.exists() or not cpath.is_dir():
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    # Load active PublishTransaction for node_id
    pts = PublishTransactionStore(cpath, node_id)
    active_ptr = pts.load_active()
    if not active_ptr or not active_ptr.get("transaction_id"):
        pts = PublishTransactionStore(cpath, "node")
        active_ptr = pts.load_active()

    if not active_ptr or not active_ptr.get("transaction_id"):
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    ckpt_file = pts.checkpoint_path(active_ptr["transaction_id"])
    if not ckpt_file.exists():
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    try:
        active_pub = _loads_strict_json_object(ckpt_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    envelope_auth = active_pub.get("envelope_authority_preimage") or {}
    if not isinstance(envelope_auth, dict):
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    tx_node_id = active_pub.get("node_id") or envelope_auth.get("node_id")
    if tx_node_id and tx_node_id != node_id:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    tx_branch = active_pub.get("branch") or envelope_auth.get("branch")
    if not tx_branch:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    if branch is not None and branch != tx_branch:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    effective_branch = tx_branch

    tx_train_id = envelope_auth.get("train_id") or getattr(coordinator_runtime, "train_id", None)
    if not tx_train_id:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    train_id = tx_train_id

    tx_roadmap_digest = envelope_auth.get("roadmap_digest") or getattr(coordinator_runtime, "roadmap_digest", None)
    if not tx_roadmap_digest:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    roadmap_digest = tx_roadmap_digest

    prior_committed_head = active_pub.get("committed_head_sha") or active_pub.get("expected_commit_oid") or active_pub.get("parent_head_sha")
    # The publish transaction anchors C0; later admissions extend its validated
    # provenance chain without rewriting that original transaction.
    if not prior_committed_head or prior_committed_head != artifact.candidate.head_sha:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    try:
        canonical_repo = canonical_repository_identity(workspace)
    except Exception:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    tx_repo = active_pub.get("canonical_repository_identity") or (envelope_auth.get("authority_domain_scope", "").removeprefix("repository:") if envelope_auth.get("authority_domain_scope", "").startswith("repository:") else None)
    if tx_repo and tx_repo != canonical_repo:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    durable_owned = active_pub.get("owned_paths") or envelope_auth.get("owned_paths")
    if not durable_owned:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    durable_owned_tuple = tuple(sorted(durable_owned))
    if owned_paths is not None and tuple(sorted(owned_paths)) != durable_owned_tuple:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None
    effective_owned_scope = durable_owned_tuple

    # Scope coverage check against changed paths
    _changed = enumerate_changed_paths(workspace, admitted_head_sha, live_head_sha)
    if not _paths_covered_by_owned(_changed, effective_owned_scope):
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    provenance_digest = (
        extended.delta_chain[-1].chain_digest
        if getattr(extended, "delta_chain", None)
        else extended.compute_c0()
    )

    auth = DeltaReadmitAuthority(
        repository=canonical_repo,
        adapter_worktree=str(workspace.resolve()),
        checkpoint_root=ckpt_root,
        branch=effective_branch,
        base=_DEFAULT_BASE,
        prior_head_sha=admitted_head_sha,
        proposed_head_sha=live_head_sha,
        train_id=train_id,
        node_id=node_id,
        fab_run_id=run_id,
        roadmap_digest=roadmap_digest,
        provenance_digest=provenance_digest,
        owned_scope=effective_owned_scope,
    )

    client = broker_store
    if client is _UNSET_BROKER:
        if coordinator_runtime is not None and getattr(coordinator_runtime, "broker_client", None) is not None:
            client = coordinator_runtime.broker_client
        else:
            try:
                client = build_routing_broker_client()
            except Exception:
                _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
                return None

    receipt = None
    if client is not None:
        if hasattr(client, "readmit_advanced_head"):
            try:
                receipt = client.readmit_advanced_head(auth)
            except Exception:
                _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
                return None
        elif hasattr(client, "admit_next"):
            try:
                rec = client.admit_next(auth)
                if isinstance(rec, DeltaReadmitReceipt):
                    receipt = rec
                elif rec is not None:
                    receipt = DeltaReadmitReceipt(
                        repository=auth.repository,
                        branch=auth.branch,
                        prior_head_sha=auth.prior_head_sha,
                        proposed_head_sha=auth.proposed_head_sha,
                        allocated_epoch=rec.epoch,
                        attempt_identity=auth.attempt_identity,
                        authority_digest=auth.authority_digest,
                    )
            except Exception:
                _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
                return None
    elif isinstance(broker_store, DeltaReadmitReceipt):
        receipt = broker_store

    if receipt is None:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    # 6. Evidentiary revocation check
    if evidence_store is None:
        from .convergence.broker.evidence import BrokerEvidenceStore
        from .convergence.broker.live import repository_broker_namespace

        try:
            ns = repository_broker_namespace(workspace)
            evidence_store = BrokerEvidenceStore(ns)
        except Exception:
            _scope_run_to_admitted_prefix(
                workspace, run_id, artifact, prefix_chain, prefix_epochs
            )
            return None

    if _check_readmission_revocation(evidence_store):
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    # 7. Commit readmitted head to ledger
    rec_to_commit = LedgerRecord(
        node_id=node_id,
        status="pr_open",
        branch=effective_branch,
        pr_url=pr_url,
        head_sha=live_head_sha,
        merge_order=merge_order,
        fab_run_id=run_id,
    )

    _commit_broker_readmitted_head(ledger_path, rec_to_commit, receipt, auth)
    from .train_ledger import read_ledger

    latest = read_ledger(ledger_path).get(node_id)
    if latest is None or latest.head_sha != live_head_sha:
        _scope_run_to_admitted_prefix(workspace, run_id, artifact, prefix_chain, prefix_epochs)
        return None

    return live_head_sha

def _gh_host_from_repo_args(repo_args: Sequence[str]) -> Optional[str]:
    """The GitHub HOST from the broker-validated ``--repo <host>/<owner>/<repo>``
    binding (#265 CR round 2, Blocker 2). ``gh api graphql`` takes no ``--repo`` and
    resolves its host from ``GH_HOST``/config — so, unlike the sibling ``gh pr view
    --repo`` REST calls, an ambient ``GH_HOST`` could silently redirect a GraphQL
    membership read / dequeue mutation to a DIFFERENT host (a wrong-host fail-open).
    Pinning ``--hostname`` to THIS host keeps every GraphQL call on the same host the
    REST calls use. ``None`` when the binding carries no explicit host (``owner/repo``
    form) — the caller then omits ``--hostname`` and relies on the shared env."""
    for i, a in enumerate(repo_args):
        if a == "--repo" and i + 1 < len(repo_args):
            parts = repo_args[i + 1].split("/")
            if len(parts) >= 3 and parts[0]:
                return parts[0]
    return None


def _live_pr_queue_status(workspace: Path, branch: str) -> Optional[dict]:
    """The PR's terminal state + merge-QUEUE MEMBERSHIP (#265 CR round 1). A merge
    queue tracks membership SEPARATELY from PR ``state``: a PR KICKED from the queue
    by a merge-group CI failure stays ``state=OPEN`` with NO queue entry, and
    ``gh pr merge`` can leave a pending ``autoMergeRequest`` that re-queues later — so
    the poll/dequeue MUST read membership, not just state. Returns
    ``{"state": OPEN|CLOSED|MERGED, "auto_merge": bool, "in_queue": True|False|None}``
    or ``None`` if the PR itself is unreadable. ``in_queue`` uses GraphQL
    ``isInMergeQueue`` (NOT exposed by ``gh pr view --json``); it is ``None`` when
    membership is UNREADABLE — callers treat None fail-closed (keep polling; a dequeue
    is NOT confirmed on unreadable membership), never as 'not queued'."""
    repo_args, env_override = _gh_repo_binding(workspace)
    try:
        got = subprocess.run(
            ["gh", "pr", "view", branch, *repo_args, "--json", "number,state,autoMergeRequest"],
            cwd=str(workspace), capture_output=True, text=True, timeout=15, env=env_override,
        )
        if got.returncode != 0:
            return None
        d = _loads_strict_json_object(got.stdout or "{}")
    except Exception:  # noqa: BLE001 - PR unreadable → None
        return None
    number = d.get("number")
    owner_repo = _repo_slug_owner_repo(repo_args)
    host = _gh_host_from_repo_args(repo_args)
    in_queue: Optional[bool] = None
    if number is not None and owner_repo and "/" in owner_repo:
        owner, name = owner_repo.split("/", 1)
        try:
            q = subprocess.run(
                ["gh", "api", "graphql", *(["--hostname", host] if host else []), "-f",
                 f'query=query{{repository(owner:"{owner}",name:"{name}")'
                 f'{{pullRequest(number:{int(number)}){{isInMergeQueue}}}}}}'],
                cwd=str(workspace), capture_output=True, text=True, timeout=30, env=env_override,
            )
            if q.returncode == 0:
                body = _loads_strict_json_object(q.stdout or "{}")
                if not body.get("errors"):
                    pr = (((body.get("data") or {}).get("repository") or {}).get("pullRequest") or {})
                    val = pr.get("isInMergeQueue")
                    in_queue = bool(val) if val is not None else None
        except Exception:  # noqa: BLE001 - membership unreadable → None (fail-closed)
            in_queue = None
    return {"state": d.get("state"), "auto_merge": d.get("autoMergeRequest") is not None, "in_queue": in_queue}


def _dequeue_pr(workspace: Path, branch: str) -> bool:
    """BEST-EFFORT FULL cancellation of a scheduled merge (#265 CR round 1). A merge
    queue tracks a queue ENTRY and an AUTO-MERGE request SEPARATELY, so a real cancel
    must remove BOTH: the GraphQL ``dequeuePullRequest`` mutation (the ``gh pr merge
    --disable-auto`` FLAG only touches auto-merge, NEVER the queue entry) AND
    ``--disable-auto``. Returns True ONLY when membership CONFIRMS both are gone
    (``in_queue is False`` AND no ``auto_merge``) and the PR is not MERGED. ANY
    ambiguity — unreadable PR/membership, a surviving entry or auto-merge, a GraphQL
    error (even on a zero exit), a still-live requeue — returns False → the caller's
    loud ``merge-queue-unreconciled`` halt, never a silent 'cancelled' on a still-live
    mutation (fail-OPEN was the CR blocker)."""
    repo_args, env_override = _gh_repo_binding(workspace)
    host = _gh_host_from_repo_args(repo_args)
    try:
        got = subprocess.run(
            ["gh", "pr", "view", branch, *repo_args, "--json", "id"],
            cwd=str(workspace), capture_output=True, text=True, timeout=15, env=env_override,
        )
        if got.returncode != 0:
            return False
        pr_id = _loads_strict_json_object(got.stdout or "{}").get("id")
        if not pr_id:
            return False
        # ATTEMPT both cancellations best-effort — the membership CONFIRM below is
        # AUTHORITATIVE (round-2 grok nit: a mutation-body error must NOT short-circuit
        # to False, e.g. `dequeuePullRequest` errors 'not queued' on an already-kicked
        # PR that IS cleanly gone). Pin the GraphQL host (Blocker 2). Always try
        # `--disable-auto` too even if the mutation errored — the queue ENTRY and the
        # AUTO-MERGE request are separate; both must go.
        subprocess.run(
            ["gh", "api", "graphql", *(["--hostname", host] if host else []), "-f",
             f'query=mutation{{ dequeuePullRequest(input: {{id: "{pr_id}"}}) {{ clientMutationId }} }}'],
            cwd=str(workspace), capture_output=True, text=True, timeout=30, env=env_override,
        )
        subprocess.run(
            ["gh", "pr", "merge", branch, *repo_args, "--disable-auto"],
            cwd=str(workspace), capture_output=True, text=True, timeout=30, env=env_override,
        )
        # CONFIRM (authoritative): BOTH the queue entry AND auto-merge are gone AND the
        # PR is not (already) MERGED. Unreadable membership / a surviving entry or
        # auto-merge → False → the caller's loud `unreconciled` halt (never a fail-open
        # 'cancelled' on a still-live mutation).
        status = _live_pr_queue_status(workspace, branch)
        if status is None or status.get("state") == "MERGED":
            return False
        return status.get("in_queue") is False and not status.get("auto_merge")
    except Exception:  # noqa: BLE001 - any failure → not-confirmed → unreconcilable halt
        return False


def _fab_queue_bound_merge_wait(
    workspace: Path,
    branch: str,
    *,
    base: str,
    head_sha: Optional[str],
    poll_interval_s: float,
    poll_timeout_s: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    dequeue_fn: Callable[[Path, str], bool],
) -> str:
    """#265 queue-bound re-assertion. Poll an ENQUEUED FAB PR to its TERMINAL state,
    re-gate against the queue-produced commit, and return that SHA (the caller records
    it in the ledger). Fail-CLOSED on every non-happy terminal — never record or
    return a merge we did not observe terminalize.

    Terminals: ``MERGED`` (bound by `_live_pr_merged_sha`'s head/base IDENTITY guards
    — NOT a second equivalence recompute; see `_terminal_or_none`) → success;
    ``CLOSED`` without merge → block; OPEN-but-removed-from-queue (no entry, no
    auto-merge) → early clean block; otherwise (in queue / auto-merge pending /
    membership unreadable) → keep polling until the timeout. On TIMEOUT: re-read
    terminal FIRST (the queue may have merged since the last poll — never block a
    merge that happened), attempt a dequeue, then re-read terminal AGAIN (a merge may
    land DURING the dequeue call); a CONFIRMED dequeue is a clean (retryable) block,
    and a dequeue that can be neither confirmed nor observed-as-merged is the loud
    ``merge-queue-unreconciled`` halt (a scheduled mutation we can neither cancel nor
    observe — the operator must reconcile before resuming)."""

    def _terminal_or_none() -> Optional[str]:
        # DETECTIVE terminal binding = IDENTITY, not a second equivalence recompute.
        # `_live_pr_merged_sha` returns the terminal merge SHA only when the PR is
        # MERGED AND its `headRefOid == head_sha` (the pinned admitted head) AND its
        # `baseRefName == base` — raising `pr-merged-wrong-head` / `pr-merged-wrong-
        # base` otherwise. That proves the queue merged EXACTLY the pinned head onto
        # the expected base, which — combined with the PREVENTIVE pre-enqueue FAB
        # re-gate (full equivalence) + `--match-head-commit` — is the terminal
        # re-assertion. We deliberately do NOT re-run `_fab_promotion_gate_before_
        # merge` here: once the head is IN the base (post-merge), the gate's
        # base-currency recompute is undefined (`merge-base(head, origin/base)==head
        # != the reviewed base_sha` → a false `base_sha_mismatch`). Equivalence is a
        # PRE-merge property; the terminal check is head/base identity.
        return _live_pr_merged_sha(workspace, branch, base=base, head_sha=head_sha)

    def _reconcile(kind: str) -> str:
        # RACE GUARD (round-2 Blocker 1) + Blocker-B: the state and membership reads
        # are NON-ATOMIC, so a merge can land BETWEEN them (or during the dequeue) and
        # leave a stale `{state: OPEN, in_queue: False}` that would otherwise
        # false-`removed` a MERGED PR ("safe to retry" while it merged). BOTH the
        # early-break (removed) and the timeout route through here: re-read terminal
        # FIRST (record a raced merge), attempt the dequeue, re-read terminal AGAIN (a
        # merge can land DURING the dequeue call). A CONFIRMED dequeue → a clean
        # retryable block; anything unconfirmed → the loud `unreconciled` halt — never
        # an unverified 'safe to retry', never a merged PR lost to a false verdict.
        sha = _terminal_or_none()
        if sha:
            return sha
        confirmed = dequeue_fn(workspace, branch)
        sha = _terminal_or_none()
        if sha:
            return sha
        if confirmed:
            if kind == "removed":
                raise RuntimeError(
                    f"merge-queue-removed: PR for branch '{branch}' in '{workspace}' was in the merge "
                    f"queue but is now OPEN with NO entry and NO auto-merge (kicked — e.g. a merge-group "
                    f"check failed) and CONFIRMED removed; no merge in flight (fail-closed; safe to retry)"
                )
            raise RuntimeError(
                f"merge-queue-timeout-dequeued: the enqueued merge of '{branch}' in '{workspace}' did not "
                f"terminalize within {poll_timeout_s:.0f}s and was CONFIRMED DEQUEUED (fail-closed; no "
                f"merge recorded — safe to retry)"
            )
        raise RuntimeError(
            f"merge-queue-unreconciled: a merge was ENQUEUED for '{branch}' in '{workspace}' and could "
            f"not be observed-to-terminal NOR confirmed-dequeued — a DEFERRED merge may still land OUTSIDE "
            f"the coordinator ledger. HALT: reconcile the queue state (dequeue the PR, or confirm its "
            f"merge and record the SHA) before resuming the train"
        )

    deadline = clock() + poll_timeout_s
    seen_live = False  # have we ever OBSERVED a live merge mutation (queue entry / auto-merge)?
    while True:
        sha = _terminal_or_none()
        if sha:
            return sha
        status = _live_pr_queue_status(workspace, branch)
        if status is not None:
            if status.get("state") == "CLOSED":
                raise RuntimeError(
                    f"merge-queue-dequeued: PR for branch '{branch}' in '{workspace}' left the merge "
                    f"queue CLOSED without merging (fail-closed); no merge was recorded — safe to retry"
                )
            # Latch "live membership seen" the moment a queue entry / auto-merge is
            # observed. This distinguishes a PR KICKED from the queue (was live, now
            # absent) from one NOT-YET-ENQUEUED (the enqueue-propagation window right
            # after `gh pr merge`, where the entry isn't visible yet) — "removed" is a
            # TRANSITION, so we only early-break AFTER having seen it live.
            if status.get("in_queue") is True or status.get("auto_merge"):
                seen_live = True
            # MEMBERSHIP-aware EARLY BREAK (CR round 1, Blocker A-ii): a PR KICKED from
            # the queue (e.g. a merge-group check failed) stays OPEN with NO queue entry
            # AND no pending auto-merge — no live merge mutation, so DON'T hang for the
            # full timeout; fail closed cleanly NOW. Only when membership was previously
            # seen live AND is now DEFINITIVELY absent (`in_queue is False`, not
            # None/unreadable) AND no auto-merge (which would re-queue). The not-yet-
            # enqueued window (never seen live) rides to the timeout ladder instead —
            # slower but fail-closed-correct, never a false early-block.
            # MEMBERSHIP-aware EARLY BREAK (Blocker A-ii) — but through _reconcile
            # (round-2 Blocker 1): a stale-OPEN read whose merge landed between the two
            # non-atomic reads is caught by _reconcile's terminal re-read and RECORDED,
            # instead of a false `merge-queue-removed`.
            elif (seen_live and status.get("state") == "OPEN"
                    and status.get("in_queue") is False and not status.get("auto_merge")):
                return _reconcile("removed")
        # In queue / auto-merge pending / membership unreadable / not-yet-enqueued → still in flight.
        if clock() >= deadline:
            return _reconcile("timeout")
        sleep(poll_interval_s)


def _live_merge_pr(
    workspace: Path,
    branch: str,
    base: str = _DEFAULT_BASE,
    head_sha: Optional[str] = None,
    run_id: Optional[str] = None,
    fab_fetch_origin: str = "origin",
    *,
    queue_poll_interval_s: float = 15.0,
    queue_poll_timeout_s: float = 1800.0,
    _clock: Optional[Callable[[], float]] = None,
    _sleep: Optional[Callable[[float], None]] = None,
    _dequeue_fn: Optional[Callable[[Path, str], bool]] = None,
) -> str:
    """Merge the PR for ``branch`` via the GitHub CLI; return the merge commit SHA.

    ``run_id`` (FAB, Consiliency/agent-harness#191, activation milestone
    piece 1; default ``None`` — byte-neutral): the TRUSTED FAB-scope marker
    for this node, sourced ONLY from the caller's own trusted
    runner/train-context bookkeeping (e.g. a future producer's
    ``completed_nodes[node_id]["fab_run_id"]`` — never from PR/branch
    content). When supplied AND ``PHASE_LOOP_FAB`` is on, see
    ``_fab_promotion_gate_before_merge`` for the design §4.4 promotion-time
    re-assertion this runs immediately before ``gh pr merge`` below — this is
    the ONLY production call site that issues a real PR merge (see
    ``_default_train_review``'s docstring for why the train-level bundle
    review cannot itself carry a per-PR binding), so it is where every
    FAB-scoped PR merge is actually covered, with no bypass.

    Idempotent: checks ``_live_pr_merged_sha`` (now base-checked — finding 3
    below) before issuing the merge command. Already-merged PRs return the
    existing SHA without error, PROVIDED they merged into the expected
    ``base``; a PR merged into a different base fails closed instead (see
    ``_live_pr_merged_sha``).

    Cross-vendor CR follow-up to N6/N7 (agent-harness#250), five findings,
    all fixed here:

    1. **No bare ``--yes``.**  ``gh pr merge`` (gh >= 2.x) has no ``--yes``
       flag; supplying one aborted every live merge attempt with
       ``unknown flag: --yes``.  Supplying a merge method (``--merge``)
       already makes ``gh pr merge`` non-interactive in a headless context,
       so the flag is simply dropped.

    2. **Draft PRs are readied before merging.**  The governed publish path
       always opens DRAFT PRs; GitHub refuses to merge a draft.  Before
       merging, ``isDraft`` is read (as part of the combined pre-merge
       ``gh pr view`` below) and, if true, ``gh pr ready <branch>`` is run.
       A ``gh pr ready`` failure fails CLOSED — no merge is issued.

    3. See ``_live_pr_merged_sha`` — the already-merged short-circuit above
       is now base-checked AND head-checked (CR recheck symmetry fix), not
       just base/head-checked at first-time merge time.

    4. **Head pinned to the broker-admitted SHA.**  A push after broker
       admission could let ``gh pr merge`` land unchecked content (the same
       TOCTOU class as the base check, applied to the head).  When
       ``head_sha`` is supplied (the ADMITTED SHA — the ledger record written
       at ``pr_open`` publish time, threaded from ``completed_nodes`` the same
       way ``base`` is threaded from ``_DEFAULT_BASE``; NEVER the live-
       preferring resume value), it is passed to ``gh pr merge`` as
       ``--match-head-commit`` so GitHub itself refuses the merge —
       atomically, closing the gap between our own pre-checks and the merge
       call — if the head has advanced. As defense-in-depth on top of that
       atomic flag, the CURRENT ``headRefOid`` (read in the same combined
       pre-merge ``gh pr view`` call as the base check below) is also compared
       to ``head_sha`` explicitly and fails CLOSED before ``gh pr merge`` is
       even invoked, for gh versions/edge-cases where ``--match-head-commit``
       alone might not be trusted. Callers that cannot supply a ``head_sha``
       degrade safely: no ``--match-head-commit`` flag is passed and no
       headRefOid comparison is made (unpinned, as before N7); the governed
       merge-loop call site always supplies the admitted SHA and fails closed
       itself if it is unexpectedly missing (see ``run_train``'s P4 merge
       loop) rather than silently degrading to an unpinned merge.

    Base retarget (pre-existing N7 guard): the PR's CURRENT ``baseRefName``
    is re-read immediately before merging (via the same combined
    ``gh pr view <branch>`` call used for the draft/head checks — the same
    branch-to-PR resolution ``gh pr merge`` itself uses) and merging fails
    CLOSED on a mismatch against the base the broker's owned-scope check
    validated at publish time.

    The idempotent already-merged guard runs FIRST and short-circuits before
    any of the draft/base/head checks below — an already-merged PR cannot be
    un-merged by a later retarget or push.

    Repo identity (agent-harness#250 CR follow-up, defect 2): every ``gh`` call
    below is bound to the broker-validated repo via an explicit ``--repo``
    (falling back to a ``GH_REPO``-neutralized environment when that cannot be
    resolved) — see ``_gh_repo_binding`` — so a stray ``GH_REPO`` cannot
    redirect the merge to a different repository than the one actually pushed
    to.

    5. **Precheck->merge TOCTOU on the post-merge SHA read (agent-harness#250
       CR recheck).** There is a window between the head/base precheck above
       and the ``gh pr merge`` call itself: an external actor can push a
       different head B and merge it in that window. ``gh`` CLI (>= 2.96.0)
       returns SUCCESS from ``gh pr merge`` when its refreshed state finds
       the PR ALREADY MERGED — it short-circuits BEFORE constructing the
       merge mutation that carries ``expectedHeadOid``, so
       ``--match-head-commit`` is NOT enforced in that case. A bare
       post-merge ``mergeCommit.oid`` read would then silently record B's
       merge SHA as this run's success. Instead, the post-merge SHA is
       resolved by RE-RUNNING the already-hardened, head/base-validated
       ``_live_pr_merged_sha`` (with the same ``base``/``head_sha`` this call
       was given) — it fails CLOSED (``pr-merged-wrong-base`` /
       ``pr-merged-wrong-head``) if the PR that actually ended up MERGED does
       not match what was admitted, instead of recording an
       externally-merged, unadmitted head as a success. ``--match-head-commit``
       is kept as defense-in-depth for the ordinary (non-already-merged) path.

    Stubbable seam: inject ``_merge_pr_fn`` into :func:`run_train`.
    """
    repo_args, env_override = _gh_repo_binding(workspace)

    # Idempotent guard: if already merged (to the expected base — finding 3
    # fails this closed on a base mismatch instead of returning; and,
    # symmetrically, to the expected head — CR recheck fails this closed on a
    # head mismatch too), return the existing SHA without any further checks
    # below.
    existing = _live_pr_merged_sha(workspace, branch, base=base, head_sha=head_sha)
    if existing:
        return existing

    # Combined pre-merge read (findings 2 + N7 base-retarget, in one `gh pr
    # view` call): draft state, current base, current head.
    pre_merge = subprocess.run(
        ["gh", "pr", "view", branch, *repo_args, "--json", "isDraft,baseRefName,headRefOid"],
        cwd=str(workspace),
        capture_output=True,
        text=True,
        timeout=30,
        env=env_override,
    )
    if pre_merge.returncode != 0:
        raise RuntimeError(
            f"could not read PR state for branch '{branch}' in '{workspace}' "
            f"before merge: {pre_merge.stderr.strip() or 'gh pr view failed'}"
        )
    try:
        pre_merge_data = _loads_strict_json_object(pre_merge.stdout or "{}")
    except Exception as exc:
        raise RuntimeError(
            f"could not parse PR state for branch '{branch}' in '{workspace}' "
            f"before merge: {exc}"
        ) from exc

    # Finding 2: draft PRs cannot be merged — ready it first; fail closed
    # (no merge issued) if `gh pr ready` itself fails.
    if pre_merge_data.get("isDraft"):
        ready = subprocess.run(
            ["gh", "pr", "ready", branch, *repo_args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=30,
            env=env_override,
        )
        if ready.returncode != 0:
            raise RuntimeError(
                f"gh pr ready failed for branch '{branch}' in '{workspace}': "
                f"{ready.stderr.strip() or 'unknown error'}; refusing to merge "
                f"a draft PR"
            )

    # TOCTOU guard (N7): the PR's CURRENT base must still match the base the
    # broker's owned-scope check validated at publish time. Fail closed on a
    # mismatch — never merge a PR whose base cannot be confirmed.
    current_base = pre_merge_data.get("baseRefName")
    if current_base != base:
        raise RuntimeError(
            f"pr-base-retargeted: branch '{branch}' in '{workspace}' currently "
            f"targets base '{current_base}', but the broker's owned-scope check "
            f"validated it against '{base}' — the PR's base was retargeted after "
            f"admission (agent-harness#250 N7 TOCTOU guard); refusing to merge"
        )

    # N7 CR follow-up (defect 1 hardening): fail closed BEFORE issuing `gh pr
    # merge` at all if our own read of the CURRENT headRefOid already diverges
    # from the admitted `head_sha` — defense-in-depth on top of
    # --match-head-commit below (finding 4), for cases where that flag alone
    # might not be trusted to reject the merge.
    current_head = pre_merge_data.get("headRefOid")
    if head_sha and current_head and current_head != head_sha:
        raise RuntimeError(
            f"pr-head-advanced: branch '{branch}' in '{workspace}' currently has "
            f"head '{current_head}', but the broker admitted '{head_sha}' at "
            f"publish time — the PR received an out-of-band push after admission "
            f"(agent-harness#250 N7 CR follow-up, defect 1); refusing to merge "
            f"unchecked content"
        )

    # FAB (Consiliency/agent-harness#191) design §4.4 promotion-time
    # re-assertion — activation milestone piece 1. Byte-neutral: no-op unless
    # a caller supplied `run_id` (never true today — no production caller
    # threads one; see this function's docstring). Placed immediately before
    # `gh pr merge` so the re-check is as close to the real merge as
    # possible, after the cheaper base/head guards above already passed.
    #
    # MERGE-QUEUE: queue-bound re-assertion (Consiliency/agent-harness#265) — this
    # REPLACES piece-2's enforced prohibition (`_fab_merge_queue_prohibition`, now
    # removed). Under a GitHub merge queue a `gh pr merge` only ENQUEUES the PR: the
    # real merge commit is created later, asynchronously. Rather than pre-probe the
    # branch rules (piece-2's approach, which fail-OPENED on classic-branch-protection
    # queues), #265 SELF-DETECTS the enqueue from the merge's actual result (a
    # synchronous merge is MERGED immediately; an enqueued PR is still OPEN with a
    # null `mergeCommit.oid`) and, for a FAB node, tracks the queue to its terminal
    # merged SHA + re-gates against THAT commit (see `_fab_queue_bound_merge_wait`).
    #
    # PREVENTIVE vs DETECTIVE (known property of delegating to a queue, distinct from
    # the synchronous path's purely-PREVENTIVE re-gate): the FAB re-gate below runs
    # BEFORE enqueue (PREVENTIVE — full equivalence authentication of the admitted
    # head, pinned via `--match-head-commit`). The terminal check in
    # `_fab_queue_bound_merge_wait` is DETECTIVE and is head/base IDENTITY, NOT a
    # second equivalence recompute: once the queue has merged, the head is IN the
    # base, so `compose_gate_status`'s base-currency recompute is undefined (it would
    # false-`base_sha_mismatch`). Instead `_live_pr_merged_sha` proves the terminal
    # merged EXACTLY the pinned head onto the expected base (`pr-merged-wrong-head` /
    # `pr-merged-wrong-base` otherwise). FAB cannot inject a gate between the queue
    # SELECTING the PR and MERGING it, so a queue that REWRITES the head (e.g. a
    # rebase-style queue) is DETECTED post-merge (fail-closed on the head mismatch)
    # but not PREVENTED. `--match-head-commit` + the pre-enqueue equivalence re-gate
    # make this narrow: a merge/squash queue preserves the pinned head and passes; a
    # rebase queue fails closed (safe).
    fab_refusal = _fab_promotion_gate_before_merge(
        workspace, run_id, live_base_ref_name=current_base, live_head_sha=current_head,
        fab_fetch_origin=fab_fetch_origin,
    )
    if fab_refusal is not None:
        raise RuntimeError(fab_refusal)

    # Finding 4: pin the merge to the broker-admitted head SHA, when supplied,
    # via GitHub's own atomic --match-head-commit check — closes the gap
    # between any of our own reads above and the merge call itself. `gh pr
    # merge` exits non-zero (raising CalledProcessError below, via
    # check=True) if the head has advanced past `head_sha`. Under a queue it
    # pins the exact head the queue will merge.
    #
    # FAB-ACTIVE gate (#265 CR round 3): FAB behaviour keys on run_id AND the CURRENT
    # flag, never run_id alone. A flag-ON run persists `fab_run_id` in the ledger; a
    # RESUME with the flag OFF restores that run_id but the FAB machinery must stay
    # DORMANT (byte-neutral). Gating the two FAB-path decisions below on `run_id is
    # None` (not the flag) would half-activate FAB on a flag-off resume — dropping
    # `--delete-branch` + tracking the queue while the pre-enqueue re-gate is inert
    # (`_fab_promotion_gate_before_merge` already short-circuits on `not
    # fab_promotion_enabled()`). `fab_active` keeps all three consistent.
    from .governed_premerge import fab_promotion_enabled

    fab_active = run_id is not None and fab_promotion_enabled()

    # `--delete-branch`: kept UNLESS the node is FAB-ACTIVE — byte-neutral vs. main
    # (a non-FAB node, OR a flag-off resume with a stale persisted run_id, keeps it).
    # DROPPED only when FAB-active (#265): `gh` REJECTS `--delete-branch` when the PR
    # is enqueued rather than merged directly, which would abort the enqueue; the
    # post-merge prune hook / repo auto-delete-head-branches handles cleanup then.
    merge_cmd = ["gh", "pr", "merge", branch, *repo_args, "--merge"]
    if not fab_active:
        merge_cmd.append("--delete-branch")
    if head_sha:
        merge_cmd += ["--match-head-commit", head_sha]

    subprocess.run(
        merge_cmd,
        cwd=str(workspace),
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
        env=env_override,
    )

    # Post-merge resolution (agent-harness#250 CR recheck: precheck->merge
    # TOCTOU close). Do NOT trust a bare `mergeCommit.oid` read here: gh CLI
    # (>= 2.96.0) returns SUCCESS from `gh pr merge` when its refreshed state
    # finds the PR is ALREADY MERGED — e.g. an external actor pushed a
    # different head B and merged it in the window between the head/base
    # precheck above and this `gh pr merge` invocation. In that short-circuit
    # path gh returns before ever constructing the merge mutation that
    # carries `expectedHeadOid`, so `--match-head-commit` is NOT enforced for
    # it. Re-running the already-hardened, head/base-validated
    # `_live_pr_merged_sha` here (instead of a bare mergeCommit.oid read)
    # closes that gap: it fails CLOSED (`pr-merged-wrong-base` /
    # `pr-merged-wrong-head`) if the PR that actually ended up MERGED does
    # not match the base/head admitted for this run, instead of recording an
    # externally-merged, unadmitted head as a success.
    sha = _live_pr_merged_sha(workspace, branch, base=base, head_sha=head_sha)
    if sha:
        return sha  # merged SYNCHRONOUSLY (no queue) — unchanged path.

    # Not merged synchronously. SELF-DETECT (no pre-probe): the PR was ENQUEUED under
    # a merge queue (still OPEN, null mergeCommit.oid).
    if not fab_active:
        # NON-FAB node (or a flag-OFF resume with a stale persisted run_id): unchanged,
        # byte-neutral fail-closed. Queue tracking is a FAB-ACTIVE capability (it needs
        # the FAB re-gate, which is inert when the flag is off); off the active-FAB path
        # we do not follow a queue and keep main's behaviour exactly.
        raise RuntimeError(
            f"could not determine merge commit SHA for branch '{branch}' in "
            f"'{workspace}' after gh pr merge reported success — the "
            f"post-merge state was not resolvable as a validated MERGED PR"
        )

    # FAB-active node enqueued under a merge queue (#265): track it to the terminal
    # SHA, re-gate against that commit, and return it (the caller records it in the
    # ledger) — never leaving a deferred merge outside the coordinator's observation.
    return _fab_queue_bound_merge_wait(
        workspace, branch, base=base, head_sha=head_sha,
        poll_interval_s=queue_poll_interval_s, poll_timeout_s=queue_poll_timeout_s,
        clock=_clock or time.monotonic, sleep=_sleep or time.sleep,
        dequeue_fn=_dequeue_fn or _dequeue_pr,
    )


def _resolve_prune_helper() -> Optional[Path]:
    """Locate the safety-verified ``prune_merged_worktrees.sh`` helper.

    Prefers the WHEEL-PACKAGED copy under ``phase_loop_runtime/skills_bundle/`` —
    it ships as package-data, so a bare ``pip install phase-loop-runtime`` (no
    dotfiles bootstrap) still resolves it and the live trigger actually fires.
    Falls back to the installed harness skill pack (``~/.<harness>/skills``) for
    environments where only that is present. Returns ``None`` if neither resolves.
    """
    # (1) Packaged bundle — always present in the wheel.
    try:
        from importlib import resources

        bundle = resources.files("phase_loop_runtime") / "skills_bundle"
        if bundle.is_dir():
            hits = sorted(
                p for p in bundle.glob("*-execute-phase/scripts/prune_merged_worktrees.sh")
            )
            if hits:
                # as_file would be needed for zip installs; agent-harness ships an
                # unzipped wheel, so the Path is directly usable.
                return Path(str(hits[0]))
    except Exception:  # noqa: BLE001 — fall through to the installed-skill-pack path
        pass
    # (2) Installed harness skill pack (dotfiles-bootstrapped fleet).
    try:
        from .skill_paths import resolve_skill_bundle_root

        root = resolve_skill_bundle_root()
        hits = sorted(root.glob("*-execute-phase/scripts/prune_merged_worktrees.sh"))
        if hits:
            return hits[0]
    except Exception:  # noqa: BLE001
        pass
    return None


def _live_post_merge_prune(workspace: Path, node_id: str) -> None:
    """LIVE prune-on-merge trigger: the moment a train node's PR merges, sweep the
    just-merged branch's worktree instead of waiting for the next execute-phase
    closeout sweep.

    This is the genuine merge-observe point for the accumulating per-branch
    worktrees. It does NOT prune ``workspace`` itself — that is the node's per-repo
    checkout (``<workspace-root>/<repo>``), NOT a disposable worktree. Instead it
    delegates to the existing, safety-verified ``prune_merged_worktrees.sh`` with
    ``cwd=workspace`` so ``git worktree list`` there enumerates THAT repo's sibling
    worktrees; the just-merged branch's worktree is caught by the helper's proven
    MERGED+CLEAN criterion (never the primary, never the current tree). The runtime
    never names a path to delete — the helper's ironclad guards decide.

    Best-effort: merges are forward-only, so a prune failure must NEVER fail the
    train. Any error (helper absent, non-zero exit, timeout) is logged and swallowed.

    Stubbable seam: inject ``_post_merge_hook`` into :func:`run_train`.
    """
    try:
        script = _resolve_prune_helper()
        if script is None:
            print(
                f"post-merge prune ({node_id}): prune_merged_worktrees.sh not resolvable "
                f"(no packaged skills_bundle, no installed skill pack); skipping live "
                f"prune (the next execute-phase closeout sweep will catch it)",
                file=sys.stderr,
            )
            return
        subprocess.run(
            ["bash", str(script)],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=180,
        )
    except Exception as exc:  # noqa: BLE001 — forward-only: never fail the train on prune
        print(
            f"post-merge prune ({node_id}): swallowed non-fatal error: {exc}",
            file=sys.stderr,
        )


def _train_reverify_enforcement_mode() -> str:
    """Train re-verify posture. Unset -> ``warn`` (unchanged; see G-6)."""
    from .closeout_validation import verify_enforce_mode

    return verify_enforce_mode(default="warn")


def _live_reverify(workspace: Path, roadmap_path: Path, run_mode: str) -> bool:
    """Re-verify a downstream node against the injected upstream merged pin.

    Called after ``set_upstream_ref`` writes the merged SHA into the downstream
    workspace.  Runs the downstream's verification commands (from its plan file)
    directly against that workspace and returns True only when they all pass.

    This is the live default for ``_reverify_fn``.  Tests stub this seam.

    NOTE: Does NOT re-publish or open a new PR — only re-verifies.  The
    existing draft PR from P3 remains open.  The merged-pin file that
    ``set_upstream_ref`` wrote is read by whatever commands the plan declares
    in its ``## Verification`` section.

    Fail-closed: if the plan cannot be located or verification cannot be run
    (for any reason), returns False — never silently green.
    """
    import os

    from .discovery import find_plan_artifact, resolve_python_pin, resolve_suite_command_doc, verification_commands_from_plan
    from .reconcile import reconcile
    from .verification_evidence import (
        ARTIFACT_NAME,
        detect_changed_dependency_manifests,
        resolve_install_command,
        run_verification,
        validate_verification_artifact,
    )

    try:
        # 1. Find the current phase from the workspace state.  The node was
        #    left at awaiting_phase_closeout by the P3 run_loop call; reconcile
        #    reads the persisted state and event log to reconstruct that status.
        snapshot = reconcile(workspace, roadmap_path)
        phase = snapshot.current_phase
        if phase is None:
            # Fallback: scan for any phase still at awaiting_phase_closeout.
            for ph, status in snapshot.phases.items():
                if status == "awaiting_phase_closeout":
                    phase = ph
                    break
        if phase is None:
            # Cannot determine which phase to verify — fail closed.
            return False

        # 2. Locate the plan file (same resolver the closeout path uses).
        plan = find_plan_artifact(workspace, phase, roadmap=roadmap_path)
        if plan is None:
            # No plan = cannot verify → fail closed.
            return False

        # 3. Extract verification commands from the plan.
        commands, operational_exemptions = verification_commands_from_plan(plan)
        suite_command, suite_findings = resolve_suite_command_doc(workspace, roadmap_path, plan)
        if suite_findings:
            # Malformed suite command — fail closed.
            return False

        # 4. If the plan declares no verification at all:
        #    - Under PHASE_LOOP_VERIFY_ENFORCE=hard, the re-verify gate cannot
        #      prove the downstream still survives the upstream's MERGED-pin
        #      contract, so it must fail-closed (return False -> the train halts
        #      at merge_halted). This is a NON-HUMAN terminal -- never adds
        #      human_required -- preserving autonomy-first. Mirrors the single-repo
        #      execute preflight (runner.py `_verification_enforcement_mode` /
        #      `_execute_verification_preflight_blocker`, which blocks on a missing
        #      suite command under hard enforce). [#39]
        #    - Under warn (the default), treat as a trivial pass (the plan author
        #      deliberately chose not to add verification).
        if not commands and suite_command is None:
            return _train_reverify_enforcement_mode() != "hard"

        # 5. Run verification against the workspace.  set_upstream_ref has
        #    already written the merged-pin file, so commands that read the
        #    pin file will see the merged SHA.
        manifests = detect_changed_dependency_manifests(workspace, "HEAD")
        install_argv = resolve_install_command(workspace, manifests) if manifests else None
        env_refresh = (
            {
                "triggered": True,
                "manifests": manifests,
                "install_argv": install_argv or [],
                "exit_code": 127,
            }
            if manifests and install_argv is None
            else (
                {"triggered": True, "manifests": manifests, "install_argv": install_argv}
                if manifests
                else None
            )
        )
        timeout_s = float(os.environ.get("PHASE_LOOP_VERIFY_TIMEOUT_SECONDS", "1200"))
        # run_verification requires run_dir inside the workspace (the same
        # constraint run_artifacts enforces).  Use a timestamped subdirectory
        # under .phase-loop/runs/ so the artifact is discoverable.
        from .models import utc_now
        from .observability import _unique_run_dir
        from .run_scratch import (
            allocate_observed_run_tmp,
            cleanup_run_tmp,
            keep_run_tmp_from_env,
            run_tmp_context,
        )

        run_id = f"{utc_now().replace(':', '').replace('-', '').replace('Z', 'Z')}-reverify"
        _run_id, run_dir = _unique_run_dir(workspace / ".phase-loop" / "runs", run_id)
        reverify_scratch = allocate_observed_run_tmp(
            workspace, run_dir, keep_run_tmp=keep_run_tmp_from_env()
        )
        reverify_ok = False
        try:
            with run_tmp_context(reverify_scratch.tmp_dir):
                run_verification(
                    workspace,
                    run_dir,
                    commands,
                    suite_command,
                    env_refresh,
                    timeout_s,
                    operational_exemptions=operational_exemptions,
                    # CR round-2 (codex): honor an automation.python pin on the
                    # train-reverification path too (was execute-only). Auto requires-
                    # python resolution already runs inside run_verification regardless.
                    python_pin=resolve_python_pin(roadmap_path, plan),
                    # agent-harness#236: thread the phase alias already resolved above
                    # (either snapshot.current_phase or the awaiting_phase_closeout
                    # scan) so verification.json records the actual phase instead of
                    # falling back to 'unknown' via _phase_alias. Mirrors
                    # agent-harness#235 (agent-harness#85b) on the execute path in
                    # runner.py.
                    phase_alias=phase,
                )
            artifact_path = run_dir / ARTIFACT_NAME
            validation = validate_verification_artifact(artifact_path)
            reverify_ok = bool(validation.ok)
            return reverify_ok
        finally:
            cleanup_run_tmp(
                reverify_scratch,
                succeeded=reverify_ok,
                keep_run_tmp=reverify_scratch.keep_run_tmp,
            )
    except Exception:
        return False


def _live_pr_merged_sha(
    workspace: Path,
    branch: str,
    base: Optional[str] = None,
    head_sha: Optional[str] = None,
) -> Optional[str]:
    """Return the merge-commit SHA if the PR for ``branch`` is already merged, else None.

    Used for idempotent resume: the merge loop skips nodes whose PR has already
    landed on main (covers crash-between-merge-and-ledger-write).

    agent-harness#250 (N7 CR follow-up, finding 3): an "already merged" PR is
    only a genuine SUCCESS for the base the broker's owned-scope check
    validated at admission time. GitHub allows the base to be retargeted
    after admission (the same TOCTOU class ``_live_merge_pr`` already guards
    at merge time) — if a PR was retargeted and merged into a DIFFERENT base
    before the coordinator could re-check, silently returning the SHA here
    would record a false success against ``base``. When ``base`` is supplied,
    a merged PR whose CURRENT ``baseRefName`` does not match it fails CLOSED
    (raises) instead of being treated as a landed merge. ``base=None`` (the
    default) preserves the old base-agnostic lookup for callers that have no
    expected base to check against.

    agent-harness#250 CR recheck (symmetry fix): the same TOCTOU class applies
    to the HEAD, and the already-merged recovery path is exactly where the
    original N7 CR follow-up left a gap — ``_live_merge_pr``'s live MERGE path
    got a ``--match-head-commit`` pin, but a PR that was *already* MERGED
    before the coordinator ever reached the merge call (out-of-band push +
    external merge during a crash window, or plain resume) skipped the head
    check entirely. When ``head_sha`` is supplied (the broker-ADMITTED SHA —
    see the callers below and ``_live_merge_pr``'s own docstring for how it is
    threaded), a merged PR whose CURRENT ``headRefOid`` does not match it fails
    CLOSED (raises) instead of being treated as a landed merge of the admitted
    content. ``head_sha=None`` (the default) preserves the old head-agnostic
    lookup for callers that have no admitted head to check against.

    Stubbable seam: inject ``_pr_merged_sha_fn`` into :func:`run_train`.

    agent-harness#250 (N7 CR follow-up, defect 2): bound to the broker-validated
    repo via an explicit ``--repo`` (or ``GH_REPO``-neutralized as a fail-closed
    fallback) — see ``_gh_repo_binding`` — so a stray ``GH_REPO`` cannot redirect
    this recovery read to a different repository than the one actually pushed to.
    """
    repo_args, env_override = _gh_repo_binding(workspace)
    try:
        result = subprocess.run(
            [
                "gh", "pr", "view", branch, *repo_args,
                "--json", "state,mergeCommit,baseRefName,headRefOid",
            ],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=15,
            env=env_override,
        )
        if result.returncode != 0:
            return None
        data = _loads_strict_json_object(result.stdout or "{}")
    except Exception:
        return None

    if data.get("state") != "MERGED":
        return None
    sha = (data.get("mergeCommit") or {}).get("oid")
    if not sha:
        return None
    if base is not None:
        current_base = data.get("baseRefName")
        if current_base != base:
            raise RuntimeError(
                f"pr-merged-wrong-base: branch '{branch}' in '{workspace}' is MERGED, "
                f"but its baseRefName is '{current_base}', not the expected '{base}' — "
                f"the PR was retargeted after admission and merged elsewhere; refusing "
                f"to record this as a successful merge to '{base}' (agent-harness#250 "
                f"N7 follow-up finding 3; the broker dedup cross-base REPLAY class is "
                f"tracked separately in #261)"
            )
    if head_sha is not None:
        current_head = data.get("headRefOid")
        if current_head != head_sha:
            raise RuntimeError(
                f"pr-merged-wrong-head: branch '{branch}' in '{workspace}' is MERGED, "
                f"but its headRefOid is '{current_head}', not the broker-admitted "
                f"'{head_sha}' — an out-of-band push landed unchecked content before "
                f"the PR merged (already-merged recovery path, symmetric to the "
                f"pr-merged-wrong-base guard above); refusing to record this as a "
                f"successful merge of the admitted head (agent-harness#250 CR recheck)"
            )
    return sha


def _default_train_review(
    artifact: str,
    run_mode: str,
    *,
    canonical_repo_authority: "Path | str | None" = None,
    native_leg_fills: "Sequence[object] | None" = None,
    monitoring_policy: str = "bounded",
) -> "LoopResult":
    """Train-level governed review: one round on the authorized board, monitored under
    ``monitoring_policy`` (``bounded`` by default; ``heartbeat_only`` via run-train
    --monitoring-policy).

    Returns a :class:`LoopResult` with ``mergeable=True`` on approval or a
    non-human terminal blocker (``human_required=False``) on rejection.

    In ``autonomous`` mode ``run_governed_premerge_loop`` short-circuits to
    ``mergeable=True`` without spawning a panel — callers should gate on
    ``run_mode == "governed"`` before reaching here (P4 enforces this).

    FAB (Consiliency/agent-harness#191) design §4.4 note (activation
    milestone, piece 1): this call deliberately forwards
    ``fab_promotion_check=None`` (the default — never set here). ``artifact``
    here is the immutable train review packet's multi-node, multi-repo BUNDLE
    text, reviewed as one logical cross-repo change — there is no single
    ``EquivalenceBinding`` (one repo_slug/base/head tuple) it could bind to.
    The load-bearing per-PR re-assertion instead lives at
    ``_live_merge_pr``, immediately before each node's own real
    ``gh pr merge`` in the P4 loop below — that is the only call site that
    actually merges a single PR, so it is the only place a per-PR FAB
    binding can be checked.

    Stubbable seam: inject ``_train_review_fn`` into :func:`run_train`.
    """
    import functools

    from .governed_premerge import run_governed_premerge_loop
    from .governed_review import governed_board_gate

    # agent-harness#906: the train review dispatches through the broker-AUTHORIZED
    # board gate. The legacy `governed_planning_gate` -> `invoke_panel` route reaches
    # the review-mode launch boundary without a HARDEN isolation authorization and
    # every leg refuses ("missing HARDEN review authorization"), which the loop then
    # reported only as `no_usable_review`. The gate performs the advisor-board CLI's
    # sequence (composition authority, compose, isolation authorization over the exact
    # staged bytes, `invoke_board`) and keeps the same GateResult contract.
    return run_governed_premerge_loop(
        native_leg_fills=tuple(native_leg_fills) if native_leg_fills else None,
        artifact=artifact,
        author_executor="train-coordinator",
        run_mode=run_mode,
        max_rounds=1,
        apply_fix=None,
        invoke=functools.partial(
            governed_board_gate, canonical_repo_authority=canonical_repo_authority,
            # run-train --monitoring-policy; the default path stays byte-identical.
            **({"monitoring_policy": monitoring_policy} if monitoring_policy != "bounded" else {}),
        ),
    )


def _default_emit_native_fill_request(
    artifact: str, *, canonical_repo_authority: "Path | str | None", native_fill_dir: "Path | str"
) -> dict:
    """The train's emit arm (D3): stage the bundle + request under ``<ledger-dir>/native-fill/``
    without minting an authorization or spending a seat."""
    from .governed_review import governed_board_gate

    gate = governed_board_gate(
        artifact=artifact, author_executor="train-coordinator", run_mode="governed",
        canonical_repo_authority=canonical_repo_authority, emit_native_request=True,
        native_fill_dir=native_fill_dir,
    )
    if not isinstance(gate, dict):
        return {"status": "review_halted", "reason": gate.reason or "native_fill_request_unavailable",
                "findings": [{"code": f.code, "reason": f.reason, "severity": f.severity} for f in gate.findings]}
    payload = gate
    excluded = list(payload.get("composition_excluded") or ())
    raw_composition = payload.get("composition")
    if isinstance(raw_composition, dict) and "seats" in raw_composition:
        composition_json = {
            "seats": list(raw_composition["seats"]),
            "excluded": list(raw_composition.get("excluded", excluded)),
        }
    elif isinstance(raw_composition, (list, tuple)):
        composition_json = {
            "seats": list(raw_composition),
            "excluded": list(excluded),
        }
    else:
        composition_json = {
            "seats": [],
            "excluded": list(excluded),
        }
    return {"status": "native_fill_requested", "request_path": payload["request_path"],
            "artifact_path": payload["artifact_path"], "instructions_path": payload["instructions_path"],
            "seat_key": payload["seat_key"], "model": payload["model"], "request_id": payload["request_id"],
            "composition": composition_json,
            "composition_excluded": list(composition_json["excluded"])}


_LEDGER_UNREADABLE = object()


def _capture_admission(ledger_path: Path, node_id: str) -> object:
    """The node's durable record BEFORE this run appends a breadcrumb over it (the P3
    ``running`` row), or ``_LEDGER_UNREADABLE``."""
    try:
        return read_ledger(ledger_path).get(node_id)
    except (OSError, ValueError):
        return _LEDGER_UNREADABLE


def _append_blocked_keeping_admission(ledger_path: Path, node_id: str, *, branch: Optional[str] = None,
                                      admission: object = None) -> None:
    """Append a ``blocked`` row that KEEPS the node's durable admission binding.

    The ledger folds last-wins, so a branch-only ``blocked`` row erased ``head_sha``,
    ``pr_url``, ``fab_run_id`` and ``merge_order``. A later run then dropped the node
    and republished it, or resumed a FAB node as non-FAB (agent-harness#978 round 9 B1,
    and its round-10 class sweep). Every refusal of a node that is already admitted
    goes through here; a node still being built in P3 has no admission to keep.
    ``branch`` is used only when the ledger has no record for the node. A ledger that
    cannot be read gets no row at all, never an unbound one. ``admission`` (from
    ``_capture_admission``) replaces the read where this run has already appended a
    breadcrumb over the admission.
    """
    from dataclasses import replace as _replace

    try:
        if admission is _LEDGER_UNREADABLE:
            raise OSError("ledger unreadable when the admission was captured")
        latest = admission if admission is not None else read_ledger(ledger_path).get(node_id)
    except (OSError, ValueError):
        # Unreadable now: append NOTHING. A branch-only row would win the last-wins fold
        # once reads recover and erase the admission (agent-harness#978 round 11, codex).
        # For an ADMITTED node the binding stays the fold because no caller has appended
        # over it: P4 callers append nothing before refusing, and P3 halts before its
        # breadcrumb when its capture fails (round 12). This branch is also reachable for a
        # fresh P3 node, whose breadcrumb is then the fold -- harmless, as a fresh node has
        # no binding to lose (agent-harness#1064).
        return
    if latest is None:
        append_record(ledger_path, LedgerRecord(node_id=node_id, status="blocked", branch=branch))
        return
    # Verbatim but for the status: no head, PR, run or order can enter the ledger here
    # (test_fab_delta_consumer's head-append inventory relies on that).
    append_record(ledger_path, _replace(latest, status="blocked", ts=""))  # fresh append time


def _non_human_train_blocker(summary: str) -> Dict[str, object]:
    return {
        "human_required": False,
        "blocker_class": "review_gate_block",
        "blocker_summary": summary,
        "required_human_inputs": (),
    }


def _train_canonical_repo_authority(
    topo_order: "List[TrainNode]", resolve_workspace: "ResolveWorkspace"
) -> Optional[Path]:
    """The repository authority a train review binds its isolation authorization to.

    agent-harness#906 D2: the coordinator's current directory's git toplevel when it is
    one (how the advisor-board CLI resolves it, and how the chunker lane runs
    ``run-train`` from the supplier checkout); otherwise the first topo-order node's
    workspace. A train bundle is reviewed as ONE artifact under that authority; the
    authorization schema carries exactly one canonical repository.
    """
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, timeout=15, check=False,
        )
        top = os.fsdecode(completed.stdout.removesuffix(b"\n")) if completed.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        # No git on PATH, or a hung resolution: not an authority, fall through to the
        # node workspaces (board r1, agent-harness#914).
        top = ""
    if top:
        return Path(top).resolve()
    for node in topo_order:
        try:
            return Path(resolve_workspace(node)).resolve()
        except Exception:  # noqa: BLE001 - a node without a workspace yields no authority
            continue
    return None




# ---------------------------------------------------------------------------
# PR body builder


def _build_pr_body(
    node: TrainNode,
    topo_order: List[TrainNode],
    upstream_results: Dict[str, Dict],
    upstream_edges: List[TrainEdge],
) -> str:
    """Build the PR body with cross-repo dependency links and merge order.

    At creation time, upstream PRs are already open (topo order guarantees
    it).  Downstream PRs are not yet open, so only backward-links are included.
    """
    lines: List[str] = [
        "## Cross-repo release train\n\n",
        f"**Node:** `{node.node_id}`\n\n",
    ]

    if upstream_edges:
        lines.append("### Upstream dependencies (must merge first)\n\n")
        for edge in upstream_edges:
            result = upstream_results.get(edge.upstream.node_id, {})
            pr_url = result.get("pr_url", "(not yet open)")
            lines.append(f"- [{edge.upstream.node_id}]({pr_url})\n")
        lines.append("\n")

    lines.append("### Train merge order\n\n")
    for i, n in enumerate(topo_order, 1):
        marker = " **(this PR)**" if n.node_id == node.node_id else ""
        lines.append(f"{i}. `{n.node_id}`{marker}\n")

    return "".join(lines)


# ---------------------------------------------------------------------------
# Main coordinator


def _run_train_unfenced(
    roadmap: TrainRoadmap,
    ledger_path: Path,
    *,
    run_mode: str = "autonomous",
    resolve_workspace: ResolveWorkspace,
    resolve_owned_paths: Optional[ResolveOwnedPaths] = None,
    coordinator_runtime: CoordinatorRuntime | None = None,
    # Injectable seams — default to the live implementations; tests override.
    _run_loop: Optional[Callable] = None,
    _publish: Optional[Callable] = None,
    _set_upstream_ref_fn: Optional[Callable] = None,
    _pr_is_open: Optional[Callable] = None,
    _live_pr_head_sha_fn: Optional[Callable] = None,
    _preflight_fn: Optional[Callable] = None,
    # agent-harness#906 prebuilt-refresh seams: (workspace) -> HEAD sha | None, and
    # (workspace, ancestor, descendant) -> bool | None. Default to the git implementations.
    _workspace_head_fn: Optional[Callable] = None,
    _is_ancestor_fn: Optional[Callable] = None,
    # agent-harness#906: (workspace, sealed_transaction) -> "complete" | <reason>; defaults
    # to the broker evidence store read in `_sealed_publish_disposition`.
    _sealed_disposition_fn: Optional[Callable] = None,
    # Prebuilt-node seam: derives a prebuilt branch's owned paths from its
    # committed diff vs base.  Defaults to the live git implementation.
    _prebuilt_owned_paths_fn: Optional[Callable] = None,
    # Broker admission builder (runtime, node, workspace, owned_paths) → AdmissionRequest.
    # Only invoked when a broker-authoritative coordinator_runtime is supplied.
    _admission_fn: Optional[Callable] = None,
    _publish_authority_fn: Optional[Callable] = None,
    # P4 gate: False (default) preserves P3 behavior for all existing callers.
    # The CLI sets this True; run_mode then determines autonomous vs governed.
    _merge_phase_enabled: bool = False,
    # agent-harness#906: review the ADMITTED heads and stop before any merge. Requires
    # governed mode with the merge phase enabled; never enters the publication step.
    review_only: bool = False,
    emit_native_request: bool = False,
    native_leg_fills: "Sequence[object] | None" = None,
    _emit_native_fill_request_fn: Optional[Callable] = None,
    review_material: "Path | str | None" = None,
    # run-train --monitoring-policy: how the DEFAULT train review watches its seats.
    # "heartbeat_only" = no model deadline, frozen four-vendor board, no native seat.
    # Scope (agent-harness#1065): only the default train-level review honours it. An
    # injected ``_train_review_fn`` owns its own monitoring, and the FAB delta-shortcut
    # review (``fab_delta_shortcut``; not exposed by the CLI) and per-node governed
    # reviews keep theirs.
    review_monitoring_policy: str = "bounded",
    # P4 seams — unused when _merge_phase_enabled is False.
    _merge_pr_fn: Optional[Callable] = None,       # (workspace, branch, base, head_sha) → merged_sha
    _reverify_fn: Optional[Callable] = None,         # (workspace, roadmap_path, run_mode) → bool
    _train_review_fn: Optional[Callable] = None,     # (artifact, run_mode) → LoopResult
    _pr_merged_sha_fn: Optional[Callable] = None,    # (workspace, branch, base, head_sha) → Optional[str]
    _post_merge_hook: Optional[Callable] = None,     # (workspace, node_id) → None; live prune-on-merge
    # FAB (agent-harness#191) fetch remote for the merge-time re-gate's live
    # equivalence recompute. Production value "origin" (byte-neutral); threaded
    # to `_live_merge_pr` ONLY for a FAB-admitted node (run_id present), so a
    # non-FAB merge stub never sees this kwarg. A test seam — points the fetch at
    # a real local bare repo while `origin` stays github-shaped for identity
    # resolution (the same two-remote pattern `_live_merge_pr` already exposes).
    fab_fetch_origin: str = "origin",
    # FAB piece 3b consumer — the TRUSTED delta-review-shortcut opt-in (operator/
    # coordinator-set at train launch, NEVER PR-derived). Default OFF = byte-neutral
    # (an advanced FAB head hits the unchanged pr-head-advanced guard). On (with
    # PHASE_LOOP_FAB) → a single-commit advance of an admitted FAB node is handled:
    # review the delta, atomically re-admit, then merge the new head.
    fab_delta_shortcut: bool = False,
    _delta_review_fn: Optional[Callable] = None,  # committed-range review seam; default = real panel
) -> Dict:
    """Coordinate a cross-repo release train: preflight, topo-sort, draft-PR open [+ merge].

    Parameters
    ----------
    roadmap:
        Parsed ``TrainRoadmap`` (P2 schema).
    ledger_path:
        Path to the coordinator-side ledger file.  Must not be inside any
        repo's ``.phase-loop/`` (enforced by ``append_record``).
    run_mode:
        ``"autonomous"`` or ``"governed"``.  Passed unchanged to each
        per-repo ``run_loop`` call and to the P4 review/merge gate.
    resolve_workspace:
        Maps a ``TrainNode`` to its workspace ``Path`` on disk.
    resolve_owned_paths:
        Maps a ``TrainNode`` to the list of paths the publish primitive
        should stage.  When ``None`` (the default for real end-to-end runs),
        the coordinator uses the paths produced by ``run_loop`` itself:
        ``StateSnapshot.phase_owned_dirty_paths`` (or ``dirty_paths`` as
        fallback).  Callers may pass an explicit resolver to override this
        (e.g. tests, or callers that know the paths ahead of time).
    _run_loop, _publish, _set_upstream_ref_fn, _pr_is_open,
    _live_pr_head_sha_fn, _preflight_fn:
        P3 injectable seams for testing.  Each defaults to the corresponding
        live implementation.
    _merge_phase_enabled:
        When ``False`` (default): P3 behavior only — returns
        ``{"status": "completed"}`` once all draft PRs are open.  This
        preserves backward compatibility with all P3 callers and tests.
        When ``True``: P4 merge logic activates.  Autonomous mode stops at
        ``{"status": "drafts_open"}``; governed mode proceeds to review+merge.
    _merge_pr_fn, _reverify_fn, _train_review_fn, _pr_merged_sha_fn:
        P4 injectable seams.  Each defaults to the corresponding live
        implementation.  Unused when ``_merge_phase_enabled=False``.

    Returns
    -------
    dict
        P3 statuses:
          ``{"status": "completed", "nodes": {…}}`` — all draft PRs open
          (``_merge_phase_enabled=False``);
          ``{"status": "blocked", "node_id": …, "detail": …}`` — P3 node
          failed; prior PRs remain open (resumable);
          ``{"status": "preflight_failed", "errors": […]}`` — zero PRs opened.
        P4 statuses (``_merge_phase_enabled=True``):
          ``{"status": "drafts_open", "nodes": {…}}`` — all draft PRs open;
          autonomous mode terminal (no merge);
          ``{"status": "review_halted", …}`` — panel rejected; ZERO merges
          (``terminal_blocker`` carries ``human_required=False``);
          ``{"status": "merged", "nodes": {nid: {branch, merged_sha}}}`` —
          all nodes merged in topo order;
          ``{"status": "merge_halted", "node_id": …, "reason": …}`` —
          downstream re-verify failed; upstream stays merged (forward-only).
    """
    refused = _heartbeat_review_refusal(
        review_monitoring_policy, run_mode=run_mode,
        native_route=bool(emit_native_request or native_leg_fills),
    )
    if refused is not None:
        return refused

    # A supplied converged runtime must remain credential-free and carries the
    # event-log authority/broker seams.  Legacy callers remain supported while
    # the CLI migration is rolled out through the explicit runtime boundary.
    if coordinator_runtime is not None and (not coordinator_runtime.train_id or coordinator_runtime.broker_client is None):
        return {"status": "blocked", "detail": {"reason": "coordinator runtime lacks broker authority"}}

    # Resolve seams
    from .publishing import publish_from_worktree as _default_publish
    from .runner import run_loop as _default_run_loop

    run_loop_fn = _run_loop if _run_loop is not None else _default_run_loop
    publish_fn = _publish if _publish is not None else _default_publish
    set_upstream_ref_fn = (
        _set_upstream_ref_fn if _set_upstream_ref_fn is not None else set_upstream_ref
    )
    pr_is_open_fn = _pr_is_open if _pr_is_open is not None else _live_pr_is_open
    live_pr_head_sha_fn = (
        _live_pr_head_sha_fn if _live_pr_head_sha_fn is not None else _live_pr_head_sha
    )
    preflight_fn = _preflight_fn if _preflight_fn is not None else _default_preflight
    workspace_head_fn = _workspace_head_fn if _workspace_head_fn is not None else _workspace_head
    is_ancestor_fn = _is_ancestor_fn if _is_ancestor_fn is not None else _is_ancestor
    sealed_disposition_fn = (
        _sealed_disposition_fn if _sealed_disposition_fn is not None else _sealed_publish_disposition
    )
    prebuilt_owned_paths_fn = (
        _prebuilt_owned_paths_fn
        if _prebuilt_owned_paths_fn is not None
        else _prebuilt_owned_paths
    )
    admission_fn = _admission_fn if _admission_fn is not None else _build_legacy_publish_admission
    publish_authority_fn = (
        _publish_authority_fn
        if _publish_authority_fn is not None
        else _default_build_publish_authority
    )

    # Track whether caller supplied an explicit owned-paths resolver so we know
    # whether to fall back to the run_loop-produced snapshot paths (Finding #1).
    _explicit_owned_paths = resolve_owned_paths is not None

    # --- Step 0: Train-schema validation (T-A/B/C/D) — BEFORE any PR ------
    # A malformed train (e.g. a none-channel dependency edge) must open ZERO
    # PRs.  validate_train_loud raises ValueError on any violation.
    from .train_roadmap import validate_train_loud

    try:
        validate_train_loud(roadmap)
    except ValueError as exc:
        return {
            "status": "preflight_failed",
            "errors": [f"train validation failed: {exc}"],
        }

    # --- Step 1: Topo-sort (raises ValueError on cycle) --------------------
    topo_order = roadmap.topo_order()

    # agent-harness#906: a prebuilt node with NO upstream edge lands under --governed.
    # The P4 re-verify path reads per-repo phase-loop state a prebuilt node does not
    # carry, and it runs for EVERY node inside `if _upstream_edges_m:` in the merge
    # loop -- the full `edges_for_downstream` list, order-only edges included (board
    # PR #907 r1, all four seats). So the refusal keys on exactly that predicate: any
    # upstream edge => refused at preflight, zero PRs opened; no upstream edge => the
    # node never reaches `reverify_fn` and every other P4 step is mode-agnostic
    # (train review, the admitted-head cross-check, `--match-head-commit`).
    # Follow-up (not here): a prebuilt-aware re-verify for upstream-bearing nodes.
    if _merge_phase_enabled and run_mode == "governed":
        unsupported: List[str] = []
        for n in topo_order:
            if getattr(n, "mode", "execute") != "prebuilt":
                continue
            upstream = roadmap.edges_for_downstream(n)
            if upstream:
                names = ", ".join(sorted(e.upstream.node_id for e in upstream))
                unsupported.append(f"{n.node_id} (upstream: {names})")
        if unsupported:
            return {
                "status": "preflight_failed",
                "errors": [
                    "prebuilt node(s) with upstream edges are not supported under "
                    "--governed (P4 re-verify needs phase-loop state a prebuilt node "
                    f"does not carry): {'; '.join(unsupported)}. Prebuilt nodes with no "
                    "upstream edge are supported. Run without --governed to open draft "
                    "PRs and stop at drafts_open."
                ],
            }

    # --- Step 2: Train-level preflight — ALL repos, BEFORE any PR ----------
    # This is the structural guarantee that preflight failure → zero PRs:
    # we return immediately here, before the per-node loop is entered.
    fabpub_resume_candidates: Dict[str, object] = {}
    transaction_workspaces: Set[Path] = set()
    transaction_conflicts: List[str] = []
    from .convergence.broker.live import fabpub_capability_active

    if (
        fabpub_capability_active()
        and coordinator_runtime is not None
        and preflight_fn is _default_preflight
    ):
        from .publishing import inspect_publish_resume_candidate

        for node in topo_order:
            workspace = Path(resolve_workspace(node)).resolve()
            authority = publish_authority_fn(coordinator_runtime, node, workspace, ())
            candidate = inspect_publish_resume_candidate(
                workspace,
                checkpoint_root=authority.checkpoint_root,
                node_id=node.node_id,
            )
            if (
                candidate.transaction is not None
                and candidate.state == "TERMINAL_SEALED"
                and candidate.transaction.committed_head_sha != workspace_head_fn(workspace)
            ):
                # agent-harness#906: a sealed transaction for an OLD head is a COMPLETED prior
                # attempt and is never a resume candidate (a sealed transaction for the
                # CURRENT head is the crash-after-seal replay and is registered below as
                # before). The broker seals on every terminal class, so the evidence store
                # decides: an observed effect or a proven no-effect means the attempt is
                # over and a fresh publish may proceed; an ambiguous outcome (or no evidence
                # at all) fails the train HERE, before any PR opens.
                disposition = sealed_disposition_fn(workspace, candidate.transaction)
                if disposition != "complete":
                    transaction_conflicts.append(
                        f"{node.node_id}: sealed publish transaction has {disposition} "
                        "terminal evidence during all-repository preflight"
                    )
                continue
            if candidate.transaction is not None and candidate.state == "CONFLICTED":
                transaction_conflicts.append(
                    f"{node.node_id}: publish transaction conflicted during all-repository preflight"
                )
            elif candidate.transaction is not None:
                fabpub_resume_candidates[node.node_id] = candidate
                transaction_workspaces.add(workspace)

    if transaction_conflicts:
        return {
            "status": "preflight_failed",
            "errors": transaction_conflicts,
        }

    if preflight_fn is _default_preflight:
        broker_client = (
            coordinator_runtime.broker_client
            if coordinator_runtime is not None
            else None
        )
        preflight_errors = preflight_fn(
            topo_order,
            resolve_workspace,
            transaction_workspaces=frozenset(transaction_workspaces),
            requires_gh_auth=getattr(
                broker_client, "requires_gh_auth_preflight", True
            ),
        )
    else:
        preflight_errors = preflight_fn(topo_order, resolve_workspace)
    if preflight_errors:
        return {
            "status": "preflight_failed",
            "errors": preflight_errors,
        }

    # --- Step 3: Re-read ledger + live PR state (resume support) -----------
    ledger_state = read_ledger(ledger_path)
    # completed_nodes: node_id → {branch, head_sha, pr_url}
    # These are the upstream refs the coordinator can inject into downstream
    # nodes via set_upstream_ref (IF-0-P2-2).
    completed_nodes: Dict[str, Dict] = {}
    # out_of_band_upstreams: nodes whose live PR head SHA differs from the
    # ledger-recorded head_sha — an out-of-band push since the last run.
    out_of_band_upstreams: Set[str] = set()

    for node in topo_order:
        nid = node.node_id
        rec = ledger_state.get(nid)
        # agent-harness#906 (PR #909 r1, codex): a REFUSED REFRESH appends `blocked` WITH the
        # admitted head and PR URL, and is classified here like pr_open. Otherwise the
        # last-wins fold would hide the prior admission, the next run would skip the
        # refresh decision entirely, and a plain retry would publish fresh over the very
        # drift that was refused. A `blocked` row without those fields (a publish failure,
        # a stale-downstream block) keeps today's meaning: not a completed node.
        refused_refresh = (
            rec is not None and rec.status == "blocked"
            and bool(rec.branch) and bool(rec.pr_url) and bool(rec.head_sha)
        )
        if rec and (rec.status in ("pr_open", "merged") or refused_refresh) and rec.branch and rec.pr_url:
            workspace = resolve_workspace(node)
            if rec.status == "pr_open" or refused_refresh:
                if not pr_is_open_fn(workspace, rec.branch):
                    # In P4 mode: before dropping, check whether this PR was
                    # already merged on GitHub (crash window between the merge
                    # call and the ledger write).  If merged, recover the SHA
                    # and add to completed_nodes so downstream injection works
                    # correctly; write a merged record so the P4 merge loop
                    # skips it (idempotent, forward-only).
                    if _merge_phase_enabled:
                        _step3_merged_sha_fn = (
                            _pr_merged_sha_fn if _pr_merged_sha_fn is not None
                            else _live_pr_merged_sha
                        )
                        # agent-harness#250 (N7 CR follow-up, finding 3): pass the
                        # expected base so an already-merged-but-wrong-base PR
                        # fails closed here too, instead of being silently
                        # recovered as a successful landed merge.
                        #
                        # CR recheck (symmetry fix): pass the broker-ADMITTED
                        # head_sha too — `rec.head_sha` on a pr_open ledger
                        # record IS the admitted SHA (written at publish time;
                        # see the P4 merge loop's identical use of
                        # `admitted_head_sha`/`rec.head_sha` below). Without
                        # this, an out-of-band push + external merge during
                        # the crash window between "gh pr merge" and the
                        # ledger write would be silently recovered as a
                        # successful merge of UNADMITTED content. A governed
                        # pr_open record always carries a head_sha (written by
                        # publish); if it is ever missing, fail closed rather
                        # than silently degrade to an unpinned recovery check.
                        if not rec.head_sha:
                            _append_blocked_keeping_admission(ledger_path, nid, branch=rec.branch)
                            return {
                                "status": "blocked",
                                "node_id": nid,
                                "detail": {
                                    "reason": "missing_admitted_head_sha",
                                    "message": (
                                        f"node '{nid}' has a pr_open ledger record with no "
                                        f"admitted head_sha; refusing to check the "
                                        f"already-merged recovery path without a head pin "
                                        f"(agent-harness#250 CR recheck, defect-1 symmetry fix)"
                                    ),
                                },
                            }
                        try:
                            _recovered_sha = _step3_merged_sha_fn(
                                workspace, rec.branch, base=_DEFAULT_BASE, head_sha=rec.head_sha
                            )
                        except Exception as _step3_exc:
                            _append_blocked_keeping_admission(ledger_path, nid, branch=rec.branch)
                            return {
                                "status": "blocked",
                                "node_id": nid,
                                "detail": {"reason": str(_step3_exc)},
                            }
                        if _recovered_sha:
                            _recovered_rec = LedgerRecord(
                                node_id=nid,
                                status="merged",
                                branch=rec.branch,
                                pr_url=rec.pr_url,
                                head_sha=rec.head_sha,
                                upstream_merge_sha=_recovered_sha,
                                fab_run_id=rec.fab_run_id,
                                merge_order=rec.merge_order,
                            )
                            append_record(ledger_path, _recovered_rec)
                            # Update in-memory view so Step 4's merged-node skip
                            # (nid_rec.status == "merged" → continue) fires correctly.
                            ledger_state[nid] = _recovered_rec
                            completed_nodes[nid] = {
                                "branch": rec.branch,
                                "head_sha": rec.head_sha,
                                "admitted_head_sha": rec.head_sha,
                                "pr_url": rec.pr_url,
                            }
                    continue  # not open: recovered-as-merged or dropped
                # Prefer the live PR head SHA (the branch may have been updated
                # since the last run); fall back to the ledger-recorded head_sha.
                # NOTE: `head_sha` (live-preferring) is used ONLY to inject the
                # upstream ref into downstream builds/re-verification below — it is
                # NEVER the value threaded to the P4 merge-time --match-head-commit
                # pin (agent-harness#250 N7 CR follow-up, defect 1). `rec.head_sha`
                # is the broker-ADMITTED SHA (the ledger record written at pr_open
                # publish time) and is preserved separately, unmodified by any live
                # OOB read, specifically for that merge-time pin.
                try:
                    live_sha = live_pr_head_sha_fn(workspace, rec.branch)
                except Exception as exc:  # agent-harness#289: a failed live read is a
                    # typed blocked return with a ledger row, never an uncaught escape.
                    # The row KEEPS the admitted head and PR (PR #909 r2, codex): a
                    # transient read failure between two refused retries must not erase
                    # the durable refusal and let the next run publish fresh.
                    append_record(
                        ledger_path,
                        LedgerRecord(
                            node_id=nid, status="blocked", branch=rec.branch,
                            head_sha=rec.head_sha, pr_url=rec.pr_url,
                            fab_run_id=rec.fab_run_id, merge_order=rec.merge_order,
                        ),
                    )
                    return {
                        "status": "blocked",
                        "node_id": nid,
                        "detail": {
                            "reason": "live_pr_head_read_failed",
                            "message": f"{type(exc).__name__}: {exc}",
                        },
                    }
                admitted_sha = rec.head_sha
                head_sha = live_sha or rec.head_sha
                # Detect out-of-band push: live SHA exists and differs from ledger.
                if live_sha and rec.head_sha and live_sha != rec.head_sha:
                    out_of_band_upstreams.add(nid)
            else:
                # status == "merged" — P4 resume: PR is already merged, no live check.
                # head_sha carries the draft SHA (written to the merged record by P4
                # so this node can still serve as the injection ref for any P3 nodes
                # that were not yet processed before the crash — see merged-record write).
                head_sha = rec.head_sha
                admitted_sha = rec.head_sha
            completed_nodes[nid] = {
                "branch": rec.branch,
                "head_sha": head_sha,
                # agent-harness#250 (N7 CR follow-up, defect 1): the broker-ADMITTED
                # head_sha — NEVER overwritten by a live/OOB read — is the ONLY value
                # the P4 merge loop may pass to --match-head-commit.
                "admitted_head_sha": admitted_sha,
                "pr_url": rec.pr_url,
            }
            # FAB (agent-harness#191 piece 3a): on RESUME the fresh run_loop
            # snapshot does not exist, so the fab_run_id bound at first admission
            # is recovered HERE from the durable ledger record — the only source on
            # the resume path — and fed to the P4 merge-time re-gate. None on every
            # non-FAB node (the field is omitted from such records).
            if rec.fab_run_id:
                completed_nodes[nid]["fab_run_id"] = rec.fab_run_id

    # --- Step 4: Execute in topo order ------------------------------------
    # rebuilt_this_run tracks nodes where run_loop was actually invoked during
    # this execution.  Used to detect when a downstream's confirmed-open PR
    # is stale because its upstream was rebuilt (Finding #4).
    rebuilt_this_run: Set[str] = set()

    if review_only:
        # agent-harness#906 D4: review-only reviews what is ADMITTED and publishes
        # nothing. Every node must already be in the completed set after the Step 3
        # live read (a closed unmerged PR was dropped there); a prebuilt workspace that
        # moved past its admitted head would be republished by the refresh arm on a
        # normal run, so it is refused here by name. Step 4 is then skipped outright,
        # which makes the refresh arm, the execute arm and the replay arm unreachable.
        missing = [n.node_id for n in topo_order if n.node_id not in completed_nodes]
        if missing:
            return {
                "status": "review_only_requires_admitted_prs",
                "nodes": completed_nodes,
                "detail": {
                    "reason": "nodes_without_admitted_pr",
                    "missing": missing,
                    "message": "review-only reviews admitted heads; run without "
                               "--review-only to publish drafts first",
                },
            }
        for _node_ro in topo_order:
            if getattr(_node_ro, "mode", "execute") != "prebuilt":
                continue
            _nid_ro = _node_ro.node_id
            _admitted_ro = completed_nodes[_nid_ro].get("admitted_head_sha")
            _head_ro = workspace_head_fn(resolve_workspace(_node_ro))
            if _admitted_ro and not _head_ro:
                # The refresh arm refuses this same condition as a typed refusal
                # (``workspace_head_unreadable``); review-only must not be looser than
                # the arm it protects (board r1, agent-harness#914, claude).
                return {
                    "status": "review_only_requires_admitted_prs",
                    "nodes": completed_nodes,
                    "detail": {
                        "reason": "workspace_head_unreadable",
                        "node_id": _nid_ro,
                        "admitted_head_sha": _admitted_ro,
                        "message": "review-only could not read the prebuilt workspace "
                                   "HEAD to confirm it is the admitted head",
                    },
                }
            if _admitted_ro and _head_ro and _head_ro != _admitted_ro:
                return {
                    "status": "review_only_requires_admitted_prs",
                    "nodes": completed_nodes,
                    "detail": {
                        "reason": "local_candidate_not_admitted",
                        "node_id": _nid_ro,
                        "workspace_head": _head_ro,
                        "admitted_head_sha": _admitted_ro,
                        "message": "the workspace HEAD is not the admitted head; "
                                   "review-only never admits a new head",
                    },
                }

    for i, node in enumerate(() if review_only else topo_order):
        nid = node.node_id

        # Resume: skip nodes already confirmed pr_open (live PR check passed) OR
        # already merged (P4 resume — merged nodes cannot be rebuilt or stale).
        # For pr_open nodes: check stale-upstream (an upstream rebuilt this run
        # or received an out-of-band push) and block with a clear reason so the
        # user can close the stale PR and re-run.
        #
        # NOTE: automatic downstream rebuild when an upstream changes requires an
        # update-existing-PR primitive and is deferred to a future release.
        if nid in completed_nodes:
            # Merged nodes: skip unconditionally — no stale-upstream check applies.
            nid_rec = ledger_state.get(nid)
            if nid_rec and nid_rec.status == "merged":
                continue

            upstream_edges = roadmap.edges_for_downstream(node)
            changed_upstreams = [
                edge for edge in upstream_edges
                # #47: an order-only edge injects nothing — the downstream never
                # consumed the upstream, so an upstream change does NOT make the
                # downstream stale. Exclude order-only edges from stale-detection
                # to avoid a spurious 'upstream_changed_downstream_pr_open' block.
                if edge.channel.kind != "order-only"
                and (
                    edge.upstream.node_id in rebuilt_this_run
                    or edge.upstream.node_id in out_of_band_upstreams
                )
            ]
            if not changed_upstreams:
                if getattr(node, "mode", "execute") != "prebuilt":
                    continue
                # agent-harness#906: a prebuilt node whose LOCAL candidate advanced past
                # the admitted head is refreshed -- it falls OUT of this block into the
                # ordinary prebuilt publish arm below (fresh admission at the new head,
                # non-force push to the same branch, existing-PR reconciliation). Remote
                # drift and a diverged candidate are refused BEFORE any admission.
                decision = _prebuilt_refresh_decision(
                    nid,
                    resolve_workspace(node),
                    completed_nodes[nid],
                    in_out_of_band=nid in out_of_band_upstreams,
                    live_pr_head_sha_fn=live_pr_head_sha_fn,
                    workspace_head_fn=workspace_head_fn,
                    is_ancestor_fn=is_ancestor_fn,
                )
                if decision == "unchanged":
                    continue
                if decision != "advanced":
                    reason, message = decision
                    # Durable refusal: keep the whole admission (head, PR, FAB run, merge
                    # order) so the next run re-enters this decision instead of publishing
                    # fresh (see Step 3).
                    _append_blocked_keeping_admission(
                        ledger_path, nid, branch=completed_nodes[nid].get("branch"))
                    return {
                        "status": "blocked",
                        "node_id": nid,
                        "detail": {"reason": reason, "message": message},
                    }
                # "advanced": fall through to the running append + prebuilt arm.
            else:
                  # An upstream changed and this node's draft PR is still open.
              # Block so the user can close the stale PR and re-run.
              change_reasons: List[str] = []
              for edge in changed_upstreams:
                  uid = edge.upstream.node_id
                  if uid in rebuilt_this_run:
                      change_reasons.append(f"upstream {uid!r} was rebuilt this run")
                  else:
                      new_sha = completed_nodes.get(uid, {}).get("head_sha", "<unknown>")
                      change_reasons.append(
                          f"upstream {uid!r} advanced to {new_sha!r} (out-of-band push)"
                      )
              detail_msg = (
                  "; ".join(change_reasons)
                  + "; close/supersede the stale downstream PR and re-run"
              )
              # agent-harness#906 (PR #909 r4, codex): keep the admitted head + PR on the
              # row. The remedy text asks the operator to close the stale PR; it does not
              # enforce it. Without these fields a plain re-run dropped the node from the
              # completed set and republished fresh -- over whatever the remote held by
              # then. With them, a re-run re-enters this same check and blocks again until
              # the PR is actually closed (then Step 3 drops it and it republishes).
              append_record(
                  ledger_path,
                  LedgerRecord(
                      node_id=nid,
                      status="blocked",
                      branch=completed_nodes[nid].get("branch"),
                      head_sha=completed_nodes[nid].get("admitted_head_sha"),
                      pr_url=completed_nodes[nid].get("pr_url"),
                      fab_run_id=nid_rec.fab_run_id,
                      merge_order=nid_rec.merge_order,
                  ),
              )
              return {
                  "status": "blocked",
                  "node_id": nid,
                  "detail": {
                      "reason": "upstream_changed_downstream_pr_open",
                      "message": detail_msg,
                  },
              }

        workspace = resolve_workspace(node)
        upstream_edges = roadmap.edges_for_downstream(node)

        # A refresh of an admitted node: keep its admission for a refusal below, before the
        # breadcrumb covers it in the last-wins fold (agent-harness#978 round 11).
        _admission_rec = _capture_admission(ledger_path, nid) if nid in completed_nodes else None
        if _admission_rec is _LEDGER_UNREADABLE:
            # Never cover an admission this run could not capture (agent-harness#978 round 12,
            # all seats): halt with the ledger untouched, so the admission stays the fold.
            return {
                "status": "blocked",
                "node_id": nid,
                "detail": {"reason": "ledger_unreadable",
                           "message": "the admitted node's ledger record could not be read before refresh"},
                "terminal_blocker": _non_human_train_blocker("ledger_unreadable"),
            }
        # Mark as running (durable breadcrumb for diagnostics)
        append_record(ledger_path, LedgerRecord(node_id=nid, status="running"))

        # FAB (agent-harness#191 piece 3a): the fab_run_id the node closeout
        # PLUMBS (via its closeout summary) for this fresh build. None on the
        # prebuilt path and whenever the producer wrote no provenance / the flag
        # is off — resolved+verified at admission (never recomputed from head).
        _node_fab_run_id: Optional[str] = None
        _resumed_publish = False

        try:
            resume_candidate = fabpub_resume_candidates.get(nid)
            if resume_candidate is not None:
                if resume_candidate.state == "CONFLICTED":
                    append_record(
                        ledger_path,
                        LedgerRecord(node_id=nid, status="blocked"),
                    )
                    return {
                        "status": "blocked",
                        "node_id": nid,
                        "detail": {"reason": "publish_transaction_conflicted"},
                    }
                transaction = resume_candidate.transaction
                owned_paths = list(transaction.owned_paths)
                recovery_root = publish_authority_fn(
                    coordinator_runtime, node, workspace, owned_paths
                ).checkpoint_root
                publish_result = publish_fn(
                    workspace,
                    owned_paths,
                    draft=transaction.draft,
                    pr_body=transaction.pr_body,
                    prebuilt=transaction.mode == "prebuilt",
                    base=transaction.base,
                    broker_client=coordinator_runtime.broker_client,
                    publish_authority=PublishAuthorityPreimages(
                        recovery_root,
                        transaction.envelope_authority_preimage,
                    ),
                    checkpoint_root=recovery_root,
                )
                _resumed_publish = True
            elif getattr(node, "mode", "execute") == "prebuilt":
                # Prebuilt node: land already-committed, independently-verified
                # work.  NO upstream injection (it would dirty the clean tree and
                # force a re-commit), NO run_loop (no executor dispatch), NO
                # snapshot guard.  owned_paths come from the committed diff vs
                # base (or an explicit resolver); publish pushes the existing
                # branch WITHOUT a new commit (prebuilt=True).
                #
                # FAB (agent-harness#191 piece 3a): a prebuilt node does NOT plumb a
                # fab_run_id (`_node_fab_run_id` stays None — there is no run_loop
                # closeout summary to read it from). So the merge-time re-gate is
                # inert for prebuilt nodes today; FAB provenance is produced only on
                # the EXECUTE path (run_loop closeout). A prebuilt node whose work
                # was FAB-reviewed elsewhere would need its run_id surfaced through
                # the prebuilt admission — a documented follow-up, not wired here.
                if _explicit_owned_paths:
                    owned_paths = list(resolve_owned_paths(node))  # type: ignore[arg-type]
                else:
                    owned_paths = list(prebuilt_owned_paths_fn(workspace, _DEFAULT_BASE))
                pr_body = _build_pr_body(node, topo_order, completed_nodes, upstream_edges)
                publish_kwargs: Dict[str, object] = {
                    "draft": True,  # P3 invariant: draft-only, never merge
                    "pr_body": pr_body,
                    "prebuilt": True,
                    # agent-harness#202: the broker re-diffs against this SAME base the
                    # owned_paths were derived from, so its server-authoritative scope
                    # check reconciles with the coordinator's diff (both origin/<base>...HEAD).
                    "base": _DEFAULT_BASE,
                }
                # Route the prebuilt publish through the broker EXACTLY as the
                # execute path does: a broker-authoritative coordinator_runtime
                # supplies the client + a per-node admission.  Without a
                # broker_client the publish primitive fails closed
                # (broker_required) — a prebuilt node never does a direct push.
                if coordinator_runtime is not None:
                    publish_kwargs["broker_client"] = coordinator_runtime.broker_client
                    from .convergence.broker.live import fabpub_capability_active

                    if fabpub_capability_active():
                        authority = publish_authority_fn(
                            coordinator_runtime, node, workspace, owned_paths
                        )
                        publish_kwargs["publish_authority"] = authority
                        publish_kwargs["checkpoint_root"] = getattr(
                            authority,
                            "checkpoint_root",
                            coordinator_runtime.coordinator_root,
                        )
                    else:
                        publish_kwargs["admission"] = admission_fn(
                            coordinator_runtime, node, workspace, owned_paths
                        )
                publish_result = publish_fn(
                    workspace,
                    owned_paths,
                    **publish_kwargs,
                )
            else:
                # (i) Inject upstream draft refs (IF-0-P2-2) BEFORE run_loop.
                #     Collect injected paths to union into owned_paths after run_loop.
                #
                # The guard below is a defensive invariant.  It should be unreachable
                # in a well-formed train: validate_train_loud (T-B) ensures every
                # upstream is a declared node, and topo-sort guarantees we processed
                # it before this node.  If the upstream failed/was blocked, run_train
                # returns immediately and never reaches this downstream.  Kept here to
                # make the "no silent skip" contract explicit and catch future refactors.
                injected_channel_paths: List[str] = []
                for edge in upstream_edges:
                    if edge.channel.kind == "order-only":
                        # #47: an order-only edge enforces merge ORDER (via the topo
                        # sort + sequential per-node execution) but carries no physical
                        # channel — the downstream does not consume the upstream, so
                        # there is nothing to inject. Skip; do not resolve a ref.
                        continue
                    upstream_result = completed_nodes.get(edge.upstream.node_id)
                    if upstream_result is None:
                        # Defensive: topo-order + T-B validation make this
                        # unreachable; kept as an explicit fail-loud guard.
                        raise RuntimeError(
                            f"upstream ref for '{edge.upstream.node_id}' is not resolved "
                            f"(not in completed_nodes) — cannot inject into "
                            f"'{nid}'; the upstream must be built and published first"
                        )
                    ref = upstream_result.get("head_sha")
                    if not ref:
                        # Block: do NOT fall back to injecting a moving branch name.
                        # A missing SHA means neither the live query nor the ledger
                        # have a pinnable ref — injecting a branch name would build
                        # the downstream against a moving target.
                        raise RuntimeError(
                            f"no resolvable SHA for upstream '{edge.upstream.node_id}' "
                            f"(live head SHA query returned None and ledger head_sha is "
                            f"None); cannot inject a moving branch name for channel "
                            f"{edge.channel.kind!r} — resolve the upstream SHA and re-run"
                        )
                    injected = set_upstream_ref_fn(workspace, edge.channel, ref)
                    if injected:
                        injected_channel_paths.extend(injected)

                # (ii) Invoke the unchanged per-repo run_loop.
                #      The real run_loop returns (StateSnapshot, list[LaunchResult]).
                result_tuple = run_loop_fn(
                    workspace, workspace / node.roadmap, run_mode=run_mode
                )

                # SHOULD-FIX 3: Guard against partial multi-phase nodes.
                #
                # run_loop defaults to max_phases=1, so a node with a >1-phase
                # roadmap stops after the first phase.  If any phase is still
                # "planned" the node is incomplete — publishing it ships a partial
                # draft PR.  Block loudly instead.
                #
                # Use getattr so we're forward-compatible with test fixtures that
                # return lightweight SimpleNamespace objects lacking a phases field.
                _node_snapshot = result_tuple[0] if isinstance(result_tuple, tuple) else None
                # FAB (agent-harness#191 piece 3a): PLUMB the producer's fab_run_id
                # out of the run_loop snapshot's closeout summary (the deterministic
                # id it derived from the reviewed tree pre-commit). Bound+verified at
                # admission below; never recomputed from the admitted head.
                _node_closeout_summary = getattr(_node_snapshot, "closeout_summary", None)
                if isinstance(_node_closeout_summary, dict):
                    _plumbed = _node_closeout_summary.get("fab_run_id")
                    _node_fab_run_id = str(_plumbed) if _plumbed else None
                _node_phases = getattr(_node_snapshot, "phases", None)
                if _node_phases is not None:
                    # A node may publish a draft PR only when EVERY phase reached a
                    # clean green terminal — "complete" or "awaiting_phase_closeout"
                    # (the post-run_loop success state under manual closeout).  ANY
                    # other state (planned/blocked/failed_verification/executing/
                    # human_required/unknown) means the node is incomplete or broken.
                    # Blocking only "planned" (the prior narrow guard) let a
                    # *failed*-phase node publish a draft that could later trivial-pass
                    # P4 re-verify on a no-verification plan — a combined false-green.
                    # Block loudly on any non-green phase instead.
                    _GREEN_PHASE_STATES = {"complete", "awaiting_phase_closeout"}
                    _not_green = sorted(
                        ph for ph, st in _node_phases.items() if st not in _GREEN_PHASE_STATES
                    )
                    from .governed_review import GOVERNED_EXECUTOR_REFUSAL, GOVERNED_EXECUTOR_SUBSTITUTED

                    _node_blocker = str(getattr(_node_snapshot, "blocker_summary", None) or "")
                    _refusal_reason = next(
                        (reason for reason in (GOVERNED_EXECUTOR_REFUSAL, GOVERNED_EXECUTOR_SUBSTITUTED)
                         if _node_blocker.startswith(reason)),
                        None,
                    )
                    if _not_green and _refusal_reason is not None:
                        # agent-harness#2051: report a governed executor refusal (a routed or a
                        # substituted executor) and its remedy under its own reason, not as a
                        # generic non-green node.
                        raise RuntimeError(f"{_refusal_reason}: node '{nid}': {_node_blocker}")
                    if _not_green:
                        raise RuntimeError(
                            f"node '{nid}' has phases not in a green state after run_loop "
                            f"({', '.join(_not_green)}); refusing to publish a partial or "
                            f"failed draft PR — every phase must reach complete/"
                            f"awaiting_phase_closeout before publishing"
                        )

                # (iii) Determine owned paths (Finding #1).
                #       If the caller supplied an explicit resolver, honour it.
                #       Otherwise use the snapshot's produced/owned paths so the
                #       published PR contains the actual implementation, not just
                #       the roadmap file.
                if _explicit_owned_paths:
                    owned_paths = list(resolve_owned_paths(node))  # type: ignore[arg-type]
                else:
                    snapshot = result_tuple[0] if isinstance(result_tuple, tuple) else None
                    if snapshot is not None:
                        produced = (
                            getattr(snapshot, "phase_owned_dirty_paths", None)
                            or getattr(snapshot, "dirty_paths", None)
                            or ()
                        )
                        owned_paths = list(produced)
                    else:
                        owned_paths = []

                # Union the coordinator-injected channel paths into owned_paths so
                # the pin/submodule change always ships in the PR even if run_loop's
                # snapshot doesn't include the injected file (Finding #6 / union fix).
                # de-duplicate while preserving order (snapshot paths first).
                if injected_channel_paths:
                    seen = set(owned_paths)
                    for p in injected_channel_paths:
                        if p not in seen:
                            owned_paths.append(p)
                            seen.add(p)

                # (iv) Publish as draft PR via the P1 runtime primitive.
                #      draft=True is structural — P3 never merges.
                pr_body = _build_pr_body(node, topo_order, completed_nodes, upstream_edges)
                publish_kwargs: Dict[str, object] = {
                    "draft": True,  # P3 invariant: draft-only, never merge
                    "pr_body": pr_body,
                }
                # Route the publish through the broker's admission+verb path when a
                # broker-authoritative runtime is supplied.  Past the line-699 guard,
                # coordinator_runtime is not None ⟹ broker_client is not None.  Legacy
                # callers (no runtime) publish exactly as before — no broker kwargs.
                if coordinator_runtime is not None:
                    publish_kwargs["broker_client"] = coordinator_runtime.broker_client
                    from .convergence.broker.live import fabpub_capability_active

                    if fabpub_capability_active():
                        authority = publish_authority_fn(
                            coordinator_runtime, node, workspace, owned_paths
                        )
                        publish_kwargs["publish_authority"] = authority
                        publish_kwargs["checkpoint_root"] = getattr(
                            authority,
                            "checkpoint_root",
                            coordinator_runtime.coordinator_root,
                        )
                    else:
                        publish_kwargs["admission"] = admission_fn(
                            coordinator_runtime, node, workspace, owned_paths
                        )
                publish_result = publish_fn(
                    workspace,
                    owned_paths,
                    **publish_kwargs,
                )

        except Exception as exc:
            from .publishing import PublishCrashInjected

            if isinstance(exc, PublishCrashInjected):
                raise
            # Inject or run_loop or publish raised — mark blocked so the node
            # is never left stuck at "running" (Finding #3 / exception safety).
            append_record(
                ledger_path,
                LedgerRecord(
                    node_id=nid,
                    status="blocked",
                    branch=None,
                ),
            )
            return {
                "status": "blocked",
                "node_id": nid,
                "detail": {"reason": str(exc)},
            }

        if publish_result.get("status") != "published":
            # Node blocked by the publish primitive (e.g. push rejected, dirty
            # worktree, publication_blocked).  Record in ledger and halt.
            # Prior nodes' draft PRs remain open; the train is resumable.
            # agent-harness#906: when this was a REFRESH of an admitted PR, keep the prior
            # admission on the row so the next run re-enters the refresh decision (and its
            # drift check) instead of publishing fresh.
            # agent-harness#978 round 11 (claude): the WHOLE binding, FAB run and merge order
            # included, via the one writer that keeps it. A fresh node has none to keep.
            if _admission_rec is not None:
                _append_blocked_keeping_admission(ledger_path, nid, branch=publish_result.get("branch"),
                                                  admission=_admission_rec)
            else:
                append_record(
                    ledger_path,
                    LedgerRecord(node_id=nid, status="blocked", branch=publish_result.get("branch")),
                )
            return {
                "status": "blocked",
                "node_id": nid,
                "detail": publish_result,
            }

        if _resumed_publish:
            clean_error = _check_repo_clean(workspace, nid)
            if clean_error:
                append_record(
                    ledger_path,
                    LedgerRecord(
                        node_id=nid,
                        status="blocked",
                        branch=publish_result.get("branch"),
                    ),
                )
                return {
                    "status": "blocked",
                    "node_id": nid,
                    "detail": {"reason": clean_error},
                }

        # Record success — store draft head in ``head_sha``; leave
        # ``upstream_merge_sha`` for P4's merged-SHA (Finding #5).
        branch = publish_result["branch"]
        head_sha = publish_result["head_sha"]
        pr_url = publish_result["pr_url"]

        # FAB (agent-harness#191 piece 3a): bind the trusted fab_run_id at
        # admission — the SAME append that records the admitted head — so the
        # merge-time re-gate reads it from the durable ledger (survives resume),
        # never a late head->run_id lookup. Verify the plumbed run_id's provenance
        # matches the admitted head; a torn/ambiguous/broken FAB scope BLOCKS the
        # node (fail-closed). Byte-neutral: `_resolve_admission_fab_run_id` returns
        # `(None, None)` when the flag is off or the node produced no provenance,
        # so a non-FAB node's ledger record is unchanged.
        _fab_run_id_bind, _fab_block_reason = _resolve_admission_fab_run_id(
            workspace, head_sha, _node_fab_run_id
        )
        if _fab_block_reason is not None:
            # Before this run's pr_open append. A REFRESH of an admitted node keeps its prior
            # admission (so the next run re-enters the refresh decision); a fresh node has none.
            if _admission_rec is not None:
                _append_blocked_keeping_admission(ledger_path, nid, branch=branch, admission=_admission_rec)
            else:
                append_record(
                    ledger_path,
                    LedgerRecord(node_id=nid, status="blocked", branch=branch),
                )
            return {
                "status": "blocked",
                "node_id": nid,
                "detail": {"reason": _fab_block_reason},
            }

        completed_nodes[nid] = {
            "branch": branch,
            "head_sha": head_sha,
            # agent-harness#250 (N7 CR follow-up, defect 1): the SHA the broker's
            # admission just confirmed for this branch — the same value the merge
            # loop's --match-head-commit pin must use.
            "admitted_head_sha": head_sha,
            "pr_url": pr_url,
        }
        if _fab_run_id_bind is not None:
            completed_nodes[nid]["fab_run_id"] = _fab_run_id_bind
        rebuilt_this_run.add(nid)

        append_record(
            ledger_path,
            LedgerRecord(
                node_id=nid,
                status="pr_open",
                branch=branch,
                pr_url=pr_url,
                head_sha=head_sha,       # draft branch HEAD SHA
                upstream_merge_sha=None,  # reserved for P4 (merge SHA only)
                merge_order=i,
                fab_run_id=_fab_run_id_bind,  # piece 3a: bound at admission (None on non-FAB)
            ),
        )

    # --- P3 complete: all draft PRs open ------------------------------------

    if not _merge_phase_enabled:
        # P3 behavior (default): done once draft PRs are open.  Cross-repo
        # merges are a P4 concern.  All existing P3 callers and tests hit this
        # path because they never set _merge_phase_enabled=True.
        return {"status": "completed", "nodes": completed_nodes}

    # --- P4: train-level governed review + sequential merge with re-verify ---
    #
    # Autonomy boundary: cross-repo merges are NEVER auto-merged.  In
    # autonomous mode (the default) the coordinator stops here at a
    # ``drafts_open`` terminal.  Only ``run_mode="governed"`` (opt-in via
    # ``--governed`` CLI flag) proceeds to the review + merge loop.
    if run_mode != "governed":
        return {"status": "drafts_open", "nodes": completed_nodes}

    # Resolve P4 seams (defaults to live; tests inject stubs).
    merge_pr_fn = _merge_pr_fn if _merge_pr_fn is not None else _live_merge_pr
    reverify_fn = _reverify_fn if _reverify_fn is not None else _live_reverify
    if _train_review_fn is not None:
        train_review_fn = _train_review_fn
    else:
        import functools as _functools

        train_review_fn = _functools.partial(
            _default_train_review,
            canonical_repo_authority=_train_canonical_repo_authority(
                topo_order, resolve_workspace
            ),
            native_leg_fills=tuple(native_leg_fills) if native_leg_fills else None,
            **({"monitoring_policy": review_monitoring_policy}
               if review_monitoring_policy != "bounded" else {}),
        )
    pr_merged_sha_fn = (
        _pr_merged_sha_fn if _pr_merged_sha_fn is not None else _live_pr_merged_sha
    )
    post_merge_hook = (
        _post_merge_hook if _post_merge_hook is not None else _live_post_merge_prune
    )

    # Re-read ledger to recover P4 state from a previous partial run
    # (idempotent resume: skip already-merged nodes, recover their SHA).
    p4_ledger_state = read_ledger(ledger_path)

    # Build merged_shas: node_id → actual merge-commit SHA.  The field
    # ``upstream_merge_sha`` on a ``merged`` record holds the real SHA
    # (NOT the draft head_sha — ledger schema keeps these distinct).
    merged_shas: Dict[str, str] = {}
    for _nid_r, _rec_r in p4_ledger_state.items():
        if _rec_r.status == "merged" and _rec_r.upstream_merge_sha:
            merged_shas[_nid_r] = _rec_r.upstream_merge_sha

    # Cross-check with live GitHub state: covers crash-between-merge-and-
    # ledger-write (the PR landed on main but the ledger write didn't happen).
    #
    # agent-harness#250 (N7 CR follow-up, finding 3): pass the expected base
    # so a PR that landed MERGED on a retargeted (wrong) base fails closed
    # here — it must never be silently recorded as a successful merge to the
    # base the broker's owned-scope check actually validated.
    #
    # CR recheck (symmetry fix): also pass the broker-ADMITTED head_sha (the
    # same `admitted_head_sha` completed_nodes entry the P4 merge loop below
    # pins --match-head-commit to — set at fresh-publish time or at Step-3
    # resume, for every node that reaches this loop). Without this, a PR that
    # merged externally with an UNADMITTED head during the crash window
    # between "gh pr merge" and the ledger write would be silently recorded
    # as a successful merge here too.
    for _node_r in topo_order:
        _nid_r = _node_r.node_id
        if _nid_r in merged_shas:
            continue  # already recovered from ledger
        _pr_branch_r = completed_nodes.get(_nid_r, {}).get("branch")
        if _pr_branch_r:
            _ws_r = resolve_workspace(_node_r)
            _admitted_head_sha_r = completed_nodes.get(_nid_r, {}).get("admitted_head_sha")
            if not _admitted_head_sha_r:
                # A node that reaches this loop with a resolved branch always
                # carries an admitted_head_sha (Step 3 populates it for every
                # completed_nodes entry). Fail closed instead of silently
                # degrading to an unpinned already-merged check.
                _append_blocked_keeping_admission(ledger_path, _nid_r, branch=_pr_branch_r)
                return {
                    "status": "merge_halted",
                    "node_id": _nid_r,
                    "reason": "missing_admitted_head_sha",
                    "detail": (
                        f"node '{_nid_r}' has no broker-admitted head_sha recorded; "
                        f"refusing to check the already-merged recovery path without "
                        f"a head pin (agent-harness#250 CR recheck, defect-1 symmetry fix)"
                    ),
                }
            try:
                _live_sha_r = pr_merged_sha_fn(
                    _ws_r, _pr_branch_r, base=_DEFAULT_BASE, head_sha=_admitted_head_sha_r
                )
            except Exception as _merged_check_exc_r:
                _append_blocked_keeping_admission(ledger_path, _nid_r, branch=_pr_branch_r)
                return {
                    "status": "merge_halted",
                    "node_id": _nid_r,
                    "reason": "pr_merged_wrong_base_or_head",
                    "detail": str(_merged_check_exc_r),
                }
            if _live_sha_r:
                merged_shas[_nid_r] = _live_sha_r

    # --- Train-level review (one-round bounded panel) ----------------------
    # Idempotent resume: skip review only if a PRIOR approval carries durable
    # EVIDENCE it met the usable-reviewer floor NOW in force (agent-harness#358).
    # A bare status=="approved" is NOT enough: a pre-#358 approval — or one written
    # by a single usable reviewer before the floor existed — must not survive an
    # upgrade and authorize pending merges without ever reaching the floor guard in
    # `run_governed_premerge_loop`. The recorded count is compared to the LIVE
    # `_MIN_USABLE_REVIEWERS`, so a floor raised later (#375) auto-invalidates a
    # stored count that no longer clears it (no old-floor snapshot is trusted).
    # Pre-#358 records have `usable_reviewers is None` → re-review.
    from .train_review_packet import (
        PacketError, build_review_packet, load_review_packet, recheck_packet_identities,
        store_review_packet, prepare_review_packet, finalize_review_packet, admission_binding,
    )
    from .governed_premerge import fab_delta_shortcut_enabled
    pending_nodes = [node for node in topo_order if node.node_id not in merged_shas]
    proposed_heads = {}
    stale = []
    # Classify the whole pending set before preparing or mutating any sibling.
    for node in pending_nodes:
        rec = p4_ledger_state.get(node.node_id)
        live_head = completed_nodes[node.node_id].get("head_sha")
        if rec is not None and live_head != rec.head_sha:
            if native_leg_fills:
                return {"status": "review_halted", "reason": "native_fill_stale_request", "nodes": completed_nodes,
                        "terminal_blocker": _non_human_train_blocker("native fill stale: a live head moved; re-emit")}
            if review_only or emit_native_request or not rec.fab_run_id or not fab_delta_shortcut_enabled(fab_delta_shortcut):
                stale.append({"node_id": node.node_id, "admitted_head_sha": rec.head_sha, "live_head_sha": live_head})
            else:
                proposed_heads[node.node_id] = live_head
    if stale:
        return {"status": "review_halted", "reason": "stale_head", "nodes": completed_nodes,
                "detail": {"stale": stale}, "terminal_blocker": _non_human_train_blocker(
                    "stale admitted head(s): " + ", ".join(row["node_id"] for row in stale))}
    train_review_rec = p4_ledger_state.get(_TRAIN_REVIEW_NODE_ID)
    packet_root = ledger_path.parent / "review-packets"
    def fresh_packet_state():
        state = read_ledger(ledger_path)
        for nid, merged_sha in merged_shas.items():
            if nid not in state:
                raise PacketError("admission_identity_drift: " + nid)
            if state[nid].status != "merged":
                state[nid] = _replace_record(state[nid], status="merged", upstream_merge_sha=merged_sha)
        recheck_packet_identities(packet, roadmap, state, resolve_workspace)
        for node in pending_nodes:
            if node.node_id not in merged_shas:
                _train_revocation_store(resolve_workspace(node), state[node.node_id])
        return state
    admission_effects_started = False
    try:
        historical = None
        if train_review_rec is not None and train_review_rec.review_packet_sha256 is not None:
            historical = load_review_packet(packet_root, train_review_rec.review_packet_sha256)
        if merged_shas and historical is None:
            raise PacketError("historical_packet_unavailable: partial train has no bound historical packet")
        # Recovery discovered a real merge without a ledger append. Its original
        # admitted identity still has to match the retained historical section.
        packet_state = dict(p4_ledger_state)
        from dataclasses import replace as _replace_record
        for nid, merged_sha in merged_shas.items():
            if nid in packet_state:
                packet_state[nid] = _replace_record(packet_state[nid], status="merged", upstream_merge_sha=merged_sha)
        packet_builder = prepare_review_packet if proposed_heads else build_review_packet
        packet = packet_builder(
            roadmap, packet_state, resolve_workspace, review_material, historical=historical,
            train_digest=coordinator_runtime.roadmap_digest if coordinator_runtime else None,
            **({"proposed_heads": proposed_heads} if proposed_heads else {}),
        )
        # Every node's exact rendered bytes have passed the material barrier.
        # Only now may real-store reads, recovery or existing readmission run.
        for node in pending_nodes:
            _train_revocation_store(resolve_workspace(node), packet_state[node.node_id])
        if not review_only and not emit_native_request:
            prior_bindings = {n.node_id: admission_binding(packet_state[n.node_id]) for n in pending_nodes}
            for node in pending_nodes:
                nid = node.node_id
                workspace = resolve_workspace(node)
                node_effects_started = False
                try:
                    current = read_ledger(ledger_path)
                    rec = current[nid]
                    # A fresh store replay immediately precedes each recovery;
                    # earlier all-node checks do not cover a sibling's race.
                    recheck_packet_identities(packet, roadmap, current, resolve_workspace,
                        node_ids={nid}, prior_bindings=prior_bindings)
                    store = _train_revocation_store(workspace, rec)
                    if nid in proposed_heads and (store is None or not fab_delta_shortcut_enabled(fab_delta_shortcut)):
                        raise PacketError("stale_head: readmission opt-in changed before recovery")
                    if store is not None:
                        node_effects_started = admission_effects_started = True
                        _fab_recover_torn_to_admitted(workspace, rec.fab_run_id, admitted_head_sha=rec.head_sha)
                    if nid in proposed_heads:
                        if not fab_delta_shortcut_enabled(fab_delta_shortcut) or store is None:
                            raise PacketError("stale_head: readmission opt-in changed")
                        recheck_packet_identities(packet, roadmap, read_ledger(ledger_path), resolve_workspace,
                            node_ids={nid}, prior_bindings=prior_bindings)
                        owned = list(resolve_owned_paths(node)) if resolve_owned_paths is not None else getattr(node, "owned_paths", None)
                        node_effects_started = admission_effects_started = True
                        refusal: dict = {}
                        admitted = _fab_delta_readmit(workspace, ledger_path, node_id=nid, run_id=rec.fab_run_id,
                            branch=rec.branch, pr_url=rec.pr_url, merge_order=rec.merge_order,
                            admitted_head_sha=rec.head_sha, live_head_sha=proposed_heads[nid],
                            delta_review_fn=_delta_review_fn or functools.partial(
                                _default_delta_review,
                                base_sha=rec.head_sha, head_sha=proposed_heads[nid],
                                # The ledger is one train's identity across resumes.
                                train=str(Path(ledger_path).resolve()), node_id=nid,
                            ),
                            owned_paths=owned,
                            fab_fetch_origin=fab_fetch_origin, coordinator_runtime=coordinator_runtime,
                            evidence_store=store, refusal_out=refusal)
                        if admitted != proposed_heads[nid]:
                            if refusal.get("reason") in _TYPED_DELTA_REFUSALS:
                                # agent-harness#2051: report the review's own reason and remedy.
                                raise PacketError(f"{refusal['reason']}: {nid}: {refusal['detail']}")
                            raise PacketError("readmission_refused: " + nid)
                except Exception as exc:
                    # The helper may have durably appended and then raised.
                    # Preserve that latest binding, never stale caller fields.
                    reason = str(exc).split(":", 1)[0] if isinstance(exc, PacketError) else (
                        "readmission_revoked" if str(exc).startswith("readmission_revoked:") else "fab_readmit_failed")
                    if node_effects_started:
                        try:
                            latest = read_ledger(ledger_path).get(nid)
                            if latest is not None:
                                append_record(ledger_path, _replace_record(latest, status="blocked"))
                        except (OSError, ValueError) as preserve_exc:
                            exc = PacketError(f"{exc}; durable failure evidence unavailable: {preserve_exc}")
                    return {"status": "merge_halted" if admission_effects_started else "review_halted", "node_id": nid,
                            "reason": reason,
                            "detail": str(exc),
                            "terminal_blocker": _non_human_train_blocker(str(exc))}
        fresh = read_ledger(ledger_path)
        for nid, merged_sha in merged_shas.items():
            if nid not in fresh:
                raise PacketError("admission_identity_drift: " + nid)
            if fresh[nid].status != "merged":
                fresh[nid] = _replace_record(fresh[nid], status="merged", upstream_merge_sha=merged_sha)
        if proposed_heads:
            packet = finalize_review_packet(packet, roadmap, fresh, resolve_workspace)
        else:
            recheck_packet_identities(packet, roadmap, fresh, resolve_workspace)
        for node in pending_nodes:
            rec = fresh[node.node_id]
            _train_revocation_store(resolve_workspace(node), rec)
            completed_nodes[node.node_id].update(branch=rec.branch, pr_url=rec.pr_url,
                head_sha=rec.head_sha, admitted_head_sha=rec.head_sha, fab_run_id=rec.fab_run_id,
                merge_order=rec.merge_order)
        stored_packet = store_review_packet(packet, packet_root)
        # Never authorize from mutable external material after this read-back.
        packet = load_review_packet(packet_root, packet.sha256)
        bundle_text = packet.artifact
    except (OSError, ValueError) as exc:
        return {"status": "merge_halted" if admission_effects_started else "review_halted", "nodes": completed_nodes,
                "reason": str(exc).split(":", 1)[0], "detail": str(exc),
                "terminal_blocker": _non_human_train_blocker(str(exc))}

    # REVIEWTRUTH early slice (D3, train): a supplied fill that does not match the bundle the
    # CURRENT ledger produces is refused typed BEFORE the approval short-circuit and before any
    # review seam — an approval recorded for an earlier bundle never launders a stale fill.
    if native_leg_fills:
        _stale = [f for f in native_leg_fills if getattr(f, "artifact_sha256", None) != packet.sha256]
        if _stale:
            return {
                "status": "review_halted",
                "reason": "native_fill_stale_request",
                "nodes": completed_nodes,
                "findings": [{"code": "native_fill_stale_request", "severity": "block",
                              "reason": "the native fill was emitted for a train bundle the current ledger no "
                                        "longer produces; re-emit the request", "body": None}],
                "terminal_blocker": {"human_required": False, "blocker_class": "review_gate_block",
                                     "blocker_summary": "native fill stale: re-emit with --emit-native-request"},
            }
    already_approved = (
        train_review_rec is not None
        and train_review_rec.status == "approved"
        and type(train_review_rec.usable_reviewers) is int
        and train_review_rec.usable_reviewers >= _MIN_USABLE_REVIEWERS
        and train_review_rec.review_packet_sha256 == packet.sha256
    )

    if already_approved and native_leg_fills:
        # Cache reuse still validates all native request bindings against current
        # composition. This creates no isolation authorization or reviewer seat.
        from dataclasses import replace as _replace_board
        from . import panel_invoker as _pi
        from .advisor_board import backing as _backing
        from .advisor_board.composition import (
            FLOOR_SEATS, compose_review_board, composition_digest, composition_exclusions,
        )
        from .governed_review import author_vendor_for_executor
        from .train_review_packet import preflight_packet
        try:
            _backing.prepare_review_composition_authorization()
            try:
                board = compose_review_board()
            finally:
                _backing.clear_review_composition_authorization()
            # agent-harness#1431: a below-floor refusal names the seats composition left out.
            unavailable = composition_exclusions(board)
            author = author_vendor_for_executor("train-coordinator")
            board = _replace_board(board, seats=tuple(s for s in board.seats if s.harness != author))
            if len(board.seats) < FLOOR_SEATS:
                raise PacketError("native_fill_refused: composed board below floor"
                                  + "".join(f"; {item.render()}" for item in unavailable))
            brief = _pi._resolve_brief("review", None)
            preflight_packet(bundle_text, instructions=brief, board=board)
            refusal = _pi.preflight_native_leg_fills(
                board, tuple(native_leg_fills), artifact_sha256=packet.sha256,
                brief_sha256=_pi.content_sha256(brief), composition_sha256=composition_digest(board),
            )
            if refusal is not None:
                # agent-harness#1431: a refusal caused by an excluded seat names it.
                raise PacketError(f"native_fill_refused: {refusal.reason}: {refusal.detail}"
                                  + "".join(f"; {item.render()}" for item in unavailable))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"status": "review_halted", "reason": "native_fill_refused", "detail": str(exc),
                    "terminal_blocker": _non_human_train_blocker(str(exc))}

    try:
        fresh_packet_state()
    except (OSError, ValueError) as exc:
        return {"status": "merge_halted" if admission_effects_started else "review_halted",
                "reason": str(exc).split(":", 1)[0], "detail": str(exc),
                "terminal_blocker": _non_human_train_blocker(str(exc))}
    if emit_native_request:
        emit_fn = _emit_native_fill_request_fn if _emit_native_fill_request_fn is not None else _default_emit_native_fill_request
        return emit_fn(bundle_text,
            canonical_repo_authority=_train_canonical_repo_authority(topo_order, resolve_workspace),
            native_fill_dir=ledger_path.parent)
    if not already_approved:
        review_result = train_review_fn(bundle_text, run_mode)

        if not review_result.mergeable:
            # Non-approval → NON-HUMAN terminal, ZERO merges.
            # The partial-merge-disaster guard: no node is merged if the panel
            # rejects the train.  terminal_blocker carries human_required=False.
            return {
                "status": "review_halted",
                "nodes": completed_nodes,
                "terminal_blocker": review_result.terminal_blocker,
                "reason": review_result.reason or "train_review_rejected",
                # agent-harness#906 D3: every leg's own reason survives the hold.
                "findings": [
                    {
                        "code": getattr(f, "code", None),
                        "reason": getattr(f, "reason", None),
                        "severity": getattr(f, "severity", None),
                        # A DISAGREE's actionable review text (board r1, grok).
                        "body": getattr(f, "body", None),
                    }
                    for f in (getattr(review_result, "findings", None) or ())
                ],
            }

        try:
            fresh_packet_state()
        except (OSError, ValueError) as exc:
            return {"status": "merge_halted" if admission_effects_started else "review_halted", "nodes": completed_nodes,
                    "reason": str(exc).split(":", 1)[0] if isinstance(exc, PacketError) else "packet_recheck_unavailable", "detail": str(exc),
                    "terminal_blocker": _non_human_train_blocker(str(exc))}

        # Record approval (synthetic node_id — never a real roadmap node) WITH
        # durable floor evidence (agent-harness#358). The count is the SAME measure
        # the floor enforces — `len(panel.usable_legs)` — so a resume-accept can
        # never diverge from what the live gate would decide. Evidence is stamped
        # ONLY when there is a real board (`panel is not None`): an autonomous short-
        # circuit or a stub that never boards leaves both fields None, keeping the
        # record BYTE-identical to a pre-#358 approval and (correctly) unhonored on a
        # future resume — fail-toward-re-review. `REVIEW_POLICY_VERSION` tags the
        # regime for a forensic reader / the #375 migration (provenance, not a gate).
        _review_panel = review_result.panel
        if _review_panel is not None:
            # agent-harness#1204 (ii): the same source-grounded count the floor enforces.
            from .seat_preflight import grounded_usable_legs
            _usable_reviewers = len(grounded_usable_legs(_review_panel))
            _review_policy_version = REVIEW_POLICY_VERSION
        else:
            _usable_reviewers = None
            _review_policy_version = None
        append_record(
            ledger_path,
            LedgerRecord(
                node_id=_TRAIN_REVIEW_NODE_ID,
                status="approved",
                usable_reviewers=_usable_reviewers,
                review_policy_version=_review_policy_version,
                review_packet_sha256=packet.sha256 if _usable_reviewers is not None and _usable_reviewers >= _MIN_USABLE_REVIEWERS else None,
            ),
        )
    else:
        _usable_reviewers = train_review_rec.usable_reviewers
        _review_policy_version = train_review_rec.review_policy_version
    if review_only:
        # agent-harness#906 D4: the approval is durable (appended above, or already on
        # the ledger); stop BEFORE the first merge. A later `--governed` run resumes
        # through `already_approved` without re-boarding.
        return {
            "status": "review_approved",
            "nodes": completed_nodes,
            "usable_reviewers": _usable_reviewers,
            "review_policy_version": _review_policy_version,
            "review_packet_sha256": packet.sha256,
            "review_packet_path": str(stored_packet / "packet.md"),
        }

    # --- Sequential merge in topo order with downstream re-verify -----------
    #
    # False-green killer: before merging each downstream node, re-resolve its
    # channel to the upstream MERGED SHA and re-verify.  NEVER merge a
    # downstream that was only green against the draft (unmerged) upstream ref.
    #
    # Forward-only: a downstream re-verify failure does NOT revert merged
    # upstream nodes.  Recommendation: use expand/contract (backward-compatible)
    # upstream contracts so sequential merges remain safe even when a downstream
    # fails post-merge of its upstream.
    for _i_m, _node_m in enumerate(topo_order):
        _nid_m = _node_m.node_id

        # Idempotent: skip already-merged nodes (never double-merge).
        if _nid_m in merged_shas:
            continue

        _ws_m = resolve_workspace(_node_m)
        _upstream_edges_m = roadmap.edges_for_downstream(_node_m)

        if _upstream_edges_m:
            # Re-resolve every upstream channel to its MERGED SHA (not the
            # draft SHA from P3).  This is the call the test asserts on:
            # set_upstream_ref must be called with the merged SHA and must
            # appear in the call log BEFORE the re-verify call.
            #
            # Wrap inject + reverify: either can raise (e.g. fs error from
            # set_upstream_ref_fn, or unexpected exception from reverify_fn).
            # An unguarded exception here would escape run_train as a traceback
            # instead of returning merge_halted, leaving already-merged upstreams
            # with no record.  Mirror the same try/except pattern used for the
            # merge call below (forward-only: already-merged upstreams stay merged).
            try:
                for _edge_m in _upstream_edges_m:
                    if _edge_m.channel.kind == "order-only":
                        # #47: order-only edges carry no channel — the merged
                        # upstream is not injected/re-resolved. Merge order is
                        # already enforced by the sequential topo-order merge loop.
                        continue
                    _upstream_merged_sha = merged_shas.get(_edge_m.upstream.node_id)
                    if _upstream_merged_sha is None:
                        # Defensive: topo-order ensures upstream is processed first.
                        raise RuntimeError(
                            f"upstream '{_edge_m.upstream.node_id}' is not yet merged "
                            f"— cannot re-verify downstream '{_nid_m}'; "
                            f"check topo order and that the upstream merge succeeded"
                        )
                    set_upstream_ref_fn(_ws_m, _edge_m.channel, _upstream_merged_sha)

                # Re-verify the downstream against the merged upstream contracts.
                # Failure means the downstream was only green against the draft ref.
                _reverify_ok = reverify_fn(_ws_m, _ws_m / _node_m.roadmap, run_mode)
            except Exception as _inject_exc_m:
                # Inject or reverify raised — record blocked + return merge_halted
                # so the status-dict contract is preserved and no traceback escapes.
                _append_blocked_keeping_admission(
                    ledger_path, _nid_m, branch=completed_nodes.get(_nid_m, {}).get("branch"))
                return {
                    "status": "merge_halted",
                    "node_id": _nid_m,
                    "reason": "reverify_failed",
                    "detail": str(_inject_exc_m),
                }

            if not _reverify_ok:
                _append_blocked_keeping_admission(
                    ledger_path, _nid_m, branch=completed_nodes.get(_nid_m, {}).get("branch"))
                # Forward-only: DO NOT revert the already-merged upstream nodes.
                # Use expand/contract upstream contracts to prevent this situation.
                return {
                    "status": "merge_halted",
                    "node_id": _nid_m,
                    "reason": "downstream_reverify_failed",
                    "detail": (
                        f"node '{_nid_m}' failed re-verification against upstream "
                        f"merged SHA(s). Upstream nodes remain merged (forward-only). "
                        f"Recommendation: use expand/contract upstream contracts so "
                        f"sequential merges are safe even when a downstream fails."
                    ),
                }

        # Merge the PR.  Wrap the call: a real gh pr merge failure (branch
        # protection, conflict, required checks) raises CalledProcessError
        # from the live default (subprocess check=True).  Record blocked +
        # return merge_halted so no uncaught exception escapes run_train and
        # already-merged upstream nodes remain recorded (forward-only).
        _pr_branch_m = completed_nodes[_nid_m]["branch"]

        # agent-harness#250 (N7 CR follow-up, finding 4; hardened per the defect-1
        # CR corroboration by codex+grok): thread the broker-ADMITTED head_sha the
        # same way `base` is already threaded — completed_nodes[...]["admitted_head_sha"]
        # is the SHA the broker's admission actually confirmed for this node's branch
        # at publish time (fresh publish: publish_result["head_sha"]; resume: the
        # ledger record's head_sha, NEVER the live-preferring resume value). Passed
        # through to _live_merge_pr as --match-head-commit so a post-admission push
        # cannot land unchecked content (TOCTOU, same class as the base check below).
        # Deliberately NOT completed_nodes[...]["head_sha"] — on a pr_open resume that
        # field prefers the LIVE PR head (to represent the current build target for
        # downstream injection/re-verification) and can legitimately diverge from what
        # was admitted; pinning --match-head-commit to it would let an out-of-band
        # push after admission merge unchecked content.
        _admitted_head_sha_m = completed_nodes[_nid_m].get("admitted_head_sha")
        if not _admitted_head_sha_m:
            # A governed node ALWAYS carries an admitted_head_sha — set at publish
            # time or at Step-3 resume (both above), for every code path that reaches
            # this P4 merge loop. Missing it here would silently degrade
            # _live_merge_pr to an UNPINNED merge (no --match-head-commit); fail
            # closed instead of merging without a head pin.
            _append_blocked_keeping_admission(ledger_path, _nid_m, branch=_pr_branch_m)
            return {
                "status": "merge_halted",
                "node_id": _nid_m,
                "reason": "missing_admitted_head_sha",
                "detail": (
                    f"node '{_nid_m}' has no broker-admitted head_sha recorded; "
                    f"refusing to merge without a --match-head-commit pin "
                    f"(agent-harness#250 N7 CR follow-up, defect 1 hardening)"
                ),
            }
        try:
            fresh = read_ledger(ledger_path)
            recheck_packet_identities(
                packet, roadmap, fresh, resolve_workspace, node_ids={_nid_m},
            )
            _train_revocation_store(_ws_m, fresh[_nid_m])
        except (OSError, ValueError) as exc:
            return {"status": "merge_halted", "node_id": _nid_m,
                    "reason": str(exc).split(":", 1)[0] if isinstance(exc, PacketError) else "packet_recheck_unavailable", "detail": str(exc),
                    "terminal_blocker": _non_human_train_blocker(str(exc))}
        try:
            # agent-harness#250 (N7): pass the SAME base the broker's owned-scope
            # check validated at publish time (the module-wide _DEFAULT_BASE; no
            # per-node base override exists yet) so the merge-time TOCTOU guard
            # in _live_merge_pr reconciles with what was actually admitted.
            _merge_kwargs_m = dict(base=_DEFAULT_BASE, head_sha=_admitted_head_sha_m)
            # FAB (Consiliency/agent-harness#191) design §4.4, activation
            # milestone piece 1: thread the node's TRUSTED FAB-scope run_id,
            # when the caller's own trusted bookkeeping carries one, so
            # `_live_merge_pr` can re-assert promotion-time equivalence
            # immediately before merging. As of piece 3a, a FAB-produced node
            # DOES carry a `fab_run_id` here — bound at admission and recovered
            # from the durable ledger on resume. A non-FAB node (flag off / no
            # provenance produced) still carries none, so this is omitted for it
            # — byte-neutral, and every pre-existing `_merge_pr_fn` test stub
            # (fixed 4-arg signature) keeps working unchanged.
            _fab_run_id_m = completed_nodes[_nid_m].get("fab_run_id")
            if _fab_run_id_m is not None:
                _merge_kwargs_m["run_id"] = _fab_run_id_m
                # Thread the FAB fetch remote alongside the run_id (same guard),
                # so the merge-time re-gate's live equivalence recompute can be
                # pointed at a test bare repo. A non-FAB node (no run_id) never
                # gets this kwarg, so strict 4-arg merge stubs are unaffected.
                _merge_kwargs_m["fab_fetch_origin"] = fab_fetch_origin
            _merged_sha_m = merge_pr_fn(_ws_m, _pr_branch_m, **_merge_kwargs_m)
        except Exception as _merge_exc_m:
            # The merge may have happened: keep the head pin so the next run's
            # already-merged recovery can prove it instead of republishing.
            _append_blocked_keeping_admission(ledger_path, _nid_m, branch=_pr_branch_m)
            return {
                "status": "merge_halted",
                "node_id": _nid_m,
                "reason": "merge_failed",
                "detail": str(_merge_exc_m),
            }
        merged_shas[_nid_m] = _merged_sha_m

        # Record the merge.  Carry branch/pr_url/head_sha forward from
        # completed_nodes so the merged record is self-sufficient for P4 resume
        # (last-wins overwrites the pr_open record; the resumed run reads branch
        # and head_sha from this merged record to inject downstream nodes).
        _node_info_m = completed_nodes[_nid_m]
        append_record(
            ledger_path,
            LedgerRecord(
                node_id=_nid_m,
                status="merged",
                branch=_node_info_m.get("branch"),
                pr_url=_node_info_m.get("pr_url"),
                head_sha=_node_info_m.get("head_sha"),   # draft SHA for downstream injection
                upstream_merge_sha=_merged_sha_m,         # actual merge-commit SHA (P4)
                merge_order=_i_m,
                fab_run_id=_node_info_m.get("fab_run_id"),
            ),
        )

        # LIVE prune-on-merge: this is the merge-observe point. Sweep the
        # just-merged branch's worktree now (via the guarded helper) rather than
        # waiting for the next execute-phase closeout. Best-effort by contract —
        # merges are forward-only, so post_merge_hook must never raise here.
        try:
            post_merge_hook(_ws_m, _nid_m)
        except Exception as _hook_exc_m:  # noqa: BLE001 — never fail the train on prune
            print(
                f"post-merge hook ({_nid_m}): swallowed non-fatal error: {_hook_exc_m}",
                file=sys.stderr,
            )

    return {
        "status": "merged",
        "nodes": {
            _nid_out: {
                "branch": completed_nodes[_nid_out]["branch"],
                "merged_sha": _sha_out,
            }
            for _nid_out, _sha_out in merged_shas.items()
            if _nid_out in completed_nodes  # exclude _train_review_ synthetic node
        },
    }


def _heartbeat_review_refusal(policy: str, *, run_mode: str, native_route: bool) -> Optional[Dict]:
    """run-train --monitoring-policy (agent-harness#1061): every refusal the review gate would
    make later, made up front -- before any lease, publish, ledger, broker or packet effect,
    for direct callers as well as the CLI. The gate still re-checks before any seat launches.
    Returns the ``review_halted`` result, or None when the run may proceed."""
    refusal = None
    if policy not in ("bounded", "heartbeat_only"):
        refusal = "review_monitoring_policy_invalid"
    elif policy == "heartbeat_only":
        if run_mode != "governed":
            refusal = "review_monitoring_requires_governed"
        elif native_route:
            refusal = "review_monitoring_unsupported_route:native_fill"
        else:
            from .advisor_board.backing import resolve_review_monitoring_policy
            from .advisor_board.fixtures import DEFAULT_BOARD
            from .panel_invoker import _preflight_gemini_heartbeat
            try:
                resolve_review_monitoring_policy(policy, DEFAULT_BOARD)
                _preflight_gemini_heartbeat(DEFAULT_BOARD, policy)
            except (OSError, ValueError) as exc:
                refusal = str(exc) or type(exc).__name__
    if refusal is None:
        return None
    return {"status": "review_halted", "reason": refusal,
            "detail": f"train review monitoring policy refused before any effect: {refusal}",
            "terminal_blocker": _non_human_train_blocker(refusal)}


def run_train(*args, **kwargs):
    """Public boundary for every CLI and direct train run. Each run counts its own governed
    review rounds."""
    from .review_rounds import review_round_scope

    with review_round_scope():
        return _run_train_fenced(*args, **kwargs)


def _run_train_fenced(*args, **kwargs):
    """The generation fence around one train run."""
    # Before the fence: its generation leases are an effect a refused review must not take.
    refused = _heartbeat_review_refusal(
        kwargs.get("review_monitoring_policy", "bounded"),
        run_mode=kwargs.get("run_mode", "autonomous"),
        native_route=bool(kwargs.get("emit_native_request") or kwargs.get("native_leg_fills")),
    )
    if refused is not None:
        return refused
    roadmap = args[0] if args else kwargs["roadmap"]
    resolve_workspace = kwargs["resolve_workspace"]
    from .convergence.broker.live import (
        fabpub_capability_active,
        is_git_repository,
        repository_namespace_root,
    )
    from .train_roadmap import validate_train_loud

    try:
        validate_train_loud(roadmap)
        ordered = roadmap.topo_order()
    except (AttributeError, ValueError):
        return _run_train_unfenced(*args, **kwargs)
    workspaces = tuple(resolve_workspace(node) for node in ordered)
    if not all(is_git_repository(path) for path in workspaces):
        return _run_train_unfenced(*args, **kwargs)
    durable_latches = tuple(
        repository_namespace_root(path) / "writer-generation.json"
        for path in workspaces
    )
    if not fabpub_capability_active() and not any(path.exists() for path in durable_latches):
        return _run_train_unfenced(*args, **kwargs)
    with run_train_generation_leases(workspaces):
        return _run_train_unfenced(*args, **kwargs)
