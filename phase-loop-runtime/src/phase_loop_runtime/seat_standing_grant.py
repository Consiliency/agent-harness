"""Disabled-by-default ``grok_standing_grant.v1`` and single-use owner-signed
``mode="board_cost_measurement"`` authorization & durable consumption ledger
(Option A Stage 3C foundation).

Implements §§2, 6, 7.1, and 10 of the Codex-approved Option A automated
self-qualification plan (``docs/proposals/option-a-automated-qualification-plan.md``):

- **Disabled-by-default standing grant (``grok_standing_grant.v1``)**:
  - Signed with the owner's Ed25519 key over RFC 8785 JCS bytes via
    ``seat_qualification_receipt.sign_jcs_payload`` / ``verify_jcs_signature``.
  - Defaults strictly to ``enabled=False``; refuses Display Grok and ``ai`` as a
    qualification host; enforces hard request ceilings (``<= 4`` per version,
    ``<= 15`` per UTC day) and ``release_channel == "latest"``.
  - Refuses ``enabled=True`` unless BOTH mandatory §7.1 pre-activation prerequisites
    (measured Grok sign-in token lifetime + measured row-window board HTTP POST cost)
    are attached by SHA-256 digest OR explicitly waived by the owner.
- **Single-use ``mode="board_cost_measurement"`` authorization & consumption store**:
  - Owner-signed, non-renewable, short-lived (``<= 24h``) single-use token bound to
    exact ``run_id``, ``host_identity`` (never ``"ai"``), ``board_composition``,
    exact open-FD ``subject_digests`` for every leg, approved jail ``policy_version`` /
    ``policy_context_digest`` / ``launch_digest``, ``expires_at``, process-start ceiling
    (``<= 13`` per ``seat_window_supply.required_envelope("grok")``), and hard HTTP POST
    ceiling.
  - Requires verified open-FD provenance, approved jail projection, fresh non-revocation,
    local ``execfind`` pass, valid sign-in expiry, and CI/OIDC portable proof before
    consuming the token durably under exclusive ``flock`` (preventing any replay).
  - Emits cost telemetry ONLY (``emits_qualification_receipt=False``,
    ``admits_build=False``) — never writes a qualification receipt and never admits any
    vendor build.

Zero live/credentialed vendor requests are performed by this module.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import seat_qualification_ledger as _ledger
from . import seat_qualification_receipt as _receipt

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows import compatibility
    fcntl = None  # type: ignore[assignment]

GROK_STANDING_GRANT_SCHEMA = "grok_standing_grant.v1"
BOARD_COST_MEASUREMENT_TOKEN_SCHEMA = "board_cost_measurement_token.v1"
BOARD_COST_MEASUREMENT_RESULT_SCHEMA = "board_cost_measurement_result.v1"
BOARD_COST_CONSUMPTION_STORE_SCHEMA = "board_cost_measurement_consumed.v1"

STANDING_GRANT_SIGNATURE_NAMESPACE = "consiliency-grok-standing-grant-v1"
BOARD_COST_TOKEN_SIGNATURE_NAMESPACE = "consiliency-board-cost-measurement-v1"

TRUST_MODEL_HYBRID_CI_OIDC = "hybrid_ci_oidc"
TRUST_MODEL_HOST_KEY_ONLY = "host_key_only"
_VALID_TRUST_MODES: frozenset[str] = frozenset(
    {TRUST_MODEL_HYBRID_CI_OIDC, TRUST_MODEL_HOST_KEY_ONLY}
)

GROK_ROW_WINDOW_MAX_PROCESS_STARTS = 13
GROK_ROW_WINDOW_MAX_HTTP_POSTS = 64
MAX_MEASUREMENT_TOKEN_TTL_S = 24 * 3600
MAX_STANDING_GRANT_TTL_S = 30 * 24 * 3600  # 30 days per Option A Rev 5 §2 & §10

_FORBIDDEN_QUALIFICATION_HOSTS: frozenset[str] = frozenset({"ai", "display", "display-grok"})
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_RUN_ID_RE = re.compile(r"\A[A-Za-z0-9._-]{8,128}\Z", re.ASCII)
_HOST_ID_RE = re.compile(r"\A[A-Za-z0-9._-]{1,128}\Z", re.ASCII)


class StandingGrantError(ValueError):
    """Typed fail-closed error raised by standing-grant or measurement-token validation."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class StandingGrantCheckResult:
    active: bool
    valid_signature: bool
    reason: str
    principal: str | None = None
    host_identity: str | None = None
    trust_mode: str | None = None
    max_requests_per_version: int = 0
    max_requests_per_utc_day: int = 0


@dataclass(frozen=True)
class BoardCostAuthorizationDecision:
    admitted: bool
    reason: str
    run_id: str | None = None
    token_digest: str | None = None
    principal: str | None = None
    max_process_starts: int = 0
    max_http_posts: int = 0
    emits_qualification_receipt: bool = False
    admits_build: bool = False


def _is_strict_int(value: object) -> bool:
    return type(value) is int


def _is_forbidden_host(host_identity: str) -> bool:
    lowered = host_identity.strip().lower()
    if lowered in _FORBIDDEN_QUALIFICATION_HOSTS:
        return True
    return lowered.startswith("ai.") or "display" in lowered


def _validate_prerequisites_block(block: object) -> tuple[bool, str]:
    if not isinstance(block, Mapping):
        return False, "activation_prerequisites_malformed"
    expected_keys = {
        "token_lifetime_measurement_sha256",
        "token_lifetime_waiver",
        "board_post_measurement_sha256",
        "board_post_waiver",
    }
    if set(block.keys()) != expected_keys:
        return False, "activation_prerequisites_keys_invalid"

    tl_sha = block["token_lifetime_measurement_sha256"]
    tl_waiver = block["token_lifetime_waiver"]
    bp_sha = block["board_post_measurement_sha256"]
    bp_waiver = block["board_post_waiver"]

    tl_ok = (isinstance(tl_sha, str) and _HEX64_RE.fullmatch(tl_sha) is not None) or (
        isinstance(tl_waiver, str) and bool(tl_waiver.strip())
    )
    bp_ok = (isinstance(bp_sha, str) and _HEX64_RE.fullmatch(bp_sha) is not None) or (
        isinstance(bp_waiver, str) and bool(bp_waiver.strip())
    )
    if tl_sha is not None and not (isinstance(tl_sha, str) and _HEX64_RE.fullmatch(tl_sha)):
        return False, "token_lifetime_measurement_sha256_invalid"
    if bp_sha is not None and not (isinstance(bp_sha, str) and _HEX64_RE.fullmatch(bp_sha)):
        return False, "board_post_measurement_sha256_invalid"
    if tl_waiver is not None and not (isinstance(tl_waiver, str) and tl_waiver.strip()):
        return False, "token_lifetime_waiver_invalid"
    if bp_waiver is not None and not (isinstance(bp_waiver, str) and bp_waiver.strip()):
        return False, "board_post_waiver_invalid"

    if not tl_ok:
        return False, "activation_missing_token_lifetime_measurement_or_waiver"
    if not bp_ok:
        return False, "activation_missing_board_post_measurement_or_waiver"
    return True, "ok"


def _validate_approved_sandbox_rules_block(
    block: object,
    *,
    require_populated: bool,
) -> tuple[bool, str]:
    if not isinstance(block, Mapping):
        return False, "approved_sandbox_rules_malformed"
    expected_keys = {
        "policy_version",
        "policy_context_digest",
        "launch_digest",
        "egress_allowlist_digest",
    }
    if set(block.keys()) != expected_keys:
        return False, "approved_sandbox_rules_keys_invalid"

    pv = block["policy_version"]
    pcd = block["policy_context_digest"]
    ld = block["launch_digest"]
    ead = block["egress_allowlist_digest"]

    if not require_populated and pv is None and pcd is None and ld is None and ead is None:
        return True, "unset"

    if not isinstance(pv, str) or not pv.strip():
        return False, "approved_sandbox_rules_policy_version_invalid"
    if not isinstance(pcd, str) or _HEX64_RE.fullmatch(pcd) is None:
        return False, "approved_sandbox_rules_policy_context_digest_invalid"
    if not isinstance(ld, str) or _HEX64_RE.fullmatch(ld) is None:
        return False, "approved_sandbox_rules_launch_digest_invalid"
    if not isinstance(ead, str) or _HEX64_RE.fullmatch(ead) is None:
        return False, "approved_sandbox_rules_egress_allowlist_digest_invalid"
    return True, "ok"


def default_disabled_grok_standing_grant(
    *,
    host_identity: str = "dev0",
    trust_mode: str = TRUST_MODEL_HYBRID_CI_OIDC,
) -> dict[str, Any]:
    """Build the canonical disabled-by-default ``grok_standing_grant.v1`` document."""
    if not isinstance(host_identity, str) or not _HOST_ID_RE.fullmatch(host_identity) or _is_forbidden_host(host_identity):
        raise StandingGrantError("host_identity_forbidden", f"disallowed host_identity {host_identity!r}")
    if trust_mode not in _VALID_TRUST_MODES:
        raise StandingGrantError("trust_mode_invalid", f"unsupported trust_mode {trust_mode!r}")
    return {
        "schema": GROK_STANDING_GRANT_SCHEMA,
        "enabled": False,
        "vendor": "grok",
        "host_identity": host_identity,
        "release_channel": "latest",
        "trust_mode": trust_mode,
        "max_requests_per_version": _ledger.GROK_MAX_REQUESTS_PER_VERSION,
        "max_requests_per_utc_day": _ledger.GROK_MAX_REQUESTS_PER_UTC_DAY,
        "display_grok_refused": True,
        "ai_qualification_host_refused": True,
        "activated_at": None,
        "expires_at": None,
        "approved_sandbox_rules": {
            "policy_version": None,
            "policy_context_digest": None,
            "launch_digest": None,
            "egress_allowlist_digest": None,
        },
        "activation_prerequisites": {
            "token_lifetime_measurement_sha256": None,
            "token_lifetime_waiver": None,
            "board_post_measurement_sha256": None,
            "board_post_waiver": None,
        },
    }


def sign_standing_grant(
    grant: Mapping[str, Any],
    *,
    key_path: Path,
    principal: str,
) -> dict[str, Any]:
    """Sign a ``grok_standing_grant.v1`` document with the owner's Ed25519 key."""
    return _receipt.sign_jcs_payload(
        grant,
        key_path=key_path,
        principal=principal,
        namespace=STANDING_GRANT_SIGNATURE_NAMESPACE,
    )


def verify_standing_grant(
    grant: Mapping[str, Any],
    *,
    allowed_signers_path: Path,
    expected_host_identity: str,
    expected_policy_version: str | None = None,
    expected_policy_context_digest: str | None = None,
    expected_launch_digest: str | None = None,
    expected_egress_allowlist_digest: str | None = None,
    expected_principal: str | None = None,
    now: int | None = None,
) -> StandingGrantCheckResult:
    """Verify an owner-signed ``grok_standing_grant.v1`` document fail-closed.

    When ``enabled=True``, enforces:
    1. Bounded 30-day TTL: strict integer ``activated_at`` and finite ``expires_at`` with
       ``0 < expires_at - activated_at <= MAX_STANDING_GRANT_TTL_S`` and
       ``activated_at <= now < expires_at``.
    2. Exact sandbox-rule binding: ``approved_sandbox_rules`` matches the caller's current
       ``(expected_policy_version, expected_policy_context_digest, expected_launch_digest,
       expected_egress_allowlist_digest)`` so any sandbox-policy change voids the grant.
    3. Mandatory §7.1 pre-activation measurement digests or explicit owner waivers.
    """
    if not isinstance(expected_host_identity, str) or not _HOST_ID_RE.fullmatch(expected_host_identity):
        return StandingGrantCheckResult(False, False, "expected_host_identity_invalid")
    if _is_forbidden_host(expected_host_identity):
        return StandingGrantCheckResult(False, False, "qualification_host_forbidden")
    if not isinstance(grant, Mapping):
        return StandingGrantCheckResult(False, False, "grant_not_mapping")

    required_keys = {
        "schema",
        "enabled",
        "vendor",
        "host_identity",
        "release_channel",
        "trust_mode",
        "max_requests_per_version",
        "max_requests_per_utc_day",
        "display_grok_refused",
        "ai_qualification_host_refused",
        "activated_at",
        "expires_at",
        "approved_sandbox_rules",
        "activation_prerequisites",
        "signature",
    }
    if set(grant.keys()) != required_keys:
        return StandingGrantCheckResult(False, False, "grant_keys_invalid")

    sig_ok, sig_reason, principal = _receipt.verify_jcs_signature(
        grant,
        allowed_signers_path=allowed_signers_path,
        expected_namespace=STANDING_GRANT_SIGNATURE_NAMESPACE,
        expected_principal=expected_principal,
    )
    if not sig_ok:
        return StandingGrantCheckResult(False, False, sig_reason)

    if grant["schema"] != GROK_STANDING_GRANT_SCHEMA:
        return StandingGrantCheckResult(False, True, "schema_mismatch", principal=principal)
    if grant["vendor"] != "grok":
        return StandingGrantCheckResult(False, True, "vendor_mismatch", principal=principal)
    if grant["release_channel"] != "latest":
        return StandingGrantCheckResult(False, True, "release_channel_invalid", principal=principal)
    host_id = grant["host_identity"]
    if not isinstance(host_id, str) or _is_forbidden_host(host_id) or host_id != expected_host_identity:
        return StandingGrantCheckResult(False, True, "host_identity_mismatch", principal=principal)
    if grant["display_grok_refused"] is not True:
        return StandingGrantCheckResult(False, True, "display_grok_must_be_refused", principal=principal)
    if grant["ai_qualification_host_refused"] is not True:
        return StandingGrantCheckResult(False, True, "ai_host_must_be_refused", principal=principal)
    trust_mode = grant["trust_mode"]
    if trust_mode not in _VALID_TRUST_MODES:
        return StandingGrantCheckResult(False, True, "trust_mode_invalid", principal=principal)

    per_ver = grant["max_requests_per_version"]
    per_day = grant["max_requests_per_utc_day"]
    if not _is_strict_int(per_ver) or per_ver < 1 or per_ver > _ledger.GROK_MAX_REQUESTS_PER_VERSION:
        return StandingGrantCheckResult(False, True, "per_version_cap_invalid", principal=principal)
    if not _is_strict_int(per_day) or per_day < 1 or per_day > _ledger.GROK_MAX_REQUESTS_PER_UTC_DAY:
        return StandingGrantCheckResult(False, True, "daily_cap_invalid", principal=principal)

    enabled = grant["enabled"]
    if type(enabled) is not bool:
        return StandingGrantCheckResult(False, True, "enabled_flag_invalid", principal=principal)

    rules_ok, rules_reason = _validate_approved_sandbox_rules_block(
        grant["approved_sandbox_rules"],
        require_populated=enabled,
    )
    if not rules_ok:
        return StandingGrantCheckResult(False, True, rules_reason, principal=principal)

    if not enabled:
        return StandingGrantCheckResult(
            active=False,
            valid_signature=True,
            reason="standing_grant_disabled",
            principal=principal,
            host_identity=host_id,
            trust_mode=trust_mode,
            max_requests_per_version=per_ver,
            max_requests_per_utc_day=per_day,
        )

    # Active grant MUST have bounded 30-day TTL (strictly finite activated_at and expires_at).
    now_epoch = int(time.time()) if now is None else int(now)
    activated_at = grant["activated_at"]
    expires_at = grant["expires_at"]
    if not _is_strict_int(activated_at) or not _is_strict_int(expires_at):
        return StandingGrantCheckResult(False, True, "standing_grant_lifetime_required", principal=principal)
    ttl_s = expires_at - activated_at
    if ttl_s <= 0 or ttl_s > MAX_STANDING_GRANT_TTL_S:
        return StandingGrantCheckResult(False, True, "standing_grant_ttl_exceeds_30d", principal=principal)
    if now_epoch < activated_at:
        return StandingGrantCheckResult(False, True, "standing_grant_not_yet_active", principal=principal)
    if now_epoch >= expires_at:
        return StandingGrantCheckResult(False, True, "standing_grant_expired", principal=principal)

    # Active grant MUST match the host's current sandbox rules; any rule change voids it automatically.
    rules = grant["approved_sandbox_rules"]
    if (
        not isinstance(expected_policy_version, str)
        or not isinstance(expected_policy_context_digest, str)
        or not isinstance(expected_launch_digest, str)
        or not isinstance(expected_egress_allowlist_digest, str)
    ):
        return StandingGrantCheckResult(False, True, "current_sandbox_rules_required", principal=principal)
    if (
        rules["policy_version"] != expected_policy_version
        or rules["policy_context_digest"] != expected_policy_context_digest
        or rules["launch_digest"] != expected_launch_digest
        or rules["egress_allowlist_digest"] != expected_egress_allowlist_digest
    ):
        return StandingGrantCheckResult(False, True, "sandbox_rules_changed", principal=principal)

    prereq_ok, prereq_reason = _validate_prerequisites_block(grant["activation_prerequisites"])
    if not prereq_ok:
        return StandingGrantCheckResult(False, True, prereq_reason, principal=principal)

    return StandingGrantCheckResult(
        active=True,
        valid_signature=True,
        reason="active",
        principal=principal,
        host_identity=host_id,
        trust_mode=trust_mode,
        max_requests_per_version=per_ver,
        max_requests_per_utc_day=per_day,
    )


def build_board_cost_measurement_token(
    *,
    run_id: str,
    host_identity: str,
    board_composition: Mapping[str, Any],
    subject_digests: Mapping[str, str],
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    issued_at: int,
    expires_at: int,
    max_process_starts: int = GROK_ROW_WINDOW_MAX_PROCESS_STARTS,
    max_http_posts: int = 32,
) -> dict[str, Any]:
    """Construct an unsigned single-use ``board_cost_measurement_token.v1`` payload."""
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        raise StandingGrantError("run_id_invalid", f"invalid run_id {run_id!r}")
    if not isinstance(host_identity, str) or not _HOST_ID_RE.fullmatch(host_identity) or _is_forbidden_host(host_identity):
        raise StandingGrantError("host_identity_forbidden", f"disallowed host_identity {host_identity!r}")
    if not isinstance(board_composition, Mapping) or not board_composition:
        raise StandingGrantError("board_composition_invalid", "board_composition must be a nonempty mapping")
    if not isinstance(subject_digests, Mapping) or not subject_digests:
        raise StandingGrantError("subject_digests_invalid", "subject_digests must be a nonempty mapping")
    if set(subject_digests.keys()) != set(board_composition.keys()):
        raise StandingGrantError(
            "subject_digests_mismatch",
            "subject_digests must cover every leg declared in board_composition",
        )
    for leg, digest in subject_digests.items():
        if not isinstance(digest, str) or _HEX64_RE.fullmatch(digest) is None:
            raise StandingGrantError("subject_digest_invalid", f"leg {leg!r} digest must be 64 lowercase hex")
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise StandingGrantError("policy_version_invalid", "policy_version must be nonempty")
    if not isinstance(policy_context_digest, str) or _HEX64_RE.fullmatch(policy_context_digest) is None:
        raise StandingGrantError("policy_context_digest_invalid", "policy_context_digest must be 64 lowercase hex")
    if not isinstance(launch_digest, str) or _HEX64_RE.fullmatch(launch_digest) is None:
        raise StandingGrantError("launch_digest_invalid", "launch_digest must be 64 lowercase hex")
    if not _is_strict_int(issued_at) or not _is_strict_int(expires_at):
        raise StandingGrantError("token_timestamps_invalid", "issued_at and expires_at must be integers")
    if expires_at <= issued_at or (expires_at - issued_at) > MAX_MEASUREMENT_TOKEN_TTL_S:
        raise StandingGrantError("token_ttl_invalid", "measurement token TTL must be in (0, 86400s]")
    if not _is_strict_int(max_process_starts) or max_process_starts < 1 or max_process_starts > GROK_ROW_WINDOW_MAX_PROCESS_STARTS:
        raise StandingGrantError(
            "max_process_starts_invalid",
            f"max_process_starts must be in [1, {GROK_ROW_WINDOW_MAX_PROCESS_STARTS}]",
        )
    if not _is_strict_int(max_http_posts) or max_http_posts < 1 or max_http_posts > GROK_ROW_WINDOW_MAX_HTTP_POSTS:
        raise StandingGrantError(
            "max_http_posts_invalid",
            f"max_http_posts must be in [1, {GROK_ROW_WINDOW_MAX_HTTP_POSTS}]",
        )

    return {
        "schema": BOARD_COST_MEASUREMENT_TOKEN_SCHEMA,
        "mode": "board_cost_measurement",
        "run_id": run_id,
        "host_identity": host_identity,
        "board_composition": dict(board_composition),
        "subject_digests": dict(subject_digests),
        "policy_version": policy_version,
        "policy_context_digest": policy_context_digest,
        "launch_digest": launch_digest,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "max_process_starts": max_process_starts,
        "max_http_posts": max_http_posts,
        "emits_qualification_receipt": False,
        "admits_build": False,
    }


def sign_board_cost_measurement_token(
    token: Mapping[str, Any],
    *,
    key_path: Path,
    principal: str,
) -> dict[str, Any]:
    """Sign a single-use ``board_cost_measurement_token.v1`` with the owner's Ed25519 key."""
    return _receipt.sign_jcs_payload(
        token,
        key_path=key_path,
        principal=principal,
        namespace=BOARD_COST_TOKEN_SIGNATURE_NAMESPACE,
    )


class BoardCostMeasurementStore:
    """Exclusive-locked durable single-use consumption store for ``mode="board_cost_measurement"``."""

    def __init__(self, state_dir: Path, *, now_fn: Callable[[], int] | None = None) -> None:
        self._state_dir = Path(os.path.abspath(os.fspath(state_dir)))
        self._now = now_fn or (lambda: int(time.time()))
        self._store_path = self._state_dir / "board_cost_measurement_consumed.json"
        self._lock_path = self._state_dir / ".board_cost_measurement.lock"
        _ledger._ensure_private_dir_durable(self._state_dir)

    def _with_lock(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        _ledger._ensure_private_dir_durable(self._state_dir)
        lock_fd = os.open(
            os.fspath(self._lock_path),
            os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            if fcntl is None:
                raise StandingGrantError(
                    "flock_unavailable",
                    "POSIX fcntl.flock is required for single-use token consumption",
                )
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            if self._store_path.exists() or os.path.lexists(self._store_path):
                try:
                    state = _ledger._read_private_json_no_follow(self._store_path)
                except (OSError, ValueError, UnicodeDecodeError, RecursionError, _ledger.SpendLedgerError) as exc:
                    raise StandingGrantError("consumption_store_corrupt", f"unreadable consumption store: {exc}") from None
                if (
                    state.get("schema") != BOARD_COST_CONSUMPTION_STORE_SCHEMA
                    or not isinstance(state.get("consumed_run_ids"), dict)
                    or not isinstance(state.get("consumed_token_digests"), dict)
                ):
                    raise StandingGrantError("consumption_store_corrupt", "unexpected consumption store schema")
            else:
                state = {
                    "schema": BOARD_COST_CONSUMPTION_STORE_SCHEMA,
                    "consumed_run_ids": {},
                    "consumed_token_digests": {},
                }
            return fn(state)
        finally:
            if fcntl is not None:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(lock_fd)
            except OSError:
                pass

    def authorize_and_consume_launch(
        self,
        token: Mapping[str, Any],
        *,
        allowed_signers_path: Path,
        expected_host_identity: str,
        expected_board_composition: Mapping[str, Any],
        expected_subject_digests: Mapping[str, str],
        expected_policy_version: str,
        expected_policy_context_digest: str,
        expected_launch_digest: str,
        open_fd_provenance_verified: bool,
        approved_jail_projection_verified: bool,
        fresh_non_revoked_verified: bool,
        local_execfind_passed: bool,
        sign_in_expiry_valid: bool,
        ci_oidc_portable_proof_verified: bool,
        expected_principal: str | None = None,
    ) -> BoardCostAuthorizationDecision:
        """Verify EVERY §6 ``mode="board_cost_measurement"`` predicate and durably consume the
        single-use token BEFORE launch. Never admits replays, expired tokens, mismatched subjects,
        or missing containment/provenance gates; emits zero qualification or production admission."""
        if not isinstance(expected_host_identity, str) or _is_forbidden_host(expected_host_identity):
            return BoardCostAuthorizationDecision(False, "qualification_host_forbidden")
        if not isinstance(token, Mapping):
            return BoardCostAuthorizationDecision(False, "token_not_mapping")

        required_keys = {
            "schema",
            "mode",
            "run_id",
            "host_identity",
            "board_composition",
            "subject_digests",
            "policy_version",
            "policy_context_digest",
            "launch_digest",
            "issued_at",
            "expires_at",
            "max_process_starts",
            "max_http_posts",
            "emits_qualification_receipt",
            "admits_build",
            "signature",
        }
        if set(token.keys()) != required_keys:
            return BoardCostAuthorizationDecision(False, "token_keys_invalid")

        sig_ok, sig_reason, principal = _receipt.verify_jcs_signature(
            token,
            allowed_signers_path=allowed_signers_path,
            expected_namespace=BOARD_COST_TOKEN_SIGNATURE_NAMESPACE,
            expected_principal=expected_principal,
        )
        if not sig_ok:
            return BoardCostAuthorizationDecision(False, sig_reason)

        if token["schema"] != BOARD_COST_MEASUREMENT_TOKEN_SCHEMA:
            return BoardCostAuthorizationDecision(False, "schema_mismatch", principal=principal)
        if token["mode"] != "board_cost_measurement":
            return BoardCostAuthorizationDecision(False, "mode_mismatch", principal=principal)
        if token["emits_qualification_receipt"] is not False or token["admits_build"] is not False:
            return BoardCostAuthorizationDecision(False, "token_side_effect_flags_invalid", principal=principal)

        run_id = token["run_id"]
        if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
            return BoardCostAuthorizationDecision(False, "run_id_invalid", principal=principal)
        if token["host_identity"] != expected_host_identity:
            return BoardCostAuthorizationDecision(False, "host_identity_mismatch", run_id=run_id, principal=principal)

        # Canonical JCS equality for board composition & exact subject binary digests.
        if _receipt.jcs_sha256(token["board_composition"]) != _receipt.jcs_sha256(dict(expected_board_composition)):
            return BoardCostAuthorizationDecision(False, "board_composition_mismatch", run_id=run_id, principal=principal)
        if not isinstance(token["subject_digests"], Mapping) or dict(token["subject_digests"]) != dict(expected_subject_digests):
            return BoardCostAuthorizationDecision(False, "subject_digests_mismatch", run_id=run_id, principal=principal)
        if set(token["subject_digests"].keys()) != set(expected_board_composition.keys()):
            return BoardCostAuthorizationDecision(False, "subject_digests_incomplete", run_id=run_id, principal=principal)
        for digest in token["subject_digests"].values():
            if not isinstance(digest, str) or _HEX64_RE.fullmatch(digest) is None:
                return BoardCostAuthorizationDecision(False, "subject_digest_invalid", run_id=run_id, principal=principal)

        if token["policy_version"] != expected_policy_version:
            return BoardCostAuthorizationDecision(False, "policy_version_mismatch", run_id=run_id, principal=principal)
        if token["policy_context_digest"] != expected_policy_context_digest:
            return BoardCostAuthorizationDecision(False, "policy_context_digest_mismatch", run_id=run_id, principal=principal)
        if token["launch_digest"] != expected_launch_digest:
            return BoardCostAuthorizationDecision(False, "launch_digest_mismatch", run_id=run_id, principal=principal)

        issued_at = token["issued_at"]
        expires_at = token["expires_at"]
        if not _is_strict_int(issued_at) or not _is_strict_int(expires_at):
            return BoardCostAuthorizationDecision(False, "token_timestamps_invalid", run_id=run_id, principal=principal)
        if expires_at <= issued_at or (expires_at - issued_at) > MAX_MEASUREMENT_TOKEN_TTL_S:
            return BoardCostAuthorizationDecision(False, "token_ttl_invalid", run_id=run_id, principal=principal)

        max_starts = token["max_process_starts"]
        max_posts = token["max_http_posts"]
        if not _is_strict_int(max_starts) or max_starts < 1 or max_starts > GROK_ROW_WINDOW_MAX_PROCESS_STARTS:
            return BoardCostAuthorizationDecision(False, "max_process_starts_invalid", run_id=run_id, principal=principal)
        if not _is_strict_int(max_posts) or max_posts < 1 or max_posts > GROK_ROW_WINDOW_MAX_HTTP_POSTS:
            return BoardCostAuthorizationDecision(False, "max_http_posts_invalid", run_id=run_id, principal=principal)

        # Mandatory §6 safety gates before consuming token.
        gates = (
            (open_fd_provenance_verified is True, "open_fd_provenance_unverified"),
            (approved_jail_projection_verified is True, "approved_jail_projection_unverified"),
            (fresh_non_revoked_verified is True, "revocation_freshness_unavailable"),
            (local_execfind_passed is True, "local_execfind_failed"),
            (sign_in_expiry_valid is True, "sign_in_expired"),
            (ci_oidc_portable_proof_verified is True, "ci_oidc_portable_proof_missing"),
        )
        for ok, reason in gates:
            if not ok:
                return BoardCostAuthorizationDecision(False, reason, run_id=run_id, principal=principal)

        token_digest = _receipt.jcs_sha256({k: v for k, v in token.items() if k != "signature"})

        def _op(state: dict[str, Any]) -> BoardCostAuthorizationDecision:
            now_epoch = int(self._now())
            if now_epoch < issued_at:
                return BoardCostAuthorizationDecision(
                    False,
                    "token_not_yet_valid",
                    run_id=run_id,
                    token_digest=token_digest,
                    principal=principal,
                )
            if now_epoch >= expires_at:
                return BoardCostAuthorizationDecision(False, "token_expired", run_id=run_id, token_digest=token_digest, principal=principal)
            consumed_runs = state.setdefault("consumed_run_ids", {})
            consumed_digests = state.setdefault("consumed_token_digests", {})
            if run_id in consumed_runs or token_digest in consumed_digests:
                return BoardCostAuthorizationDecision(
                    False,
                    "token_already_consumed",
                    run_id=run_id,
                    token_digest=token_digest,
                    principal=principal,
                )
            record = {
                "run_id": run_id,
                "token_digest": token_digest,
                "principal": principal,
                "host_identity": expected_host_identity,
                "consumed_at": now_epoch,
                "expires_at": expires_at,
                "max_process_starts": max_starts,
                "max_http_posts": max_posts,
            }
            consumed_runs[run_id] = record
            consumed_digests[token_digest] = run_id
            _ledger._atomic_write_private_json(self._store_path, state)
            return BoardCostAuthorizationDecision(
                admitted=True,
                reason="admitted_single_use_measurement_only",
                run_id=run_id,
                token_digest=token_digest,
                principal=principal,
                max_process_starts=max_starts,
                max_http_posts=max_posts,
                emits_qualification_receipt=False,
                admits_build=False,
            )

        return self._with_lock(_op)


def build_board_cost_measurement_result(
    *,
    run_id: str,
    token_digest: str,
    host_identity: str,
    max_process_starts: int,
    max_http_posts: int,
    per_start_observations: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Assemble verifiable ``board_cost_measurement_result.v1`` cost evidence ONLY.

    Marks ``complete=False`` whenever any start observation was interrupted/incomplete;
    always sets ``emits_qualification_receipt=False`` and ``admits_build=False``.
    """
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        raise StandingGrantError("run_id_invalid", f"invalid run_id {run_id!r}")
    if not isinstance(token_digest, str) or _HEX64_RE.fullmatch(token_digest) is None:
        raise StandingGrantError("token_digest_invalid", "token_digest must be 64 lowercase hex")
    if not _is_strict_int(max_process_starts) or max_process_starts < 1:
        raise StandingGrantError("ceiling_invalid", "max_process_starts must be a positive int")
    if not _is_strict_int(max_http_posts) or max_http_posts < 1:
        raise StandingGrantError("ceiling_invalid", "max_http_posts must be a positive int")

    total_starts = len(per_start_observations)
    total_posts = 0
    incomplete_starts = 0
    normalized_obs: list[dict[str, Any]] = []
    for obs in per_start_observations:
        raw_counted = obs.get("counted_posts", 0)
        if not _is_strict_int(raw_counted) or raw_counted < 0:
            raise StandingGrantError("observation_invalid", "counted_posts must be a non-negative int")
        counted = raw_counted
        complete = bool(obs.get("complete") is True)
        if not complete:
            incomplete_starts += 1
        total_posts += counted
        normalized_obs.append(
            {
                "leg": str(obs.get("leg", "")),
                "complete": complete,
                "counted_posts": counted,
                "reason": str(obs.get("reason", "unknown")),
            }
        )

    body: dict[str, Any] = {
        "schema": BOARD_COST_MEASUREMENT_RESULT_SCHEMA,
        "mode": "board_cost_measurement",
        "run_id": run_id,
        "token_digest": token_digest,
        "host_identity": host_identity,
        "total_process_starts": total_starts,
        "total_allowed_http_posts": total_posts,
        "max_process_starts": max_process_starts,
        "max_http_posts": max_http_posts,
        "exceeded_start_ceiling": total_starts > max_process_starts,
        "exceeded_post_ceiling": total_posts > max_http_posts,
        "incomplete_starts": incomplete_starts,
        "complete": total_starts > 0 and incomplete_starts == 0,
        "per_start_observations": normalized_obs,
        "emits_qualification_receipt": False,
        "admits_build": False,
    }
    return {
        **body,
        "result_digest": _receipt.jcs_sha256(body),
    }


__all__ = [
    "BOARD_COST_CONSUMPTION_STORE_SCHEMA",
    "BOARD_COST_MEASUREMENT_RESULT_SCHEMA",
    "BOARD_COST_MEASUREMENT_TOKEN_SCHEMA",
    "BOARD_COST_TOKEN_SIGNATURE_NAMESPACE",
    "BoardCostAuthorizationDecision",
    "BoardCostMeasurementStore",
    "GROK_ROW_WINDOW_MAX_HTTP_POSTS",
    "GROK_ROW_WINDOW_MAX_PROCESS_STARTS",
    "GROK_STANDING_GRANT_SCHEMA",
    "MAX_MEASUREMENT_TOKEN_TTL_S",
    "MAX_STANDING_GRANT_TTL_S",
    "STANDING_GRANT_SIGNATURE_NAMESPACE",
    "StandingGrantCheckResult",
    "StandingGrantError",
    "TRUST_MODEL_HOST_KEY_ONLY",
    "TRUST_MODEL_HYBRID_CI_OIDC",
    "build_board_cost_measurement_result",
    "build_board_cost_measurement_token",
    "default_disabled_grok_standing_grant",
    "sign_board_cost_measurement_token",
    "sign_standing_grant",
    "verify_standing_grant",
]
