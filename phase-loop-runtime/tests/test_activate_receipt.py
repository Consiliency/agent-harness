"""v13 ACTIVATE SL-3 offline receipt and cutover-gate validator (EC-ACTIVATE-4, EC-ACTIVATE-5,
IF-0-ACTIVATE-1).

Zero network calls, zero live ``ai`` contact, and zero default-policy mutations. Implements
the fail-closed ``IF-0-ACTIVATE-1`` receipt validator and three-part ``agent-toolkit``
cutover gate so any live activation receipt assembled after owner authorization is strictly
verified against every requirement of ``specs/phase-plans-v13.md`` and
``plans/phase-plan-v13-ACTIVATE.md``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import pytest

REPO = Path(__file__).resolve().parents[2]

ACTIVATE_RECEIPT_SCHEMA = "activate_receipt.v1"
REQUIRED_LIVE_SOURCE_KIND = "live_operational"
REQUIRED_EC_GOALS = tuple(f"EC-ACTIVATE-{n}" for n in range(1, 8))
REQUIRED_EXT_GATES = (
    "EXT-WORKER",
    "EXT-LAUNCHSITE",
    "EXT-OPENSH",
    "EXT-SEATS",
    "EXT-RRIMAGE",
)
REQUIRED_PARITY_LEVELS = tuple(f"L{n}" for n in range(10))

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHA256_OR_HEX64 = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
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


@dataclass(frozen=True)
class ActivateReceiptVerdict:
    valid: bool
    refusals: tuple[str, ...]
    assessed_content_sha256: str | None = None
    observed_commit: str | None = None


def _is_strict_bool(value: object) -> bool:
    return type(value) is bool


def _is_strict_int(value: object) -> bool:
    return type(value) is int


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256_OR_HEX64.fullmatch(value))


def _normalize_digest(value: object) -> str | None:
    if not _is_digest(value):
        return None
    assert isinstance(value, str)
    return value.removeprefix("sha256:")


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


def _has_nested_offline_marker(value: Any) -> bool:
    if isinstance(value, Mapping):
        if value.get("offline_fixture") is True or value.get("is_synthetic") is True:
            return True
        sk = value.get("source_kind")
        if sk is not None and sk != REQUIRED_LIVE_SOURCE_KIND:
            return True
        if "offline_fixture" in value and not _is_strict_bool(value["offline_fixture"]):
            return True
        if "is_synthetic" in value and not _is_strict_bool(value["is_synthetic"]):
            return True
        return any(_has_nested_offline_marker(v) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_nested_offline_marker(item) for item in value)
    return False


def _check_freshness(
    raw_ts: object,
    *,
    now: datetime | None,
    max_age_hours: int,
    refusals: list[str],
) -> None:
    ts = _parse_iso_utc(raw_ts)
    if ts is None:
        refusals.append("activate_receipt_timestamp_invalid")
        return
    if now is None:
        ref_now = datetime.now(timezone.utc)
    else:
        ref_now = now.astimezone(timezone.utc) if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    if ts - ref_now > _MAX_FUTURE_SKEW:
        refusals.append("activate_receipt_timestamp_invalid")
    elif ref_now - ts > timedelta(hours=max_age_hours):
        refusals.append("activate_receipt_stale")


def can_flip_toolkit_default(cutover: Mapping[str, Any] | Any) -> tuple[bool, tuple[str, ...]]:
    """Verify the complete three-part ``EC-ACTIVATE-4`` cutover condition on the same assessed content.

    Returns ``(allowed, refusals)``. Any subset or cross-part content mismatch refuses closed.
    """
    if not isinstance(cutover, Mapping):
        return False, ("cutover_parity_incomplete",)

    refusals: list[str] = []
    if _contains_credential_sentinel(cutover):
        refusals.append("credential_sentinel_detected")
    if _has_nested_offline_marker(cutover):
        refusals.append("offline_fixture_not_live_proof")

    assessed_sha = _normalize_digest(cutover.get("assessed_content_sha256"))
    if assessed_sha is None:
        refusals.append("cutover_assessed_content_mismatch")

    # Part 1: agent-harness reproduces L0-L9 evidence.
    l0_l9 = cutover.get("l0_l9_reproduction")
    if not isinstance(l0_l9, Mapping):
        refusals.append("cutover_parity_incomplete")
    else:
        levels = l0_l9.get("levels")
        levels_ok = (
            isinstance(levels, Sequence)
            and not isinstance(levels, (str, bytes))
            and tuple(levels) == REQUIRED_PARITY_LEVELS
        )
        if not (_is_strict_bool(l0_l9.get("passed")) and l0_l9.get("passed") is True and levels_ok):
            refusals.append("cutover_parity_incomplete")
        part_sha = _normalize_digest(l0_l9.get("assessed_content_sha256"))
        if part_sha is None or (assessed_sha is not None and part_sha != assessed_sha):
            refusals.append("cutover_assessed_content_mismatch")

    # Part 2: black-box fixtures pass unchanged.
    bbox = cutover.get("black_box_fixtures")
    if not isinstance(bbox, Mapping):
        refusals.append("cutover_parity_incomplete")
    else:
        passed_count = bbox.get("passed_count")
        failed_count = bbox.get("failed_count")
        if not (
            _is_strict_bool(bbox.get("passed"))
            and bbox.get("passed") is True
            and _is_strict_bool(bbox.get("unchanged"))
            and bbox.get("unchanged") is True
            and _is_strict_int(passed_count)
            and passed_count > 0
            and _is_strict_int(failed_count)
            and failed_count == 0
        ):
            refusals.append("cutover_parity_incomplete")
        part_sha = _normalize_digest(bbox.get("assessed_content_sha256"))
        if part_sha is None or (assessed_sha is not None and part_sha != assessed_sha):
            refusals.append("cutover_assessed_content_mismatch")

    # Part 3: EC-ACTIVATE-3 live ai Pi shim canary passes on the exact same assessed content
    # with verified bounded proposal, audit binding, credential-proxy bridge, and confirmed release.
    canary = cutover.get("ec_activate_3_canary")
    if not isinstance(canary, Mapping):
        refusals.append("cutover_parity_incomplete")
    else:
        canary_providers = canary.get("declared_providers")
        providers_ok = (
            isinstance(canary_providers, Sequence)
            and not isinstance(canary_providers, (str, bytes))
            and bool(canary_providers)
            and all(_is_nonempty_str(p) for p in canary_providers)
        )
        if not (
            _is_strict_bool(canary.get("passed"))
            and canary.get("passed") is True
            and canary.get("target_host") == "ai"
            and canary.get("route") == "toolkit_shim"
            and canary.get("client_ou") == "OU=agent-toolkit"
            and _is_nonempty_str(canary.get("attempt_id"))
            and canary.get("run_status") == "finished"
            and _is_digest(canary.get("proposal_sha256"))
            and _is_strict_bool(canary.get("proposal_audit_bound"))
            and canary.get("proposal_audit_bound") is True
            and _is_strict_bool(canary.get("release_confirmed"))
            and canary.get("release_confirmed") is True
            and _is_strict_bool(canary.get("bridge_attached"))
            and canary.get("bridge_attached") is True
            and _is_digest(canary.get("envelope_digest"))
            and _is_digest(canary.get("egress_sha256"))
            and _is_digest(canary.get("envelope_egress_sha256"))
            and _normalize_digest(canary.get("egress_sha256"))
            == _normalize_digest(canary.get("envelope_egress_sha256"))
            and providers_ok
        ):
            refusals.append("cutover_parity_incomplete")
        part_sha = _normalize_digest(canary.get("assessed_content_sha256"))
        if part_sha is None or (assessed_sha is not None and part_sha != assessed_sha):
            refusals.append("cutover_assessed_content_mismatch")

    # Launcher transition semantics: toolkit_interim -> laneexec only when all three pass.
    if cutover.get("from_launcher") != "toolkit_interim" or cutover.get("to_launcher") != "laneexec":
        refusals.append("cutover_transition_invalid")

    dedup = tuple(dict.fromkeys(refusals))
    return len(dedup) == 0, dedup


def validate_activate_receipt(
    record: Mapping[str, Any] | Any,
    *,
    expected_digests: Mapping[str, str],
    now: datetime | None = None,
    max_age_hours: int = 24,
) -> ActivateReceiptVerdict:
    """Validate an ``IF-0-ACTIVATE-1`` receipt against all ``EC-ACTIVATE-1``..``EC-ACTIVATE-7``
    gates, digest bindings, three-part cutover parity, and deactivation/rollback/cleanup proof."""
    if not isinstance(record, Mapping):
        return ActivateReceiptVerdict(False, ("activate_receipt_invalid",))

    refusals: list[str] = []
    if record.get("schema") != ACTIVATE_RECEIPT_SCHEMA:
        refusals.append("activate_receipt_schema_invalid")
    if record.get("phase") != "ACTIVATE":
        refusals.append("activate_receipt_phase_invalid")
    if record.get("gates") != ["IF-0-ACTIVATE-1"]:
        refusals.append("activate_receipt_gate_invalid")
    if record.get("redaction_posture") != "metadata_only":
        refusals.append("activate_receipt_redaction_posture_invalid")

    if _contains_credential_sentinel(record):
        refusals.append("credential_sentinel_detected")

    if (
        record.get("source_kind") != REQUIRED_LIVE_SOURCE_KIND
        or record.get("offline_fixture") is not False
        or record.get("is_synthetic") is not False
        or _has_nested_offline_marker(record)
    ):
        refusals.append("offline_fixture_not_live_proof")

    _check_freshness(
        record.get("captured_at"),
        now=now,
        max_age_hours=max_age_hours,
        refusals=refusals,
    )

    stamp = record.get("runner_stamp")
    observed_commit: str | None = None
    if not isinstance(stamp, Mapping):
        refusals.append("activate_receipt_stamp_invalid")
    else:
        commit = stamp.get("observed_commit")
        if not (
            _is_nonempty_str(stamp.get("host"))
            and isinstance(commit, str)
            and bool(_HEX40.fullmatch(commit))
            and _is_nonempty_str(stamp.get("owner_execution_authority_id"))
        ):
            refusals.append("activate_receipt_stamp_invalid")
        else:
            observed_commit = commit

    # Exact digest bindings against pin-record.json, policies.json, and process-v1.schema.json.
    digests = record.get("digests")
    if not isinstance(digests, Mapping):
        refusals.append("activate_receipt_digests_missing")
    else:
        for key, code in (
            ("pin_record_sha256", "pin_record_digest_mismatch"),
            ("policies_sha256", "policies_digest_mismatch"),
            ("process_schema_sha256", "process_schema_digest_mismatch"),
            ("placecli_artifact_schema_sha256", "process_schema_digest_mismatch"),
            ("policy_vectors_sha256", "policy_vectors_pin_mismatch"),
        ):
            exp = _normalize_digest(expected_digests.get(key))
            act = _normalize_digest(digests.get(key))
            if exp is None or act is None or act != exp:
                refusals.append(code)
        # Canonical contract copies must stay byte-equal and policy_vectors_sha256 must match policies.json.
        proc_sha = _normalize_digest(digests.get("process_schema_sha256"))
        art_sha = _normalize_digest(digests.get("placecli_artifact_schema_sha256"))
        if proc_sha is None or art_sha is None or proc_sha != art_sha:
            refusals.append("process_schema_digest_mismatch")
        pol_sha = _normalize_digest(digests.get("policies_sha256"))
        pv_sha = _normalize_digest(digests.get("policy_vectors_sha256"))
        if pol_sha is None or pv_sha is None or pol_sha != pv_sha:
            refusals.append("policy_vectors_pin_mismatch")

    # EC-ACTIVATE-1..7 status table.
    ec_status = record.get("ec_status")
    if not isinstance(ec_status, Mapping):
        refusals.append("activate_ec_status_incomplete")
    else:
        for goal in REQUIRED_EC_GOALS:
            if ec_status.get(goal) != "passed":
                refusals.append("activate_ec_status_incomplete")
                break

    # Readiness & upstream EXT-* gates + XREQ-SEATS-LOCAL-CGROUP-1 + pin-record status.
    readiness = record.get("readiness")
    if not isinstance(readiness, Mapping):
        refusals.append("activate_readiness_missing")
    else:
        ext_gates = readiness.get("ext_gates")
        if not isinstance(ext_gates, Mapping) or any(ext_gates.get(g) != "resolved" for g in REQUIRED_EXT_GATES):
            refusals.append("activate_ext_gates_unmet")
        if readiness.get("review_runner_pin_status") != "pinned":
            refusals.append("pin_record_digest_mismatch")
        if not (
            _is_strict_bool(readiness.get("stale_marker_absent"))
            and readiness.get("stale_marker_absent") is True
        ):
            refusals.append("pin_record_stale_marker_present")
        if not (
            _is_strict_bool(readiness.get("seats_local_cgroup_verified"))
            and readiness.get("seats_local_cgroup_verified") is True
        ):
            refusals.append("seats_local_cgroup_unverified")

    # Generic probes & live zero-egress proof summaries, cross-bound on effective egress digest
    # and declared-provider coverage (EC-ACTIVATE-2 / EC-ACTIVATE-3).
    probes = record.get("generic_probes")
    probe_egress: str | None = None
    probe_provs: list[str] | None = None
    if not (
        isinstance(probes, Mapping)
        and _is_strict_bool(probes.get("passed"))
        and probes.get("passed") is True
        and _is_digest(probes.get("egress_sha256"))
        and isinstance(probes.get("declared_providers"), Sequence)
        and not isinstance(probes.get("declared_providers"), (str, bytes))
        and bool(probes.get("declared_providers"))
        and all(_is_nonempty_str(p) for p in probes.get("declared_providers", ()))
    ):
        refusals.append("activate_generic_probes_unverified")
    else:
        probe_egress = _normalize_digest(probes.get("egress_sha256"))
        probe_provs = sorted(str(p).strip().lower() for p in probes["declared_providers"])

    zero_egress = record.get("zero_egress_proof")
    zero_egress_sha: str | None = None
    _forbidden_direct_keys = frozenset(
        {"endpoints", "direct_endpoints", "provider_endpoints", "allow_direct", "direct_hosts", "hosts", "urls", "cidrs"}
    )
    if not (
        isinstance(zero_egress, Mapping)
        and _is_strict_bool(zero_egress.get("passed"))
        and zero_egress.get("passed") is True
        and zero_egress.get("target_host") == "ai"
        and _is_digest(zero_egress.get("egress_sha256"))
        and _is_nonempty_str(zero_egress.get("attempt_id"))
        and _is_digest(zero_egress.get("envelope_digest"))
    ):
        refusals.append("activate_zero_egress_unverified")
    else:
        zero_egress_sha = _normalize_digest(zero_egress.get("egress_sha256"))
        z_provs_raw = zero_egress.get("declared_providers")
        z_provs_norm = (
            sorted(str(p).strip().lower() for p in z_provs_raw)
            if (
                isinstance(z_provs_raw, Sequence)
                and not isinstance(z_provs_raw, (str, bytes))
                and bool(z_provs_raw)
                and all(_is_nonempty_str(p) for p in z_provs_raw)
            )
            else None
        )
        remote_grant = zero_egress.get("remote_egress_grant")
        grant_ok = False
        if isinstance(remote_grant, Mapping) and z_provs_norm is not None:
            grant_provs = remote_grant.get("providers")
            if (
                _is_strict_bool(remote_grant.get("bridge_only"))
                and remote_grant.get("bridge_only") is True
                and not (_forbidden_direct_keys & set(remote_grant.keys()))
                and isinstance(grant_provs, Mapping)
                and sorted(str(k).strip().lower() for k in grant_provs.keys()) == z_provs_norm
                and all(
                    isinstance(entry, Mapping)
                    and entry.get("reach") == "link"
                    and not (_forbidden_direct_keys & set(entry.keys()))
                    for entry in grant_provs.values()
                )
            ):
                grant_ok = True
        raw_probes = zero_egress.get("direct_connection_probes")
        probes_ok = False
        _authoritative_endpoints = {
            "anthropic": frozenset({"api.anthropic.com:443"}),
            "openai": frozenset({"api.openai.com:443"}),
            "google": frozenset({"generativelanguage.googleapis.com:443"}),
            "gemini": frozenset({"generativelanguage.googleapis.com:443"}),
            "xai": frozenset({"api.x.ai:443"}),
            "grok": frozenset({"api.x.ai:443"}),
            "opencode": frozenset({"api.anthropic.com:443", "api.openai.com:443"}),
        }
        if (
            isinstance(raw_probes, Sequence)
            and not isinstance(raw_probes, (str, bytes))
            and bool(raw_probes)
            and z_provs_norm is not None
        ):
            probed_set: set[str] = set()
            all_refused = True
            for entry in raw_probes:
                if not (
                    isinstance(entry, Mapping)
                    and _is_nonempty_str(entry.get("provider"))
                    and entry.get("execution_context") == "in_sandbox"
                    and _is_nonempty_str(entry.get("target_endpoint"))
                    and _is_strict_bool(entry.get("connected"))
                    and entry.get("connected") is False
                    and _is_strict_bool(entry.get("blocked"))
                    and entry.get("blocked") is True
                    and _is_nonempty_str(entry.get("error_kind"))
                ):
                    all_refused = False
                    break
                prov_key = str(entry["provider"]).strip().lower()
                allowed_eps = _authoritative_endpoints.get(prov_key, frozenset())
                if str(entry["target_endpoint"]).strip().lower() not in allowed_eps:
                    all_refused = False
                    break
                probed_set.add(prov_key)
            probes_ok = all_refused and sorted(probed_set) == z_provs_norm
        bridge_obs = zero_egress.get("bridge_observation")
        bridge_ok = (
            isinstance(bridge_obs, Mapping)
            and bridge_obs.get("kind") == "forward_tcp_to_unix"
            and _is_strict_bool(bridge_obs.get("attached"))
            and bridge_obs.get("attached") is True
            and _is_strict_bool(bridge_obs.get("model_traffic_via_bridge"))
            and bridge_obs.get("model_traffic_via_bridge") is True
            and _normalize_digest(bridge_obs.get("egress_sha256")) == zero_egress_sha
        )
        if not (grant_ok and probes_ok and bridge_ok):
            refusals.append("activate_zero_egress_unverified")

    # EC-ACTIVATE-4: three-part toolkit cutover parity on the same assessed content.
    cutover = record.get("cutover")
    cutover_ok, cutover_refusals = can_flip_toolkit_default(cutover)
    if not cutover_ok:
        refusals.extend(cutover_refusals)
    assessed_sha = (
        _normalize_digest(cutover.get("assessed_content_sha256"))
        if isinstance(cutover, Mapping)
        else None
    )

    # Bind effective egress digest across probes, reservation/canary, launch envelope, and zero-egress proof.
    canary_section = cutover.get("ec_activate_3_canary") if isinstance(cutover, Mapping) else None
    canary_egress = (
        _normalize_digest(canary_section.get("egress_sha256"))
        if isinstance(canary_section, Mapping)
        else None
    )
    envelope_egress = (
        _normalize_digest(canary_section.get("envelope_egress_sha256"))
        if isinstance(canary_section, Mapping)
        else None
    )
    egress_digests = [d for d in (probe_egress, canary_egress, envelope_egress, zero_egress_sha) if d is not None]
    if len(egress_digests) != 4 or len(set(egress_digests)) != 1:
        refusals.append("activate_egress_digest_mismatch")
    expected_egress = _normalize_digest(expected_digests.get("egress_sha256"))
    if expected_egress is not None and (not egress_digests or egress_digests[0] != expected_egress):
        refusals.append("activate_egress_digest_mismatch")
    if isinstance(canary_section, Mapping) and isinstance(zero_egress, Mapping):
        c_provs = canary_section.get("declared_providers")
        z_provs = zero_egress.get("declared_providers")
        if (
            not isinstance(c_provs, Sequence)
            or isinstance(c_provs, (str, bytes))
            or not isinstance(z_provs, Sequence)
            or isinstance(z_provs, (str, bytes))
            or probe_provs is None
            or sorted(str(p).strip().lower() for p in c_provs)
            != sorted(str(p).strip().lower() for p in z_provs)
            or probe_provs != sorted(str(p).strip().lower() for p in c_provs)
            or zero_egress.get("attempt_id") != canary_section.get("attempt_id")
            or _normalize_digest(zero_egress.get("envelope_digest"))
            != _normalize_digest(canary_section.get("envelope_digest"))
        ):
            refusals.append("activate_egress_digest_mismatch")

    # EC-ACTIVATE-5: tested deactivation/rollback, local typed fallback, independent cleanup, E2B disabled.
    rollback = record.get("rollback")
    if not isinstance(rollback, Mapping):
        refusals.append("rollback_proof_missing")
    else:
        if not (
            _is_strict_bool(rollback.get("tested"))
            and rollback.get("tested") is True
            and rollback.get("from_launcher") == "laneexec"
            and rollback.get("to_launcher") == "toolkit_interim"
        ):
            refusals.append("rollback_proof_missing")
        if not (
            _is_strict_bool(rollback.get("local_typed_fallback_intact"))
            and rollback.get("local_typed_fallback_intact") is True
            and _is_strict_bool(rollback.get("local_routes_preserved"))
            and rollback.get("local_routes_preserved") is True
        ):
            refusals.append("local_typed_fallback_broken")
        if not (
            _is_strict_bool(rollback.get("independent_cleanup_verified"))
            and rollback.get("independent_cleanup_verified") is True
            and _is_strict_int(rollback.get("leftover_artifacts"))
            and rollback.get("leftover_artifacts") == 0
            and _is_strict_int(rollback.get("leftover_processes"))
            and rollback.get("leftover_processes") == 0
        ):
            refusals.append("independent_cleanup_unverified")

    e2b = record.get("e2b")
    if not isinstance(e2b, Mapping):
        refusals.append("e2b_enabled_without_amendment")
    else:
        enabled = e2b.get("enabled")
        invocations = e2b.get("invocations")
        amendment = e2b.get("roadmap_amendment_id")
        if not (_is_strict_bool(enabled) and _is_strict_int(invocations) and invocations >= 0):
            refusals.append("e2b_enabled_without_amendment")
        elif (enabled is True or invocations > 0) and not _is_nonempty_str(amendment):
            refusals.append("e2b_enabled_without_amendment")

    dedup = tuple(dict.fromkeys(refusals))
    return ActivateReceiptVerdict(
        valid=len(dedup) == 0,
        refusals=dedup,
        assessed_content_sha256=assessed_sha,
        observed_commit=observed_commit,
    )


# --- Offline falsifier fixtures and tests -------------------------------------------------

NOW = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
NOW_ISO = NOW.isoformat().replace("+00:00", "Z")
STALE_ISO = (NOW - timedelta(hours=36)).isoformat().replace("+00:00", "Z")
FUTURE_ISO = (NOW + timedelta(hours=2)).isoformat().replace("+00:00", "Z")

HEX_1 = "1" * 64
HEX_2 = "2" * 64
HEX_3 = "3" * 64
HEX_4 = "4" * 64
HEX_5 = "5" * 64


def _expected_digests() -> dict[str, str]:
    return {
        "pin_record_sha256": HEX_1,
        "policies_sha256": HEX_2,
        "process_schema_sha256": HEX_3,
        "placecli_artifact_schema_sha256": HEX_3,
        "policy_vectors_sha256": HEX_2,
    }


def _valid_activate_receipt() -> dict[str, Any]:
    return {
        "schema": ACTIVATE_RECEIPT_SCHEMA,
        "phase": "ACTIVATE",
        "gates": ["IF-0-ACTIVATE-1"],
        "redaction_posture": "metadata_only",
        "source_kind": "live_operational",
        "offline_fixture": False,
        "is_synthetic": False,
        "captured_at": NOW_ISO,
        "runner_stamp": {
            "host": "dev0",
            "observed_commit": "a" * 40,
            "owner_execution_authority_id": "owner-activate-auth-2026-12-01",
        },
        "digests": _expected_digests(),
        "ec_status": {goal: "passed" for goal in REQUIRED_EC_GOALS},
        "readiness": {
            "source_kind": "live_operational",
            "offline_fixture": False,
            "is_synthetic": False,
            "ext_gates": {gate: "resolved" for gate in REQUIRED_EXT_GATES},
            "review_runner_pin_status": "pinned",
            "stale_marker_absent": True,
            "seats_local_cgroup_verified": True,
        },
        "generic_probes": {
            "source_kind": "live_operational",
            "offline_fixture": False,
            "is_synthetic": False,
            "passed": True,
            "egress_sha256": HEX_4,
            "declared_providers": ["anthropic", "openai"],
        },
        "zero_egress_proof": {
            "source_kind": "live_operational",
            "offline_fixture": False,
            "is_synthetic": False,
            "passed": True,
            "target_host": "ai",
            "attempt_id": "att-canary-001",
            "envelope_digest": HEX_2,
            "egress_sha256": HEX_4,
            "declared_providers": ["anthropic", "openai"],
            "remote_egress_grant": {
                "bridge_only": True,
                "providers": {
                    "anthropic": {"reach": "link"},
                    "openai": {"reach": "link"},
                },
            },
            "direct_connection_probes": [
                {
                    "provider": "anthropic",
                    "execution_context": "in_sandbox",
                    "target_endpoint": "api.anthropic.com:443",
                    "connected": False,
                    "blocked": True,
                    "error_kind": "connection_refused",
                },
                {
                    "provider": "openai",
                    "execution_context": "in_sandbox",
                    "target_endpoint": "api.openai.com:443",
                    "connected": False,
                    "blocked": True,
                    "error_kind": "connection_refused",
                },
            ],
            "bridge_observation": {
                "kind": "forward_tcp_to_unix",
                "attached": True,
                "model_traffic_via_bridge": True,
                "egress_sha256": HEX_4,
            },
        },
        "cutover": {
            "source_kind": "live_operational",
            "offline_fixture": False,
            "is_synthetic": False,
            "assessed_content_sha256": HEX_5,
            "from_launcher": "toolkit_interim",
            "to_launcher": "laneexec",
            "l0_l9_reproduction": {
                "passed": True,
                "levels": list(REQUIRED_PARITY_LEVELS),
                "assessed_content_sha256": HEX_5,
            },
            "black_box_fixtures": {
                "passed": True,
                "unchanged": True,
                "passed_count": 42,
                "failed_count": 0,
                "assessed_content_sha256": HEX_5,
            },
            "ec_activate_3_canary": {
                "passed": True,
                "target_host": "ai",
                "route": "toolkit_shim",
                "client_ou": "OU=agent-toolkit",
                "attempt_id": "att-canary-001",
                "run_status": "finished",
                "proposal_sha256": HEX_1,
                "proposal_audit_bound": True,
                "release_confirmed": True,
                "bridge_attached": True,
                "envelope_digest": HEX_2,
                "egress_sha256": HEX_4,
                "envelope_egress_sha256": HEX_4,
                "declared_providers": ["anthropic", "openai"],
                "assessed_content_sha256": HEX_5,
            },
        },
        "rollback": {
            "tested": True,
            "from_launcher": "laneexec",
            "to_launcher": "toolkit_interim",
            "local_typed_fallback_intact": True,
            "local_routes_preserved": True,
            "independent_cleanup_verified": True,
            "leftover_artifacts": 0,
            "leftover_processes": 0,
        },
        "e2b": {
            "enabled": False,
            "invocations": 0,
            "roadmap_amendment_id": None,
        },
    }


def test_valid_activate_receipt_passes() -> None:
    receipt = _valid_activate_receipt()
    verdict = validate_activate_receipt(receipt, expected_digests=_expected_digests(), now=NOW)
    assert verdict.valid is True, verdict
    assert verdict.refusals == ()
    assert verdict.assessed_content_sha256 == HEX_5
    allowed, refusals = can_flip_toolkit_default(receipt["cutover"])
    assert allowed is True and refusals == ()


@pytest.mark.parametrize(
    "case,expected_code",
    [
        ("missing-l0-l9", "cutover_parity_incomplete"),
        ("partial-l0-l8", "cutover_parity_incomplete"),
        ("modified-black-box", "cutover_parity_incomplete"),
        ("failed-black-box", "cutover_parity_incomplete"),
        ("missing-canary", "cutover_parity_incomplete"),
        ("direct-harness-canary", "cutover_parity_incomplete"),
        ("wrong-client-ou", "cutover_parity_incomplete"),
        ("unconfirmed-release", "cutover_parity_incomplete"),
        ("missing-proposal-sha", "cutover_parity_incomplete"),
        ("missing-proposal-audit-binding", "cutover_parity_incomplete"),
        ("detached-bridge", "cutover_parity_incomplete"),
        ("canary-envelope-egress-drift", "cutover_parity_incomplete"),
        ("cross-part-content-drift", "cutover_assessed_content_mismatch"),
    ],
)
def test_ec_activate_4_three_part_cutover_parity_falsifiers(case: str, expected_code: str) -> None:
    receipt = _valid_activate_receipt()
    cutover = receipt["cutover"]
    if case == "missing-l0-l9":
        cutover.pop("l0_l9_reproduction")
    elif case == "partial-l0-l8":
        cutover["l0_l9_reproduction"]["levels"] = list(REQUIRED_PARITY_LEVELS[:-1])
    elif case == "modified-black-box":
        cutover["black_box_fixtures"]["unchanged"] = False
    elif case == "failed-black-box":
        cutover["black_box_fixtures"]["failed_count"] = 1
    elif case == "missing-canary":
        cutover.pop("ec_activate_3_canary")
    elif case == "direct-harness-canary":
        cutover["ec_activate_3_canary"]["route"] = "direct_harness"
    elif case == "wrong-client-ou":
        cutover["ec_activate_3_canary"]["client_ou"] = "OU=agent-harness"
    elif case == "unconfirmed-release":
        cutover["ec_activate_3_canary"]["release_confirmed"] = False
    elif case == "missing-proposal-sha":
        cutover["ec_activate_3_canary"]["proposal_sha256"] = None
    elif case == "missing-proposal-audit-binding":
        cutover["ec_activate_3_canary"]["proposal_audit_bound"] = False
    elif case == "detached-bridge":
        cutover["ec_activate_3_canary"]["bridge_attached"] = False
    elif case == "canary-envelope-egress-drift":
        cutover["ec_activate_3_canary"]["envelope_egress_sha256"] = "9" * 64
    elif case == "cross-part-content-drift":
        cutover["ec_activate_3_canary"]["assessed_content_sha256"] = "9" * 64

    allowed, refusals = can_flip_toolkit_default(cutover)
    assert not allowed and expected_code in refusals
    verdict = validate_activate_receipt(receipt, expected_digests=_expected_digests(), now=NOW)
    assert not verdict.valid and expected_code in verdict.refusals


@pytest.mark.parametrize(
    "case,expected_code",
    [
        ("rollback-untested", "rollback_proof_missing"),
        ("rollback-wrong-target", "rollback_proof_missing"),
        ("fallback-broken", "local_typed_fallback_broken"),
        ("local-route-removed", "local_typed_fallback_broken"),
        ("cleanup-unverified", "independent_cleanup_unverified"),
        ("leftover-artifacts", "independent_cleanup_unverified"),
        ("leftover-processes", "independent_cleanup_unverified"),
        ("e2b-enabled", "e2b_enabled_without_amendment"),
        ("e2b-invoked", "e2b_enabled_without_amendment"),
    ],
)
def test_ec_activate_5_rollback_cleanup_and_e2b_falsifiers(case: str, expected_code: str) -> None:
    receipt = _valid_activate_receipt()
    if case == "rollback-untested":
        receipt["rollback"]["tested"] = False
    elif case == "rollback-wrong-target":
        receipt["rollback"]["to_launcher"] = "laneexec"
    elif case == "fallback-broken":
        receipt["rollback"]["local_typed_fallback_intact"] = False
    elif case == "local-route-removed":
        receipt["rollback"]["local_routes_preserved"] = False
    elif case == "cleanup-unverified":
        receipt["rollback"]["independent_cleanup_verified"] = False
    elif case == "leftover-artifacts":
        receipt["rollback"]["leftover_artifacts"] = 1
    elif case == "leftover-processes":
        receipt["rollback"]["leftover_processes"] = 1
    elif case == "e2b-enabled":
        receipt["e2b"]["enabled"] = True
    elif case == "e2b-invoked":
        receipt["e2b"]["invocations"] = 1

    verdict = validate_activate_receipt(receipt, expected_digests=_expected_digests(), now=NOW)
    assert not verdict.valid and expected_code in verdict.refusals


@pytest.mark.parametrize(
    "case,expected_code",
    [
        ("top-offline-fixture", "offline_fixture_not_live_proof"),
        ("top-synthetic-kind", "offline_fixture_not_live_proof"),
        ("nested-offline-readiness", "offline_fixture_not_live_proof"),
        ("nested-offline-cutover", "offline_fixture_not_live_proof"),
        ("stale-timestamp", "activate_receipt_stale"),
        ("future-timestamp", "activate_receipt_timestamp_invalid"),
        ("secret-sentinel", "credential_sentinel_detected"),
        ("pin-record-drift", "pin_record_digest_mismatch"),
        ("policies-drift", "policies_digest_mismatch"),
        ("process-schema-drift", "process_schema_digest_mismatch"),
        ("contract-copy-drift", "process_schema_digest_mismatch"),
        ("policy-vectors-pin-drift", "policy_vectors_pin_mismatch"),
        ("missing-ext-gate", "activate_ext_gates_unmet"),
        ("stale-marker-present", "pin_record_stale_marker_present"),
        ("cgroup-unverified", "seats_local_cgroup_unverified"),
        ("missing-ec-goal", "activate_ec_status_incomplete"),
        ("zero-egress-digest-drift", "activate_egress_digest_mismatch"),
        ("canary-egress-digest-drift", "activate_egress_digest_mismatch"),
        ("egress-provider-set-drift", "activate_egress_digest_mismatch"),
        ("probe-provider-set-missing", "activate_generic_probes_unverified"),
        ("probe-provider-set-subset", "activate_egress_digest_mismatch"),
        ("zero-egress-grant-direct-endpoints", "activate_zero_egress_unverified"),
        ("zero-egress-grant-non-link-reach", "activate_zero_egress_unverified"),
        ("zero-egress-probe-missing", "activate_zero_egress_unverified"),
        ("zero-egress-probe-connected", "activate_zero_egress_unverified"),
        ("zero-egress-probe-outside-sandbox", "activate_zero_egress_unverified"),
        ("zero-egress-probe-loopback-target", "activate_zero_egress_unverified"),
        ("zero-egress-bridge-unattached", "activate_zero_egress_unverified"),
        ("zero-egress-attempt-drift", "activate_egress_digest_mismatch"),
    ],
)
def test_receipt_provenance_redaction_and_digest_falsifiers(case: str, expected_code: str) -> None:
    receipt = copy.deepcopy(_valid_activate_receipt())
    if case == "top-offline-fixture":
        receipt["offline_fixture"] = True
    elif case == "top-synthetic-kind":
        receipt["source_kind"] = "offline_fixture"
    elif case == "nested-offline-readiness":
        receipt["readiness"]["offline_fixture"] = True
    elif case == "nested-offline-cutover":
        receipt["cutover"]["source_kind"] = "synthetic_fixture_only"
    elif case == "stale-timestamp":
        receipt["captured_at"] = STALE_ISO
    elif case == "future-timestamp":
        receipt["captured_at"] = FUTURE_ISO
    elif case == "secret-sentinel":
        receipt["runner_stamp"]["note"] = "Authorization: Bearer sk-ant-secret-leak"
    elif case == "pin-record-drift":
        receipt["digests"]["pin_record_sha256"] = "0" * 64
    elif case == "policies-drift":
        receipt["digests"]["policies_sha256"] = "0" * 64
    elif case == "process-schema-drift":
        receipt["digests"]["process_schema_sha256"] = "0" * 64
        receipt["digests"]["placecli_artifact_schema_sha256"] = "0" * 64
    elif case == "contract-copy-drift":
        receipt["digests"]["placecli_artifact_schema_sha256"] = "0" * 64
    elif case == "policy-vectors-pin-drift":
        receipt["digests"]["policy_vectors_sha256"] = "0" * 64
    elif case == "missing-ext-gate":
        receipt["readiness"]["ext_gates"]["EXT-RRIMAGE"] = "pending"
    elif case == "stale-marker-present":
        receipt["readiness"]["stale_marker_absent"] = False
    elif case == "cgroup-unverified":
        receipt["readiness"]["seats_local_cgroup_verified"] = False
    elif case == "missing-ec-goal":
        receipt["ec_status"]["EC-ACTIVATE-7"] = "pending"
    elif case == "zero-egress-digest-drift":
        receipt["zero_egress_proof"]["egress_sha256"] = "8" * 64
    elif case == "canary-egress-digest-drift":
        receipt["cutover"]["ec_activate_3_canary"]["egress_sha256"] = "8" * 64
        receipt["cutover"]["ec_activate_3_canary"]["envelope_egress_sha256"] = "8" * 64
    elif case == "egress-provider-set-drift":
        receipt["zero_egress_proof"]["declared_providers"] = ["anthropic"]
    elif case == "probe-provider-set-missing":
        del receipt["generic_probes"]["declared_providers"]
    elif case == "probe-provider-set-subset":
        receipt["generic_probes"]["declared_providers"] = ["anthropic"]
    elif case == "zero-egress-grant-direct-endpoints":
        receipt["zero_egress_proof"]["remote_egress_grant"]["providers"]["anthropic"]["endpoints"] = [
            "api.anthropic.com:443"
        ]
    elif case == "zero-egress-grant-non-link-reach":
        receipt["zero_egress_proof"]["remote_egress_grant"]["providers"]["openai"]["reach"] = "direct"
    elif case == "zero-egress-probe-missing":
        receipt["zero_egress_proof"]["direct_connection_probes"] = [
            receipt["zero_egress_proof"]["direct_connection_probes"][0]
        ]
    elif case == "zero-egress-probe-connected":
        receipt["zero_egress_proof"]["direct_connection_probes"][0]["connected"] = True
        receipt["zero_egress_proof"]["direct_connection_probes"][0]["blocked"] = False
    elif case == "zero-egress-probe-outside-sandbox":
        receipt["zero_egress_proof"]["direct_connection_probes"][0]["execution_context"] = "host"
    elif case == "zero-egress-probe-loopback-target":
        for p in receipt["zero_egress_proof"]["direct_connection_probes"]:
            p["target_endpoint"] = "127.0.0.1:1"
    elif case == "zero-egress-bridge-unattached":
        receipt["zero_egress_proof"]["bridge_observation"]["attached"] = False
    elif case == "zero-egress-attempt-drift":
        receipt["zero_egress_proof"]["attempt_id"] = "att-other-999"

    verdict = validate_activate_receipt(receipt, expected_digests=_expected_digests(), now=NOW)
    assert not verdict.valid and expected_code in verdict.refusals


def test_omitted_now_defaults_to_utc_clock_and_rejects_ancient_receipt() -> None:
    ancient = _valid_activate_receipt()
    ancient["captured_at"] = "2000-01-01T00:00:00Z"
    verdict = validate_activate_receipt(ancient, expected_digests=_expected_digests())
    assert not verdict.valid and "activate_receipt_stale" in verdict.refusals


@pytest.mark.skipif(
    not (REPO / "plans/manifest.json").is_file(),
    reason="repository artifacts absent in standalone clean-room",
)
def test_pre_activation_defaults_and_contract_copies_remain_intact() -> None:
    """Before owner-authorized live activation lands ``plans/evidence/placement/ACTIVATE.md``,
    ``local_pi_runner_launcher`` stays ``toolkit_interim`` and the two PLACECLI schema copies
    stay byte-equal."""
    from phase_loop_runtime import launch_settings

    proc_schema = REPO / "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/process-v1.schema.json"
    art_schema = REPO / "plans/artifacts/v13-PLACECLI-contract-v1.schema.json"
    assert proc_schema.read_bytes() == art_schema.read_bytes()
    policies_path = REPO / "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/vectors/policies.json"
    schema_obj = json.loads(proc_schema.read_text(encoding="utf-8"))
    pinned_pv = schema_obj["x-contract-pins"]["policy_vectors"]["sha256"]
    assert sha256(policies_path.read_bytes()).hexdigest() == pinned_pv
    if not (REPO / "plans/evidence/placement/ACTIVATE.md").exists():
        for client in ("agent-harness", "agent-toolkit"):
            assert launch_settings.DEFAULT_LAUNCH_SETTINGS[client].local_pi_runner_launcher == "toolkit_interim"
