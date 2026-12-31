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

import contextlib
import contextvars
import json
import os
import re
import sys
from hashlib import sha256
from dataclasses import dataclass
from dataclasses import replace
from typing import Callable, Iterable, Iterator, Mapping, Sequence

from .advisor_board.schema import vendor_family, vendor_of_harness, vendor_of_model
from .capability_registry import provider_policy_capabilities
from .closeout_validators import ReviewFinding
from .models import ROUTED_EXECUTORS, ROUTED_PROVIDER_EVENT_KEY, ROUTED_PROVIDER_REQUIRED_EVENT_KEY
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
# vendor, carried by the typed ``AuthorVendors`` below and never by strings in a set.
ROUTED_EXECUTOR_LANES: frozenset[str] = frozenset(ROUTED_EXECUTORS)
# OpenCode is native to no vendor either: it runs the model the run selects. Its vendor is
# read from the recorded model (``_dispatch_model_vendors``), never from its name or from
# the shipped default model.
MODEL_VENDOR_EXECUTORS: frozenset[str] = frozenset({"opencode"})
# Agy (the Gemini executor) passes a model name that is not a Gemini name on unchanged, and
# it serves models of other vendors too. With no name it runs its own Gemini default, so its
# vendor is Gemini unless the recorded model says otherwise (``_executor_model_vendors``).
_AGY_EXECUTOR = "gemini"
# The launch-policy key a work-unit launch records the model of its built launch spec under.
# ``model`` in a policy is only the phase's selection, which may belong to another executor.
LAUNCHED_MODEL_POLICY_KEY = "launched_model"
AUTHOR_PROVIDER_UNKNOWN = "author_provider_unknown"
REVIEWER_PROVIDER_UNKNOWN = "reviewer_provider_unknown"
AUTHOR_PROVIDER_OVERLAP = "governed_author_provider_overlap"
NATIVE_VENDOR_FAMILIES: frozenset[str] = frozenset({"codex", "claude", "gemini", "grok"})

# Vendor names and model-family words -> vendor family. The first four groups are the
# native review legs. The rest are recognised vendors with no native leg: each is a family
# of its own, so it overlaps none of the native legs. Hosts and routers (openrouter,
# azure, bedrock, vertex, github-copilot, together) name no vendor and resolve nothing.
_VENDOR_NAMES: dict[str, str] = {
    "openai": "codex", "codex": "codex", "gpt": "codex", "chatgpt": "codex",
    "o1": "codex", "o3": "codex", "o4": "codex",
    "anthropic": "claude", "claude": "claude", "opus": "claude", "sonnet": "claude",
    "haiku": "claude", "fable": "claude",
    "google": "gemini", "gemini": "gemini", "gemma": "gemini",
    "xai": "grok", "x-ai": "grok", "grok": "grok",
    "deepseek": "deepseek",
    "mistral": "mistral", "mistralai": "mistral", "codestral": "mistral", "devstral": "mistral",
    "qwen": "qwen", "qwq": "qwen", "alibaba": "qwen",
    "moonshot": "moonshot", "moonshotai": "moonshot", "kimi": "moonshot",
    "zhipu": "zhipu", "z-ai": "zhipu", "glm": "zhipu",
    "meta": "meta", "meta-llama": "meta", "llama": "meta",
    "minimax": "minimax",
}
# A provider record is a route of segments separated by ``/`` (route) or ``:``/``@``
# (model suffixes such as ``:free`` or ``@20250514``). Each segment is ASCII words joined
# by ``.``, ``_`` or ``-``.
_PROVIDER_SEPARATORS = re.compile(r"[/:@]")
_PROVIDER_SEGMENT = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_PROVIDER_WORD_SPLIT = re.compile(r"[._-]")
_ROUTING_DIRECTIVES = frozenset({"auto"})
_VENDOR_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = tuple(
    (tuple(alias.split("-")), family) for alias, family in _VENDOR_NAMES.items()
)


def _segment_vendors(words: Sequence[str]) -> set[str]:
    """Vendor families named in one segment: an alias matches whole words (a hyphenated
    alias such as ``x-ai`` matches consecutive words), and a one-word alias also matches
    a word with a version number appended (``qwen3``, ``gpt5``)."""
    found: set[str] = set()
    for parts, family in _VENDOR_ALIASES:
        width = len(parts)
        for i in range(len(words) - width + 1):
            window = tuple(words[i:i + width])
            if window == parts or (width == 1 and words[i].rstrip("0123456789") == parts[0]):
                found.add(family)
                break
    return found


def routed_provider_vendors(provider: object) -> frozenset[str]:
    """Every vendor family a recorded routed provider (or routed model id) names; empty
    when the record is not a valid provider route or names no recognised vendor.

    The whole record is validated before any vendor match counts: it must be a string,
    ASCII after trimming outer whitespace (checked before lowercasing), and every
    segment must be non-empty words with no routing directive (``auto``). Each segment
    then resolves on its own and every vendor named counts: ``openrouter/openai/gpt-6``,
    ``azure/gpt-6`` and ``github-copilot/gpt-6`` are ``{"codex"}``;
    ``openai/claude-sonnet-5`` is ``{"codex", "claude"}``, so a prefix never outvotes
    the model part. A recognised vendor with no native leg (``deepseek``, ``mistral``,
    ``qwen`` ...) is its own family.
    """
    if not isinstance(provider, str):
        return frozenset()
    value = provider.strip()
    if not value or not value.isascii():
        return frozenset()
    segments = _PROVIDER_SEPARATORS.split(value.lower())
    if not all(_PROVIDER_SEGMENT.fullmatch(segment) for segment in segments):
        return frozenset()
    found: set[str] = set()
    for segment in segments:
        words = _PROVIDER_WORD_SPLIT.split(segment)
        if _ROUTING_DIRECTIVES.intersection(words):
            return frozenset()
        found |= _segment_vendors(words)
    return frozenset(found)


@dataclass(frozen=True)
class AuthorVendors:
    """Typed reviewer≠author evidence for a phase's authors (agent-harness#2051).

    ``vendors``: every vendor family the authors count as, plus each routed lane's own
    name, so the router's own review seat stays excluded.
    ``unresolved_lanes``: routed lanes with a dispatch that had to record its provider and
    did not, or whose record conflicts, and ``opencode`` or ``gemini`` when one of its launches records
    a model of no recognised vendor (for ``opencode`` also no model). The governed gates hold on these with
    ``author_provider_unknown``.
    ``overlap_lanes``: routed lanes with a dispatch written before the cutover marker
    (``routed_provider_required``) and no provider. That provider can never be recorded
    now, so it does not hold: it may be any vendor, the review runs with every available
    reviewer, and the verdict records the overlap (EC-ROUTE-4's reading) as a non-gating
    ``governed_author_provider_overlap`` finding.

    Iterating yields ``vendors`` (sorted), so a caller that only reads the vendor set keeps
    working. A plain vendor set carries no provider record: ``coerce_author_vendors`` makes
    every routed lane, and ``opencode``, in it unresolved.
    """

    vendors: frozenset[str] = frozenset()
    unresolved_lanes: frozenset[str] = frozenset()
    overlap_lanes: frozenset[str] = frozenset()

    def __iter__(self):
        return iter(sorted(self.vendors))

    def __contains__(self, vendor: object) -> bool:
        return vendor in self.vendors

    def __len__(self) -> int:
        return len(self.vendors)

    def union(self, *others: "AuthorVendors | Iterable[str]") -> "AuthorVendors":
        """Merge author evidence. A plain set merged in brings no provider record."""
        merged = (self, *(coerce_author_vendors(other) for other in others))
        return AuthorVendors(
            vendors=frozenset().union(*(m.vendors for m in merged)),
            unresolved_lanes=frozenset().union(*(m.unresolved_lanes for m in merged)),
            overlap_lanes=frozenset().union(*(m.overlap_lanes for m in merged)),
        )


def coerce_author_vendors(authors: "AuthorVendors | Iterable[str] | str | None") -> AuthorVendors:
    """``AuthorVendors`` as given; a vendor string or plain set becomes one whose routed
    lanes and OpenCode are unresolved, because a bare lane name records no provider and no
    model."""
    if isinstance(authors, AuthorVendors):
        return authors
    if authors is None:
        return AuthorVendors()
    if isinstance(authors, str):
        authors = (authors,)
    vendors = frozenset(str(a).lower() for a in authors if a)
    return AuthorVendors(
        vendors=vendors, unresolved_lanes=vendors & (ROUTED_EXECUTOR_LANES | MODEL_VENDOR_EXECUTORS),
    )


def gate_author_evidence(
    author_vendors: "AuthorVendors | Iterable[str] | None", author_executor: str | None,
) -> AuthorVendors:
    """The author evidence of a gate call: the recorded evidence when there is any, else the
    vendor of the named executor. OpenCode's name alone gives no vendor, so it is unresolved."""
    if author_vendors is not None:
        return coerce_author_vendors(author_vendors)
    executor = normalize_executor(author_executor)
    if executor in MODEL_VENDOR_EXECUTORS:
        return coerce_author_vendors(executor)
    return coerce_author_vendors(author_vendor_for_executor(author_executor or ""))


def _same_provider_record(first: object, second: object) -> bool:
    """Both copies are strings naming the same route (outer whitespace and ASCII case
    ignored)."""
    return (
        isinstance(first, str) and isinstance(second, str)
        and first.strip().isascii() and second.strip().isascii()
        and first.strip().lower() == second.strip().lower()
    )


def _routed_dispatch_evidence(event: Mapping[str, object]) -> tuple[str, frozenset[str]]:
    """``("resolved", vendors)``, ``("unresolved", {})`` or ``("overlap", {})`` for one
    routed-lane authoring dispatch.

    - A marker key whose value is not literal ``True`` is malformed: unresolved.
    - A ``metadata.routed_provider`` key (detected by presence, any value) must be a
      valid string equal to a top-level one; otherwise the record conflicts: unresolved.
    - A present top-level ``routed_provider`` must be a valid route naming a recognised
      vendor, marked or not; otherwise unresolved.
    - No record at all: unresolved when marked, an overlap when the marker is absent
      (the dispatch predates the contract and can never gain a record).
    """
    if ROUTED_PROVIDER_REQUIRED_EVENT_KEY in event and event[ROUTED_PROVIDER_REQUIRED_EVENT_KEY] is not True:
        return "unresolved", frozenset()
    has_record = ROUTED_PROVIDER_EVENT_KEY in event
    provider = event.get(ROUTED_PROVIDER_EVENT_KEY)
    metadata = event.get("metadata")
    if isinstance(metadata, Mapping) and ROUTED_PROVIDER_EVENT_KEY in metadata:
        if not has_record or not _same_provider_record(provider, metadata[ROUTED_PROVIDER_EVENT_KEY]):
            return "unresolved", frozenset()
    if has_record:
        families = routed_provider_vendors(provider)
        return ("resolved", families) if families else ("unresolved", frozenset())
    if event.get(ROUTED_PROVIDER_REQUIRED_EVENT_KEY) is True:
        return "unresolved", frozenset()
    return "overlap", frozenset()


def _work_unit_launch_policy(event: Mapping) -> Mapping | None:
    """The runner's launch policy on a work-unit LAUNCH record, or ``None`` for any other
    event. Closeout data and executor output never reach this field."""
    if (
        event.get("event_kind") != "work_unit"
        or event.get("event_type") != "launch"
        or event.get("source") != "work_unit_ledger"
    ):
        return None
    work_unit = event.get("work_unit")
    launch = work_unit.get("launch_metadata") if isinstance(work_unit, Mapping) else None
    policy = launch.get("policy") if isinstance(launch, Mapping) else None
    return policy if isinstance(policy, Mapping) else None


def launched_model_policy(spec: object) -> dict[str, str]:
    """The launch-policy entry naming the model a built launch spec launches; empty when the
    spec binds none. It comes from the spec, never from a selection or executor output."""
    model = getattr(spec, "selected_model", None)
    return {LAUNCHED_MODEL_POLICY_KEY: model} if isinstance(model, str) and model.strip() else {}


def _executor_model_vendors(executor: str, model: object) -> frozenset[str]:
    """Vendor families ``model`` names on an executor that runs models of several vendors;
    empty when it names none. The Gemini executor launches its Gemini default when no model
    is given. It knows short and display names (``pro``, ``Gemini 4 Argon (High)``), and the
    runtime's registered policy aliases (``phase-loop-execute-medium``) are Gemini settings."""
    families = routed_provider_vendors(model)
    if executor != _AGY_EXECUTOR:
        return families
    name = model.strip() if isinstance(model, str) else model
    if name in (None, "", *provider_policy_capabilities()[_AGY_EXECUTOR].model_aliases.values()):
        return frozenset({_AGY_EXECUTOR})
    named = vendor_of_model(model) if isinstance(model, str) else ""
    return families | ({named} if named else set())


def _dispatch_model_vendors(executor: str, event: Mapping[str, object]) -> frozenset[str]:
    """Vendor families of the model one OpenCode or Gemini dispatch ran; empty when a
    recorded model names no recognised vendor.

    A work-unit launch records it in its launch policy (``launched_model_policy``). Every
    other event records it as the top-level ``model``, and a launch also as
    ``selected_model`` of its launch metadata: each copy present must name a vendor, and
    every vendor named counts. The phase event beside a work-unit launch carries the run's
    own selection, which may belong to another executor: it records no launched model.
    """
    policy = _work_unit_launch_policy(event)
    if policy is not None:
        return _executor_model_vendors(executor, policy.get(LAUNCHED_MODEL_POLICY_KEY))
    metadata = event.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    models = [None if metadata.get("work_unit_mode") is True else event.get("model")]
    launch = metadata.get("launch")
    if isinstance(launch, Mapping) and launch.get("selected_model") is not None:
        models.append(launch["selected_model"])
    families = [_executor_model_vendors(executor, model) for model in models]
    return frozenset().union(*families) if all(families) else frozenset()


def legacy_work_unit_launch_executor(event: Mapping) -> str | None:
    """The runner-selected executor of a work-unit launch record written before launch
    records carried a top-level ``selected_executor``: read from the launch policy only."""
    if "selected_executor" in event:
        return None
    policy = _work_unit_launch_policy(event)
    executor = policy.get("executor") if policy is not None else None
    return executor.lower() if isinstance(executor, str) and executor.strip() else None


# --- governed executor choke point ---------------------------------------------------------
# agent-harness#2051, owner decision 2026-12-07: governed runs cannot select a routed
# executor (Pi) until its routed provider is recorded. No producer records it yet, so every
# such selection is refused where the executor is resolved, before any launch spec,
# launch.json, host request, journal or handoff exists. Autonomous runs are unchanged.
GOVERNED_EXECUTOR_REFUSAL = "governed_executor_unrecorded_provider"
GOVERNED_EXECUTOR_REMEDIATION = (
    "Use a native executor (codex, claude or gemini) for governed runs; autonomous runs "
    "may still use pi."
)


# A governed launch spec is pinned to the selected executor when it is built, so the
# ledger names the executor that launches; a builder that substitutes another is refused.
GOVERNED_EXECUTOR_SUBSTITUTED = "governed_executor_substituted"
GOVERNED_EXECUTOR_SUBSTITUTED_REMEDIATION = (
    "Keep the selected executor through spec building and host launch in governed runs; "
    "select the executor you want to launch instead."
)


@dataclass(frozen=True)
class GovernedExecutorRefusal:
    """Typed refusal of a governed run's executor: a routed executor
    (``GOVERNED_EXECUTOR_REFUSAL``), or a launch whose executor differs from the selected
    one (``GOVERNED_EXECUTOR_SUBSTITUTED``, with ``expected``)."""

    executor: str
    reason: str = GOVERNED_EXECUTOR_REFUSAL
    remediation: str = GOVERNED_EXECUTOR_REMEDIATION
    expected: str | None = None

    @property
    def summary(self) -> str:
        if self.reason == GOVERNED_EXECUTOR_SUBSTITUTED:
            return (
                f"{self.reason}: the governed run selected the {self.expected!r} executor but "
                f"its launch would use {self.executor!r}, which the ledger would not name as "
                f"the author. {self.remediation}"
            )
        return (
            f"{self.reason}: governed runs cannot use the {self.executor!r} executor until "
            f"its routed provider is recorded, and no producer records it yet. "
            f"{self.remediation}"
        )

    def to_json(self) -> dict[str, str]:
        payload = {"reason": self.reason, "executor": self.executor,
                   "remediation": self.remediation, "summary": self.summary}
        if self.expected is not None:
            payload["expected"] = self.expected
        return payload


class GovernedExecutorRefused(ValueError):
    """Raised where a caller has no blocked result to return (``resume_work_units``) and by
    the launch boundaries (``require_executor_allowed``). ``boundary`` names the boundary
    that raised it, when one did."""

    def __init__(self, refusal: GovernedExecutorRefusal, *, boundary: str | None = None) -> None:
        super().__init__(refusal.summary if boundary is None else f"{refusal.summary} (at {boundary})")
        self.refusal = refusal
        self.boundary = boundary


class GovernedLaunchSpecContractError(ValueError):
    """A registered builder returned something other than the native ``LaunchSpec`` itself
    (an opaque result or a subclass) for a governed build: a builder contract error, raised
    after the executor pin so a routed, substituted or missing executor keeps its typed
    refusal. It propagates to the caller; it is never a worktree or recovery failure."""


# The effective run mode of the run that is executing, set by ``run_loop`` and the
# standalone lane and resume APIs for their whole call. The launch boundaries read it.
_ACTIVE_RUN_MODE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "phase_loop_active_run_mode", default=None
)


@contextlib.contextmanager
def run_mode_scope(run_mode: str) -> Iterator[None]:
    """Mark the enclosed calls as part of a run in ``run_mode`` (thread-local; a worker
    thread inherits it only through ``contextvars.copy_context``)."""
    if run_mode not in RUN_MODES:
        raise ValueError(f"invalid run mode: {run_mode!r}")
    token = _ACTIVE_RUN_MODE.set(run_mode)
    try:
        yield
    finally:
        _ACTIVE_RUN_MODE.reset(token)


def active_run_mode() -> str | None:
    """The run mode of the enclosing ``run_mode_scope``, or ``None`` outside a run."""
    return _ACTIVE_RUN_MODE.get()


def require_executor_allowed(executor: object, *, boundary: str, run_mode: str | None = None) -> None:
    """Runtime check at a launch boundary (host request, launch spec, launch artifacts,
    launcher, work-unit launch, lane placement): raise ``GovernedExecutorRefused`` when the
    effective mode (``run_mode``, else the enclosing ``run_mode_scope``) is governed and
    ``executor`` is routed. The runner refuses earlier, where the executor is resolved,
    and writes a typed blocked result; this check holds whatever path reaches the boundary."""
    mode = run_mode if run_mode is not None else _ACTIVE_RUN_MODE.get()
    refusal = governed_executor_refusal(executor, run_mode=mode)
    if refusal is not None:
        raise GovernedExecutorRefused(refusal, boundary=boundary)


def governed_executor_pin_refusal(executor: object, *, expected: object, run_mode: str | None) -> GovernedExecutorRefusal | None:
    """The executor pin for what a governed run actually launches: a routed executor is
    refused first (``GOVERNED_EXECUTOR_REFUSAL``), then any executor other than the selected
    native one (``GOVERNED_EXECUTOR_SUBSTITUTED``). Autonomous runs are not pinned."""
    if run_mode != "governed":
        return None
    if (refusal := governed_executor_refusal(executor, run_mode=run_mode)) is not None:
        return refusal
    actual, selected = normalize_executor(executor), normalize_executor(expected)
    if actual == selected:
        return None
    return GovernedExecutorRefusal(
        executor=actual, reason=GOVERNED_EXECUTOR_SUBSTITUTED,
        remediation=GOVERNED_EXECUTOR_SUBSTITUTED_REMEDIATION, expected=selected,
    )


def require_executor_pinned(executor: object, *, expected: object, boundary: str, run_mode: str | None = None) -> None:
    """``require_executor_allowed`` plus the pin: inside a governed run (``run_mode``, else
    the enclosing scope) the executor must be the selected ``expected`` one."""
    mode = run_mode if run_mode is not None else _ACTIVE_RUN_MODE.get()
    refusal = governed_executor_pin_refusal(executor, expected=expected, run_mode=mode)
    if refusal is not None:
        raise GovernedExecutorRefused(refusal, boundary=boundary)


def checked_run_mode(run_mode: str | None, env: Mapping[str, str] | None = None) -> str:
    """Effective mode for an API whose ``run_mode`` is optional. Precedence: an explicit
    value, which must name a known mode (``ValueError`` otherwise, never a silent fallback);
    then the enclosing run's mode (``active_run_mode``), so a call made inside a governed
    run stays governed; then ``PHASE_LOOP_RUN_MODE`` (``resolve_run_mode``); then the
    autonomous default."""
    if run_mode is None:
        enclosing = active_run_mode()
        if enclosing is not None:
            return enclosing
        return resolve_run_mode(os.environ if env is None else env)
    value = str(run_mode).strip().lower()
    if value not in RUN_MODES:
        raise ValueError(f"invalid run mode: {run_mode!r}")
    return value


def normalize_executor(executor: object) -> str:
    """The one executor normalisation the governed resolver and the launch boundaries use:
    the value as text, whitespace-stripped and lower-cased (``None`` is ``""``)."""
    return str(executor if executor is not None else "").strip().lower()


def governed_executor_refusal(executor: object, *, run_mode: str | None) -> GovernedExecutorRefusal | None:
    """The one resolver every executor and lane-executor selection for a run goes through.
    Returns a typed refusal when a governed run selects a routed executor, else ``None``.
    The executor is compared after ``normalize_executor`` (``"PI"`` and ``" pi "`` are Pi)."""
    if run_mode != "governed":
        return None
    normalized = normalize_executor(executor)
    if author_vendor_for_executor(normalized) not in ROUTED_EXECUTOR_LANES:
        return None
    return GovernedExecutorRefusal(executor=normalized)


def author_vendors_for_dispatch_events(events: Iterable[object]) -> AuthorVendors:
    """Typed author evidence over every runner event that records an executor selection.

    A native executor contributes its vendor family. A routed executor contributes its
    lane plus every vendor its recorded provider names (``routed_provider_vendors``); see
    ``_routed_dispatch_evidence`` for when it is unresolved (the gates hold) or an
    overlap (the review runs and records it). OpenCode and Gemini contribute the vendors
    their recorded model names, and are unresolved when that model is unknown, OpenCode also
    when it is missing (``_dispatch_model_vendors``).

    Governed runs refuse to select a routed executor (``governed_executor_refusal``), so a
    Pi record reaches this reader only from an autonomous run or older history. With no
    marker and no provider record it is an overlap; a marked selection without a valid
    record, a malformed marker, or an invalid or conflicting record holds.

    The provider is read only from the event's top-level ``routed_provider``. No producer
    writes it yet; the contract is that the runner will write it from the launcher's
    route record, never from executor output. A work-unit launch with no top-level
    ``selected_executor`` is read from its runner launch policy
    (``legacy_work_unit_launch_executor``) and validated the same way.
    """
    vendors: set[str] = set()
    unresolved: set[str] = set()
    overlap: set[str] = set()
    for event in events:
        if not isinstance(event, Mapping):
            continue
        executor = event.get("selected_executor")
        if not executor:
            # An older work-unit launch: only a routed lane or OpenCode is restored from its
            # runner launch policy, and it takes the same validation as a top-level
            # selection (a routed lane with no marker and no record is the legacy overlap).
            executor = legacy_work_unit_launch_executor(event)
            if normalize_executor(executor) not in MODEL_VENDOR_EXECUTORS | ROUTED_EXECUTOR_LANES:
                continue
        name = normalize_executor(executor)
        if name in MODEL_VENDOR_EXECUTORS or name == _AGY_EXECUTOR:
            families = _dispatch_model_vendors(name, event)
            vendors.update(families or {name})
            if not families:
                unresolved.add(name)
            continue
        lane = author_vendor_for_executor(str(executor))
        if not lane:
            continue
        vendors.add(lane)
        if lane not in ROUTED_EXECUTOR_LANES:
            continue
        state, families = _routed_dispatch_evidence(event)
        vendors.update(families)
        if state == "unresolved":
            unresolved.add(lane)
        elif state == "overlap":
            overlap.add(lane)
    return AuthorVendors(
        vendors=frozenset(vendors),
        unresolved_lanes=frozenset(unresolved),
        overlap_lanes=frozenset(overlap),
    )


def reviewer_vendor_families(harness: object, model: object = "") -> frozenset[str]:
    """Vendor families of a REVIEWER leg or seat; empty when none is established.

    Every vendor the seat's model id names counts, on any lane
    (``routed_provider_vendors``). A native lane also keeps its model-first projection
    (``vendor_family``), or its lane vendor when no model is given. A routed lane is
    established only by a model id that names a vendor; the lane name alone, or
    ``auto``, leaves the reviewer's provider unknown. The same holds for OpenCode, and for a
    Gemini lane whose model names no vendor (``_executor_model_vendors``).
    """
    lane = str(harness or "").lower()
    model_id = model.strip() if isinstance(model, str) else ""
    named = routed_provider_vendors(model_id)
    if vendor_of_harness(lane) in ROUTED_EXECUTOR_LANES:
        return named
    if (lane in MODEL_VENDOR_EXECUTORS or lane == _AGY_EXECUTOR) and not _executor_model_vendors(lane, model_id):
        return frozenset()
    legacy = vendor_family(model_id, lane) if model_id else vendor_of_harness(lane)
    return named | ({legacy} if legacy else set())


def resolve_run_mode(env: Mapping[str, str] | None = None, explicit: str | None = None) -> str:
    if explicit:
        value = str(explicit).strip().lower()
        return value if value in RUN_MODES else DEFAULT_RUN_MODE
    value = str((env or {}).get(RUN_MODE_ENV) or "").strip().lower()
    return value if value in RUN_MODES else DEFAULT_RUN_MODE


def select_reviewer_pool(
    author_vendor: "str | Iterable[str] | AuthorVendors",
    available_legs: Sequence[str],
) -> tuple[tuple[str, ...], str | None]:
    """Return (pool, degraded_reason). The pool excludes EVERY author vendor.

    ``author_vendor`` may be a single vendor or a set of them — under
    rotation/repair a phase can be authored by more than one vendor (e.g. codex
    executes, claude repairs), and ALL of them must be excluded so no author
    reviews its own work (advisor-panel reconciliation, verified).
    ``degraded_reason`` is set when no disjoint reviewer is available.

    ABDHOME (model-first fix): the disjointness compares VENDOR FAMILY to VENDOR
    FAMILY, not leg-name to family. Each available leg is projected through
    ``reviewer_vendor_families`` before exclusion; a leg name that gives no vendor
    (``pi``, ``opencode``) is never counted as independent. For the built-3 / default panel the
    leg name IS its family, so this is byte-neutral. The returned pool keeps the
    original leg NAMES (``invoke_panel`` dispatches on those).
    """
    authors = coerce_author_vendors(author_vendor)
    if authors.unresolved_lanes:
        # agent-harness#2051: an author routed to an unrecorded provider overlaps every
        # reviewer; no leg is provably a different vendor.
        return (), AUTHOR_PROVIDER_UNKNOWN
    # A leg NAME on a routed lane carries no provider evidence, so it is never counted
    # as independent (the symmetric case: unknown reviewer provider).
    known = tuple(leg for leg in available_legs if reviewer_vendor_families(leg))
    pool = tuple(leg for leg in known if not reviewer_vendor_families(leg) & authors.vendors)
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


# Holds the authorized review routes return under their own reason. The pre-merge loop and
# the train both report these verbatim instead of ``non_convergence`` or
# ``readmission_refused``. For some of them a review has already run.
GOVERNED_REVIEW_HOLD_REASONS: frozenset[str] = frozenset({
    "review_isolation_unavailable",
    "governed_tier_floor_conflict",
    "governed_tier_lineup_unavailable",
    "governed_review_policy_refused",
    "governed_review_evidence_incomplete",
    "governed_candidate_tree_mismatch",
    "governed_candidate_changed",
    "governed_plan_unusable",
    "governed_plan_changed",
    "governed_review_round_cap",
    "governed_review_record_unavailable",
    "governed_dissent_standing",
    "governed_board_not_unanimous",
    "governed_president_ruling_missing",
    "governed_president_blocking",
})


def governed_hold(
    reason: str, detail: str, *, extra_findings: tuple[ReviewFinding, ...] = (),
) -> GateResult:
    """A typed, non-human hold from ``GOVERNED_REVIEW_HOLD_REASONS``."""
    if reason not in GOVERNED_REVIEW_HOLD_REASONS:
        raise ValueError(f"unknown governed review hold: {reason!r}")
    return _block_result(
        reason, reason, f"{detail}; holding (non-human)", extra_findings=extra_findings,
    )


def _author_provider_unknown_hold(lanes: Iterable[str]) -> GateResult:
    """agent-harness#2051: fail-closed hold for an author whose vendor is unknown."""
    routed = sorted(set(lanes) & ROUTED_EXECUTOR_LANES)
    models = sorted(set(lanes) - ROUTED_EXECUTOR_LANES)
    causes = []
    if routed:
        named = ", ".join(repr(lane) for lane in routed)
        causes.append(
            f"the phase has a selection of "
            f"routed executor lane(s) {named} whose provider record is missing, malformed "
            f"or conflicting. A router label is not a vendor, so no reviewer is provably a "
            f"different vendor. Governed runs cannot use the Pi executor until its routed "
            f"provider is recorded, so this comes from older history: required evidence is "
            f"a valid top-level {ROUTED_PROVIDER_EVENT_KEY!r} on each event marked "
            f"{ROUTED_PROVIDER_REQUIRED_EVENT_KEY!r}, with no differing 'metadata' copy. "
            f"A later dispatch cannot clear it; use a native executor for governed phases"
        )
    if models:
        named = ", ".join(repr(lane) for lane in models)
        causes.append(
            f"the phase has a selection of executor(s) {named}, which run models of several "
            f"vendors, whose recorded model is missing or names no recognised vendor. A later "
            f"dispatch cannot clear it: a person reviews the work, commits it, and records "
            f"the phase with 'phase-loop reconcile --phase <alias> --verification-status "
            f"passed'"
        )
    return _block_result(
        AUTHOR_PROVIDER_UNKNOWN,
        "governed_author_provider_unknown",
        f"governed mode cannot establish reviewer≠author: {'; '.join(causes)}; "
        f"holding (non-human)",
    )


def _author_provider_overlap_findings(
    evidence: AuthorVendors, reviewed_sha: str | None,
) -> tuple[ReviewFinding, ...]:
    """agent-harness#2051 cutover: a routed dispatch written before the provider record
    existed may have used any vendor. The review runs; the overlap is recorded here."""
    if not evidence.overlap_lanes:
        return ()
    named = ", ".join(repr(lane) for lane in sorted(evidence.overlap_lanes))
    finding = ReviewFinding(
        code=AUTHOR_PROVIDER_OVERLAP,
        reason=(
            f"author overlap recorded: the phase has dispatch(es) through routed executor "
            f"lane(s) {named} written before {ROUTED_PROVIDER_REQUIRED_EVENT_KEY!r} "
            f"existed, with no {ROUTED_PROVIDER_EVENT_KEY!r}; their provider may be any "
            f"reviewer's vendor ({', '.join(sorted(NATIVE_VENDOR_FAMILIES))} or another). "
            f"The review ran with every available non-author reviewer; not a hold"
        ),
        severity="warn",
        reviewed_sha=reviewed_sha,
    )
    print(f"governed review: {finding.reason}", file=sys.stderr)
    return (finding,)


def _with_findings(result: GateResult, extra: tuple[ReviewFinding, ...]) -> GateResult:
    return replace(result, findings=(*result.findings, *extra)) if extra else result


def governed_planning_gate(
    *,
    artifact: str,
    author_executor: str | None = None,
    author_vendors: "Iterable[str] | AuthorVendors | None" = None,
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

    evidence = gate_author_evidence(author_vendors, author_executor)
    if evidence.unresolved_lanes:
        return _author_provider_unknown_hold(evidence.unresolved_lanes)
    authors = evidence.vendors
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
    pool, degraded_reason = select_reviewer_pool(evidence, legs)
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
    return _with_findings(
        _gate_result_from_panel(panel, reviewed_sha=reviewed_sha, artifact=artifact),
        _author_provider_overlap_findings(evidence, reviewed_sha),
    )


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


def author_evidence_hold(evidence: AuthorVendors) -> GateResult | None:
    """Hold when the evidence cannot establish reviewer≠author."""
    if evidence.unresolved_lanes:
        return _author_provider_unknown_hold(evidence.unresolved_lanes)
    if not evidence.vendors:
        return _block_result(
            "unknown_author",
            "governed_unknown_author",
            "governed mode could not determine the authoring vendor(s) for "
            "reviewer≠author exclusion; holding (non-human) rather than risk a "
            "self-review",
        )
    return None


@dataclass(frozen=True)
class GovernedComposition:
    """One composed board after author exclusion. ``hold`` is set when it is below the
    composition floor; ``board`` then still names the seats that were left."""

    board: object
    dropped: tuple[object, ...]
    findings: tuple[ReviewFinding, ...]
    unavailable: tuple[object, ...] = ()
    hold: GateResult | None = None


def _independent_review_seat(seat: object, authors: frozenset[str]) -> bool:
    # agent-harness#2051 requires positive evidence for the lane and its model family.
    harness = getattr(seat, "harness", None)
    if str(harness or "").lower() in authors:
        return False
    families = reviewer_vendor_families(harness, getattr(seat, "model", ""))
    return bool(families) and not families.intersection(authors)


def compose_governed_board(
    evidence: AuthorVendors,
    compose_fn: Callable[[], object],
    *,
    reviewed_sha: str | None = None,
) -> GovernedComposition:
    """Compose once, drop every seat that is not independent of the author, apply the
    composition floor. Launches nothing. Raises what ``compose_fn`` raises."""
    from .advisor_board import backing as _backing
    from .advisor_board.composition import FLOOR_SEATS, composition_exclusions

    authors = evidence.vendors
    _backing.prepare_review_composition_authorization()
    try:
        board = compose_fn()
    finally:
        _backing.clear_review_composition_authorization()

    seats = tuple(s for s in board.seats if _independent_review_seat(s, authors))
    dropped = tuple(s for s in board.seats if not _independent_review_seat(s, authors))
    dropped_keys = {getattr(s, "seat_key", None) for s in dropped}
    # agent-harness#1431 / agent-harness#1523: a seat composition left out is never silent.
    # Filter author-vendor seats before rendering exclusions so a hold or finding never
    # claims an excluded seat was "replaced by" a backfilled seat the gate just removed.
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
    hold = None
    if len(seats) < FLOOR_SEATS:
        composed = sorted({getattr(s, "harness", "?") for s in seats})
        excluded = sorted({getattr(s, "harness", "?") for s in dropped})
        why_missing = "".join(f" {item.render()}." for item in unavailable)
        hold = _block_result(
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
        board = replace(board, seats=seats)
    return GovernedComposition(board, dropped, composition_findings, unavailable, hold)


def landing_tier_hold(landing_tier: str) -> GateResult | None:
    """The tier policies that no governed board can satisfy, refused before composition:
    a one-seat tier can never clear the governed composition floor. The tier is not
    raised and the policy is not replaced."""
    from .advisor_board.composition import FLOOR_SEATS
    from .panel_invoker import PresidentPolicyError, review_policy_for_tier

    try:
        policy = review_policy_for_tier(landing_tier)
    except PresidentPolicyError as exc:
        return governed_hold("governed_review_policy_refused", f"{exc.code}: {exc}")
    if len(policy.required_seats) < FLOOR_SEATS:
        return governed_hold(
            "governed_tier_floor_conflict",
            f"the repository's {landing_tier} review policy requires "
            f"{len(policy.required_seats)} seat(s), below the governed composition floor of "
            f"{FLOOR_SEATS}; no governed board can satisfy both",
        )
    return None


def landing_lineup_hold(
    board: object, landing_tier: str, *, extra_findings: tuple[ReviewFinding, ...] = (),
) -> GateResult | None:
    """Require the unmodified tier policy's exact seats on the author-disjoint board."""
    from .panel_invoker import (
        PresidentPolicyError, _validate_review_board_policy, review_policy_for_tier,
    )

    try:
        _validate_review_board_policy(board, review_policy_for_tier(landing_tier), None)
    except PresidentPolicyError as exc:
        return governed_hold(
            "governed_tier_lineup_unavailable",
            f"after author exclusion the board cannot meet the repository's {landing_tier} "
            f"review policy: {exc}",
            extra_findings=extra_findings,
        )
    return None


def _landing_result(result: GateResult, panel: PanelResult, landing_tier: str) -> GateResult:
    """A switched-repository landing: every required seat present, counted and AGREE, and a
    non-blocking president ruling. The ordinary reduction already ran and is not enough."""
    from .agy_qualification import counts_toward_landing
    from .panel_invoker import president_blocks_landing, review_policy_for_tier
    from .seat_preflight import counts_as_grounded_vote

    def held(reason: str, detail: str) -> GateResult:
        return governed_hold(reason, detail, extra_findings=result.findings)

    policy = review_policy_for_tier(landing_tier)
    refusal = president_refusal(panel)
    if refusal is not None:
        return held("governed_president_ruling_missing", f"no president ruling exists ({refusal})")
    if len(panel.legs) != len(policy.required_seats) or any(
        not counts_as_grounded_vote(leg, counts_toward_landing)
        or terminal_verdict(leg.text) != "AGREE"
        for leg in panel.legs
    ):
        return held(
            "governed_board_not_unanimous",
            f"the {landing_tier} board did not unanimously AGREE with every required seat counted",
        )
    if policy.requires_president:
        if panel.president is None:
            return held("governed_president_ruling_missing", "the board returned no president ruling")
        if president_blocks_landing(panel.president):
            return held("governed_president_blocking", "the president ruled a finding BLOCKING")
    if not result.promoted:
        return held("governed_dissent_standing", "a blocking finding stands under the board's verdicts")
    return result


def president_refusal(panel: PanelResult) -> str | None:
    """The typed refusal that replaced every leg when no valid ruling exists."""
    return next(
        (str(leg.detail) for leg in panel.legs
         if str(leg.detail or "").startswith("president_ruling_missing:")),
        None,
    )


_UNSET: object = object()  # "no digest bound" — distinct from any token value


def _pi_brief_pinned(brief_ref: str) -> bool:
    from .panel_invoker import _brief_pinned

    return _brief_pinned(brief_ref)


def governed_board_gate(
    *,
    artifact: str,
    author_executor: str | None = None,
    author_vendors: "Iterable[str] | AuthorVendors | None" = None,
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
    landing_tier: str | None = None,
    middle_seats: Sequence[int] | None = None,
    expected_tree_manifest: str | None = None,
    governance_repo: "Path | str | None" = None,
    composition: GovernedComposition | None = None,
    on_panel: Callable[[object, PanelResult, Sequence[object]], None] | None = None,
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

    With the arguments below unset it never passes ``landing_tier``/``president_invoke``/
    ``mode``: ``invoke_board`` decides the authority switch over ``repo_dir`` (scratch here,
    exactly as the CLI), so a tierless call is never refused, while forcing a tier onto a
    live-composed board would demand seats the composition may have backfilled
    (agent-harness#913 r1).

    Used by ``review_rounds`` for the planning, closeout and train-delta routes:

    - ``landing_tier``: the governance repository has switched. The unmodified tier policy
      must match the author-disjoint board before minting, the president is built from
      ``governance_repo``'s ladder, and a promotion needs every required seat to AGREE and a
      non-blocking ruling.
    - ``middle_seats``: positions on the full checked board to ask again. Never a landing:
      the result is always ``promoted=False`` with ``panel=None``.
    - ``expected_tree_manifest``: a staged seat tree with any other manifest holds.
    - ``composition``: a board already composed by ``compose_governed_board`` for this round.
    - ``on_panel``: receives the board, the raw panel and the president attempts before any
      reduction, so per-seat outcomes survive a suppressed panel.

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

    if run_mode != "governed":
        return GateResult(ran=False, promoted=True)
    if falsifier_policy not in ("optional", "required"):
        return _block_result(
            "invalid_falsifier_policy", "governed_invalid_falsifier_policy",
            f"unsupported falsifier policy {falsifier_policy!r}; holding (non-human)",
        )
    evidence = gate_author_evidence(author_vendors, author_executor)
    if (author_hold := author_evidence_hold(evidence)) is not None:
        return author_hold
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

    if landing_tier is not None and (tier_hold := landing_tier_hold(landing_tier)) is not None:
        return tier_hold
    # heartbeat_only seats the frozen default board, as the advisor-board CLI does: an
    # unavailable vendor then fails its own seat instead of being silently backfilled.
    compose_fn = compose if compose is not None else (
        (lambda: DEFAULT_BOARD) if heartbeat_only else compose_review_board
    )
    if composition is None:
        try:
            composition = compose_governed_board(evidence, compose_fn, reviewed_sha=reviewed_sha)
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as exc:
            return _block_result(
                "review_isolation_unavailable",
                "governed_board_composition_unavailable",
                f"review board composition unavailable: {exc}; holding (non-human)",
            )
    if composition.hold is not None:
        return composition.hold
    board = composition.board
    composition_findings = composition.findings
    # Recheck the full lineup before selecting middle-round positions. Dropping a
    # seat here would silently change which reviewer each persisted position names.
    if len(board.seats) < FLOOR_SEATS:
        return _block_result(
            "below_reviewer_floor", "governed_board_below_floor",
            f"the prepared review board has fewer than {FLOOR_SEATS} seats",
            extra_findings=composition_findings,
        )
    if any(not _independent_review_seat(seat, evidence.vendors) for seat in board.seats):
        return governed_hold(
            "governed_review_policy_refused",
            "the prepared review board is not independent of the current authors",
            extra_findings=composition_findings,
        )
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
    landing_policy = None
    president_ladder: tuple[str, ...] | None = None
    if landing_tier is not None:
        lineup_hold = landing_lineup_hold(
            board, landing_tier, extra_findings=composition_findings,
        )
        if lineup_hold is not None:
            return lineup_hold
        landing_policy = _pi.review_policy_for_tier(landing_tier)
    if middle_seats is not None:
        positions = tuple(middle_seats)
        if (not positions or len(set(positions)) != len(positions)
                or any(type(i) is not int or not 0 <= i < len(board.seats) for i in positions)):
            return governed_hold(
                "governed_review_policy_refused", "a middle round named seats the board does not hold",
            )
        board = replace(board, seats=tuple(board.seats[i] for i in sorted(positions)))
        if landing_policy is not None:
            # CONTRACTS.md, standalone launcher: a caller that lands nothing states its exact
            # seats and no president. The full lineup was checked above.
            landing_policy = _pi.ReviewLandingPolicy(
                required_seats=tuple(
                    _pi.DEFAULT_REVIEW_SEAT_ALIASES.get(seat.model, seat.model)
                    for seat in board.seats
                ),
                requires_president=False,
            )
    elif landing_policy is not None and landing_policy.requires_president:
        from .advisor_board.config import BoardConfigError, load_president_ladder

        try:
            president_ladder = _pi.validate_president_ladder(load_president_ladder(
                Path(governance_repo or canonical_repo_authority), review_base=True,
            ))
        except (BoardConfigError, _pi.PresidentPolicyError) as exc:
            return governed_hold(
                "governed_review_policy_refused", f"the president ladder is unusable: {exc}",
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
            payload["composition_excluded"] = [item.as_json() for item in composition.unavailable]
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
    president_invoke = None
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
        staged_manifest = getattr(authorization, "staged_tree_sha256", None)
        if expected_tree_manifest is not None and staged_manifest != expected_tree_manifest:
            _backing.close_review_isolation_authorization(authorization)
            return governed_hold(
                "governed_candidate_tree_mismatch",
                "the seat tree is not the exact candidate under review",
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
        if middle_seats is not None:
            if landing_policy is not None:
                invoke_kwargs["review_policy"] = landing_policy
        elif landing_tier is not None:
            invoke_kwargs["landing_tier"] = landing_tier
            if president_ladder is not None:
                from .president_adapter import build_president_invoke

                stream_dir = scratch / "president"
                president_invoke = build_president_invoke(
                    board, repo_dir=Path(governance_repo or canonical_repo_authority),
                    stream_dir=stream_dir, ladder=president_ladder,
                )
                invoke_kwargs["stream_dir"] = stream_dir
                invoke_kwargs["president_invoke"] = president_invoke
        panel = invoke_fn(board, staged_artifact, **invoke_kwargs)
        if on_panel is not None:
            on_panel(board, panel, tuple(getattr(president_invoke, "attempts", None) or ()))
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
    # agent-harness#2051: the reviewers ran, so every verdict from here on, a falsifier
    # hold included, carries the recorded author overlap.
    overlap_findings = _author_provider_overlap_findings(evidence, reviewed_sha)
    held = _foreign_falsifier_hold(
        panel, reviewed_sha=reviewed_sha, falsifier_policy=falsifier_policy,
    )
    if held is not None:
        if missing_preflight:
            held = replace(held, findings=(*held.findings, *missing_preflight))
        return _with_findings(held, overlap_findings)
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
                *overlap_findings,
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
                *overlap_findings,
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
    result = _with_findings(result, overlap_findings)
    if middle_seats is not None:
        return replace(
            result, promoted=False, panel=None, reason=result.reason or "governed_middle_round",
        )
    if landing_tier is not None:
        return _landing_result(result, panel, landing_tier)
    return result


# agent-harness#802: the landing-brief pin re-enters the real gate with the same arguments.
_GOVERNED_BOARD_GATE = governed_board_gate
_GOVERNED_BOARD_GATE_PARAMS = frozenset(
    governed_board_gate.__code__.co_varnames[
        : governed_board_gate.__code__.co_argcount + governed_board_gate.__code__.co_kwonlyargcount
    ]
)

