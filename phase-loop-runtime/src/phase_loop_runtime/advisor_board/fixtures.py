"""Shared canonical fixtures (IF-0-ABDFREEZE-2 keystone).

ONE fixture set, importable from both ``src`` and ``tests``, that ABDREG
populates *from* and ABDRESOLVE / ABDHOME test *against* — so the parallel lanes
never diverge into a mock-vs-real integration cliff.

The values here are **golden expectations**, deliberately hard-coded (not derived
from ``panel_invoker``) so a change to model-first board defaults trips tests
instead of silently re-baselining. The legacy three-leg order remains a separate
fixture for explicit ``invoke_panel`` compatibility.
"""
from __future__ import annotations

from .schema import (
    AUTH_SUBSCRIPTION,
    BACKING_HOMEBREW,
    Board,
    Seat,
)

# The legacy built-3 panel legs, in ``panel_invoker.PANEL_LEGS`` order. This
# compatibility fixture remains frozen even though the model-first default board
# now has four vendors.
CANONICAL_LEG_ORDER: tuple[str, ...] = ("codex", "gemini", "claude")
DEFAULT_BOARD_VENDOR_ORDER: tuple[str, ...] = ("codex", "gemini", "claude", "grok")

# The default board's four seats — model-first, effort split out of the model
# name. These reconstruct ``DEFAULT_LEG_MODELS`` under
# ``harness_mapping.render_seat_invocation``:
#   codex  gpt-6.3-astra         + effort high  -> ``-c model_reasoning_effort=high``
#   gemini gemini-4-neon      + effort high   -> model ``gemini-4-neon-high``
#   claude claude-opus-5-5   + effort high  -> ``--effort high``
#   grok   grok-4.7           + effort high  -> ``--reasoning-effort high``
#
# The claude seat runs Opus 5.5 (``claude-opus-5-5``), the maintainer's review default
# "for now" (2026-09-23; Fable ``claude-fable-5-1`` before that), not the implementer
# model ``claude-sonnet-5-5``. It keeps the review-policy seat NAME ``fable``. This is
# byte-pinned to ``panel_invoker.DEFAULT_LEG_MODELS["claude"]`` by the golden proof.
DEFAULT_SEATS: tuple[Seat, ...] = (
    Seat(model="gpt-6.3-astra", effort="high", harness="codex", lens="red-team",
         auth=AUTH_SUBSCRIPTION, backing=BACKING_HOMEBREW),
    Seat(model="gemini-4-neon", effort="high", harness="gemini", lens="alternative-approach",
         auth=AUTH_SUBSCRIPTION, backing=BACKING_HOMEBREW),
    Seat(model="claude-opus-5-5", effort="high", harness="claude", lens="correctness",
         auth=AUTH_SUBSCRIPTION, backing=BACKING_HOMEBREW),
    Seat(model="grok-4.7", effort="high", harness="grok", lens="adversarial",
         auth=AUTH_SUBSCRIPTION, backing=BACKING_HOMEBREW),
)

DEFAULT_BOARD: Board = Board(
    name="default",
    purpose="premerge-review",
    seats=DEFAULT_SEATS,
    allow_api_key_fallback=False,
)

# Golden literals the default seats must reproduce (cross-checked in the
# back-compat test against the live ``panel_invoker`` constants).
DEFAULT_SEAT_RENDERED_MODEL: dict[str, str] = {
    "codex": "gpt-6.3-astra",
    "gemini": "gemini-4-neon-high",
    "claude": "claude-opus-5-5",
    "grok": "grok-4.7",
}
DEFAULT_SEAT_EFFORT_ARGS: dict[str, tuple[str, ...]] = {
    "codex": ("-c", "model_reasoning_effort=high"),
    "gemini": (),
    "claude": ("--effort", "high"),
    "grok": ("--reasoning-effort", "high"),
}

# Canonical (model x harness) pairs ABDREG's matrix + ABDRESOLVE's validation test
# against. Same-vendor-across-harness (gpt-6-astra on codex and opencode) is VALID and
# projects to one family; a cross-vendor mismatch (gpt-6-astra on claude) is INVALID.
CANONICAL_VALID_PAIRS: tuple[tuple[str, str], ...] = (
    ("gpt-6.3-astra", "codex"),  # default OpenAI seat
    ("gpt-6.2-astra", "codex"),  # explicit seat (the prior default, since 2026-11-19)
    # vendor-family policy coverage, not launch availability (opencode's catalog lacks these models)
    ("gpt-6.3-astra", "opencode"),
    ("gpt-6.2-astra", "opencode"),
    ("gpt-6.2-sol", "codex"),  # explicit seat (codex execute/repair default), not a board default
    ("gpt-6.2-sol", "opencode"),  # vendor-family policy coverage, not launch availability
    ("gpt-6-astra", "codex"),  # the prior default stays an explicit seat
    ("gpt-6-astra", "opencode"),
    ("gpt-5.6-sol", "codex"),  # legacy default id remains expressible
    ("gpt-6-sol", "codex"),  # explicit seat on user/ad-hoc boards (not a governed grok stand-in)
    ("gpt-6-sol", "opencode"),  # same family; matches the production registry's runnable_by
    ("gpt-6.1-sol", "codex"),  # explicit seat, selected by board config (not a default)
    ("gpt-6.1-sol", "opencode"),  # same family; registered by vendor family, not launch-verified
    ("claude-sonnet-5", "claude"),
    ("claude-sonnet-5-5", "claude"),  # explicit seat, selected by board config (not a default)
    ("claude-opus-5-5", "claude"),
    ("claude-fable-5-1", "claude"),
    ("Gemini 3.1 Pro", "gemini"),
    ("gemini-4-neon", "gemini"),
    ("gemini-4-carbon", "gemini"),  # model-id-source: registered Carbon review seat
    ("gemini-4-argon", "gemini"),  # the prior default stays an explicit seat
    ("gemini-3.8-flash", "gemini"),  # an earlier default stays an explicit seat
    ("gemini-3.7-flash", "gemini"),
    ("gemini-3.6-flash", "gemini"),
    ("grok-4.7", "grok"),
    ("grok-4.6", "grok"),
    ("grok-4.5", "grok"),  # xAI-family model on the grok lane (4-vendor board)
)
CANONICAL_INVALID_PAIRS: tuple[tuple[str, str], ...] = (
    ("gpt-6-astra", "claude"),        # openai-family model on the claude lane
    ("gpt-6.3-astra", "claude"),      # the default is OpenAI-family only
    ("gpt-6.2-astra", "claude"),
    ("claude-sonnet-5", "codex"),  # anthropic model on the codex lane
    ("grok-4.6", "claude"),        # xAI-family model on the claude lane
    ("gpt-6-astra", "grok"),       # openai-family model on the grok lane
)

# A two-same-vendor-seat board: exercises result re-keying (leg -> seat) and the
# governed reviewer != author disjointness under model-first (both seats project
# to ``codex``). Used by ABDRESOLVE / ABDHOME.
TWO_SAME_VENDOR_BOARD: Board = Board(
    name="two-openai",
    purpose="brainstorm",
    seats=(
        Seat(model="gpt-6-astra", effort="high", harness="codex"),
        Seat(model="gpt-6-astra", effort="high", harness="opencode"),
    ),
)
