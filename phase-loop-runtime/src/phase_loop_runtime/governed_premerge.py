"""Implementation escalation ladder + governed pre-merge review loop
(model-routing-v1 P3).

Two behaviors, both **mode-branched** and **non-human terminal**:

1. ``next_escalation`` — the failure ladder. On repeated failure the model_class
   escalates ``implementer → planner``; a still-failing planner then forks by
   run_mode: ``governed`` invokes the panel, ``autonomous`` terminates as a
   **repairable non-human blocker** (``repeated_verification_failure``, never
   ``human_required``).

2. ``run_governed_premerge_loop`` — the bounded pre-merge gate. In ``governed``
   mode it runs panel review → fix → re-review, capped at ``max_rounds`` (default
   3). Zero ``block`` findings ⇒ mergeable (``nit`` findings recorded, non-gating).
   Non-convergence — or losing the panel while still failing — terminates as a
   non-human ``review_gate_block`` + halt, surfaced in the run-end summary. In
   ``autonomous`` mode the loop does NOT run and never spawns a panel.

The functions expose a mockable panel seam and use non-human blockers. When a
``fab_promotion_check`` is supplied, its live equivalence check can refuse either
mode immediately before an otherwise-mergeable result. Autonomous mode skips
panel review but still performs this optional check.
"""
from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from .closeout_validators import ReviewFinding
from .fab_canonical import EquivalenceBinding
from .fab_canonical import equivalent as fab_equivalent
from .fab_provenance import EQUIVALENCE_EQUIVALENT, EquivalenceResult
from .governed_review import (
    GOVERNED_REVIEW_HOLD_REASONS,
    AuthorVendors,
    GateResult,
    governed_board_gate,
)
from .panel_invoker import PanelResult, refused_seat_notices

#: A class is escalated once it has failed this many times (tests or patch retries).
ESCALATION_FAIL_THRESHOLD = 2
#: Default cap on governed pre-merge review→fix rounds (bounded; never infinite).
DEFAULT_MAX_REVIEW_ROUNDS = 3

#: Consiliency/agent-harness#358: minimum USABLE reviewer legs for a governed
#: PRE-MERGE review to be a real board. A single usable reviewer is not a board —
#: it cannot ratify a merge — so the pre-merge loop holds below this floor, not
#: only at ZERO usable. Decision-INDEPENDENT lower bound: a 1-reviewer review is
#: insufficient under EVERY version of the amended REVIEWTRUTH criteria (#375). It
#: counts LEGS, not distinct vendor families, on purpose — requiring 2 DISTINCT
#: vendors would forbid a deliberately-configured same-family breadth board (e.g.
#: codex+opencode), and telling a degraded same-family board apart from a chosen
#: one needs the declared-vs-achieved distinction (the three-state model, held for
#: #375). It is below the pre-merge-CR quorum (3), whose 2-vs-3 semantics are that
#: same held model. It lives HERE, on the PRE-MERGE loop, and NOT on
#: `governed_planning_gate`: plan/design ratification is deliberately autonomy-first
#: (`proceed_degraded` — a plan is not held hostage to reviewer availability,
#: ratification_policy.py:96-100), while the merge gate demands a real board. A
#: planning-gate floor would be a REVIEWTRUTH criterion with its own falsifier, not
#: a side effect of this merge-gate fix.
_MIN_USABLE_REVIEWERS = 2

#: Consiliency/agent-harness#358: PROVENANCE tag stamped onto a persisted train-
#: review approval so a forensic reader / the #375 review-semantics migration can
#: answer "under which review regime was this approved". It is NOT a resume gate —
#: a persisted approval is honored on resume iff its recorded `usable_reviewers`
#: still clears the LIVE `_MIN_USABLE_REVIEWERS`; the version is recorded evidence,
#: never the thing that authorizes or invalidates. Bump only when the MEANING of a
#: recorded approval changes (e.g. #375 redefining "usable" via grounding/EC-12).
REVIEW_POLICY_VERSION = "usable-reviewer-floor@1"

#: FAB (Consiliency/agent-harness#191) design §4.4 promotion-time
#: re-assertion — activation milestone piece 1. Opt-in env control mirroring
#: `closeout_validators.REVIEW_MODE_ENV`'s posture: default OFF/absent means
#: no PRODUCTION caller (`train_runner._live_merge_pr`,
#: `runner.governed_premerge_for_run`) even ATTEMPTS to construct a
#: `FabPromotionCheck` — the merge path stays byte-for-byte unchanged. This
#: flag does NOT itself gate `run_governed_premerge_loop`/
#: `_fab_promotion_override`, which already branch on
#: ``fab_promotion_check is None`` regardless of any env var (so tests can
#: exercise the override directly without setting this); it gates whether
#: the PRODUCTION wiring is willing to even look for FAB provenance.
FAB_PROMOTION_ENV = "PHASE_LOOP_FAB"


def fab_promotion_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True iff ``PHASE_LOOP_FAB`` is set to a truthy token (``1``/``true``/
    ``yes``/``on``, case-insensitive). Unset — or any other value — is OFF,
    the byte-neutral default."""
    env = os.environ if env is None else env
    value = str(env.get(FAB_PROMOTION_ENV) or "").strip().lower()
    return value in {"1", "true", "yes", "on"}


DEFAULT_SUPPORTED_PUBLISHERS = (
    "phase_loop_runtime.convergence.broker.live.BrokerClient.publish_committed_branch",
    "phase_loop_runtime.convergence.broker.verbs.publish_committed_branch",
)

FABREADMIT_ACTIVATION_ENV = "PHASE_LOOP_TDD_EXPECT_FABREADMIT"
FABREADMIT_MARKER_MODULE = "phase_loop_runtime.fabreadmit_capability"
FABREADMIT_MARKER_ATTRIBUTE = "FABREADMIT_CAPABILITY_VERSION"
FABREADMIT_MARKER_VERSION = 1


def _fabreadmit_capability_active() -> bool:
    """Return whether the broker-readmission capability marker is active."""
    if os.environ.get(FABREADMIT_ACTIVATION_ENV) == "1":
        return True
    try:
        module = importlib.import_module(FABREADMIT_MARKER_MODULE)
    except ModuleNotFoundError as error:
        if error.name != FABREADMIT_MARKER_MODULE:
            raise
        return False
    return getattr(module, FABREADMIT_MARKER_ATTRIBUTE, None) == FABREADMIT_MARKER_VERSION


def _has_no_hardcoded_epoch_publishers(search_root: Path | str | None = None) -> bool:
    import ast
    if search_root is None:
        search_root = Path(__file__).resolve().parent

    supported_names = tuple(p.rsplit(".", 1)[-1] for p in DEFAULT_SUPPORTED_PUBLISHERS)

    for path in Path(search_root).rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                func_name = None
                if isinstance(func, ast.Name):
                    func_name = func.id
                elif isinstance(func, ast.Attribute):
                    func_name = func.attr

                if func_name in supported_names:
                    for kw in node.keywords:
                        if kw.arg == "epoch":
                            return False
                    if len(node.args) >= 3:
                        return False
    return True


_FAB_DELTA_BROKER_READMIT_READY = _fabreadmit_capability_active()


def fab_delta_shortcut_enabled(coordinator_opt_in: bool, env: Mapping[str, str] | None = None) -> bool:
    """FAB piece 3b consumer — the TRUSTED opt-in gate for the delta-review
    shortcut (the train-merge-loop handled branch). True iff ALL of:
      * the deferred broker re-admission is READY (``_FAB_DELTA_BROKER_READMIT_
        READY`` — the #288 interlock; False until that lands, fencing ENGAGE off
        by construction), AND
      * the master ``PHASE_LOOP_FAB`` control is on (``fab_promotion_enabled``), AND
      * ``coordinator_opt_in`` is set — an OPERATOR/COORDINATOR-controlled signal
        (a ``run_train`` launch parameter / trusted train-config field), AND
      * no hardcoded-epoch publisher remains in search path.
    """
    from .convergence.broker.live import fabpub_capability_active

    return (
        _FAB_DELTA_BROKER_READMIT_READY
        and fabpub_capability_active()
        and fab_promotion_enabled(env)
        and bool(coordinator_opt_in)
        and _has_no_hardcoded_epoch_publishers()
    )


# implementer → planner is the only model_class escalation; planner is terminal.
_NEXT_CLASS = {"implementer": "planner", "worker": "implementer"}


def _uncounted_seats(panel: PanelResult) -> str:
    """agent-harness#1244: each seat refused before it ran, named with its fix, for a
    below-floor hold. Empty when there is none."""
    return "".join(f" Not counted: {notice.seat_key} [{notice.code}] fix: {notice.fix}."
                   for notice in refused_seat_notices(panel.legs))


def _non_human_blocker(blocker_class: str, summary: str) -> dict:
    """Every terminal in this module is a repairable, non-human blocker."""
    return {
        "human_required": False,
        "blocker_class": blocker_class,
        "blocker_summary": summary,
        "required_human_inputs": (),
    }


@dataclass(frozen=True)
class EscalationDecision:
    action: str          # "retry" | "escalate_class" | "invoke_panel" | "terminal_blocker"
    model_class: str     # the class to use for the next attempt
    run_mode: str
    reason: str
    blocker: dict | None = None   # set iff action == "terminal_blocker" (non-human)


def next_escalation(
    *,
    model_class: str,
    failed_tests: int = 0,
    patch_retries: int = 0,
    run_mode: str = "autonomous",
) -> EscalationDecision:
    """The mode-branched failure ladder.

    Below threshold → ``retry`` (same class). At/over threshold:
    ``implementer → planner`` (escalate_class); a failing ``planner`` forks by
    run_mode — ``governed`` ⇒ ``invoke_panel``, ``autonomous`` ⇒ non-human
    ``terminal_blocker``.
    """
    failing = failed_tests >= ESCALATION_FAIL_THRESHOLD or patch_retries >= ESCALATION_FAIL_THRESHOLD
    if not failing:
        return EscalationDecision(
            action="retry", model_class=model_class, run_mode=run_mode,
            reason="below escalation threshold",
        )
    nxt = _NEXT_CLASS.get(model_class)
    if nxt is not None:
        return EscalationDecision(
            action="escalate_class", model_class=nxt, run_mode=run_mode,
            reason=f"{model_class} failed threshold → escalate to {nxt}",
        )
    # planner (terminal class) still failing → branch by mode.
    if run_mode == "governed":
        return EscalationDecision(
            action="invoke_panel", model_class=model_class, run_mode=run_mode,
            reason="planner tier failing in governed mode → invoke advisor panel",
        )
    return EscalationDecision(
        action="terminal_blocker", model_class=model_class, run_mode=run_mode,
        reason="planner tier failing in autonomous mode → non-human terminal",
        blocker=_non_human_blocker(
            "repeated_verification_failure",
            "implementer→planner escalation exhausted; autonomous run halts as a "
            "repairable non-human blocker (no panel, no human_required)",
        ),
    )


@dataclass(frozen=True, kw_only=True)
class FabPromotionCheck:
    """FAB (Consiliency/agent-harness#191) Lane D, design §4.4 — the
    promotion-time re-assertion binding. Carries the bound tuple
    `(binding.repo_slug, binding.base_ref_name, binding.base_sha,
    binding.expected_head_digest)` FAB's gate recorded (re-derive via
    `fab_gate.resolve_equivalence_binding(artifact)` against the SAME trusted
    provenance the gate read — `GateStatus` itself does not carry enough to
    re-derive this, see `fab_gate`'s module docstring resolved-ambiguity #1)
    plus the LIVE PR values to re-run `fab_canonical.equivalent()` against
    immediately before merge. `live_base_ref_name`/`live_head_sha` MUST be
    resolved by the caller from the LIVE PR/host state AT MERGE TIME (never a
    cached value from when the gate originally passed) — this is exactly the
    "conflict resolved outside the head after a pass" backstop design §4.2's
    residual closure describes; it holds even if GitHub's "require branches
    up to date" branch-protection setting is absent or misconfigured."""

    binding: EquivalenceBinding
    repo_dir: str | Path
    live_base_ref_name: str
    live_head_sha: str
    origin: str = "origin"


def _fab_promotion_override(
    check: FabPromotionCheck | None,
    equivalent_fn: Callable[..., EquivalenceResult],
) -> LoopResult | None:
    """design §4.4: re-run `equivalent()` against the LIVE PR immediately
    before merge. Returns a blocking, non-human `LoopResult` iff `check` is
    supplied and equivalence no longer holds; returns `None` (no override)
    when there is nothing to check or it still holds — the caller's own
    `mergeable=True` result is left untouched in that case."""
    if check is None:
        return None
    result = equivalent_fn(
        check.binding,
        check.repo_dir,
        live_base_ref_name=check.live_base_ref_name,
        live_head_sha=check.live_head_sha,
        origin=check.origin,
    )
    if result.result == EQUIVALENCE_EQUIVALENT:
        return None
    return LoopResult(
        mergeable=False,
        ran=True,
        rounds=0,
        terminal_blocker=_non_human_blocker(
            "review_gate_block",
            "FAB promotion-time re-assertion failed immediately before merge (design §4.4): "
            f"{result.reason} — refusing to merge (non-human, agent-recoverable)",
        ),
        reason="fab_promotion_reassertion_failed",
    )


def fab_promotion_refusal_reason(
    check: FabPromotionCheck | None,
    equivalent_fn: Callable[..., EquivalenceResult] = fab_equivalent,
) -> str | None:
    """Public wrapper around `_fab_promotion_override` for a REAL merge
    caller that is not reached through `run_governed_premerge_loop` itself —
    activation milestone piece 1's other production choke point,
    `train_runner._live_merge_pr`'s `gh pr merge` (the loop's own
    ``fab_promotion_check`` covers only the loop's TWO ``mergeable=True``
    return points, :213/:269; a caller whose real merge command lives
    elsewhere must invoke this immediately before issuing it, per this
    module's own §4.4 docstring). Reuses `_fab_promotion_override` rather
    than re-implementing the equivalence re-check.

    Returns ``None`` when the merge may proceed (``check`` is ``None``, or
    the live re-assertion still finds `EQUIVALENT`); returns the non-human
    blocker's ``blocker_summary`` text (never raises) when a supplied
    check's live re-assertion fails — the caller decides how to surface that
    (e.g. as a ``RuntimeError``) in its own idiom."""
    override = _fab_promotion_override(check, equivalent_fn)
    if override is None:
        return None
    blocker = override.terminal_blocker or {}
    return blocker.get("blocker_summary") or override.reason or "fab_promotion_reassertion_failed"


@dataclass(frozen=True)
class LoopResult:
    mergeable: bool
    ran: bool
    rounds: int = 0
    findings: tuple[ReviewFinding, ...] = ()
    degraded: bool = False
    terminal_blocker: dict | None = None
    reason: str | None = None
    # FAB (Consiliency/agent-harness#191) piece 2: the passing round's
    # `PanelResult`, surfaced so the FAB producer can capture the REAL panel
    # legs (verdict/status/evidence) at invocation. Populated only on the
    # converged `mergeable=True` governed return; `None` everywhere else and
    # for every non-FAB caller (an unused, behaviorally-inert field).
    panel: "PanelResult | None" = None


def run_governed_premerge_loop(
    *,
    artifact: str,
    author_executor: str,
    run_mode: str,
    # agent-harness#2051: typed evidence passes through to the gate unchanged.
    author_vendors: "AuthorVendors | Iterable[str] | None" = None,
    apply_fix: Callable[[int, str, tuple[ReviewFinding, ...]], str] | None = None,
    available_legs: Sequence[str] | None = None,
    invoke: Callable[..., GateResult] = governed_board_gate,
    spawn=None,
    repo_dir=None,
    max_rounds: int = DEFAULT_MAX_REVIEW_ROUNDS,
    max_concurrency: int | None = None,
    fab_promotion_check: FabPromotionCheck | None = None,
    fab_equivalent_fn: Callable[..., EquivalenceResult] = fab_equivalent,
    native_leg_fills: Sequence[object] | None = None,
) -> LoopResult:
    """Bounded governed pre-merge review loop — ALSO the FAB (Consiliency/
    agent-harness#191) design §4.4 promotion-time re-assertion host: this
    function is "the pre-merge gate" that design §4.4 names, so it is the
    natural place to re-run FAB's §4 `equivalent()` check against the LIVE PR
    IMMEDIATELY before merge, independent of ``run_mode``.

    Autonomous mode is a no-op (mergeable, no panel). Governed mode reviews up to
    ``max_rounds`` times, applying ``apply_fix`` between rounds while ``block``
    findings remain. Terminals are always non-human. ``author_vendors`` (the set
    of vendors that authored the phase) takes precedence over ``author_executor``
    for reviewer≠author exclusion when provided.

    ``invoke`` defaults to the authorized board gate, which holds before any launch without
    a canonical repository. Production callers pass ``review_rounds.run_review_round`` bound
    to their exact candidate.

    ``fab_promotion_check`` (default ``None`` — byte-for-byte unchanged
    behavior for every existing caller) is checked as the LAST step before
    EITHER of this function's two ``mergeable=True`` outcomes (the autonomous
    no-op and a converged governed round): when supplied, a non-EQUIVALENT
    live re-check overrides an otherwise-mergeable result into a non-human
    ``review_gate_block`` — the runtime fail-closed backstop for "conflict
    resolved outside the head after a pass" (design §4.2/§4.4), independent
    of whether GitHub's "require branches up to date" branch-protection
    setting is configured.
    """
    if run_mode != "governed":
        override = _fab_promotion_override(fab_promotion_check, fab_equivalent_fn)
        if override is not None:
            return override
        return LoopResult(mergeable=True, ran=False, reason="autonomous")

    # Reasons that mean "the gate could not run a real review" (no disjoint
    # reviewer / unknown author / no usable verdict / too few usable reviewers)
    # — surfaced verbatim in the terminal so the operator sees the ACCURATE cause
    # and remedy (authenticate/add a reviewer), not a generic "non_convergence" that
    # implies code defects to repair (CR finding). Consiliency/agent-harness#358:
    # `below_reviewer_floor` is a STRUCTURAL hold. NOTE: under the current design the
    # floor check above returns DIRECTLY with reason="below_reviewer_floor" and the
    # gate never sets that reason, so no path reaches this classifier with it —
    # membership here is UNREACHABLE-BY-CONSTRUCTION today (verified: deleting it
    # leaves the whole cluster green). It is retained DEFENSIVELY so that if a future
    # change ever routes a below-floor hold through the fall-through instead of a
    # direct return, it stays classified structural, never non_convergence.
    _STRUCTURAL_HOLD = frozenset({
        "unknown_author", "no_disjoint_reviewer", "author_vendor_only",
        "no_reviewers", "no_usable_review", "below_reviewer_floor",
        # agent-harness#2051: a routed author or reviewer with no recorded provider.
        "author_provider_unknown", "reviewer_provider_unknown",
    })
    _PROVIDER_EVIDENCE_HOLD = frozenset({"author_provider_unknown", "reviewer_provider_unknown"})
    seen_block = False
    current = artifact
    collected: list[ReviewFinding] = []
    rnd = 0
    last_reason: str | None = None
    for rnd in range(1, max_rounds + 1):
        invoke_kwargs = {
            "artifact": current,
            "author_executor": author_executor,
            "author_vendors": author_vendors,
            "run_mode": "governed",
            "available_legs": available_legs,
            "spawn": spawn,
        }
        if repo_dir is not None:
            invoke_kwargs["repo_dir"] = repo_dir
        # Parallel by default; threaded only when a caller requests a cap/sequential
        # (byte-neutral for the default path + a strict-signature custom ``invoke``).
        if max_concurrency is not None:
            invoke_kwargs["max_concurrency"] = max_concurrency
        # REVIEWTRUTH early slice: forwarded ONLY when set (a strict-signature custom
        # ``invoke`` stays unaffected; a fill is bound once, on the round it was emitted for).
        if native_leg_fills and rnd == 1:
            invoke_kwargs["native_leg_fills"] = tuple(native_leg_fills)
        gate = invoke(**invoke_kwargs)
        collected.extend(gate.findings)
        last_reason = gate.reason

        if gate.degraded:
            # FAIL-CLOSED (advisor-panel reconciliation): in governed mode, "no
            # usable disjoint reviewer" is NOT an advisory pass — the prior
            # advisory-pass-before-any-block was a fail-open (a codex-empty phase
            # whose only disjoint reviewer was offline both rendered an empty diff
            # AND advisory-passed). The gate now blocks on no-usable-review
            # directly (promoted=False), so reaching here means a degraded result
            # we treat as a non-human halt regardless of `seen_block`.
            return LoopResult(
                mergeable=False, ran=True, rounds=rnd, findings=tuple(collected),
                terminal_blocker=_non_human_blocker(
                    "review_gate_block",
                    f"governed pre-merge review could not obtain a usable disjoint "
                    f"reviewer after {rnd} round(s); halting (non-human)",
                ),
                reason=gate.reason or "panel_unavailable",
            )

        # Consiliency/agent-harness#358: usable-reviewer floor — PRE-MERGE ONLY.
        # The gate promotes on a lone usable reviewer (no block finding), which would
        # authorize a merge that ONE opinion "reviewed". Hold below the floor here, on
        # the merge path, leaving the plan-stage gate's autonomy-first posture intact
        # (ratification_policy.py:96-100). `gate.panel is None` on every structural
        # `_block_result` (no_usable_review / no_disjoint_reviewer / unknown_author …)
        # and on the autonomous no-op, so this fires ONLY when a real board ran and
        # delivered fewer than the floor of usable legs — i.e. exactly 1 (0 usable is
        # already `no_usable_review`, handled above). `collected` already holds the
        # panel findings, so a lone DISAGREE keeps its concrete #80 body; append the
        # structural floor finding and terminate. Retrying cannot add a reviewer
        # (apply_fix re-dispatches the SAME board; per-leg transient retry is LEGLIFE,
        # held for #359), so this is a round-1 STRUCTURAL hold, not a spin to max_rounds.
        # agent-harness#1204 (ii): a seat that could not open a pointer brief's files is
        # not source-grounded and is not a reviewer for this floor.
        from .seat_preflight import grounded_usable_legs
        if gate.panel is not None and len(grounded_usable_legs(gate.panel)) < _MIN_USABLE_REVIEWERS:
            usable_n = len(grounded_usable_legs(gate.panel))
            reviewed_sha = next((f.reviewed_sha for f in gate.findings if f.reviewed_sha), None)
            floor_finding = ReviewFinding(
                code="governed_below_reviewer_floor",
                reason=(
                    f"governed pre-merge review had only {usable_n} usable reviewer "
                    f"leg(s), below the minimum of {_MIN_USABLE_REVIEWERS} for a real "
                    f"review board; a single reviewer cannot ratify a merge; holding "
                    f"(non-human). Authenticate or install a second non-author panel leg "
                    f"(a different vendor is preferred). Requiring DISTINCT vendors or "
                    f"the full 3-vendor quorum is the three-state model, held for #375."
                    f"{_uncounted_seats(gate.panel)}"
                ),
                severity="block",
                blocker_class="review_gate_block",
                reviewed_sha=reviewed_sha,
            )
            return LoopResult(
                mergeable=False, ran=True, rounds=rnd,
                findings=tuple(collected) + (floor_finding,),
                terminal_blocker=_non_human_blocker(
                    "review_gate_block",
                    f"governed pre-merge review held (below_reviewer_floor) — only "
                    f"{usable_n} usable reviewer leg(s), below the minimum of "
                    f"{_MIN_USABLE_REVIEWERS} for a real board; halting (non-human, "
                    f"remedy: add a non-author reviewer)",
                ),
                reason="below_reviewer_floor",
            )

        if gate.promoted:  # zero block findings; any nits already in `collected`
            override = _fab_promotion_override(fab_promotion_check, fab_equivalent_fn)
            if override is not None:
                return LoopResult(
                    mergeable=False, ran=True, rounds=rnd, findings=tuple(collected),
                    terminal_blocker=override.terminal_blocker, reason=override.reason,
                )
            return LoopResult(
                mergeable=True, ran=True, rounds=rnd, findings=tuple(collected),
                panel=gate.panel,  # GateResult always carries the reviewed panel on a promoted return
            )

        # Unresolved block findings this round.
        seen_block = True
        # agent-harness#2051: provider evidence comes from the dispatch events, which a
        # repair round cannot change. Stop before any repair callback runs. The same holds
        # for the authorized routes' typed holds: this loop cannot rebind their candidate.
        if gate.reason in _PROVIDER_EVIDENCE_HOLD or gate.reason in GOVERNED_REVIEW_HOLD_REASONS:
            break
        if apply_fix is None or rnd == max_rounds:
            break
        current = apply_fix(rnd, current, gate.findings)

    # Fell out of the loop while held. Distinguish a fail-closed STRUCTURAL hold
    # (no disjoint reviewer / unknown author / no usable verdict — the review never
    # really ran) from genuine NON-CONVERGENCE (real block findings unresolved), so
    # the terminal carries the accurate cause instead of always "non_convergence".
    if last_reason in _STRUCTURAL_HOLD:
        summary = (
            f"governed pre-merge review held ({last_reason}) — no real review could "
            f"run after {rnd} round(s); halting (non-human, surfaced in run-end summary)"
        )
        reason = last_reason
    elif last_reason in GOVERNED_REVIEW_HOLD_REASONS:
        # Reported verbatim. Unlike the holds above, a review may really have run.
        summary = (
            f"governed pre-merge review held ({last_reason}) after {rnd} round(s); "
            f"halting (non-human, surfaced in run-end summary)"
        )
        reason = last_reason
    else:
        summary = (
            f"governed pre-merge review did not converge to zero block findings "
            f"after {rnd} round(s); halting (non-human, surfaced in run-end summary)"
        )
        reason = "non_convergence"
    return LoopResult(
        mergeable=False, ran=True, rounds=rnd, findings=tuple(collected),
        terminal_blocker=_non_human_blocker("review_gate_block", summary),
        reason=reason,
    )
