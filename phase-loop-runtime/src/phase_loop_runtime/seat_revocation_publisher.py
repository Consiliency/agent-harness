"""Option A §5.2 monotonic ``seat_qualification_revocations.v1`` publisher.

Produces and self-verifies fresh, rollback-resistant, RFC 8785 JCS signed
``seat_qualification_revocations.v1`` documents for the scheduled 2-hour GitHub
Actions refresh workflow (``.github/workflows/seat-revocation-refresh.yml``):

- **Bounded TTL**: strictly ``0 < ttl_s <= MAX_REVOCATION_TTL_S`` (default 6h;
  2h scheduled refresh provides a 3x safety margin inside the fail-closed cliff).
- **Strict monotonic sequence**: ``next_sequence = max(prior_sequence + 1, floor_sequence)``.
  When a prior signed revocation document is supplied, its signature is verified
  before inheriting its ``sequence`` and unioning its active revocations (so a
  routine refresh can never silently drop an active revocation or roll back
  ``sequence``).
- **Round-trip self-verification**: before returning, the signed document is
  verified through
  :func:`~phase_loop_runtime.seat_qualification_receipt.verify_and_record_revocation_list`
  so an invalid or expired revocation list is never published.

Zero live vendor requests or network calls are performed by this module.
"""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from . import seat_qualification_receipt as _receipt

REVOCATION_REFRESH_INTERVAL_S = 2 * 3600  # 2 hours (3x safety margin inside 6h TTL)
DEFAULT_REVOCATION_TTL_S = _receipt.MAX_REVOCATION_TTL_S  # 6 hours per §5.2
REVOCATION_SOURCE_SCHEMA = "seat_revocation_source_list.v1"
DEFAULT_REVOCATION_PRINCIPAL = "consiliency-revocations"

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_PRINCIPAL_RE = re.compile(r"\A[A-Za-z0-9._:@/-]{1,128}\Z", re.ASCII)


class RevocationPublishError(ValueError):
    """Typed fail-closed error raised when revocation publishing invariants fail."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _is_strict_int(value: object) -> bool:
    return type(value) is int


def normalize_revocation_entries(
    *,
    revoked_binary_sha256s: Sequence[str] = (),
    revoked_qualifier_ids: Sequence[str] = (),
) -> tuple[list[str], list[str]]:
    """Validate, deduplicate, and canonically sort binary digest & qualifier revocations."""
    if not isinstance(revoked_binary_sha256s, (list, tuple, set, frozenset)):
        raise RevocationPublishError(
            "revocation_binary_list_invalid",
            "revoked_binary_sha256s must be a sequence of 64-hex strings",
        )
    if not isinstance(revoked_qualifier_ids, (list, tuple, set, frozenset)):
        raise RevocationPublishError(
            "revocation_qualifier_list_invalid",
            "revoked_qualifier_ids must be a sequence of principal strings",
        )

    bins: set[str] = set()
    for item in revoked_binary_sha256s:
        if not isinstance(item, str) or _HEX64_RE.fullmatch(item) is None:
            raise RevocationPublishError(
                "revocation_binary_digest_invalid",
                f"invalid binary sha256 {item!r}",
            )
        bins.add(item)

    quals: set[str] = set()
    for item in revoked_qualifier_ids:
        if not isinstance(item, str) or _PRINCIPAL_RE.fullmatch(item) is None:
            raise RevocationPublishError(
                "revocation_qualifier_id_invalid",
                f"invalid qualifier_id {item!r}",
            )
        quals.add(item)

    return sorted(bins), sorted(quals)


def compute_next_sequence(
    *,
    prior_sequence: int = 0,
    floor_sequence: int = 1,
) -> int:
    """Compute a strictly advancing revocation sequence number."""
    if not _is_strict_int(prior_sequence) or prior_sequence < 0:
        raise RevocationPublishError(
            "revocation_prior_sequence_invalid",
            f"prior_sequence must be a non-negative int, got {prior_sequence!r}",
        )
    if not _is_strict_int(floor_sequence) or floor_sequence < 1:
        raise RevocationPublishError(
            "revocation_floor_sequence_invalid",
            f"floor_sequence must be a positive int, got {floor_sequence!r}",
        )
    return max(prior_sequence + 1, floor_sequence)


def verify_revocation_monotonic_advance(
    previous_doc: Mapping[str, Any],
    next_doc: Mapping[str, Any],
    *,
    allow_unrevoke: bool = False,
) -> None:
    """Assert ``next_doc`` strictly advances ``sequence`` and preserves active revocations."""
    if not isinstance(previous_doc, Mapping) or not isinstance(next_doc, Mapping):
        raise RevocationPublishError("revocation_doc_invalid", "revocation documents must be mappings")
    prev_seq = previous_doc.get("sequence")
    next_seq = next_doc.get("sequence")
    if not _is_strict_int(prev_seq) or not _is_strict_int(next_seq) or next_seq <= prev_seq:
        raise RevocationPublishError(
            "revocation_sequence_not_monotonic",
            f"sequence must strictly increase ({prev_seq!r} -> {next_seq!r})",
        )
    if not allow_unrevoke:
        raw_prev_bins = previous_doc.get("revoked_binary_sha256s")
        raw_next_bins = next_doc.get("revoked_binary_sha256s")
        raw_prev_quals = previous_doc.get("revoked_qualifier_ids")
        raw_next_quals = next_doc.get("revoked_qualifier_ids")
        prev_bins_list, prev_quals_list = normalize_revocation_entries(
            revoked_binary_sha256s=() if raw_prev_bins is None else raw_prev_bins,
            revoked_qualifier_ids=() if raw_prev_quals is None else raw_prev_quals,
        )
        next_bins_list, next_quals_list = normalize_revocation_entries(
            revoked_binary_sha256s=() if raw_next_bins is None else raw_next_bins,
            revoked_qualifier_ids=() if raw_next_quals is None else raw_next_quals,
        )
        dropped_bins = sorted(set(prev_bins_list) - set(next_bins_list))
        if dropped_bins:
            raise RevocationPublishError(
                "revocation_active_binary_dropped",
                f"refusing to silently drop revoked binaries: {dropped_bins}",
            )
        dropped_quals = sorted(set(prev_quals_list) - set(next_quals_list))
        if dropped_quals:
            raise RevocationPublishError(
                "revocation_active_qualifier_dropped",
                f"refusing to silently drop revoked qualifiers: {dropped_quals}",
            )


def build_and_sign_revocation_list(
    *,
    key_path: Path,
    allowed_signers_path: Path,
    principal: str = DEFAULT_REVOCATION_PRINCIPAL,
    revoked_binary_sha256s: Sequence[str] = (),
    revoked_qualifier_ids: Sequence[str] = (),
    prior_revocation_doc: Mapping[str, Any] | None = None,
    require_prior: bool = False,
    floor_sequence: int = 1,
    allow_unrevoke: bool = False,
    now_epoch: int | None = None,
    ttl_s: int = DEFAULT_REVOCATION_TTL_S,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Build, sign, and round-trip self-verify a fresh ``seat_qualification_revocations.v1``.

    When ``prior_revocation_doc`` is provided, its Ed25519 signature and schema are
    verified first (note: an expired prior doc is still accepted for sequence/entry
    continuity so recovery after an outage can advance cleanly, while an invalidly
    signed prior doc fails closed). Active revocations from ``prior_revocation_doc``
    are unioned with the new entries unless ``allow_unrevoke=True``. When
    ``require_prior=True`` (the scheduled refresh mode), a missing prior document
    fails closed instead of silently resetting sequence or revocations.
    """
    if not isinstance(principal, str) or _PRINCIPAL_RE.fullmatch(principal) is None:
        raise RevocationPublishError("revocation_principal_invalid", f"invalid principal {principal!r}")
    if not _is_strict_int(ttl_s) or ttl_s <= 0 or ttl_s > _receipt.MAX_REVOCATION_TTL_S:
        raise RevocationPublishError(
            "revocation_ttl_invalid",
            f"ttl_s must satisfy 1 <= ttl_s <= {_receipt.MAX_REVOCATION_TTL_S}, got {ttl_s!r}",
        )
    if now_epoch is not None and not _is_strict_int(now_epoch):
        raise RevocationPublishError("revocation_now_invalid", f"now_epoch must be an integer, got {now_epoch!r}")
    now = int(time.time()) if now_epoch is None else now_epoch
    if now <= 0:
        raise RevocationPublishError("revocation_now_invalid", f"now_epoch must be positive, got {now!r}")

    # Validate caller-supplied lists BEFORE any unpacking/union so a bare string is never iterated by character.
    req_bins, req_quals = normalize_revocation_entries(
        revoked_binary_sha256s=revoked_binary_sha256s,
        revoked_qualifier_ids=revoked_qualifier_ids,
    )

    runner_kwargs = {"runner": runner} if runner is not None else {}

    if require_prior and prior_revocation_doc is None:
        raise RevocationPublishError(
            "prior_revocation_missing",
            "refusing silent reset without a prior signed revocation list",
        )

    prior_seq = 0
    inherited_bins: list[str] = []
    inherited_quals: list[str] = []
    if prior_revocation_doc is not None:
        if (
            not isinstance(prior_revocation_doc, Mapping)
            or prior_revocation_doc.get("schema") != _receipt.REVOCATIONS_SCHEMA
        ):
            raise RevocationPublishError("prior_revocation_schema_invalid", "invalid prior revocation schema")
        sig_ok, sig_reason, _ = _receipt.verify_jcs_signature(
            prior_revocation_doc,
            allowed_signers_path=allowed_signers_path,
            expected_namespace=_receipt.REVOCATION_SIGNATURE_NAMESPACE,
            expected_principal=principal,
            **runner_kwargs,
        )
        if not sig_ok:
            raise RevocationPublishError(
                f"prior_revocation_{sig_reason}",
                "refusing to advance from unverified prior revocation list",
            )
        raw_prior_seq = prior_revocation_doc.get("sequence")
        if not _is_strict_int(raw_prior_seq) or raw_prior_seq < 1:
            raise RevocationPublishError("prior_revocation_sequence_invalid", f"bad sequence {raw_prior_seq!r}")
        prior_seq = raw_prior_seq
        if not allow_unrevoke:
            inherited_bins, inherited_quals = normalize_revocation_entries(
                revoked_binary_sha256s=prior_revocation_doc.get("revoked_binary_sha256s") or (),
                revoked_qualifier_ids=prior_revocation_doc.get("revoked_qualifier_ids") or (),
            )

    new_bins, new_quals = normalize_revocation_entries(
        revoked_binary_sha256s=[*inherited_bins, *req_bins],
        revoked_qualifier_ids=[*inherited_quals, *req_quals],
    )
    next_seq = compute_next_sequence(prior_sequence=prior_seq, floor_sequence=floor_sequence)

    unsigned = {
        "schema": _receipt.REVOCATIONS_SCHEMA,
        "sequence": next_seq,
        "issued_at": now,
        "expires_at": now + ttl_s,
        "revoked_binary_sha256s": new_bins,
        "revoked_qualifier_ids": new_quals,
    }
    signed = _receipt.sign_jcs_payload(
        unsigned,
        key_path=key_path,
        principal=principal,
        namespace=_receipt.REVOCATION_SIGNATURE_NAMESPACE,
        **runner_kwargs,
    )

    if prior_revocation_doc is not None:
        verify_revocation_monotonic_advance(
            prior_revocation_doc,
            signed,
            allow_unrevoke=allow_unrevoke,
        )

    # Round-trip self-verification through the production consumer verifier before publishing.
    with tempfile.TemporaryDirectory(prefix="seat-rev-selfcheck-") as td:
        check = _receipt.verify_and_record_revocation_list(
            signed,
            allowed_signers_path=allowed_signers_path,
            watermark_path=Path(td) / "selfcheck-watermark.json",
            now_epoch=now,
            expected_principal=principal,
            **runner_kwargs,
        )
        if not check.valid:
            raise RevocationPublishError(
                f"revocation_selfcheck_failed:{check.reason}",
                "freshly signed revocation list failed consumer self-verification",
            )

    return signed
