"""Governed planning-review gate (model-routing-v1 P2, IF-0-P2-1).

This is the **plan-stage** gate. It is deliberately NOT the closeout
`_VALIDATORS` registry: that hook fires at closeout time on every closeout and
is warn-gated by `PHASE_LOOP_REVIEW` — the wrong host for a run_mode-aware,
fail-closed, planning-stage gate (panel finding, verified). This module reuses
only the `ReviewFinding` / `block` / `nit` vocabulary.

Run modes (the second orthogonal axis; the first is `model_policy`):
- `autonomous` (default): the gate does NOT run — it returns immediately and
  **never invokes the panel** (no CLI spawn, no cost, no `human_required`).
- `governed` (opt-in): the panel reviews the artifact; `block` findings hold
  promotion, `nit` findings are recorded but non-gating.

Reviewer ≠ author: the panel pool must differ from the author in vendor. If the
only authed reviewer is the author's vendor — or none are authed — the gate
holds fail-closed with a non-human review-gate blocker rather than rubber-
stamping a same-vendor self-review as a pass.
"""
from __future__ import annotations

import json
import re
import sys
from hashlib import sha256
from dataclasses import dataclass
from dataclasses import replace
from typing import Callable, Iterable, Mapping, Sequence

from .advisor_board.schema import vendor_family, vendor_of_harness, vendor_of_model
from .closeout_validators import ReviewFinding
from pathlib import Path

from .panel_invoker import PanelResult, available_panel_legs, invoke_panel, terminal_verdict
from .falsifier import FALSIFIER_OUTCOMES, FalsifierRunResult, run_finding_falsifier


RUN_MODES: tuple[str, ...] = ("autonomous", "governed")
DEFAULT_RUN_MODE = "autonomous"
RUN_MODE_ENV = "PHASE_LOOP_RUN_MODE"


def _leg_blocks(text: str) -> bool:
    """True iff a usable leg's review signals a blocking concern.

    A usable leg is conforming by construction (``_classify_leg`` only returns
    ``ok`` when ``terminal_verdict`` is non-None), so this is a pure read of the
    structured terminal verdict — only a bare ``DISAGREE`` blocks. No substring /
    negation guessing (that whack-a-mole mis-blocked "I cannot AGREE or DISAGREE"
    and mis-passed junk containing the words — advisor-panel reconciliation).
    """
    return terminal_verdict(text) == "DISAGREE"

# Reviewer≠author disjointness is keyed on VENDOR FAMILY, and the ONE canonical
# model-first projection lives in ``advisor_board.schema`` (ABDFREEZE IF-0-1). These
# are thin wrappers onto it — NOT a parallel copy — so a custom/model-first board
# can never drift the executor→vendor and model→vendor mappings out of sync with the
# seat projection (the drift this fix exists to kill). ``vendor_of_harness`` mirrors
# the old ``_EXECUTOR_VENDOR`` table exactly; ``vendor_family`` reproduces the old
# ``author_vendor_for_model`` (family, or the bare lowercased model when
# inconclusive). See tests/test_advisor_board_schema.py for the byte-consistency.


def author_vendor_for_executor(executor: str) -> str:
    return vendor_of_harness(executor)


def author_vendor_for_model(model_id: str) -> str:
    """Map a concrete model id to its panel-leg vendor family (codex/gemini/claude/…).

    Fallback author signal for reviewer≠author when no recorded executor is
    available: the implementing model's vendor must be excluded from the pool.
    Delegates to the frozen ``vendor_family`` projection (model-first, harness
    unknown here), which returns the family or the bare lowercased model.
    """
    return vendor_family(model_id)


# agent-harness#2051: a ROUTED lane names a router, not a model vendor. Its label says
# nothing about which vendor's model did the work, so it is never evidence that an
# author and a reviewer differ. Independence needs positive evidence of a different
# vendor: a routed author (or reviewer) whose provider is not recorded is UNKNOWN and
# is treated as overlapping every vendor, never as a vendor of its own.
ROUTED_EXECUTOR_LANES: frozenset[str] = frozenset({"pi"})
AUTHOR_PROVIDER_UNKNOWN = "author_provider_unknown"
REVIEWER_PROVIDER_UNKNOWN = "reviewer_provider_unknown"
ROUTED_PROVIDER_EVENT_KEY = "routed_provider"
_ROUTED_PROVIDER_EVIDENCE_SUFFIX = ":routed-provider-recorded"
_ROUTED_PROVIDER_VENDOR: dict[str, str] = {
    "openai": "codex", "codex": "codex",
    "anthropic": "claude", "claude": "claude",
    "google": "gemini", "gemini": "gemini",
    "xai": "grok", "grok": "grok",
}


def author_vendor_for_routed_provider(provider: object) -> str:
    """Recorded routed provider (or routed model id) -> vendor family, ``""`` when the
    record is absent or does not name a vendor this gate recognises. ``auto`` is a
    routing instruction, not a provider, so it is never evidence."""
    value = str(provider or "").strip().lower()
    if not value or value == "auto":
        return ""
    head = value.split("/", 1)[0].split(":", 1)[0]
    return _ROUTED_PROVIDER_VENDOR.get(value) or _ROUTED_PROVIDER_VENDOR.get(head) or vendor_of_model(value)


def routed_provider_evidence(lane: str) -> str:
    """The token that says EVERY dispatch through routed ``lane`` recorded its provider."""
    return f"{str(lane).lower()}{_ROUTED_PROVIDER_EVIDENCE_SUFFIX}"


def author_vendors_for_dispatches(dispatches: Iterable[tuple[object, object]]) -> frozenset[str]:
    """Author vendor set for ``(selected_executor, routed_provider)`` dispatch pairs.

    A native executor contributes its vendor family. A routed executor contributes its
    lane (so the lane's own review seat stays excluded) plus the recorded provider's
    vendor family. The lane's evidence token is added only when EVERY dispatch through
    that lane recorded a recognised provider; one unrecorded dispatch leaves the lane
    unresolved and the governed gates hold with ``author_provider_unknown``.
    """
    vendors: set[str] = set()
    unrecorded: set[str] = set()
    routed: set[str] = set()
    for executor, provider in dispatches:
        lane = author_vendor_for_executor(str(executor or ""))
        if not lane:
            continue
        vendors.add(lane)
        if lane not in ROUTED_EXECUTOR_LANES:
            continue
        routed.add(lane)
        family = author_vendor_for_routed_provider(provider)
        if family:
            vendors.add(family)
        else:
            unrecorded.add(lane)
    vendors.update(routed_provider_evidence(lane) for lane in routed - unrecorded)
    return frozenset(vendors)


def author_vendors_for_dispatch_events(events: Iterable[object]) -> frozenset[str]:
    """``author_vendors_for_dispatches`` over runner dispatch events. The routed provider
    is read from the event's top-level ``routed_provider`` or its ``metadata``."""
    pairs = []
    for event in events:
        if not isinstance(event, Mapping) or not event.get("selected_executor"):
            continue
        metadata = event.get("metadata")
        provider = event.get(ROUTED_PROVIDER_EVENT_KEY) or (
            metadata.get(ROUTED_PROVIDER_EVENT_KEY) if isinstance(metadata, Mapping) else None
        )
        pairs.append((event.get("selected_executor"), provider))
    return author_vendors_for_dispatches(pairs)


def _split_author_evidence(authors: Iterable[str]) -> tuple[frozenset[str], tuple[str, ...]]:
    """(author vendors without evidence tokens, routed lanes with no provider evidence)."""
    raw = {str(a).lower() for a in authors if a}
    vendors = frozenset(a for a in raw if not a.endswith(_ROUTED_PROVIDER_EVIDENCE_SUFFIX))
    unresolved = tuple(sorted(
        lane for lane in ROUTED_EXECUTOR_LANES
        if lane in vendors and (
            routed_provider_evidence(lane) not in raw
            # the token alone is not evidence: a recognised vendor must be named too
            or not (vendors - ROUTED_EXECUTOR_LANES)
        )
    ))
    return vendors, unresolved


def reviewer_vendor_family(harness: object, model: object = "") -> str:
    """Vendor family of a REVIEWER leg or seat, ``""`` when it is not established.

    A native lane is its vendor (model-first when a model is given). A routed lane is
    established only by a model id that names a vendor; the lane name alone, or
    ``auto``, leaves the reviewer's provider unknown.
    """
    lane = str(harness or "").lower()
    model_id = str(model or "").strip()
    if vendor_of_harness(lane) in ROUTED_EXECUTOR_LANES:
        return author_vendor_for_routed_provider(model_id)
    return vendor_family(model_id, lane) if model_id else vendor_of_harness(lane)


def resolve_run_mode(env: Mapping[str, str] | None = None, explicit: str | None = None) -> str:
    if explicit:
        value = str(explicit).strip().lower()
        return value if value in RUN_MODES else DEFAULT_RUN_MODE
    value = str((env or {}).get(RUN_MODE_ENV) or "").strip().lower()
    return value if value in RUN_MODES else DEFAULT_RUN_MODE


def select_reviewer_pool(
    author_vendor: str | Iterable[str],
    available_legs: Sequence[str],
) -> tuple[tuple[str, ...], str | None]:
    """Return (pool, degraded_reason). The pool excludes EVERY author vendor.

    ``author_vendor`` may be a single vendor or a set of them — under
    rotation/repair a phase can be authored by more than one vendor (e.g. codex
    executes, claude repairs), and ALL of them must be excluded so no author
    reviews its own work (advisor-panel reconciliation, verified).
    ``degraded_reason`` is set when no disjoint reviewer is available.

    ABDHOME (model-first fix): the disjointness compares VENDOR FAMILY to VENDOR
    FAMILY, not leg-name to family. Each available leg is projected through the
    frozen ``vendor_of_harness`` before exclusion, so a same-vendor breadth lane
    (e.g. an ``opencode`` reviewer over a ``codex``-authored artifact — both the
    ``codex`` family) is correctly excluded. For the built-3 / default panel the
    leg name IS its family, so this is byte-neutral. The returned pool keeps the
    original leg NAMES (``invoke_panel`` dispatches on those).
    """
    authors = {author_vendor} if isinstance(author_vendor, str) else set(author_vendor)
    authors, unresolved = _split_author_evidence(authors)
    if unresolved:
        # agent-harness#2051: an author routed to an unrecorded provider overlaps every
        # reviewer; no leg is provably a different vendor.
        return (), AUTHOR_PROVIDER_UNKNOWN
    # A leg NAME on a routed lane carries no provider evidence, so it is never counted
    # as independent (the symmetric case: unknown reviewer provider).
    known = tuple(leg for leg in available_legs if reviewer_vendor_family(leg))
    pool = tuple(leg for leg in known if reviewer_vendor_family(leg) not in authors)
    if pool:
        return pool, None
    if not available_legs:
        return (), "no_reviewers"
    return (), ("author_vendor_only" if known else REVIEWER_PROVIDER_UNKNOWN)


@dataclass(frozen=True)
class GateResult:
    ran: bool                       # did the governed gate actually evaluate?
    promoted: bool                  # may the artifact advance? (False only on unresolved block)
    findings: tuple[ReviewFinding, ...] = ()
    degraded: bool = False          # Legacy field; governed gate holds fail-closed.
    reason: str | None = None
    panel: PanelResult | None = None


@dataclass(frozen=True)
class FalsifierRunBinding:
    seat_key: str
    finding_id: str
    reviewed_sha: str
    result: FalsifierRunResult
    record_digest: str


def _seat_preflight_leg_notices(leg: object):
    from .seat_preflight import leg_notices
    return leg_notices(leg)


def _seat_preflight_findings(notices, reviewed_sha: str | None) -> tuple[ReviewFinding, ...]:
    """One non-gating finding per unique pointer-brief notice, rendered from the notice literals."""
    return tuple(ReviewFinding(code=notice.code, reason=f"seat preflight: {notice.render()}",
                               severity="warn", reviewed_sha=reviewed_sha)
                 for notice in dict.fromkeys(notices))


def _missing_published_preflight_findings(
    panel: PanelResult,
    published_preflight: Sequence[object],
    reviewed_sha: str | None,
) -> tuple[ReviewFinding, ...]:
    """agent-harness#1216: fold preflight notices published before launch into GateResult
    findings even when ``invoke_board`` returns a refusal panel whose fresh UNAVAILABLE
    legs do not carry ``_seat_preflight_notices``. Full notice identity (including
    ``position``) ensures distinct identical-key seats both survive while each unique
    notice is emitted at most once."""
    if not published_preflight:
        return ()
    seen: set[object] = set()
    for leg in panel.legs:
        seen.update(_seat_preflight_leg_notices(leg))
    missing = []
    for notice in published_preflight:
        if notice not in seen:
            seen.add(notice)
            missing.append(notice)
    return _seat_preflight_findings(missing, reviewed_sha)


def _foreign_falsifier_hold(
    panel: PanelResult, *, reviewed_sha: str | None, falsifier_policy: str,
) -> "GateResult | None":
    """agent-harness#1134 (EC-EXECFIND-2): hold a panel whose legs arrived already
    carrying a falsifier attachment. Only ``governed_board_gate`` parses and runs
    attachments, so an outcome or receipt never comes from a seat, jailed or not.
    Every leg's findings are kept, reduced from copies without the attachment, so
    the refused attachment is never read as a receipt and no dissent is dropped."""
    foreign = tuple(leg.seat_key or leg.leg for leg in panel.legs
                    if leg.finding_falsifiers is not None)
    if not foreign:
        return None
    stripped = PanelResult(tuple(replace(leg) for leg in panel.legs))
    # agent-harness#1204: each copy keeps its own leg's pointer-brief marks (non-field).
    for original, copy in zip(panel.legs, stripped.legs):
        marks = _seat_preflight_leg_notices(original)
        if marks:
            object.__setattr__(copy, "_seat_preflight_notices", marks)
    return _block_result(
        "foreign_falsifier_attachment", "governed_foreign_falsifier_attachment",
        f"seat {foreign[0]} arrived with a falsifier attachment the gate did not parse; "
        "holding (non-human)",
        extra_findings=_findings_from_panel(
            stripped, reviewed_sha=reviewed_sha, falsifier_policy=falsifier_policy,
        ),
    )


def _findings_from_panel(
    panel: PanelResult, reviewed_sha: str | None = None, *,
    falsifier_runs: Mapping[tuple[str, str], FalsifierRunBinding] | None = None,
    falsifier_policy: str = "optional",
) -> tuple[ReviewFinding, ...]:
    """Fail-closed translation of panel leg outputs into findings. A leg that is
    not usable (empty/timeout/degraded/unavailable) becomes a `warn` finding so
    the reduced confidence is recorded; a usable leg whose verdict signals a
    blocking concern becomes a `block` finding.

    #80: a leg that carries SUBSTANTIVE review text (a block or a non-conforming
    review) stamps that text onto the finding's ``body`` so the concrete, actionable
    review survives the panel-scratch teardown and reaches durable artifacts — the
    generic ``reason`` alone is not enough for a non-human repair. #88: every finding
    is bound to ``reviewed_sha`` (the exact reviewed commit) when known."""
    findings: list[ReviewFinding] = []
    if falsifier_policy not in ("optional", "required"):
        raise ValueError("invalid falsifier policy")

    def receipt_reason(leg, item) -> str:
        unresolved = f"finding {item.finding_id} record_digest=unresolved"
        key = (leg.seat_key or leg.leg, item.finding_id)
        binding = (falsifier_runs or {}).get(key)
        if not isinstance(binding, FalsifierRunBinding) or reviewed_sha is None:
            return unresolved
        result = binding.result
        if not isinstance(result, FalsifierRunResult) or not isinstance(result.record, dict):
            return unresolved
        record = result.record
        fields = {
            "schema", "authorization_identity", "seat_key", "reviewed_sha",
            "finding_id", "nodeid", "outcome", "red_output_digest", "diff_digest",
            "wall_clock_bound_s", "output_cap_bytes",
        }
        expected_diff = sha256(item.diff.encode("utf-8")).hexdigest()
        if (set(record) != fields or record.get("schema") != "finding_falsifier.v1"
                or record.get("authorization_identity") != "public_board_falsifier.v1"
                or binding.seat_key != key[0] or record.get("seat_key") != key[0]
                or binding.finding_id != item.finding_id
                or record.get("finding_id") != item.finding_id
                or binding.reviewed_sha != reviewed_sha
                or record.get("reviewed_sha") != reviewed_sha
                or record.get("nodeid") != item.expected_nodeid
                or result.nodeid != record.get("nodeid")
                or record.get("diff_digest") != expected_diff
                or result.diff_digest != expected_diff
                or record.get("outcome") not in FALSIFIER_OUTCOMES
                or result.outcome != record.get("outcome")
                or result.red_output_digest != record.get("red_output_digest")):
            return unresolved
        red_digest = record.get("red_output_digest")
        if record["outcome"] == "red_on_head":
            if not isinstance(red_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", red_digest):
                return unresolved
        elif red_digest is not None:
            return unresolved
        try:
            digest = sha256(json.dumps(
                record, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            ).encode("utf-8")).hexdigest()
        except (TypeError, ValueError, UnicodeError, OverflowError, RecursionError):
            return unresolved
        if binding.record_digest != digest:
            return unresolved
        return (f"finding {item.finding_id} observed_outcome={record['outcome']} "
                f"record_digest={digest}; president ruling required")

    seen_preflight: set[object] = set()
    for leg in panel.legs:
        # agent-harness#1132 (L4b): the leg's typed seat notices reach the governed path
        # too, one non-gating finding each, rendered only from the notice table's literals.
        for notice in getattr(leg, "seat_notices", ()):
            findings.append(ReviewFinding(
                code="seat_notice",
                reason=(f"seat {notice.seat_key or leg.leg} notice {notice.code}: "
                        f"{notice.what} / {notice.why} / fix: {notice.fix}"),
                severity="warn",
                reviewed_sha=reviewed_sha,
            ))
        # agent-harness#1176: a heartbeat_only seat that went without genuine progress past its
        # notice window is recorded, whatever its final status. A warn: the notice is history,
        # never a verdict, and never permission to end a seat.
        monitoring = leg.review_monitoring or {}
        notices = monitoring.get("progress_notice_count")
        if type(notices) is int and notices > 0:
            window = monitoring.get("stall_notice_s")
            window_s = f"{int(window)}s" if type(window) in (int, float) else "its"
            findings.append(ReviewFinding(
                code="seat_progress_stalled",
                reason=(f"panel leg {leg.leg} went without genuine progress past its {window_s} "
                        f"notice window ({notices} notice(s); final status {leg.status})"),
                severity="warn",
                reviewed_sha=reviewed_sha,
            ))
        # agent-harness#1204 / #1216: each unique pre-launch seat notice (by full identity
        # including position) reaches the governed path at most once as a non-gating finding,
        # rendered only from the notice table's literals.
        leg_preflight = []
        for notice in _seat_preflight_leg_notices(leg):
            if notice not in seen_preflight:
                seen_preflight.add(notice)
                leg_preflight.append(notice)
        findings.extend(_seat_preflight_findings(leg_preflight, reviewed_sha))
        if not leg.usable:
            # A leg with SUBSTANTIVE text but no conforming terminal verdict is a
            # review that violated the contract — we cannot confirm it approved, so
            # fail closed (BLOCK), never downgrade a possible objection to a
            # non-gating warn (CR finding). A leg with no usable text
            # (empty / timeout / unavailable / auth error) is "no review happened"
            # → a recorded warn (reduced confidence), not a block.
            if leg.text.strip():
                findings.append(ReviewFinding(
                    code="panel_nonconforming",
                    reason=(
                        f"panel leg {leg.leg} produced a review with no conforming "
                        f"terminal verdict ({leg.status}); holding fail-closed"
                    ),
                    severity="block",
                    blocker_class="review_gate_block",
                    body=leg.text,
                    reviewed_sha=reviewed_sha,
                ))
            else:
                # agent-harness#906: keep the leg's DETAIL, not only its status. Without it
                # a launch-boundary refusal ("missing HARDEN review authorization") could
                # never reach the coordinator's diagnostic; four such refusals read only
                # as `no_usable_review`.
                detail = f": {leg.detail}" if leg.detail else ""
                findings.append(ReviewFinding(
                    code="panel_leg_degraded",
                    reason=f"panel leg {leg.leg} unusable ({leg.status}{detail})",
                    severity="warn",
                    reviewed_sha=reviewed_sha,
                ))
            continue
        # EXECFIND per-finding branch (EC-EXECFIND-3): a leg with an attached falsifier
        # or a blocking verdict naming FINDING ids decomposes per finding; the
        # whole-leg branches below are reached only when it does not.
        attachment = leg.finding_falsifiers
        attached = {item.finding_id: item for item in attachment.falsifiers} if attachment else {}
        ids = tuple(dict.fromkeys(re.findall(r"(?m)^FINDING ([A-Za-z0-9_]+):", leg.text)))
        if (_leg_blocks(leg.text) or attached) and (ids or attached):
            seat = leg.seat_key or leg.leg
            for finding_id in dict.fromkeys((*ids, *attached)):
                item = attached.get(finding_id)
                if item is not None:
                    findings.append(ReviewFinding(
                        code="finding_receipt", reason=f"seat {seat} {receipt_reason(leg, item)}",
                        severity="block", blocker_class="review_gate_block",
                        body=leg.text, reviewed_sha=reviewed_sha,
                    ))
                else:
                    findings.append(ReviewFinding(
                        code="finding_prose",
                        reason=f"seat {seat} finding {finding_id} has no executable receipt",
                        severity="block" if falsifier_policy == "required" else "warn",
                        blocker_class="review_gate_block" if falsifier_policy == "required" else None,
                        body=leg.text, reviewed_sha=reviewed_sha,
                    ))
            continue
        if _leg_blocks(leg.text):
            findings.append(ReviewFinding(
                code="panel_block",
                reason=f"panel leg {leg.leg} raised a blocking concern",
                severity="block",
                blocker_class="review_gate_block",
                # #80: the actual blocking review text, not just the generic reason.
                body=leg.text,
                reviewed_sha=reviewed_sha,
            ))
        else:
            # A "nit" is non-blocking; recorded at `warn` severity (the rigor-v1
            # model has no separate nit literal — block vs not-block).
            findings.append(ReviewFinding(
                code="panel_nit",
                reason=f"panel leg {leg.leg} reviewed with non-blocking notes",
                severity="warn",
            ))
    return tuple(findings)


def _block_result(
    reason: str,
    code: str,
    detail: str,
    *,
    extra_findings: tuple[ReviewFinding, ...] = (),
) -> GateResult:
    """A fail-closed governed result: held (not promoted), non-degraded block.

    ``extra_findings`` (agent-harness#906) carries the per-leg diagnostics behind a
    structural hold so the reason each leg was unusable survives. ``panel`` stays
    ``None`` on purpose: ``run_governed_premerge_loop``'s reviewer-floor guard keys on
    ``gate.panel``, and attaching a zero-usable panel here would relabel the hold
    ``below_reviewer_floor`` with the wrong remedy.
    """
    return GateResult(
        ran=True,
        promoted=False,
        degraded=False,
        reason=reason,
        findings=(ReviewFinding(
            code=code,
            reason=detail,
            severity="block",
            blocker_class="review_gate_block",
        ),) + tuple(extra_findings),
    )


def _author_provider_unknown_hold(lanes: Sequence[str]) -> GateResult:
    """agent-harness#2051: fail-closed hold for an author whose routed provider is unknown."""
    named = ", ".join(repr(lane) for lane in lanes)
    return _block_result(
        AUTHOR_PROVIDER_UNKNOWN,
        "governed_author_provider_unknown",
        (
            f"governed mode cannot establish reviewer≠author: the phase was authored "
            f"through routed executor lane(s) {named}, and the provider the router "
            f"selected was not recorded for every dispatch. A router label is not a "
            f"vendor, so no reviewer is provably a different vendor. Missing evidence: "
            f"a {ROUTED_PROVIDER_EVENT_KEY!r} value (for example 'openai', 'anthropic', "
            f"'google' or 'xai', or a concrete model id) on each of that lane's dispatch "
            f"events, top-level or under 'metadata'. Record it, or author the phase "
            f"with a native executor; holding (non-human)"
        ),
    )


def governed_planning_gate(
    *,
    artifact: str,
    author_executor: str | None = None,
    author_vendors: Iterable[str] | None = None,
    run_mode: str,
    available_legs: Sequence[str] | None = None,
    invoke: Callable[..., PanelResult] = invoke_panel,
    spawn=None,
    repo_dir=None,
    max_concurrency: int | None = None,
    reviewed_sha: str | None = None,
) -> GateResult:
    """Evaluate a governed gate (plan-stage or pre-merge).

    AUTONOMOUS SHORT-CIRCUIT: when `run_mode != "governed"` this returns BEFORE
    selecting a pool or touching `invoke` — the panel is never spawned. This is
    the zero-panel-call guarantee for the default path.

    FAIL-CLOSED (governed is the opt-in enforcement mode): if there is no reviewer
    disjoint from the author vendor(s), or every selected leg is unusable / non-
    conforming, the gate HOLDS (non-human ``review_gate_block``) rather than
    advisory-passing a review that never really happened (advisor-panel
    reconciliation, verified — the prior advisory-pass was a fail-open).

    ``reviewed_sha`` (#88): the exact commit under review — stamped onto every
    emitted finding so a consumer can bind the verdict to that commit
    (``closeout_validators.verdict_binds_to``) and reject a stale verdict.
    """
    if run_mode != "governed":
        return GateResult(ran=False, promoted=True)

    if author_vendors is not None:
        authors = frozenset(v for v in author_vendors if v)
    else:
        authors = frozenset({author_vendor_for_executor(author_executor or "")} - {""})
    evidenced_authors = authors  # keeps the routed-provider evidence for the pool check
    authors, unresolved_routed = _split_author_evidence(authors)
    if unresolved_routed:
        return _author_provider_unknown_hold(unresolved_routed)
    if not authors:
        # Unknown author → CANNOT establish reviewer≠author. Fail closed (CR
        # finding): an empty author set otherwise excluded nothing and ran the
        # FULL panel including the author's own vendor (a silent self-review).
        return _block_result(
            "unknown_author",
            "governed_unknown_author",
            "governed mode could not determine the authoring vendor(s) for "
            "reviewer≠author exclusion; holding (non-human) rather than risk a "
            "self-review",
        )
    legs = tuple(available_legs) if available_legs is not None else available_panel_legs()
    pool, degraded_reason = select_reviewer_pool(evidenced_authors, legs)
    if not pool:
        return _block_result(
            degraded_reason or "no_disjoint_reviewer",
            "governed_no_disjoint_reviewer",
            (
                f"governed mode requires a reviewer disjoint from author vendor(s) "
                f"{sorted(authors)} but none is available ({degraded_reason}); "
                f"holding (non-human). Authenticate or install at least one available "
                f"non-author panel leg; the Claude leg can satisfy this when its "
                f"local Claude Code subscription route is available."
            ),
        )

    invoke_kwargs = {"spawn": spawn}
    if repo_dir is not None:
        invoke_kwargs["repo_dir"] = repo_dir
    # Parallel by default; a caller can force sequential (max_concurrency=1). Passed
    # ONLY when set so a custom ``invoke`` with a strict signature stays unaffected
    # (byte-neutral for the default governed path).
    if max_concurrency is not None:
        invoke_kwargs["max_concurrency"] = max_concurrency
    panel = invoke(artifact, pool, **invoke_kwargs)
    return _gate_result_from_panel(panel, reviewed_sha=reviewed_sha, artifact=artifact)


def _gate_result_from_panel(
    panel: PanelResult, *, reviewed_sha: str | None, artifact: str | None = None,
    falsifier_runs: Mapping[tuple[str, str], FalsifierRunBinding] | None = None,
    falsifier_policy: str = "optional",
) -> GateResult:
    if falsifier_runs is None:
        # Only governed_board_gate runs attachments and passes its results; any other
        # caller (the planning gate, a direct reduction) holds an attached leg.
        held = _foreign_falsifier_hold(
            panel, reviewed_sha=reviewed_sha, falsifier_policy=falsifier_policy,
        )
        if held is not None:
            return held
    findings = _findings_from_panel(
        panel, reviewed_sha=reviewed_sha, falsifier_runs=falsifier_runs,
        falsifier_policy=falsifier_policy,
    )
    # agent-harness#1076 D1: only a leg that counts toward landing is a review.
    # agent-harness#1204 (ii): and a seat that could not open a pointer brief's files is
    # not source-grounded, so it never counts either (its DISAGREE still blocks above).
    from .agy_qualification import counts_toward_landing, landing_findings
    from .seat_preflight import counts_as_grounded_vote
    findings += landing_findings(panel.legs, artifact=artifact, reviewed_sha=reviewed_sha)
    if not any(counts_as_grounded_vote(leg, counts_toward_landing) for leg in panel.legs):
        # Pool existed but no leg produced a usable, conforming review → the review
        # did not actually happen. Fail closed, never silent-pass. The per-leg
        # findings ride along (agent-harness#906) so the hold names each refusal.
        return _block_result(
            "no_usable_review",
            "governed_no_usable_review",
            f"no disjoint reviewer produced a usable verdict ({len(panel.legs)} leg(s) unusable); holding (non-human)",
            extra_findings=findings,
        )
    has_block = any(f.severity == "block" for f in findings)
    unresolved_prose_dissent = not has_block and any(
        leg.usable and _leg_blocks(leg.text) for leg in panel.legs
    )
    if unresolved_prose_dissent:
        has_block = True
    return GateResult(
        ran=True,
        promoted=not has_block,
        findings=findings,
        degraded=False,
        reason="unresolved_prose_dissent" if unresolved_prose_dissent else None,
        panel=panel,
    )


_UNSET: object = object()  # "no digest bound" — distinct from any token value


def _pi_brief_pinned(brief_ref: str) -> bool:
    from .panel_invoker import _brief_pinned

    return _brief_pinned(brief_ref)


def governed_board_gate(
    *,
    artifact: str,
    author_executor: str | None = None,
    author_vendors: Iterable[str] | None = None,
    run_mode: str,
    available_legs: Sequence[str] | None = None,
    spawn=None,
    repo_dir=None,
    max_concurrency: int | None = None,
    reviewed_sha: str | None = None,
    canonical_repo_authority: "Path | str | None" = None,
    brief_ref: str | None = None,
    compose: Callable[[], object] | None = None,
    invoke: Callable[..., PanelResult] | None = None,
    native_leg_fills: Sequence[object] | None = None,
    emit_native_request: bool = False,
    native_fill_dir: "Path | str | None" = None,
    monitoring_policy: str = "bounded",
    falsifier_policy: str = "optional",
    pointer_brief: bool = False,
) -> "GateResult | dict[str, object]":
    """A governed gate backed by the broker-AUTHORIZED review board (agent-harness#906).

    ``monitoring_policy="heartbeat_only"`` (agent-harness#906, ``run-train
    --monitoring-policy``) runs the review the way ``advisor-board --monitoring-policy
    heartbeat_only`` does: the frozen default four-vendor board (any other composition is
    refused, even from an injected ``compose``), no model deadline, and no native host seat.
    It is checked here, before minting or any launch, and forwarded to both the
    authorization and ``invoke_board``, which refuse a mismatch between the two.

    REVIEWTRUTH early slice (EC-REVIEWTRUTH-14, plan agent-harness#918): ``emit_native_request``
    performs the same composition, author exclusion, floor and staging the invoke arm will
    redo, writes ``request.json`` / ``artifact.md`` / ``instructions.md`` under
    ``native_fill_dir`` (or a caller-owned scratch) and returns WITHOUT minting an
    authorization or invoking any seat. ``native_leg_fills`` are preflighted against the
    staged artifact, the resolved brief and the composed board BEFORE any launch (typed
    refusal, zero launches) and then handed to ``invoke_board`` to be bound onto the deferred
    seat after every seat has returned and before the president rules.

    Same ``GateResult`` contract and same keyword surface as ``governed_planning_gate``
    (``run_governed_premerge_loop`` forwards ``available_legs``/``spawn``/``repo_dir``/
    ``max_concurrency`` unconditionally), but the review is dispatched through
    ``invoke_board`` with the typed HARDEN isolation authorization the review-mode
    launch boundary requires -- the sequence the ``advisor-board`` CLI runs
    (``cli.py``), verbatim and tierless:

    composition authority -> ``compose_review_board()`` -> clear -> drop author-vendor
    seats -> composition floor -> bind the instruction digest -> mint the isolation
    authorization over the EXACT artifact bytes staged for the invoker -> ``invoke_board``
    with a throwaway scratch ``repo_dir`` -> reset the digest on every exit.

    Never passes ``landing_tier``/``president_invoke``/``mode``: ``invoke_board`` decides
    the authority switch over ``repo_dir`` (scratch here, exactly as the CLI), so a
    tierless call is never refused, while forcing a tier onto a live-composed board
    would demand seats the composition may have backfilled (board PR #913 r1).
    ``spawn`` is forwarded as received: production passes ``None``; a hermetic test
    passes a callback that the invoker accepts only under the sanctioned
    factory-replacement seam. The backing factory is resolved DYNAMICALLY at call time
    for the same reason. ``available_legs`` is accepted for the loop's contract and
    ignored: composition is the board's, not a leg list. Nothing here constructs a
    leg authorization, a lease, a claim, or the seal.
    """
    import shutil
    import subprocess
    import tempfile
    from dataclasses import replace as _replace

    if run_mode != "governed":
        return GateResult(ran=False, promoted=True)
    if falsifier_policy not in ("optional", "required"):
        return _block_result(
            "invalid_falsifier_policy", "governed_invalid_falsifier_policy",
            f"unsupported falsifier policy {falsifier_policy!r}; holding (non-human)",
        )
    if author_vendors is not None:
        authors = frozenset(v for v in author_vendors if v)
    else:
        authors = frozenset({author_vendor_for_executor(author_executor or "")} - {""})
    authors, unresolved_routed = _split_author_evidence(authors)
    if unresolved_routed:
        return _author_provider_unknown_hold(unresolved_routed)
    if not authors:
        return _block_result(
            "unknown_author",
            "governed_unknown_author",
            "governed mode could not determine the authoring vendor(s) for "
            "reviewer≠author exclusion; holding (non-human) rather than risk a "
            "self-review",
        )
    if canonical_repo_authority is None:
        return _block_result(
            "review_isolation_unavailable",
            "governed_board_no_canonical_authority",
            "authorized train review requires a canonical repository authority "
            "(the coordinator's git toplevel or the first node's workspace); none was "
            "resolved; holding (non-human)",
        )
    if brief_ref is not None and not _pi_brief_pinned(brief_ref):
        # agent-harness#802: a governed gate is a landing path. It resolves its brief ONCE,
        # holds an advisory contract before composition, minting or any launch, and runs on
        # that exact text: every later resolution in this call, the invoker's included,
        # returns the pinned bytes.
        from .advisor_board.advisory_contract import AdvisoryLandingRefused
        from .panel_invoker import _pin_landing_brief, _unpin_brief

        call = {name: value for name, value in locals().items() if name in _GOVERNED_BOARD_GATE_PARAMS}
        try:
            pin_token = _pin_landing_brief("review", brief_ref)
        except AdvisoryLandingRefused as exc:
            return _block_result(
                "advisory_not_landing_evidence", exc.code,
                f"{exc}; holding (non-human)",
            )
        try:
            return _GOVERNED_BOARD_GATE(**call)
        finally:
            _unpin_brief(pin_token)
    heartbeat_only = monitoring_policy == "heartbeat_only"
    if monitoring_policy not in ("bounded", "heartbeat_only"):
        return _block_result(
            "review_isolation_unavailable", "governed_board_monitoring_policy_refused",
            f"review monitoring policy {monitoring_policy!r} is not supported; holding (non-human)",
        )
    if heartbeat_only and (native_leg_fills or emit_native_request):
        # CONTRACTS.md, review monitoring policy v1: heartbeat-only has no native host seat.
        return _block_result(
            "review_isolation_unavailable", "governed_board_monitoring_policy_refused",
            "review_monitoring_unsupported_route:native_fill: heartbeat_only review has no "
            "native host seat; holding (non-human)",
        )
    from . import panel_invoker as _pi
    from .advisor_board import backing as _backing
    from .advisor_board.composition import FLOOR_SEATS, compose_review_board
    from .advisor_board.fixtures import DEFAULT_BOARD

    # heartbeat_only seats the frozen default board, as the advisor-board CLI does: an
    # unavailable vendor then fails its own seat instead of being silently backfilled.
    compose_fn = compose if compose is not None else (
        (lambda: DEFAULT_BOARD) if heartbeat_only else compose_review_board
    )
    try:
        _backing.prepare_review_composition_authorization()
        try:
            board = compose_fn()
        finally:
            _backing.clear_review_composition_authorization()
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as exc:
        return _block_result(
            "review_isolation_unavailable",
            "governed_board_composition_unavailable",
            f"review board composition unavailable: {exc}; holding (non-human)",
        )
    # agent-harness#1431 / agent-harness#1523: a seat composition left out is never silent.
    # Filter author-vendor seats before rendering exclusions so a hold or finding never
    # claims an excluded seat was "replaced by" a backfilled seat the gate just removed.
    from .advisor_board.composition import composition_exclusions

    # agent-harness#2051: a seat is independent only on positive evidence. It is dropped
    # when its lane OR its model-first vendor family is an author (the same vendor
    # reached through another route), and when it sits on a routed lane whose model
    # does not name a vendor (unknown reviewer provider).
    def _seat_not_independent(seat: object) -> bool:
        harness = getattr(seat, "harness", None)
        if harness in authors:
            return True
        family = reviewer_vendor_family(harness, getattr(seat, "model", ""))
        return not family or family in authors

    seats = tuple(s for s in board.seats if not _seat_not_independent(s))
    dropped = tuple(s for s in board.seats if _seat_not_independent(s))
    dropped_keys = {getattr(s, "seat_key", None) for s in dropped}
    unavailable = tuple(
        replace(item, replaced_by=None)
        if item.replaced_by is not None and item.replaced_by in dropped_keys
        else item
        for item in composition_exclusions(board)
    )
    for item in unavailable:
        print(f"governed board: composition: {item.render()}", file=sys.stderr)
    composition_findings = tuple(
        ReviewFinding(code=item.code, reason=f"board composition: {item.render()}",
                      severity="warn", reviewed_sha=reviewed_sha)
        for item in unavailable)
    if len(seats) < FLOOR_SEATS:
        composed = sorted({getattr(s, "harness", "?") for s in seats})
        excluded = sorted({getattr(s, "harness", "?") for s in dropped})
        why_missing = "".join(f" {item.render()}." for item in unavailable)
        return _block_result(
            "below_reviewer_floor" if seats else "no_disjoint_reviewer",
            "governed_board_below_floor",
            (
                f"authorized review board composed {len(seats)} seat(s) {composed} "
                f"disjoint from author vendor(s) {sorted(authors)} (excluded {excluded}); "
                f"the composition floor is {FLOOR_SEATS}. Authenticate or install the "
                f"missing vendor CLIs;{why_missing} holding (non-human)"
            ),
            extra_findings=composition_findings,
        )
    if dropped:
        board = _replace(board, seats=seats)
    if heartbeat_only:
        if board != DEFAULT_BOARD:
            # Frozen composition, whatever produced it: an injected composer or author
            # exclusion that changes the seats is refused, never reviewed (agent-harness#1061 r1).
            return _block_result(
                "review_isolation_unavailable", "governed_board_monitoring_policy_refused",
                "heartbeat_only review requires the frozen four-vendor default board; "
                f"composed {sorted(getattr(s, 'harness', '?') for s in board.seats)}; holding (non-human)",
            )
        try:
            _backing.resolve_review_monitoring_policy(monitoring_policy, board)
            _pi._preflight_gemini_heartbeat(board, monitoring_policy)
        except (OSError, ValueError) as exc:
            return _block_result(
                "review_isolation_unavailable", "governed_board_monitoring_policy_refused",
                f"review monitoring policy refused before any launch: {exc}; holding (non-human)",
            )
    policy_kwargs: dict[str, object] = {"monitoring_policy": monitoring_policy} if heartbeat_only else {}
    invoke_fn = invoke if invoke is not None else _pi.invoke_board
    from .advisor_board.composition import composition_digest

    if artifact.startswith("# Train review packet v1\n"):
        try:
            from .train_review_packet import preflight_packet
            preflight_packet(artifact, instructions=_pi._resolve_brief("review", brief_ref), board=board)
        except (OSError, UnicodeError, ValueError) as exc:
            return _block_result(
                "review_isolation_unavailable", "governed_board_packet_preflight_failed",
                f"review packet transport preflight failed: {exc}; holding (non-human)",
            )

    if emit_native_request:
        # Emit arm: no authorization, no seat, no digest binding beyond the read-back bytes.
        from .seat_host_namespace import operator_private_dir, write_private_atomic
        from .seat_jail import SeatSandboxRefused

        try:
            from .run_scratch import run_tmp_dir_str

            brief_text = _pi._resolve_brief("review", brief_ref)
            out_root = (
                Path(native_fill_dir)
                if native_fill_dir is not None
                else Path(tempfile.mkdtemp(prefix="native-fill-", dir=run_tmp_dir_str()))
            ).resolve()
            payload = _pi.native_fill_request_payload(board, artifact, brief_ref=brief_ref)
            out_dir = operator_private_dir(
                "native_fill", base=out_root / "native-fill" / str(payload["request_id"]),
            )
            artifact_path = out_dir / _pi.NATIVE_FILL_ARTIFACT_FILE
            write_private_atomic(
                out_dir, _pi.NATIVE_FILL_ARTIFACT_FILE, artifact.encode("utf-8"),
            )
            # Digest the READ-BACK text (universal newlines), exactly as the invoke arm stages it.
            payload["artifact_sha256"] = _pi.content_sha256(artifact_path.read_text(encoding="utf-8"))
            instructions_path = out_dir / _pi.NATIVE_FILL_INSTRUCTIONS_FILE
            write_private_atomic(
                out_dir, _pi.NATIVE_FILL_INSTRUCTIONS_FILE, brief_text.encode("utf-8"),
            )
            payload["artifact_path"] = str(artifact_path)
            payload["instructions_path"] = str(instructions_path)
            payload["composition_excluded"] = [item.as_json() for item in unavailable]
            request_path = out_dir / _pi.NATIVE_FILL_REQUEST_FILE
            write_private_atomic(
                out_dir,
                _pi.NATIVE_FILL_REQUEST_FILE,
                (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )
            payload["request_path"] = str(request_path)
        except (OSError, UnicodeError, ValueError, SeatSandboxRefused) as exc:
            return _block_result(
                "native_fill_request_unavailable",
                "governed_board_native_fill_request_unavailable",
                f"native fill request could not be emitted: {exc}; holding (non-human)",
            )
        # The emit arm's result is the request envelope itself (a Mapping); ``GateResult``
        # gains nothing (plan r8). Callers branch on ``emit_native_request``.
        return payload
    # Board r1 (agent-harness#914, codex): brief resolution, scratch allocation and the
    # digest binding are PREPARATION and can fail like everything after them — an
    # unreadable brief, a full tmpdir, a refused digest. They run inside the same
    # guarded scope so every failure holds as ``review_isolation_unavailable`` and the
    # ``finally`` undoes exactly what was set up (a digest bound without a scratch, a
    # scratch allocated without a digest).
    scratch: Path | None = None
    token: object = _UNSET
    published_preflight: list = []

    def _publish_governed_preflight(notices) -> None:
        # agent-harness#1204 / #1216: called by the invoker BEFORE any seat launches.
        published_preflight.extend(notices)
        for notice in notices:
            print(f"governed board: preflight: {notice.render()}", file=sys.stderr)
    try:
        from .run_scratch import run_tmp_dir_str

        brief_text = _pi._resolve_brief("review", brief_ref)
        scratch = Path(tempfile.mkdtemp(prefix="train-review-", dir=run_tmp_dir_str()))
        token = _backing.set_review_instruction_digest(brief_text)
        provider_scratch = scratch / "provider"
        provider_scratch.mkdir()
        artifact_path = scratch / "train-review-bundle.md"
        artifact_path.write_text(artifact, encoding="utf-8")
        # Mint over the READ-BACK staged text, as the CLI does: ``invoke_board`` resolves
        # ``artifact_ref`` through ``read_text`` (universal newlines), so minting over the
        # in-memory string would diverge on any CR and fail closed for no reason (board
        # r1, agent-harness#914, claude). This is the "exact staged bytes" promise.
        staged_artifact = artifact_path.read_text(encoding="utf-8")
        if native_leg_fills:
            # D2 refusal timing: preflight BEFORE minting or launching anything.
            refusal = _pi.preflight_native_leg_fills(
                board, tuple(native_leg_fills),
                artifact_sha256=_pi.content_sha256(staged_artifact),
                brief_sha256=_pi.content_sha256(brief_text),
                composition_sha256=composition_digest(board),
            )
            if refusal is not None:
                return _block_result(
                    "native_fill_refused", refusal.reason,
                    f"native fill refused before any reviewer launch: {refusal.detail} (seat {refusal.seat_key}); holding (non-human)",
                )
        # Dynamic lookup on purpose: the sanctioned hermetic seam replaces this factory
        # and requires the invoker's own lookup to return the identical object.
        authorization = _backing.prepare_review_isolation_authorization(
            board,
            staged_artifact,
            mode="review",
            canonical_repo_authority=canonical_repo_authority,
            **policy_kwargs,
        )
        invoke_kwargs: dict[str, object] = {
            "repo_dir": provider_scratch,
            "artifact_ref": str(artifact_path),
            "review_authorization": authorization,
            "canonical_repo_authority": canonical_repo_authority,
            "spawn": spawn,
            **policy_kwargs,
        }
        if brief_ref is not None:
            invoke_kwargs["brief_ref"] = brief_ref
        if max_concurrency is not None:
            invoke_kwargs["max_concurrency"] = max_concurrency
        if native_leg_fills:
            invoke_kwargs["native_leg_fills"] = tuple(native_leg_fills)
        if pointer_brief:
            # agent-harness#1204: the invoker publishes the notices before any launch; the
            # gate prints them (an operator sees them before the seats run) and keeps them,
            # so a hold before any leg returns still carries them as findings.
            invoke_kwargs["pointer_brief"] = True
            invoke_kwargs["on_seat_preflight"] = _publish_governed_preflight
        panel = invoke_fn(board, staged_artifact, **invoke_kwargs)
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as exc:
        return _block_result(
            "review_isolation_unavailable",
            "governed_board_isolation_unavailable",
            f"review isolation unavailable: {exc}; holding (non-human)",
            extra_findings=_seat_preflight_findings(published_preflight, reviewed_sha),
        )
    finally:
        if token is not _UNSET:
            _backing.reset_review_instruction_digest(token)
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
    missing_preflight = _missing_published_preflight_findings(
        panel, published_preflight, reviewed_sha,
    )
    held = _foreign_falsifier_hold(
        panel, reviewed_sha=reviewed_sha, falsifier_policy=falsifier_policy,
    )
    if held is not None:
        if missing_preflight:
            held = replace(held, findings=(*held.findings, *missing_preflight))
        return held
    attachments = []
    invalid: list[tuple[str, ValueError]] = []
    for leg in panel.legs:
        if not leg.usable:
            continue
        try:
            attachment = _pi.parse_finding_falsifiers(leg.text)
        except ValueError as exc:
            invalid.append((leg.seat_key or leg.leg, exc))
            continue
        if attachment.falsifiers:
            _pi.attach_finding_falsifiers(leg, attachment)
            attachments.append((leg, attachment))
    if invalid:
        seat_key, exc = invalid[0]
        return _block_result(
            "invalid_falsifier", "governed_invalid_falsifier",
            f"seat {seat_key} supplied an invalid falsifier: {exc}; holding (non-human)",
            extra_findings=(
                *_findings_from_panel(
                    panel, reviewed_sha=reviewed_sha, falsifier_policy=falsifier_policy,
                ),
                *missing_preflight,
            ),
        )
    per_seat_exceeded = tuple(leg.seat_key or leg.leg for leg, attachment in attachments
                              if len(attachment.falsifiers) > 4)
    if (per_seat_exceeded
            or sum(len(attachment.falsifiers) for _, attachment in attachments) > 12):
        involved_seats = per_seat_exceeded or tuple(leg.seat_key or leg.leg
                                                    for leg, _ in attachments)
        return _block_result(
            "falsifier_count_exceeded", "governed_falsifier_count_exceeded",
            f"falsifier count exceeds four per seat or twelve per board "
            f"(seats: {', '.join(involved_seats)}); holding (non-human)",
            extra_findings=(
                *_findings_from_panel(
                    panel, reviewed_sha=reviewed_sha, falsifier_policy=falsifier_policy,
                ),
                *missing_preflight,
            ),
        )
    falsifier_runs: dict[tuple[str, str], FalsifierRunBinding] = {}
    if reviewed_sha is not None:
        for leg, attachment in attachments:
            for item in attachment.falsifiers:
                authorization = None
                try:
                    authorization = _backing.prepare_falsifier_isolation_authorization(
                        repo=Path(canonical_repo_authority), reviewed_sha=reviewed_sha,
                    )
                    result = run_finding_falsifier(
                        falsifier=item, seat_key=leg.seat_key or leg.leg,
                        authorization=authorization, repo=Path(canonical_repo_authority),
                        wall_clock_s=30.0, output_cap_bytes=65536,
                    )
                    digest = sha256(json.dumps(
                        result.record, sort_keys=True, separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode("utf-8")).hexdigest()
                    key = (leg.seat_key or leg.leg, item.finding_id)
                    falsifier_runs[key] = FalsifierRunBinding(
                        seat_key=key[0], finding_id=key[1], reviewed_sha=reviewed_sha,
                        result=result, record_digest=digest,
                    )
                except (OSError, ValueError, TypeError, RecursionError,
                        RuntimeError, subprocess.SubprocessError):
                    # An unrecorded or failed operation stays an unresolved receipt.
                    pass
                finally:
                    if authorization is not None:
                        _backing.close_falsifier_isolation_authorization(authorization)
    result = _gate_result_from_panel(
        panel, reviewed_sha=reviewed_sha, artifact=staged_artifact,
        falsifier_runs=falsifier_runs, falsifier_policy=falsifier_policy,
    )
    if missing_preflight:
        result = replace(result, findings=(*result.findings, *missing_preflight))
    if composition_findings:
        result = replace(result, findings=(*result.findings, *composition_findings))
    return result


# agent-harness#802: the landing-brief pin re-enters the real gate with the same arguments.
_GOVERNED_BOARD_GATE = governed_board_gate
_GOVERNED_BOARD_GATE_PARAMS = frozenset(
    governed_board_gate.__code__.co_varnames[
        : governed_board_gate.__code__.co_argcount + governed_board_gate.__code__.co_kwonlyargcount
    ]
)

