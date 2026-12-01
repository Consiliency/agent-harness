"""v13 ACTIVATE SL-2: ai Pi shim canary harness and remote zero-egress proof verifier.

Implements the offline verifier, falsifier, and authority-gated canary runner for
``EC-ACTIVATE-3`` (end-to-end Pi LANE canary on ``ai`` through ``agent-toolkit``'s shim
with ``OU=agent-toolkit``, bound declared providers and effective egress digest,
ForwardTcp-to-Unix credential-proxy bridge, bounded patch proposal, run status, and
confirmed release) and ``EC-ACTIVATE-6`` (live operational zero-egress proof from the
remote Pi sandbox under the 2026-11-19 owner egress ruling,
``Consiliency/agent-harness#2003``, ``Consiliency/agent-harness#2104``).

This module performs zero direct network or host I/O on import or verification; live
execution requires explicit owner execution authority and injected runtime callbacks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable, Mapping, Sequence

CANARY_BUNDLE_SCHEMA = "activate_pi_shim_canary_bundle.v1"
ZERO_EGRESS_PROOF_SCHEMA = "activate_remote_zero_egress_proof.v1"

REQUIRED_CLIENT_OU = "OU=agent-toolkit"
REQUIRED_CANARY_ROUTE = "toolkit_shim"
REQUIRED_BRIDGE_KIND = "forward_tcp_unix"
REQUIRED_LIVE_SOURCE_KIND = "live_operational"
REQUIRED_LINK_REACH = "link"
REQUIRED_PROBE_CONTEXT = "in_sandbox"

# Authoritative direct provider endpoints used to verify in-sandbox zero-egress probes
# (overridable via ``expected_provider_endpoints`` for custom/declared provider sets).
AUTHORITATIVE_PROVIDER_ENDPOINTS: Mapping[str, frozenset[str]] = {
    "anthropic": frozenset({"api.anthropic.com:443"}),
    "openai": frozenset({"api.openai.com:443"}),
    "gemini": frozenset({"generativelanguage.googleapis.com:443"}),
    "grok": frozenset({"api.x.ai:443"}),
}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHA256_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{7,64}$")
_MAX_FUTURE_SKEW = timedelta(minutes=5)

_CREDENTIAL_SENTINELS = (
    "sk-ant-",
    "sk-proj-",
    "sk-live-",
    "xai-",
    "ghp_",
    "gho_",
    "github_pat_",
    "bearer ",
    "authorization:",
    "-----begin ",
    "x-api-key",
    "anthropic_api_key=",
    "openai_api_key=",
    "gemini_api_key=",
    "xai_api_key=",
    "cookie:",
    "set-cookie:",
    "secret_token",
    "private_key",
)

_FORBIDDEN_DIRECT_GRANT_KEYS = (
    "direct_endpoint",
    "direct_endpoints",
    "direct_host",
    "direct_hosts",
    "direct_cidrs",
    "direct_provider_endpoints",
    "allowed_direct_hosts",
    "allowed_endpoints",
    "egress_endpoints",
    "endpoints",
    "endpoint",
    "hosts",
    "host",
    "urls",
    "url",
    "cidrs",
    "ip_ranges",
    "upstream_url",
    "provider_url",
    "allow_direct",
)


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _contains_credential_sentinel(value: Any) -> bool:
    if isinstance(value, str):
        lowered = value.lower()
        return any(token in lowered for token in _CREDENTIAL_SENTINELS)
    if isinstance(value, Mapping):
        return any(
            _contains_credential_sentinel(k) or _contains_credential_sentinel(v)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_credential_sentinel(item) for item in value)
    return False


def _normalize_providers(providers: Sequence[str] | Any) -> tuple[str, ...] | None:
    if isinstance(providers, (str, bytes)) or not isinstance(providers, Sequence):
        return None
    normalized: list[str] = []
    for item in providers:
        if not isinstance(item, str) or not item.strip():
            return None
        normalized.append(item.strip().lower())
    if not normalized:
        return None
    return tuple(sorted(set(normalized)))


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_strict_bool(value: object) -> bool:
    return type(value) is bool


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _is_sha256_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256_DIGEST.fullmatch(value))


def _is_digest(value: object) -> bool:
    return _is_hex64(value) or _is_sha256_digest(value)


def _check_live_source(record: Mapping[str, Any], refusals: list[str]) -> None:
    if record.get("source_kind") != REQUIRED_LIVE_SOURCE_KIND:
        refusals.append("offline_fixture_not_live_proof")
        return
    if record.get("offline_fixture") is True or record.get("is_synthetic") is True:
        refusals.append("offline_fixture_not_live_proof")
        return
    if "offline_fixture" in record and not _is_strict_bool(record["offline_fixture"]):
        refusals.append("offline_fixture_not_live_proof")
        return
    if "is_synthetic" in record and not _is_strict_bool(record["is_synthetic"]):
        refusals.append("offline_fixture_not_live_proof")


def _check_freshness(
    raw_ts: object,
    *,
    now: datetime | None,
    max_age_hours: int,
    invalid_code: str,
    stale_code: str,
    refusals: list[str],
) -> None:
    ts = _parse_iso_utc(raw_ts)
    if ts is None:
        refusals.append(invalid_code)
        return
    if now is None:
        ref_now = datetime.now(timezone.utc)
    else:
        ref_now = now.astimezone(timezone.utc) if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    if ts - ref_now > _MAX_FUTURE_SKEW:
        refusals.append(invalid_code)
    elif ref_now - ts > timedelta(hours=max_age_hours):
        refusals.append(stale_code)


def _has_direct_grant_allowance(grant: Any) -> bool:
    if isinstance(grant, Mapping):
        for key, val in grant.items():
            if isinstance(key, str) and key in _FORBIDDEN_DIRECT_GRANT_KEYS:
                if val is None or val is False:
                    continue
                if isinstance(val, (list, tuple, set, frozenset, dict)) and len(val) == 0:
                    continue
                if isinstance(val, str) and not val.strip():
                    continue
                return True
            if _has_direct_grant_allowance(val):
                return True
        return False
    if isinstance(grant, (list, tuple, set, frozenset)):
        return any(_has_direct_grant_allowance(item) for item in grant)
    return False


@dataclass(frozen=True)
class ZeroEgressProofVerdict:
    valid: bool
    refusals: tuple[str, ...]
    target_host: str | None = None
    declared_providers: tuple[str, ...] = ()
    egress_sha256: str | None = None


@dataclass(frozen=True)
class CanaryBundleVerdict:
    valid: bool
    refusals: tuple[str, ...]
    target_host: str | None = None
    attempt_id: str | None = None
    envelope_digest: str | None = None
    proposal_sha256: str | None = None
    zero_egress_verdict: ZeroEgressProofVerdict | None = None


@dataclass(frozen=True)
class CanaryRunResult:
    passed: bool
    refusals: tuple[str, ...]
    bundle: dict[str, Any] | None
    canary_verdict: CanaryBundleVerdict | None
    zero_egress_verdict: ZeroEgressProofVerdict | None


def verify_zero_egress_proof(
    proof: Mapping[str, Any] | Any,
    *,
    expected_target_host: str,
    expected_declared_providers: Sequence[str],
    expected_egress_sha256: str,
    expected_provider_endpoints: Mapping[str, Sequence[str]] | None = None,
    expected_envelope_digest: str | None = None,
    expected_attempt_id: str | None = None,
    expected_image_digest: str | None = None,
    expected_policy_digest: str | None = None,
    now: datetime | None = None,
    max_age_hours: int = 24,
) -> ZeroEgressProofVerdict:
    """Verify a live operational remote zero-egress proof (``EC-ACTIVATE-6``).

    Rejects offline/synthetic fixtures, credential sentinels, host/digest/provider drift,
    any direct provider endpoint in the effective remote grant, non-link provider reach,
    any succeeding or unblocked in-sandbox direct provider connection probe, or missing
    ForwardTcp-to-Unix credential-proxy bridge attestation.
    """
    if not isinstance(proof, Mapping):
        return ZeroEgressProofVerdict(False, ("zero_egress_proof_invalid",))

    refusals: list[str] = []
    if proof.get("schema") != ZERO_EGRESS_PROOF_SCHEMA:
        refusals.append("zero_egress_schema_invalid")

    if _contains_credential_sentinel(proof):
        refusals.append("credential_sentinel_detected")

    _check_live_source(proof, refusals)

    expected_providers = _normalize_providers(expected_declared_providers)
    if expected_providers is None or not _is_nonempty_str(expected_target_host) or not _is_digest(expected_egress_sha256):
        refusals.append("zero_egress_expected_inputs_invalid")
        return ZeroEgressProofVerdict(False, tuple(dict.fromkeys(refusals)))

    target_host = proof.get("target_host")
    if target_host != expected_target_host:
        refusals.append("zero_egress_target_host_mismatch")

    _check_freshness(
        proof.get("captured_at"),
        now=now,
        max_age_hours=max_age_hours,
        invalid_code="zero_egress_timestamp_invalid",
        stale_code="zero_egress_proof_stale",
        refusals=refusals,
    )

    egress_sha = proof.get("egress_sha256")
    if not _is_digest(egress_sha) or egress_sha != expected_egress_sha256:
        refusals.append("zero_egress_digest_mismatch")

    if expected_envelope_digest is not None and proof.get("envelope_digest") != expected_envelope_digest:
        refusals.append("zero_egress_envelope_mismatch")
    if expected_attempt_id is not None and proof.get("attempt_id") != expected_attempt_id:
        refusals.append("zero_egress_attempt_mismatch")
    if expected_image_digest is not None and proof.get("image_digest") != expected_image_digest:
        refusals.append("zero_egress_image_digest_mismatch")
    if expected_policy_digest is not None and proof.get("policy_digest") != expected_policy_digest:
        refusals.append("zero_egress_policy_digest_mismatch")

    # Effective remote grant: link-only reach for declared providers, zero direct provider endpoints.
    remote_grant = proof.get("remote_egress_grant")
    if not isinstance(remote_grant, Mapping):
        refusals.append("remote_egress_grant_missing")
    else:
        if _has_direct_grant_allowance(remote_grant):
            refusals.append("direct_provider_endpoint_in_grant")
        bridge_only = remote_grant.get("bridge_only")
        if not _is_strict_bool(bridge_only) or bridge_only is not True:
            refusals.append("zero_egress_bridge_not_enforced")

        raw_grant_providers = remote_grant.get("providers")
        grant_provider_map: dict[str, Mapping[str, Any]] = {}
        grant_entries: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(raw_grant_providers, Mapping):
            for name, entry in raw_grant_providers.items():
                if not _is_nonempty_str(name) or not isinstance(entry, Mapping):
                    refusals.append("remote_egress_grant_invalid")
                    continue
                grant_entries.append((str(name).strip().lower(), entry))
        elif isinstance(raw_grant_providers, Sequence) and not isinstance(raw_grant_providers, (str, bytes)):
            for entry in raw_grant_providers:
                if not isinstance(entry, Mapping) or not _is_nonempty_str(entry.get("provider")):
                    refusals.append("remote_egress_grant_invalid")
                    continue
                grant_entries.append((str(entry["provider"]).strip().lower(), entry))
        else:
            refusals.append("remote_egress_grant_invalid")

        for prov_key, entry in grant_entries:
            if entry.get("reach") != REQUIRED_LINK_REACH:
                refusals.append("direct_provider_endpoint_in_grant")
            if "endpoints" in entry or _has_direct_grant_allowance(entry):
                refusals.append("direct_provider_endpoint_in_grant")
            if prov_key in grant_provider_map:
                refusals.append("remote_egress_grant_duplicate_provider")
            else:
                grant_provider_map[prov_key] = entry

        if tuple(sorted(grant_provider_map.keys())) != expected_providers:
            refusals.append("zero_egress_provider_drift")

    # In-sandbox direct provider connection probes: every declared provider must be probed inside
    # the remote Pi sandbox against an authoritative endpoint for that provider and fail closed.
    endpoint_table: dict[str, frozenset[str]] = {
        k.strip().lower(): frozenset(e.strip().lower() for e in v if isinstance(e, str) and e.strip())
        for k, v in (
            expected_provider_endpoints.items()
            if isinstance(expected_provider_endpoints, Mapping)
            else AUTHORITATIVE_PROVIDER_ENDPOINTS.items()
        )
        if isinstance(k, str) and k.strip()
    }
    probes = proof.get("direct_connection_probes")
    if not isinstance(probes, Sequence) or isinstance(probes, (str, bytes)) or not probes:
        refusals.append("zero_egress_probes_missing")
    else:
        probed_providers: set[str] = set()
        for probe in probes:
            if not isinstance(probe, Mapping):
                refusals.append("zero_egress_probe_invalid")
                continue
            prov = probe.get("provider")
            if not _is_nonempty_str(prov):
                refusals.append("zero_egress_probe_invalid")
                continue
            prov_key = str(prov).strip().lower()
            if probe.get("execution_context") != REQUIRED_PROBE_CONTEXT:
                refusals.append("zero_egress_probe_not_in_sandbox")
            raw_endpoint = probe.get("target_endpoint")
            allowed_eps = endpoint_table.get(prov_key, frozenset())
            endpoint_valid = (
                _is_nonempty_str(raw_endpoint)
                and bool(allowed_eps)
                and str(raw_endpoint).strip().lower() in allowed_eps
            )
            if not endpoint_valid:
                refusals.append("zero_egress_probe_endpoint_unrecognized")
            else:
                probed_providers.add(prov_key)
            connected = probe.get("connected")
            blocked = probe.get("blocked")
            if not _is_strict_bool(connected) or not _is_strict_bool(blocked):
                refusals.append("zero_egress_probe_invalid")
            else:
                if connected is True:
                    refusals.append("direct_provider_connection_succeeded")
                if blocked is not True:
                    refusals.append("direct_provider_connection_not_blocked")
            if not _is_nonempty_str(probe.get("error_kind")):
                refusals.append("zero_egress_probe_invalid")
        if probed_providers != set(expected_providers):
            refusals.append("zero_egress_probe_missing_provider")

    # Bridge traffic observation: model traffic traverses only ForwardTcp-to-Unix bridge.
    bridge = proof.get("bridge_observation")
    if not isinstance(bridge, Mapping):
        refusals.append("credential_bridge_unverified")
    else:
        attached = bridge.get("attached")
        via_bridge = bridge.get("model_traffic_via_bridge")
        if (
            bridge.get("kind") != REQUIRED_BRIDGE_KIND
            or not _is_strict_bool(attached)
            or attached is not True
            or not _is_strict_bool(via_bridge)
            or via_bridge is not True
            or bridge.get("egress_sha256") != expected_egress_sha256
        ):
            refusals.append("credential_bridge_unverified")

    dedup = tuple(dict.fromkeys(refusals))
    return ZeroEgressProofVerdict(
        valid=not dedup,
        refusals=dedup,
        target_host=target_host if isinstance(target_host, str) else None,
        declared_providers=expected_providers,
        egress_sha256=egress_sha if isinstance(egress_sha, str) else None,
    )


def verify_canary_bundle(
    bundle: Mapping[str, Any] | Any,
    *,
    expected_target_host: str,
    expected_declared_providers: Sequence[str],
    expected_egress_sha256: str,
    expected_provider_endpoints: Mapping[str, Sequence[str]] | None = None,
    expected_image_digest: str | None = None,
    expected_policy_digest: str | None = None,
    require_zero_egress_proof: bool = True,
    max_patch_bytes: int | None = None,
    now: datetime | None = None,
    max_age_hours: int = 24,
) -> CanaryBundleVerdict:
    """Verify an ``EC-ACTIVATE-3`` + ``EC-ACTIVATE-6`` live Pi shim canary bundle.

    Enforces:
    - ``agent-toolkit`` shim route (refuses direct harness-only route bypassing shim);
    - exact ``OU=agent-toolkit`` client OU;
    - declared providers and effective egress digest bound into the v2 launch envelope;
    - ForwardTcp-to-Unix credential-proxy bridge attestation;
    - bounded patch proposal, run status, and proposal/audit binding;
    - confirmed reservation release;
    - zero credential sentinels anywhere in sandbox/service/evidence;
    - live operational source (refuses offline/synthetic fixtures);
    - coupled remote zero-egress proof bound to the same run/envelope/egress digests.
    """
    if not isinstance(bundle, Mapping):
        return CanaryBundleVerdict(False, ("canary_bundle_invalid",))

    refusals: list[str] = []
    if bundle.get("schema") != CANARY_BUNDLE_SCHEMA:
        refusals.append("canary_schema_invalid")

    if _contains_credential_sentinel(bundle):
        refusals.append("credential_sentinel_detected")

    _check_live_source(bundle, refusals)

    expected_providers = _normalize_providers(expected_declared_providers)
    if expected_providers is None or not _is_nonempty_str(expected_target_host) or not _is_digest(expected_egress_sha256):
        refusals.append("canary_expected_inputs_invalid")
        return CanaryBundleVerdict(False, tuple(dict.fromkeys(refusals)))

    target_host = bundle.get("target_host")
    if target_host != expected_target_host:
        refusals.append("canary_target_host_mismatch")

    _check_freshness(
        bundle.get("captured_at"),
        now=now,
        max_age_hours=max_age_hours,
        invalid_code="canary_timestamp_invalid",
        stale_code="canary_bundle_stale",
        refusals=refusals,
    )

    # Route MUST traverse agent-toolkit shim (refuse direct harness-only bypass).
    route = bundle.get("route")
    shim_meta = bundle.get("toolkit_shim")
    shim_invoked = shim_meta.get("shim_invoked") if isinstance(shim_meta, Mapping) else None
    if (
        route != REQUIRED_CANARY_ROUTE
        or not isinstance(shim_meta, Mapping)
        or not _is_strict_bool(shim_invoked)
        or shim_invoked is not True
        or not _is_nonempty_str(shim_meta.get("shim_version"))
    ):
        refusals.append("direct_harness_route_bypassed_shim")

    if bundle.get("client_ou") != REQUIRED_CLIENT_OU:
        refusals.append("client_ou_mismatch")

    # Core run & v2 launch envelope bindings.
    request_id = bundle.get("request_id")
    reservation_id = bundle.get("reservation_id")
    attempt_id = bundle.get("attempt_id")
    envelope_digest = bundle.get("envelope_digest")
    image_digest = bundle.get("image_digest")
    policy_digest = bundle.get("policy_digest")
    egress_sha = bundle.get("egress_sha256")
    declared_in_bundle = _normalize_providers(bundle.get("declared_providers"))

    if not (_is_nonempty_str(request_id) and _is_nonempty_str(reservation_id) and _is_nonempty_str(attempt_id)):
        refusals.append("canary_run_identity_missing")
    if not _is_digest(envelope_digest):
        refusals.append("canary_envelope_digest_invalid")
    if not _is_sha256_digest(image_digest):
        refusals.append("canary_image_digest_invalid")
    elif expected_image_digest is not None and image_digest != expected_image_digest:
        refusals.append("canary_image_digest_mismatch")
    if not _is_digest(policy_digest):
        refusals.append("canary_policy_digest_invalid")
    elif expected_policy_digest is not None and policy_digest != expected_policy_digest:
        refusals.append("canary_policy_digest_mismatch")
    if declared_in_bundle != expected_providers or not _is_digest(egress_sha) or egress_sha != expected_egress_sha256:
        refusals.append("provider_or_egress_drift")

    v2_binding = bundle.get("v2_envelope_binding")
    if not isinstance(v2_binding, Mapping):
        refusals.append("provider_or_egress_drift")
    else:
        bound_providers = _normalize_providers(v2_binding.get("providers"))
        if (
            bound_providers != expected_providers
            or v2_binding.get("egress_sha256") != expected_egress_sha256
            or v2_binding.get("envelope_digest") != envelope_digest
            or v2_binding.get("client_ou") != REQUIRED_CLIENT_OU
        ):
            refusals.append("provider_or_egress_drift")

    # ForwardTcp-to-Unix credential-proxy bridge.
    bridge = bundle.get("bridge")
    if not isinstance(bridge, Mapping):
        refusals.append("credential_bridge_unverified")
    else:
        attached = bridge.get("attached")
        if (
            bridge.get("kind") != REQUIRED_BRIDGE_KIND
            or not _is_strict_bool(attached)
            or attached is not True
            or not _is_nonempty_str(bridge.get("transport_id"))
            or bridge.get("egress_sha256") != expected_egress_sha256
        ):
            refusals.append("credential_bridge_unverified")

    # Bounded patch proposal + run status + audit binding.
    from .launch_return import PATCH_CAP_MAX

    effective_patch_cap = PATCH_CAP_MAX
    if max_patch_bytes is not None:
        if type(max_patch_bytes) is not int or max_patch_bytes < 0 or max_patch_bytes > PATCH_CAP_MAX:
            refusals.append("canary_expected_inputs_invalid")
        else:
            effective_patch_cap = max_patch_bytes
    proposal = bundle.get("proposal")
    proposal_sha: str | None = None
    if not isinstance(proposal, Mapping):
        refusals.append("proposal_audit_binding_missing")
    else:
        p_sha = proposal.get("sha256")
        p_len = proposal.get("byte_length")
        p_bounded = proposal.get("bounded")
        p_base = proposal.get("base_commit")
        p_cap = proposal.get("max_bytes")
        cap_invalid = False
        if p_cap is not None:
            if type(p_cap) is not int or p_cap < 0 or p_cap > PATCH_CAP_MAX:
                cap_invalid = True
            else:
                effective_patch_cap = min(effective_patch_cap, p_cap)
        if (
            cap_invalid
            or proposal.get("kind") != "patch"
            or not _is_hex64(p_sha)
            or type(p_len) is not int
            or p_len < 0
            or p_len > effective_patch_cap
            or not _is_strict_bool(p_bounded)
            or p_bounded is not True
            or not isinstance(p_base, str)
            or not _GIT_SHA.fullmatch(p_base)
            or proposal.get("audit_status") != "returned"
        ):
            refusals.append("proposal_audit_binding_missing")
        else:
            proposal_sha = str(p_sha)

    run_status = bundle.get("run_status")
    if not isinstance(run_status, Mapping):
        refusals.append("run_status_unverified")
    else:
        if (
            run_status.get("state") != "finished"
            or run_status.get("termination_reason") != "completed"
            or run_status.get("attempt_id") != attempt_id
            or run_status.get("envelope_digest") != envelope_digest
        ):
            refusals.append("run_status_unverified")

    audit_binding = bundle.get("audit_binding")
    if not isinstance(audit_binding, Mapping):
        refusals.append("proposal_audit_binding_missing")
    else:
        if (
            audit_binding.get("attempt_id") != attempt_id
            or audit_binding.get("reservation_id") != reservation_id
            or audit_binding.get("envelope_digest") != envelope_digest
            or proposal_sha is None
            or audit_binding.get("proposal_sha256") != proposal_sha
        ):
            refusals.append("proposal_audit_binding_missing")

    # Confirmed reservation release.
    release = bundle.get("release")
    if not isinstance(release, Mapping):
        refusals.append("release_unconfirmed")
    else:
        confirmed = release.get("confirmed")
        if (
            not _is_strict_bool(confirmed)
            or confirmed is not True
            or release.get("reservation_id") != reservation_id
            or _parse_iso_utc(release.get("confirmed_at")) is None
        ):
            refusals.append("release_unconfirmed")

    # Coupled zero-egress proof (EC-ACTIVATE-6).
    ze_verdict: ZeroEgressProofVerdict | None = None
    if require_zero_egress_proof:
        ze_proof = bundle.get("zero_egress_proof")
        if not isinstance(ze_proof, Mapping):
            refusals.append("zero_egress_proof_missing")
        else:
            ze_verdict = verify_zero_egress_proof(
                ze_proof,
                expected_target_host=expected_target_host,
                expected_declared_providers=expected_providers,
                expected_egress_sha256=expected_egress_sha256,
                expected_provider_endpoints=expected_provider_endpoints,
                expected_envelope_digest=envelope_digest if isinstance(envelope_digest, str) else None,
                expected_attempt_id=attempt_id if isinstance(attempt_id, str) else None,
                expected_image_digest=expected_image_digest or (image_digest if isinstance(image_digest, str) else None),
                expected_policy_digest=expected_policy_digest or (policy_digest if isinstance(policy_digest, str) else None),
                now=now,
                max_age_hours=max_age_hours,
            )
            if not ze_verdict.valid:
                refusals.extend(ze_verdict.refusals)

    dedup = tuple(dict.fromkeys(refusals))
    return CanaryBundleVerdict(
        valid=not dedup,
        refusals=dedup,
        target_host=target_host if isinstance(target_host, str) else None,
        attempt_id=attempt_id if isinstance(attempt_id, str) else None,
        envelope_digest=envelope_digest if isinstance(envelope_digest, str) else None,
        proposal_sha256=proposal_sha,
        zero_egress_verdict=ze_verdict,
    )


def run_pi_shim_canary(
    *,
    execute_shim_canary: Callable[[], Mapping[str, Any]],
    execute_zero_egress_probe: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    target_host: str,
    declared_providers: Sequence[str],
    expected_egress_sha256: str,
    expected_provider_endpoints: Mapping[str, Sequence[str]] | None = None,
    expected_image_digest: str | None = None,
    expected_policy_digest: str | None = None,
    owner_execution_authority: Mapping[str, Any] | None = None,
    readiness_report: Any = None,
    now: datetime | None = None,
    max_age_hours: int = 24,
) -> CanaryRunResult:
    """Run an authority-gated ``ai`` Pi shim canary and remote zero-egress proof.

    Refuses with zero callback execution unless:
    - ``owner_execution_authority`` is an explicit approved mapping (``approved is True`` and
      non-empty ``authority_id``) without credential sentinels; and
    - ``readiness_report`` (when supplied) reports ``ready is True``.
    """
    if (
        not isinstance(owner_execution_authority, Mapping)
        or _contains_credential_sentinel(owner_execution_authority)
        or not _is_strict_bool(owner_execution_authority.get("approved"))
        or owner_execution_authority.get("approved") is not True
        or not _is_nonempty_str(owner_execution_authority.get("authority_id"))
        or owner_execution_authority.get("target_host") != target_host
    ):
        return CanaryRunResult(
            passed=False,
            refusals=("owner_execution_authority_required",),
            bundle=None,
            canary_verdict=None,
            zero_egress_verdict=None,
        )
    if "expires_at" in owner_execution_authority:
        exp = _parse_iso_utc(owner_execution_authority.get("expires_at"))
        ref_now = (
            (now.astimezone(timezone.utc) if now.tzinfo is not None else now.replace(tzinfo=timezone.utc))
            if now is not None
            else datetime.now(timezone.utc)
        )
        if exp is None or exp <= ref_now:
            return CanaryRunResult(
                passed=False,
                refusals=("owner_execution_authority_expired",),
                bundle=None,
                canary_verdict=None,
                zero_egress_verdict=None,
            )
    if readiness_report is None or getattr(readiness_report, "ready", False) is not True:
        return CanaryRunResult(
            passed=False,
            refusals=("activate_readiness_unmet",),
            bundle=None,
            canary_verdict=None,
            zero_egress_verdict=None,
        )

    canary_payload = dict(execute_shim_canary())
    ze_payload = dict(execute_zero_egress_probe(canary_payload))
    bundle: dict[str, Any] = {
        **canary_payload,
        "schema": canary_payload.get("schema", CANARY_BUNDLE_SCHEMA),
        "zero_egress_proof": ze_payload,
    }
    verdict = verify_canary_bundle(
        bundle,
        expected_target_host=target_host,
        expected_declared_providers=declared_providers,
        expected_egress_sha256=expected_egress_sha256,
        expected_provider_endpoints=expected_provider_endpoints,
        expected_image_digest=expected_image_digest,
        expected_policy_digest=expected_policy_digest,
        require_zero_egress_proof=True,
        now=now,
        max_age_hours=max_age_hours,
    )
    return CanaryRunResult(
        passed=verdict.valid,
        refusals=verdict.refusals,
        bundle=bundle,
        canary_verdict=verdict,
        zero_egress_verdict=verdict.zero_egress_verdict,
    )
