"""Availability- and authentication-aware review-board composition.

The default target is four seats, with a floor of three. The primary vendor order
is Grok, Claude, Codex, Gemini, using ``_VENDOR_SEAT`` models and efforts (high
for every vendor). Gemini's model may be overridden by the
caller or resolved from the configured default.

Production probes require review-composition authorization and check both PATH
availability and subscription authentication. Excluded vendors have typed reasons
and replacement-seat metadata. Remaining vendors receive distinct-lens backfill
in round-robin order. No available authenticated vendor yields an empty board;
backfill stops if the finite lens cycle is exhausted. Static injected probes can
build snapshots without live admission.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
import os
import threading
from typing import Any, NamedTuple
import weakref

from .registries import DEFAULT_HARNESS_REGISTRY
from .schema import Board, Seat, vendor_family


def prepare_review_composition_authorization():
    """Expose the pre-effect review authorization at the composition seam."""
    from .backing import prepare_review_composition_authorization as prepare

    return prepare()


def revalidate_review_composition_authorization(authorization) -> None:
    """Reject an absent or forged composition authorization before probes."""
    from .backing import revalidate_review_composition_authorization as revalidate

    revalidate(authorization)


def _composition_authorization():
    from .backing import current_review_composition_authorization

    return current_review_composition_authorization()


def _clear_composition_authorization() -> None:
    from .backing import clear_review_composition_authorization

    clear_review_composition_authorization()


def _uses_production_composition_probe(
    is_available: Callable[[str], bool] | None,
    auth_ok: Callable[[str], bool] | None,
) -> bool:
    """Keep static injected probes hermetic, never treat real probes as static."""
    production_availability = (
        is_available is DEFAULT_HARNESS_REGISTRY.is_available
        or (
            getattr(is_available, "__self__", None) is DEFAULT_HARNESS_REGISTRY
            and getattr(is_available, "__func__", None)
            is getattr(type(DEFAULT_HARNESS_REGISTRY), "is_available", None)
        )
    )
    return (
        is_available is None
        or auth_ok is None
        or production_availability
        or auth_ok is default_board_auth_ok
    )

# Ideal per-vendor seat, in deterministic composition order. Each vendor runs at
# the panel default effort with a distinct primary lens.
_VENDOR_ORDER: tuple[str, ...] = ("grok", "claude", "codex", "gemini")
_VENDOR_SEAT: dict[str, dict[str, str]] = {
    "grok": {"model": "grok-4.7", "harness": "grok", "effort": "high", "lens": "adversarial"},
    "claude": {"model": "claude-opus-5-6", "harness": "claude", "effort": "high", "lens": "correctness"},
    "codex": {"model": "gpt-6.3-astra", "harness": "codex", "effort": "high", "lens": "red-team"},
    "gemini": {"model": "gemini-4-neon", "harness": "gemini", "effort": "high", "lens": "alternative-approach"},
}

# Distinct lenses the backfill cycles through (each vendor's primary lens is drawn
# from this set, so backfill naturally hands a vendor a lens it does not yet hold).
# Longer than the floor so a single available vendor can always fill to target with
# distinct lenses.
LENS_CYCLE: tuple[str, ...] = (
    "adversarial",
    "correctness",
    "red-team",
    "opposing-counsel",
    "conservative",
    "alternative-approach",
)

DEFAULT_TARGET_SEATS = 4
FLOOR_SEATS = 3


def _seat_for(vendor: str, lens: str, gemini_model: str | None = None) -> Seat:
    spec = _VENDOR_SEAT[vendor]
    model = gemini_model if vendor == "gemini" and gemini_model is not None else spec["model"]
    return Seat(model=model, effort=spec["effort"], harness=spec["harness"], lens=lens)


# --- excluded seats (agent-harness#1431) -------------------------------------------------
#
# A seat is never dropped silently. Every vendor the composer leaves out is returned as an
# ``ExcludedSeat`` naming the seat the board would have had, a typed reason and the one
# thing to run. The reason is the probe's OWN refusal code when it raised one that the
# seat-notice table knows (``agy_image_unqualified``, ``seat_profile_unavailable``, ...),
# so composition and the seat's own notice say the same thing; otherwise it is one of the
# composition codes below.

SEAT_CLI_NOT_ON_PATH = "board_seat_cli_not_on_path"
SEAT_PROBE_FAILED = "board_seat_probe_failed"
SEAT_CLI_NEEDS_COMPANION_FILES = "board_seat_cli_needs_companion_files"
SEAT_PROBE_TIMED_OUT = "board_seat_probe_timed_out"
SEAT_SCRATCH_UNAVAILABLE = "board_seat_scratch_unavailable"
SEAT_NOT_LOGGED_IN = "board_seat_not_logged_in"
SEAT_UNAUTHENTICATED = "board_seat_unauthenticated"

#: code -> (why, fix). ``{cli}`` is the vendor's CLI binary, ``{probe}`` the probe that failed.
_EXCLUSION_TEXT: dict[str, tuple[str, str]] = {
    SEAT_CLI_NOT_ON_PATH: (
        "the `{cli}` CLI is not on PATH",
        "install the `{cli}` CLI on PATH, then re-run"),
    SEAT_PROBE_FAILED: (
        "the availability probe `{probe}` did not succeed",
        "run `{probe}` yourself and repair what it reports, then re-run"),
    SEAT_CLI_NEEDS_COMPANION_FILES: (
        "the `{cli}` on PATH is a launcher script, and the isolated availability probe "
        "`{probe}` does not have the other files it needs",
        "put the directory of the self-contained `{cli}` binary first on PATH, ahead of the "
        "launcher script, then re-run"),
    SEAT_PROBE_TIMED_OUT: (
        "the availability probe `{probe}` did not answer in time",
        "run `{probe}` yourself; when it answers promptly, re-run"),
    SEAT_SCRATCH_UNAVAILABLE: (
        "scratch space for the availability probe `{probe}` was refused",
        "free disk space or configure a disk-backed staging/scratch directory (or unset `PHASE_LOOP_SANDBOX_REFUSE_RAM`), then re-run"),
    SEAT_NOT_LOGGED_IN: (
        "`{probe}` does not report a logged-in subscription session",
        "log in to the `{cli}` CLI as yourself, check with `{probe}`, then re-run"),
    SEAT_UNAUTHENTICATED: (
        "the vendor's authentication gate did not pass",
        "log in to the `{cli}` CLI as yourself, then re-run"),
}


@dataclass(frozen=True)
class ExcludedSeat:
    """One seat the composer left out, and why (agent-harness#1431)."""

    vendor: str
    #: The seat the board would have seated for this vendor.
    seat_key: str
    code: str
    why: str
    fix: str
    #: The backfilled seat that took its place, or ``None`` when nothing did.
    replaced_by: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {"vendor": self.vendor, "seat_key": self.seat_key, "code": self.code,
                "why": self.why, "fix": self.fix, "replaced_by": self.replaced_by}

    def render(self) -> str:
        replaced = f"; replaced by {self.replaced_by}" if self.replaced_by else "; not replaced"
        return f"{self.seat_key} excluded [{self.code}]: {self.why} -- fix: {self.fix}{replaced}"


@dataclass(frozen=True)
class CompositionOutcome:
    status: str
    code: str | None
    unmet_slots: tuple[str, ...]
    fix: str


class ReviewComposition(NamedTuple):
    """A composed board with every seat the composer left out of it."""

    board: Board
    excluded: tuple[ExcludedSeat, ...]

    def policy_outcome(self, tier="plan", *, seat_aliases=None) -> CompositionOutcome:
        """Validate the composed board against the unchanged landing policy."""
        from .. import panel_invoker as pi

        policy = pi.review_policy_for_tier(tier)
        try:
            pi._validate_review_board_policy(self.board, policy, seat_aliases)
        except pi.PresidentPolicyError:
            aliases = dict(pi.DEFAULT_REVIEW_SEAT_ALIASES)
            aliases.update(seat_aliases or {})
            actual = Counter(aliases.get(s.model, s.model) for s in self.board.seats)
            unmet = tuple((Counter(policy.required_seats) - actual).elements())
            return CompositionOutcome(
                "policy_refused", "review_composition_refused", unmet,
                "restore the required vendor subscription sessions and check the board policy, then re-run the board",
            )
        return CompositionOutcome("admitted", None, (), "")


# Per-board exclusions keyed by ``id(board)`` with weakref eviction (agent-harness#1521).
# ``compose_review_board`` keeps returning a bare ``Board`` (callers and their tests pin
# that), so each composed board's exclusions stay attached for THAT board's lifetime,
# surviving later compositions and cross-thread handoffs, and are evicted automatically
# when the board is garbage-collected. Matched by object identity (``ref() is board``),
# never by value equality, so fixtures and copies never inherit another board's exclusions.
_BOARD_EXCLUSIONS: dict[int, tuple[weakref.ref[Board], tuple[ExcludedSeat, ...]]] = {}
_BOARD_EXCLUSIONS_LOCK = threading.RLock()


def _record_board_exclusions(board: Board, excluded: tuple[ExcludedSeat, ...]) -> None:
    if not excluded:
        return
    board_id = id(board)

    def _evict(dead_ref: weakref.ref[Board], *, _id: int = board_id) -> None:
        with _BOARD_EXCLUSIONS_LOCK:
            current = _BOARD_EXCLUSIONS.get(_id)
            if current is not None and current[0] is dead_ref:
                _BOARD_EXCLUSIONS.pop(_id, None)

    ref = weakref.ref(board, _evict)
    with _BOARD_EXCLUSIONS_LOCK:
        _BOARD_EXCLUSIONS[board_id] = (ref, excluded)


def composition_exclusions(board: Board) -> tuple[ExcludedSeat, ...]:
    """The seats left out when ``board`` was composed; ``()`` for any other board.

    Matched by object identity and retained for ``board``'s lifetime (surviving later
    compositions and cross-thread handoffs; agent-harness#1521), so a fixture, a copy, or
    a board from a replaced composer never inherits another board's exclusions."""
    with _BOARD_EXCLUSIONS_LOCK:
        entry = _BOARD_EXCLUSIONS.get(id(board))
        if entry is None:
            return ()
        ref, excluded = entry
        return excluded if ref() is board else ()


def _vendor_cli(vendor: str) -> str:
    try:
        return DEFAULT_HARNESS_REGISTRY.get(vendor).cli
    except Exception:
        return vendor


def _exclusion(vendor: str, code: str, *, probe: str = "", why: str | None = None,
               fix: str | None = None) -> ExcludedSeat:
    spec = _VENDOR_SEAT[vendor]
    text_why, text_fix = _EXCLUSION_TEXT.get(code, ("", ""))
    names = {"cli": _vendor_cli(vendor), "probe": probe}
    return ExcludedSeat(
        vendor=vendor, seat_key=_seat_for(vendor, spec["lens"]).seat_key, code=code,
        why=why if why is not None else text_why.format(**names),
        fix=fix if fix is not None else text_fix.format(**names),
    )


def _excluded_seat_from_refusal(vendor: str, refusal: Any) -> ExcludedSeat:
    if refusal is None:
        return _exclusion(vendor, SEAT_UNAUTHENTICATED)
    if refusal.kind == "raised" and refusal.code is not None:
        from ..seat_jail import notice_text

        entry = notice_text(refusal.code, harness=vendor)
        if entry is not None:
            _what, why, fix = entry
            return _exclusion(vendor, refusal.code, probe=refusal.probe, why=why, fix=fix)
    code = {
        "timed_out": SEAT_PROBE_TIMED_OUT,
        "not_logged_in": SEAT_NOT_LOGGED_IN,
        "scratch_unavailable": SEAT_SCRATCH_UNAVAILABLE,
        "needs_companion_files": SEAT_CLI_NEEDS_COMPANION_FILES,
    }.get(refusal.kind, SEAT_PROBE_FAILED)
    excluded = _exclusion(vendor, code, probe=refusal.probe)
    if refusal.kind == "raised" and refusal.exception:
        named = refusal.code or refusal.exception
        return replace(excluded, why=f"{excluded.why} ({named})")
    if refusal.kind == "nonzero_exit":
        return replace(excluded, why=f"{excluded.why} (exit {refusal.returncode})")
    return excluded


def default_board_auth_refusal(vendor: str) -> ExcludedSeat:
    """Why ``default_board_auth_ok(vendor)`` just said no, as an ``ExcludedSeat``.

    Reads the refusal the gate recorded (``executor_availability.auth_refusal_for``); it
    runs no probe. A typed refusal the seat-notice table knows keeps its code and the
    table's own why/fix."""
    from ..capability_registry import capability_registry
    from ..executor_availability import auth_refusal_for

    try:
        record = capability_registry().get(vendor)
        probes = tuple(getattr(record, "auth_preflight_probes", ()) or ())
        refusal = auth_refusal_for(vendor, probes)
    except Exception:
        refusal = None
    return _excluded_seat_from_refusal(vendor, refusal)


def _evaluate_board_auth_probe(
    auth_probe: Callable[[str], bool],
    vendor: str,
) -> tuple[bool, ExcludedSeat | None]:
    """Run ``auth_probe(vendor)`` while capturing any paired ``auth_verdict_for`` refusal
    from the exact same evaluation (agent-harness#1523).

    Always invokes ``auth_probe`` so monkeypatched ``default_board_auth_ok`` callbacks
    and HARDEN ordering spies remain authoritative, while keeping the real registry
    gate's verdict and refusal atomic under concurrent cache misses."""
    from ..capability_registry import capability_registry
    from ..executor_availability import capture_auth_verdict

    with capture_auth_verdict() as captured:
        ok = bool(auth_probe(vendor))
    if ok:
        return True, None
    try:
        gate = capability_registry().get(vendor)
        probes = tuple(getattr(gate, "auth_preflight_probes", ()) or ())
    except Exception:
        probes = ()
    key = (vendor, probes)
    if key in captured:
        return False, _excluded_seat_from_refusal(vendor, captured[key][1])
    if auth_probe is _ORIGINAL_DEFAULT_BOARD_AUTH_OK:
        return False, default_board_auth_refusal(vendor)
    return False, _exclusion(vendor, SEAT_UNAUTHENTICATED)


def default_board_auth_verdict(vendor: str) -> tuple[bool, ExcludedSeat | None]:
    """Evaluate ``default_board_auth_ok(vendor)`` and return its paired ``ExcludedSeat``
    from the exact same probe/cache evaluation, preventing concurrent probes from
    overwriting the refusal between verdict and explanation (agent-harness#1523)."""
    return _evaluate_board_auth_probe(default_board_auth_ok, vendor)


def default_board_auth_ok(vendor: str) -> bool:
    """Production auth gate for a board vendor (REVIEWGOV-W1 / #151).

    Reuses the executor's OWN cached, timeout-bounded, fail-closed ``auth_ok`` — the
    closure ``capability_registry`` binds onto each record, which wraps
    ``executor_availability.auth_ok_for`` over that record's
    ``auth_preflight_probes`` (the same probes ``run_auth_preflight`` uses). So the
    board's auth verdict is single-sourced with the dispatch path's, cached across
    the board's seats, and never re-implements probing. A board vendor with no
    registered capability record, or whose gate raises, fails CLOSED (treated as
    unauthed → dropped → backfilled). The board vendors (grok/claude/codex/gemini)
    map 1:1 onto executor names. Import is function-local to avoid the
    ``advisor_board`` ↔ ``capability_registry`` import cycle."""
    from ..capability_registry import capability_registry

    try:
        gate = capability_registry().get(vendor)
        auth_ok = getattr(gate, "auth_ok", None) if gate is not None else None
        return bool(auth_ok()) if auth_ok is not None else False
    except Exception:
        return False


_ORIGINAL_DEFAULT_BOARD_AUTH_OK = default_board_auth_ok


def compose_review_board(
    *,
    is_available: Callable[[str], bool] | None = None,
    auth_ok: Callable[[str], bool] | None = None,
    target: int = DEFAULT_TARGET_SEATS,
    floor: int = FLOOR_SEATS,
    name: str = "code-review",
    purpose: str = "code-review",
    gemini_model: str | None = None,
    landing_tier: str | None = None,
) -> Board:
    """Compose the availability-aware review board (``compose_review_board_report().board``).

    The seats it left out, and why, are ``composition_exclusions(board)``."""
    composed = compose_review_board_report(
        is_available=is_available, auth_ok=auth_ok, target=target, floor=floor,
        name=name, purpose=purpose, gemini_model=gemini_model, landing_tier=landing_tier,
    )
    if composed.excluded and not composition_exclusions(composed.board):
        _record_board_exclusions(composed.board, composed.excluded)
    return composed.board


def compose_review_board_report(
    *,
    is_available: Callable[[str], bool] | None = None,
    auth_ok: Callable[[str], bool] | None = None,
    target: int = DEFAULT_TARGET_SEATS,
    floor: int = FLOOR_SEATS,
    name: str = "code-review",
    purpose: str = "code-review",
    gemini_model: str | None = None,
    landing_tier: str | None = None,
) -> ReviewComposition:
    """Compose the availability-aware review board, with every seat it left out.

    A vendor is seated only when it is BOTH reachable AND authenticated —
    composition gates on ``is_available ∧ auth_ok`` (REVIEWGOV IF-0-REVIEWGOV-1 /
    #151). A PATH-present-but-unauthenticated vendor (e.g. a ``grok`` binary on PATH
    with no logged-in session) is treated as **down**: it is dropped and its seat is
    backfilled onto an authenticated vendor with a distinct lens, exactly like a
    PATH-absent vendor. This closes the hole where the board composed on PATH alone
    and seated a vendor whose leg would then fail-closed to DEGRADED.

    ``is_available(vendor) -> bool`` decides reachability; it defaults to the
    advisor-board's canonical PATH probe (``DEFAULT_HARNESS_REGISTRY.is_available``)
    so composition is registration-driven and grok is probed exactly like
    codex/gemini/claude.

    ``auth_ok(vendor) -> bool`` decides authentication; it defaults to
    ``default_board_auth_ok`` (the cached, timeout-bounded, fail-closed
    ``auth_ok_for`` gate), so the production default is genuinely auth-aware.

    **Injected probes:** when ``is_available`` is supplied but ``auth_ok`` is
    absent, auth defaults to pass-through (every vendor treated authed), while
    live composition admission still applies. Supply ``auth_ok`` explicitly to
    simulate authentication, or use ``default_board_auth_ok`` for the real gate.
    Import-time snapshots (``presets.CODE_REVIEW_BOARD`` and
    ``resolver._STANDIN_CODE_REVIEW``) supply BOTH pure callbacks explicitly so
    static catalog construction requires no live admission. Passing the actual
    registry availability method or ``default_board_auth_ok`` still requires
    live admission even when both arguments are supplied.

    Returns a ``Board`` of exactly ``target`` seats whenever ≥1 vendor is available
    and authed (never fewer than ``floor``); an empty board only when NO vendor is
    both up and authed.

    For a grounded landing tier, select the first eligible vendor in the president
    ladder and stop probing. The single seat replaces the target/floor and backfill rules.

    **Never silent (agent-harness#1431):** each vendor left out is returned as an
    ``ExcludedSeat`` -- the seat it would have held, the typed reason, the fix and the
    backfilled seat that replaced it. The reason of an injected ``auth_ok`` is not
    knowable here, so it is the generic ``board_seat_unauthenticated``.
    """
    grounded = False
    vendor_order = _VENDOR_ORDER
    if landing_tier is not None:
        from ..panel_invoker import (
            DEFAULT_REVIEW_SEAT_ALIASES, PRESIDENT_LADDER, PresidentPolicyError, review_policy_for_tier,
        )

        grounded = review_policy_for_tier(landing_tier).required_seats == ("grounded",)
        if grounded:
            # Use the aliases of the default seats to order vendors. A configured
            # Gemini model still occupies the same vendor slot.
            vendors_by_alias = {
                DEFAULT_REVIEW_SEAT_ALIASES.get(spec["model"]): vendor
                for vendor, spec in _VENDOR_SEAT.items()
            }
            missing = tuple(alias for alias in PRESIDENT_LADDER if alias not in vendors_by_alias)
            if missing:
                raise PresidentPolicyError(
                    "review_board_grounded_ladder_invalid",
                    f"built-in president ladder has no review seat for {', '.join(missing)}; "
                    "use a runtime with a complete built-in ladder",
                )
            vendor_order = tuple(vendors_by_alias[alias] for alias in PRESIDENT_LADDER)

    if not grounded and target < floor:
        raise ValueError(f"target {target} is below the floor {floor}")
    from .harness_mapping import gemini_default_model, validate_gemini_base_model

    if gemini_model is None:
        gemini_model = gemini_default_model(_VENDOR_SEAT["gemini"]["model"], review=True)
    else:
        gemini_model = validate_gemini_base_model(gemini_model, source="gemini_model")
    # A bare production composition executes availability and subscription-auth
    # probes. Bind and validate one operation before either probe can run. Injected
    # static probes remain pure configuration controls and require no authority.
    authorization = None
    if _uses_production_composition_probe(is_available, auth_ok):
        authorization = _composition_authorization()
        if authorization is None:
            authorization = prepare_review_composition_authorization()
        try:
            revalidate_review_composition_authorization(authorization)
        except Exception:
            _clear_composition_authorization()
            raise
    avail_probe = is_available if is_available is not None else DEFAULT_HARNESS_REGISTRY.is_available
    if auth_ok is not None:
        auth_probe = auth_ok
    elif is_available is not None:
        # Injected availability owns the gate: auth defaults to pass-through so a
        # simulation caller never shells out (see docstring test affordance).
        auth_probe = lambda _vendor: True  # noqa: E731
    else:
        auth_probe = default_board_auth_ok
    available: list[str] = []
    excluded: list[ExcludedSeat] = []
    try:
        for vendor in vendor_order:
            if not avail_probe(vendor):
                excluded.append(_exclusion(vendor, SEAT_CLI_NOT_ON_PATH))
                continue
            if auth_probe is default_board_auth_ok or auth_probe is _ORIGINAL_DEFAULT_BOARD_AUTH_OK:
                ok, seat_exclusion = _evaluate_board_auth_probe(auth_probe, vendor)
            else:
                ok, seat_exclusion = auth_probe(vendor), None
            if not ok:
                excluded.append(seat_exclusion or _exclusion(vendor, SEAT_UNAUTHENTICATED))
                continue
            if grounded and vendor == "grok":
                from ..seat_jail import NOTICES
                from ..seat_profile_grok import TOOL_SURFACE_UNVERIFIED, tool_surface_code

                code = tool_surface_code()
                if code is not None:
                    _, why, fix = NOTICES.get(code, NOTICES[TOOL_SURFACE_UNVERIFIED])
                    excluded.append(_exclusion(vendor, code, why=why, fix=fix))
                    continue
            if grounded:
                from ..seat_jail_autoqualify import REASON_FIXES
                from ..seat_route import cached_qualification_failure

                reason = cached_qualification_failure(vendor, os.environ)
                if reason is not None:
                    excluded.append(_exclusion(
                        vendor, "seat_jail_qualification_failed",
                        why=f"the current seat jail has a cached qualification failure ({reason})",
                        fix=REASON_FIXES[reason],
                    ))
                    continue
            available.append(vendor)
            if grounded:
                break
    finally:
        if authorization is not None:
            _clear_composition_authorization()

    def _composed(seats: tuple[Seat, ...], backfilled: tuple[Seat, ...] = ()) -> ReviewComposition:
        # The i-th excluded vendor is paired with the i-th backfilled seat.
        paired = tuple(
            replace(seat,
                    seat_key=_seat_for("gemini", _VENDOR_SEAT["gemini"]["lens"], gemini_model).seat_key
                    if seat.vendor == "gemini" else seat.seat_key,
                    replaced_by=backfilled[i].seat_key if i < len(backfilled) else None)
            for i, seat in enumerate(excluded))
        composed = ReviewComposition(Board(name=name, purpose=purpose, seats=seats), paired)
        _record_board_exclusions(composed.board, paired)
        return composed

    if not available:
        # Nothing to compose — the caller's run degrades wholesale. (The floor is a
        # count of INDEPENDENT reviewers to seat on AVAILABLE vendors; with zero up
        # there is no reviewer to seat, so an empty board is the honest result.)
        return _composed(())

    if grounded:
        vendor = available[0]
        return _composed((_seat_for(vendor, _VENDOR_SEAT[vendor]["lens"], gemini_model),))

    seats: list[Seat] = []
    used_keys: set[tuple[str, str, str]] = set()
    used_lenses: dict[str, set[str]] = defaultdict(set)

    def _add(vendor: str, lens: str) -> bool:
        spec = _VENDOR_SEAT[vendor]
        key = (vendor, spec["model"], lens)
        if key in used_keys:
            return False
        seats.append(_seat_for(vendor, lens, gemini_model))
        used_keys.add(key)
        used_lenses[vendor].add(lens)
        return True

    # Phase 1 — one vendor-pure seat per available vendor (its primary lens).
    for vendor in available:
        _add(vendor, _VENDOR_SEAT[vendor]["lens"])

    # Phase 2 — backfill to target, round-robin across available vendors, each next
    # seat carrying the vendor's next UNUSED lens from the cycle. A vendor that has
    # exhausted the lens cycle is skipped; the loop stops if no vendor can add a new
    # distinct seat (unreachable with target ≤ len(LENS_CYCLE) and ≥1 vendor).
    rr = 0
    while len(seats) < target:
        progressed = False
        for _ in range(len(available)):
            vendor = available[rr % len(available)]
            rr += 1
            next_lens = next((l for l in LENS_CYCLE if l not in used_lenses[vendor]), None)
            if next_lens is not None and _add(vendor, next_lens):
                progressed = True
                break
        if not progressed:
            break  # every available vendor exhausted its lens cycle

    return _composed(tuple(seats), tuple(seats[len(available):]))


class BoardIndependence(NamedTuple):
    """The cross-vendor independence of a composed board — the governance signal a
    consumer reads (e.g. gp's ``degraded_independence`` gate: auto_merge_disabled +
    human_signoff) so it never trusts a same-vendor backfilled panel as if it were
    cross-vendor independent."""

    level: str            # "independent" | "degraded" | "none"
    distinct_vendors: int
    seats: int


def board_independence(board: Board) -> BoardIndependence:
    """Report whether ``board`` is cross-vendor ``independent`` or ``degraded``.

    ``independent`` ONLY when every seat is a distinct vendor family (no backfill).
    Any repeated vendor family means correlated blind spots → ``degraded`` (e.g. a
    1-vendor board of 4 lens-varied seats). An empty board is ``none``. This is the
    field the availability-aware fallback was missing: the 4-vendor CR (grok +
    codex + gemini + claude, unanimous) flagged that a backfilled board looked
    identical to a true cross-vendor one, so a governed gate could not fire on the
    correlated-blind-spot risk."""
    families = [vendor_family(seat.model, seat.harness) for seat in board.seats]
    distinct = len(set(families))
    n = len(families)
    if n == 0:
        level = "none"
    elif distinct == n:
        level = "independent"
    else:
        level = "degraded"
    return BoardIndependence(level=level, distinct_vendors=distinct, seats=n)


__all__ = [
    "compose_review_board",
    "compose_review_board_report",
    "composition_exclusions",
    "default_board_auth_ok",
    "ExcludedSeat",
    "ReviewComposition",
    "LENS_CYCLE",
    "DEFAULT_TARGET_SEATS",
    "FLOOR_SEATS",
]


def composition_digest(board: "Board") -> str:
    """SHA-256 over the sorted ``seat_key``s of a composed board (REVIEWTRUTH early slice, D3).

    Order-independent and content-only: it binds a native fill to the exact set of seats the
    request was emitted for, so a peer seat lost or backfilled between the emit and invoke
    commands is a typed refusal (``native_fill_composition_drift``), never a silent 1-of-3.
    """
    import hashlib

    return hashlib.sha256("\n".join(sorted(seat.seat_key for seat in board.seats)).encode("utf-8")).hexdigest()
