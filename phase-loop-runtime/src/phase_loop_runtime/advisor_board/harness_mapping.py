"""Per-harness model/effort -> invocation mapping (IF-0-ABDFREEZE-1).

Effort reaches each subscription CLI differently. The model-first
``{model, effort}`` split therefore needs one per-harness mapping that turns a
canonical pair into the exact invocation token shared by launcher and board paths:

    claude  -> effort flag        ``--effort max``
    codex   -> config override    ``-c model_reasoning_effort=xhigh``
    gemini  -> model-name embed   ``gemini-3.8-flash-high``
    grok    -> effort flag        ``--reasoning-effort xhigh``

Legacy Gemini Pro display names remain supported for explicit boards.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from .schema import EFFORT_LEVELS


class EffortMappingError(NotImplementedError):
    """Raised when a harness's effort mapping is not frozen here (breadth lanes
    land in ABDREG/ABDHOME/ABDOMNI)."""


# Effort mechanism: HOW the effort reaches the CLI for a harness.
MECH_FLAG = "flag"          # a dedicated flag, e.g. claude ``--effort <level>``
MECH_CONFIG = "config"      # a ``-c key=value`` override, e.g. codex reasoning
MECH_MODEL_NAME = "model_name"  # baked into the model string, e.g. agy/gemini


@dataclass(frozen=True)
class SeatInvocation:
    """The frozen, harness-specific shape ``(model, effort)`` renders to.

    ``model``        the model string to pass to the CLI (effort-embedded for the
                     ``model_name`` mechanism; otherwise the model verbatim).
    ``effort_args``  extra CLI args carrying effort (empty for ``model_name``).
    ``mechanism``    one of ``MECH_FLAG`` / ``MECH_CONFIG`` / ``MECH_MODEL_NAME``.
    ``harness``      the execution lane this rendering targets.
    """

    harness: str
    model: str
    effort_args: tuple[str, ...]
    mechanism: str


# canonical effort -> codex ``model_reasoning_effort`` token. codex's max reasoning
# is ``xhigh`` (panel_invoker.py:992), so canonical ``max`` -> ``xhigh``.
_CODEX_EFFORT: dict[str, str] = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "max": "xhigh",
}

# canonical effort -> grok ``--reasoning-effort`` token. The grok CLI's accepted set is
# established by an out-of-range probe, NOT by assumption. Re-probed 2026-09-22:
# ``--reasoning-effort max`` -> ``unknown effort level 'max'; use one of: xhigh, high,
# medium, low``. So the ceiling is ``xhigh``, and canonical ``max`` clamps to it.
#
# THE CEILING MOVED AND THE CLAMP DID NOT FOLLOW. The previous probe (ah#222) returned
# ``use one of: high, medium, low``, so the map clamped both ``max`` and ``xhigh`` down to
# ``high`` and a comment here asserted "grok has no 'max'/'xhigh'; its ceiling is 'high'"
# as a standing fact. The CLI later gained ``xhigh``; the assertion was never re-probed, so
# every panel and CR round ran the grok seat ONE NOTCH BELOW what was available. Verified on
# both the pinned model and the newer one: ``grok -m grok-4.6 --reasoning-effort xhigh`` and
# ``-m grok-4.7 --reasoning-effort xhigh`` both succeed, so this is a CLI-level ceiling and
# not model-specific. (ah#222: a prior literal ``max`` made the grok leg ERROR on every
# default panel run — that hazard is unchanged, ``max`` is still not a valid CLI token.)
#
# A probe result is a MEASUREMENT WITH A DATE, not a property. Re-probe before trusting this
# comment; the accepted set is the vendor's to change and it has changed once already.
#
# ah#231: kept as an OVERRIDES map (only the entries that don't pass through unchanged) plus a
# ``.get``-with-clamp lookup below, matching ``launcher._GROK_CLI_EFFORT_OVERRIDES`` /
# ``_grok_cli_effort`` VERBATIM (same keys, same values) for parity: the panel and the launcher
# must clamp the same canonical effort to the same grok CLI token. Direct ``_GROK_EFFORT[effort]``
# indexing (the prior form) would ``KeyError`` on any effort outside its literal 4-key set (e.g.
# if the panel effort vocabulary ever grows past today's ``EFFORT_LEVELS`` to include
# ``minimal``/``xhigh``, which ``NORMALIZED_EFFORT_LEVELS`` already knows about); the ``.get`` form
# instead clamps a recognized-but-unsupported token to a valid one (and passes a genuinely unknown
# token through unchanged) so the grok leg never KeyErrors and never emits an invalid CLI token.
_GROK_EFFORT_OVERRIDES: dict[str, str] = {
    "minimal": "low",   # matches launcher._GROK_CLI_EFFORT_OVERRIDES verbatim
    # ``xhigh`` is NOT listed: the CLI now accepts it, so it passes through unchanged via
    # the ``.get`` default below. Listing it would re-introduce the stale down-clamp.
    "max": "xhigh",  # 'max' is not a CLI token; 'xhigh' is the CLI's current ceiling
}


def _grok_panel_effort(effort: str) -> str:
    """Map a canonical panel effort to a grok-CLI-supported token (ah#231, robust lookup).

    Low/medium/high/xhigh pass through unchanged (all are valid CLI tokens as of the
    2026-09-22 probe). minimal and max clamp to a valid grok CLI token via
    ``_GROK_EFFORT_OVERRIDES`` (identical to ``launcher._grok_cli_effort``'s map, for
    panel/launcher parity). Any other, genuinely unrecognized effort passes
    through unchanged via the ``.get`` default, so this can never ``KeyError`` — unlike
    the direct-index form it replaces.
    """
    return _GROK_EFFORT_OVERRIDES.get(effort, effort)


# canonical effort -> the ``(Word)`` token used by agy's legacy display names.
_GEMINI_EFFORT_WORD: dict[str, str] = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "max": "Max",
}

# strip a trailing ``" (Effort)"`` embed so re-rendering is idempotent when a caller
# passes an already-baked model string (e.g. ``"Gemini 3.1 Pro (High)"``). Matches
# ONLY the four canonical effort words (the Title-case tokens ``render_gemini_model``
# emits) — a model whose name genuinely ends in a parenthetical (e.g.
# ``"Gemini 3.1 Pro (Preview)"``) is a DIFFERENT model and must be left untouched,
# never silently rewritten to a lower effort.
_GEMINI_EMBED_RE = re.compile(r"\s*\((?:Low|Medium|High|Max)\)\s*$")

# Canonical agy model ids embed effort as a suffix. Keep the phase-loop matrix
# aliases here too: launcher and advisor-board seats must share one renderer so a
# given (model, effort) pair cannot select different Gemini models by entrypoint.
# Only the registered Gemini 4 base IDs are admitted without a minor version
# (literal ids, not a family); every other id needs ``<maj>.<min>-(flash|pro)``, so an
# unknown or malformed ``gemini-*`` id still fails loud. agy also lists
# ``gemini-4-neon-xhigh``; it stays inadmissible because the shipped Gemini effort
# policy is capped at ``high``.
_AGY_CANONICAL_GEMINI = re.compile(
    r"^(?!gemini-4-carbon-thinking$)"  # model-id-source: Carbon effort restriction
    r"(gemini-(?:\d+\.\d+-(?:flash|pro)|4-(?:neon|argon|carbon)))-(high|medium|low|thinking)$"
)
_AGY_BASE_GEMINI = re.compile(r"^gemini-(?:\d+\.\d+-(?:flash|pro)|4-(?:neon|argon|carbon))$")
_ARGON_DISPLAY = re.compile(r"^Gemini 4 Argon(?: \((Low|Medium|High)\))?$")
_GEMINI_MODEL_ID_ALIASES: dict[str, str] = {
    "gemini-3.1-pro-preview": "Gemini 3.1 Pro (High)",  # model-id-source: shared agy compatibility alias
    "gemini-3.5-flash-lite": "gemini-3.5-flash-high",  # model-id-source: shared agy capability fallback
}


def gemini_base_model(model: str) -> str:
    """Return the gemini model with any trailing ``(Effort)`` embed removed."""
    return _GEMINI_EMBED_RE.sub("", model or "").strip()


def validate_gemini_base_model(value: str, *, source: str = "gemini_model") -> str:
    """Validate that ``value`` names a registered canonical Gemini base model."""
    if not isinstance(value, str):
        raise ValueError(f"{source} must name a registered Gemini base model")
    candidate = value.strip()
    from .registries import DEFAULT_MODEL_REGISTRY, UnknownModelError

    try:
        spec = DEFAULT_MODEL_REGISTRY.get(candidate)
    except UnknownModelError:
        raise ValueError(f"{source} must name a registered Gemini base model") from None
    if spec.vendor_family != "gemini" or not _AGY_BASE_GEMINI.fullmatch(candidate):
        raise ValueError(f"{source} must name a registered Gemini base model")
    return candidate


class GeminiReviewOnlyModelError(ValueError):
    """The Gemini environment preference selected a review-only model."""

    code = "gemini_preference_review_only"

    def __init__(self):
        super().__init__(f"{self.code}: PHASE_LOOP_GEMINI_MODEL selects Carbon, which is review-only")


def gemini_default_model(model: str, env=None, *, review: bool = False) -> str:
    """Apply the local preference only at a Gemini default-selection boundary."""
    value = (os.environ if env is None else env).get("PHASE_LOOP_GEMINI_MODEL")
    if value is None:
        return model
    preferred = validate_gemini_base_model(value, source="PHASE_LOOP_GEMINI_MODEL")
    if not review and preferred == "gemini-4-carbon":  # model-id-source: review-only preference
        raise GeminiReviewOnlyModelError()
    return preferred


def render_agy_model(model: str, effort: str | None = None) -> str:
    """Render a Gemini model for agy's effort-in-model-name convention.

    Canonical ids such as ``gemini-3.8-flash`` become
    ``gemini-3.8-flash-high``. Legacy display names retain their parenthesized
    effort spelling, and the established routing aliases remain compatible.
    Unknown ``gemini-*`` ids fail loud instead of silently selecting Pro.
    """
    candidate = (model or "").strip()
    if candidate.startswith("Gemini 4 Argon"):
        display = _ARGON_DISPLAY.fullmatch(candidate)
        if display is None:
            raise ValueError("Gemini 4 Argon requires low, medium, or high effort")
        embedded = display.group(1).lower() if display.group(1) else None
        if effort not in (None, "low", "medium", "high"):
            raise ValueError("Gemini 4 Argon requires low, medium, or high effort")
        if effort is not None and embedded is not None and effort != embedded:
            raise ValueError(f"gemini model {candidate!r} conflicts with requested effort {effort!r}")
        return render_agy_model("gemini-4-argon", effort or embedded)  # model-id-source: display alias
    if _AGY_BASE_GEMINI.match(candidate):
        rendered_effort = effort or "high"
        if candidate == "gemini-4-carbon" and rendered_effort == "thinking":  # model-id-source: Carbon effort restriction
            raise ValueError("Gemini 4 Carbon requires low, medium, or high effort")
        if rendered_effort not in {"high", "medium", "low", "thinking"}:
            raise ValueError(
                f"gemini base model {candidate!r} requires a supported agy effort; got {effort!r}"
            )
        return f"{candidate}-{rendered_effort}"
    if candidate in {"", "auto", "pro"}:
        return "Gemini 3.1 Pro (High)"
    if candidate in _GEMINI_MODEL_ID_ALIASES:
        return _GEMINI_MODEL_ID_ALIASES[candidate]
    canonical = _AGY_CANONICAL_GEMINI.match(candidate)
    if canonical:
        embedded_effort = canonical.group(2)
        if effort is not None and effort != embedded_effort:
            raise ValueError(
                f"gemini model {candidate!r} embeds effort {embedded_effort!r}, "
                f"which conflicts with requested effort {effort!r}"
            )
        return candidate
    if candidate.startswith("gemini-"):
        raise ValueError(
            f"unmapped gemini model id {candidate!r}: add it to "
            "_GEMINI_MODEL_ID_ALIASES (never silently coerce a gemini-* id to Pro)"
        )
    # Explicit non-Gemini operator overrides are opaque agy tokens. Preserve
    # them verbatim even when the routing policy supplies effort; only legacy
    # human-readable Gemini display names use the parenthesized convention.
    if effort is None or not candidate.lower().startswith("gemini "):
        return candidate
    _require_effort(effort)
    return f"{gemini_base_model(candidate)} ({_GEMINI_EFFORT_WORD[effort]})"


def agy_model_effort(model: str) -> str | None:
    """Return the effort embedded in a rendered agy model, when present."""
    canonical = _AGY_CANONICAL_GEMINI.match(model)
    if canonical:
        return canonical.group(2)
    display = re.search(r"\((High|Medium|Low|Thinking|Max)\)$", model)
    return display.group(1).lower() if display else None


def render_gemini_model(model: str, effort: str) -> str:
    """Compatibility name for the shared agy renderer."""
    return render_agy_model(model, effort)


def _require_effort(effort: str) -> None:
    if effort not in EFFORT_LEVELS:
        raise ValueError(f"effort {effort!r} not in {EFFORT_LEVELS}")


def render_seat_invocation(harness: str, model: str, effort: str) -> SeatInvocation:
    """Freeze: turn a canonical ``(harness, model, effort)`` into its CLI invocation.

    Only the homebrew lanes (claude / codex / gemini / grok) are frozen here —
    claude / codex / gemini are what the ``default`` board's back-compat proof
    rides on; grok joins them for the 4-vendor ``code-review`` board. Breadth
    lanes (opencode / pi / cursor / amp) raise ``EffortMappingError`` until
    ABDREG/ABDHOME/ABDOMNI populate them; a board with an unmapped lane degrades
    skip-with-warning, never silently drops effort.
    """
    _require_effort(effort)
    lane = (harness or "").lower()
    if lane == "claude":
        # panel_invoker.py:322-325 -> ``--model <model> --effort <level>``
        return SeatInvocation(lane, model, ("--effort", effort), MECH_FLAG)
    if lane == "codex":
        # panel_invoker.py:991-992 -> ``--model <model> -c model_reasoning_effort=<tok>``
        token = _CODEX_EFFORT[effort]
        return SeatInvocation(lane, model, ("-c", f"model_reasoning_effort={token}"), MECH_CONFIG)
    if lane == "gemini":
        # panel_invoker.py:1016 -> effort baked into ``--model "<base> (Word)"``
        return SeatInvocation(lane, render_gemini_model(model, effort), (), MECH_MODEL_NAME)
    if lane == "grok":
        # grok headless -> ``--reasoning-effort <token>`` (alias ``--effort``); the
        # model is passed verbatim via ``-m``. Same flag mechanism as claude.
        token = _grok_panel_effort(effort)
        return SeatInvocation(lane, model, ("--reasoning-effort", token), MECH_FLAG)
    raise EffortMappingError(
        f"effort mapping for harness {harness!r} is populated in ABDREG/ABDHOME/ABDOMNI"
    )
