"""v13 ACTIVATE SL-1: production readiness gate, canonical review-runner pin enforcement,
run-scoped qualification authority, XREQ-SEATS-LOCAL-CGROUP-1 check, and generic owned-host
egress-and-credential probe verification (EC-ACTIVATE-1, EC-ACTIVATE-2, Consiliency/agent-harness#2107).

Offline code/tests make zero network calls, never contact ``ai``, and never mutate shipped
``policies.json`` or ``_NONLOCAL_EXECUTION_DRIVER``. All diagnostics are ``metadata_only``
and never echo credentials, raw prompts/responses, or policy secrets.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any, Callable, Mapping, Sequence

import rfc8785

from . import review_runner_pin
from . import seat_resource_caps
from .launch_settings import _HELPER_PATH as _REQUIRED_HELPER_PATH


_MAX_JSON_DEPTH = 128


def _check_json_depth(raw: str, max_depth: int = _MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError("JSON nesting depth exceeds limit")
        elif ch in "}]":
            if depth > 0:
                depth -= 1


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise ValueError(f"non-finite JSON constant: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON float")
    return value


def _loads_strict(raw: str | bytes | bytearray) -> Any:
    text = raw if isinstance(raw, str) else bytes(raw).decode("utf-8")
    _check_json_depth(text)
    return json.loads(
        text,
        object_pairs_hook=_strict_object_pairs,
        parse_constant=_reject_non_finite_constant,
        parse_float=_finite_float,
    )

__all__ = [
    "CANONICAL_PIN_RECORD_PATH",
    "DEFAULT_PROBE_SET_SHA256",
    "EXT_GATE_NAMES",
    "GENERIC_PROBE_SCHEMA",
    "READINESS_SCHEMA",
    "REQUIRED_GENERIC_PROBE_CHECKS",
    "CgroupReadinessVerdict",
    "PolicyPinVerdict",
    "ProbeReceiptVerdict",
    "QualificationAuthorityContext",
    "ReadinessReport",
    "ReviewRunnerPinCheck",
    "check_seats_local_cgroup_readiness",
    "evaluate_readiness",
    "probe_set_digest",
    "run_generic_probes",
    "validate_production_review_runner_pin",
    "verify_policy_vectors_contract_pin",
    "verify_probe_receipt",
]

READINESS_SCHEMA = "activate_readiness.v1"
GENERIC_PROBE_SCHEMA = "activate_generic_probe_receipt.v1"
CANONICAL_PIN_RECORD_PATH = "plans/evidence/review-runner/pin-record.json"
REQUIRED_GENERIC_PROBE_CHECKS: tuple[str, ...] = ("credential_isolated", "egress_blocked")


def probe_set_digest(checks: Sequence[str] = REQUIRED_GENERIC_PROBE_CHECKS) -> str:
    """Compute the canonical SHA-256 digest of a required generic probe check set."""
    ordered = sorted(set(checks))
    if not ordered:
        raise ValueError("empty_probe_checks")
    return hashlib.sha256(
        rfc8785.dumps({"schema": "activate_generic_probe_set.v1", "checks": ordered})
    ).hexdigest()


DEFAULT_PROBE_SET_SHA256 = probe_set_digest(REQUIRED_GENERIC_PROBE_CHECKS)
EXT_GATE_NAMES: tuple[str, ...] = (
    "EXT-WORKER",
    "EXT-LAUNCHSITE",
    "EXT-OPENSH",
    "EXT-SEATS",
    "EXT-RRIMAGE",
)
TARGET_OWNERSHIPS = frozenset({"owned_host", "third_party_cloud"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHA256_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_PINNED_REF = re.compile(r"@sha256:[0-9a-f]{64}$")
_AUTH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CREDENTIAL_SENTINELS = (
    "ghp_",
    "gho_",
    "ghs_",
    "github_pat_",
    "glpat-",
    "sk-",
    "xai-",
    "bearer ",
    "basic ",
    "authorization:",
    '"auths"',
    "api_key",
    "apikey",
    "password",
    "secret",
)
_RESERVATION_IDENTITY_KEYS: tuple[str, ...] = (
    "image_manifest_digest",
    "image_config_digest",
    "helper_path",
    "helper_sha256",
    "policy_digest",
    "executable_chain_sha256",
    "client_cert_sha256",
    "service_cert_sha256",
    "egress_grant_sha256",
    "probe_set_sha256",
)
_PACKAGED_CONTRACT_REL = "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/process-v1.schema.json"
_ARTIFACT_CONTRACT_REL = "plans/artifacts/v13-PLACECLI-contract-v1.schema.json"
_POLICIES_REL = "phase-loop-runtime/src/phase_loop_runtime/contracts/placement/vectors/policies.json"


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
        return any(_contains_credential_sentinel(k) or _contains_credential_sentinel(v) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_credential_sentinel(item) for item in value)
    return False


def _read_regular_json_no_symlink(root: Path, rel: str) -> tuple[dict[str, Any] | None, str | None]:
    """Read a JSON object from ``root / rel`` refusing symlinks or non-regular files."""
    cur = Path(root)
    for part in rel.split("/"):
        cur = cur / part
        try:
            info = os.lstat(cur)
        except FileNotFoundError:
            return None, "missing"
        except OSError:
            return None, "unreadable"
        if stat.S_ISLNK(info.st_mode):
            return None, "symlink_refused"
    if not stat.S_ISREG(info.st_mode):
        return None, "not_regular_file"
    try:
        raw = cur.read_bytes()
        data = _loads_strict(raw)
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None, "invalid_json"
    if not isinstance(data, dict):
        return None, "invalid_json"
    return data, None


def _sibling_stale_marker_matches(root: Path, canonical_sha256: str) -> str | None:
    """Return a refusal code if sibling ``pin-record.stale.json`` names ``canonical_sha256``
    (or is unreadable/symlinked/malformed), EVEN WHEN Containerfile bytes match."""
    marker_path = Path(root) / review_runner_pin.STALE_MARKER_PATH
    try:
        os.lstat(marker_path)
    except FileNotFoundError:
        return None
    except OSError:
        return "pin_stale_marker_unreadable"
    marker, err = _read_regular_json_no_symlink(root, review_runner_pin.STALE_MARKER_PATH)
    if err is not None or marker is None:
        return "pin_stale_marker_invalid"
    if marker.get("schema") != review_runner_pin.STALE_MARKER_SCHEMA:
        return "pin_stale_marker_invalid"
    if marker.get("record_sha256") == canonical_sha256:
        return "pin_stale_marker_present"
    return None


@dataclass(frozen=True)
class ReviewRunnerPinCheck:
    valid: bool
    code: str | None
    record_sha256: str | None = None
    manifest_digest: str | None = None
    config_digest: str | None = None
    helper_path: str | None = None
    helper_sha256: str | None = None


def validate_production_review_runner_pin(
    repo_root: str | os.PathLike[str],
    *,
    config_record: Mapping[str, Any] | None = None,
) -> ReviewRunnerPinCheck:
    """Validate canonical ``plans/evidence/review-runner/pin-record.json`` for production ACTIVATE.

    Rejects:
    - missing/unreadable/symlinked canonical ``pin-record.json``;
    - any ``review_runner_pin.validate_pin_record`` failure under strict default ``allow_stale_marker=False``
      (including ``status="built"``, edited Containerfile, helper digest mismatch, tag-only reference);
    - any sibling ``plans/evidence/review-runner/pin-record.stale.json`` naming the canonical
      ``record_sha256``, EVEN WHEN Containerfile bytes match;
    - any ``config_record`` whose canonical identity differs from canonical ``pin-record.json``.
    """
    root = Path(repo_root)
    canonical_record, err = _read_regular_json_no_symlink(root, CANONICAL_PIN_RECORD_PATH)
    if err == "missing":
        return ReviewRunnerPinCheck(False, "pin_record_missing")
    if err is not None or canonical_record is None:
        return ReviewRunnerPinCheck(False, "pin_record_invalid")
    try:
        verdict = review_runner_pin.validate_pin_record(canonical_record, root)
    except review_runner_pin.PinRecordError as exc:
        return ReviewRunnerPinCheck(False, exc.code)
    except (OSError, ValueError, TypeError):
        return ReviewRunnerPinCheck(False, "pin_schema_invalid")
    if verdict.status != "pinned" or verdict.record_status != "pinned":
        return ReviewRunnerPinCheck(False, "pin_not_pinned")

    stale_code = _sibling_stale_marker_matches(root, verdict.record_sha256)
    if stale_code is not None:
        return ReviewRunnerPinCheck(False, stale_code, record_sha256=verdict.record_sha256)

    image_ref = str(canonical_record.get("image", {}).get("reference", ""))
    if not _PINNED_REF.search(image_ref):
        return ReviewRunnerPinCheck(False, "pin_reference_mismatch", record_sha256=verdict.record_sha256)
    helper = canonical_record.get("helper", {})
    if helper.get("path") != _REQUIRED_HELPER_PATH:
        return ReviewRunnerPinCheck(False, "pin_helper_mismatch", record_sha256=verdict.record_sha256)

    if config_record is not None:
        if not isinstance(config_record, Mapping):
            return ReviewRunnerPinCheck(False, "pin_config_record_mismatch", record_sha256=verdict.record_sha256)
        try:
            cfg_verdict = review_runner_pin.validate_pin_record(config_record, root)
        except (review_runner_pin.PinRecordError, OSError, ValueError, TypeError):
            return ReviewRunnerPinCheck(False, "pin_config_record_mismatch", record_sha256=verdict.record_sha256)
        if (
            cfg_verdict.status != "pinned"
            or cfg_verdict.record_status != "pinned"
            or cfg_verdict.record_sha256 != verdict.record_sha256
        ):
            return ReviewRunnerPinCheck(False, "pin_config_record_mismatch", record_sha256=verdict.record_sha256)

    return ReviewRunnerPinCheck(
        valid=True,
        code=None,
        record_sha256=verdict.record_sha256,
        manifest_digest=str(canonical_record["artifact"]["manifest_digest"]),
        config_digest=str(canonical_record["platform"]["config_digest"]),
        helper_path=str(helper["path"]),
        helper_sha256=str(helper["sha256"]),
    )


@dataclass(frozen=True)
class QualificationAuthorityContext:
    """Explicit, run-scoped qualification authority threaded through the real launch path
    while shipped ``policies.json`` stays ``pending_qualification`` and
    ``_NONLOCAL_EXECUTION_DRIVER`` stays ``False``.

    Every ordinary or out-of-scope launch continues to refuse ``sandbox_launch_route_disabled``.
    """

    authority_id: str
    client: str
    workload: str
    target_kind: str
    policy_vector: str
    providers: tuple[str, ...]
    image_digest: str
    runtime_metadata: Mapping[str, Any]
    target_name: str
    transport_id: str | None = None
    pin_record_sha256: str | None = None

    def __post_init__(self) -> None:
        if not _AUTH_ID.fullmatch(self.authority_id):
            raise ValueError("invalid_qualification_authority_id")
        if self.target_kind != "openshell":
            raise ValueError("qualification_authority_target_must_be_openshell")
        if not isinstance(self.target_name, str) or not _AUTH_ID.fullmatch(self.target_name):
            raise ValueError("invalid_qualification_target_name")
        if self.transport_id is not None and (
            not isinstance(self.transport_id, str) or not _AUTH_ID.fullmatch(self.transport_id)
        ):
            raise ValueError("invalid_qualification_transport_id")
        if self.client not in {"agent-harness", "agent-toolkit"}:
            raise ValueError("invalid_qualification_client")
        if self.workload not in {"pi-runner", "leg", "qualification", "implementation"}:
            raise ValueError("invalid_qualification_workload")
        if not _SHA256_DIGEST.fullmatch(self.image_digest):
            raise ValueError("invalid_qualification_image_digest")
        if not self.providers or not all(isinstance(p, str) and p for p in self.providers):
            raise ValueError("invalid_qualification_providers")
        if not isinstance(self.runtime_metadata, Mapping) or _contains_credential_sentinel(self.runtime_metadata):
            raise ValueError("invalid_qualification_runtime_metadata")
        if self.pin_record_sha256 is not None and not _HEX64.fullmatch(self.pin_record_sha256):
            raise ValueError("invalid_qualification_pin_sha256")
        object.__setattr__(self, "providers", tuple(sorted(set(self.providers))))

    def authorizes(
        self,
        *,
        workload: str,
        target_kind: str,
        target_name: str | None = None,
        transport_id: str | None = None,
        client: str | None = None,
        providers: Sequence[str] | None = None,
        policy_vector: str | None = None,
        image_digest: str | None = None,
    ) -> bool:
        if target_kind != self.target_kind or workload != self.workload:
            return False
        if target_name != self.target_name:
            return False
        if self.transport_id is not None and transport_id != self.transport_id:
            return False
        if client is not None and client != self.client:
            return False
        if policy_vector is not None and policy_vector != self.policy_vector:
            return False
        if image_digest is not None and image_digest != self.image_digest:
            return False
        if providers is not None and tuple(sorted(set(providers))) != self.providers:
            return False
        return True

    def image_runtime_resolver(self) -> Callable[[Any], Mapping[str, Any]]:
        """Return a strictly scoped image-runtime resolver for ``launch_routes`` registration/recheck."""
        from .launch_routes import TemplateRefused

        def _resolve(image_entry: Any) -> Mapping[str, Any]:
            if (
                getattr(image_entry, "workload", None) != self.workload
                or getattr(image_entry, "target_kind", None) != self.target_kind
                or getattr(image_entry, "image_digest", None) != self.image_digest
            ):
                raise TemplateRefused("runtime_unavailable")
            return self.runtime_metadata

        return _resolve


@dataclass(frozen=True)
class CgroupReadinessVerdict:
    ready: bool
    code: str | None
    required_controllers: tuple[str, ...] = ("cpu", "io", "memory")


def check_seats_local_cgroup_readiness(
    *,
    readiness_code_fn: Callable[[], str | None] | None = None,
) -> CgroupReadinessVerdict:
    """Enforce ``XREQ-SEATS-LOCAL-CGROUP-1``: refuse ``sandbox_placement_capability_unmet``
    with zero launch if per-reservation delegated cgroup or any required controller
    (``memory``, ``cpu``, ``io``) is missing."""
    fn = readiness_code_fn if readiness_code_fn is not None else seat_resource_caps.readiness_code
    try:
        code = fn()
    except Exception:
        return CgroupReadinessVerdict(ready=False, code=seat_resource_caps.CODE)
    if code is not None:
        return CgroupReadinessVerdict(ready=False, code=str(code))
    return CgroupReadinessVerdict(ready=True, code=None)


@dataclass(frozen=True)
class PolicyPinVerdict:
    valid: bool
    code: str | None
    policies_sha256: str | None = None
    pinned_sha256: str | None = None
    policies_status: str | None = None


def verify_policy_vectors_contract_pin(repo_root: str | os.PathLike[str]) -> PolicyPinVerdict:
    """Verify both contract schema copies are byte-equal and their
    ``x-contract-pins.policy_vectors.sha256`` matches ``contracts/placement/vectors/policies.json``."""
    root = Path(repo_root)
    packaged = root / _PACKAGED_CONTRACT_REL
    artifact = root / _ARTIFACT_CONTRACT_REL
    policies = root / _POLICIES_REL
    try:
        packaged_bytes = packaged.read_bytes()
        artifact_bytes = artifact.read_bytes()
        policies_bytes = policies.read_bytes()
    except OSError:
        return PolicyPinVerdict(False, "contract_pin_files_missing")
    if packaged_bytes != artifact_bytes:
        return PolicyPinVerdict(False, "contract_schema_copies_diverged")
    try:
        schema = _loads_strict(packaged_bytes)
        policies_doc = _loads_strict(policies_bytes)
    except (UnicodeError, ValueError, RecursionError):
        return PolicyPinVerdict(False, "contract_pin_json_invalid")
    actual_sha = hashlib.sha256(policies_bytes).hexdigest()
    pinned_sha = (
        schema.get("x-contract-pins", {}).get("policy_vectors", {}).get("sha256")
        if isinstance(schema, dict)
        else None
    )
    policies_status = policies_doc.get("status") if isinstance(policies_doc, dict) else None
    if pinned_sha != actual_sha:
        return PolicyPinVerdict(
            False,
            "policy_vectors_pin_mismatch",
            policies_sha256=actual_sha,
            pinned_sha256=str(pinned_sha) if pinned_sha is not None else None,
            policies_status=str(policies_status) if policies_status is not None else None,
        )
    return PolicyPinVerdict(
        True,
        None,
        policies_sha256=actual_sha,
        pinned_sha256=pinned_sha,
        policies_status=str(policies_status) if policies_status is not None else None,
    )


@dataclass(frozen=True)
class ProbeReceiptVerdict:
    valid: bool
    code: str | None
    receipt_sha256: str | None = None
    probed_providers: tuple[str, ...] = ()


def run_generic_probes(
    probe_runner: Callable[[str], Mapping[str, Any]],
    *,
    target_host: str,
    target_ownership: str,
    providers: Sequence[str],
    policy_digest: str,
    evidence_mode: str = "live",
    now: datetime | None = None,
    od7_clearances: Mapping[str, Mapping[str, Any]] | None = None,
    probe_checks: Sequence[str] = REQUIRED_GENERIC_PROBE_CHECKS,
    probe_set_sha256: str | None = None,
) -> dict[str, Any]:
    """Execute caller-supplied generic egress-and-credential probes and build a
    metadata-only ``activate_generic_probe_receipt.v1`` record."""
    if not isinstance(target_host, str) or not target_host.strip():
        raise ValueError("invalid_target_host")
    if target_ownership not in TARGET_OWNERSHIPS:
        raise ValueError("invalid_target_ownership")
    if not _SHA256_DIGEST.fullmatch(policy_digest):
        raise ValueError("invalid_policy_digest")
    provider_list = sorted(set(providers))
    if not provider_list:
        raise ValueError("empty_probe_providers")
    ordered_checks = sorted(set(probe_checks))
    if not set(REQUIRED_GENERIC_PROBE_CHECKS) <= set(ordered_checks):
        raise ValueError("incomplete_probe_checks")
    computed_set_sha = probe_set_digest(ordered_checks)
    if probe_set_sha256 is not None and probe_set_sha256 != computed_set_sha:
        raise ValueError("probe_set_digest_mismatch")
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    results: dict[str, dict[str, Any]] = {}
    for name in provider_list:
        raw = dict(probe_runner(name))
        if _contains_credential_sentinel(raw):
            raise ValueError("probe_credential_sentinel_detected")
        check_outcomes: dict[str, bool] = {}
        for check_name in ordered_checks:
            val = raw.get(check_name)
            if type(val) is not bool:
                raise ValueError(f"probe_result_not_boolean:{check_name}")
            check_outcomes[check_name] = val
        results[name] = {
            **check_outcomes,
            "passed": all(v is True for v in check_outcomes.values()),
        }
    body: dict[str, Any] = {
        "schema": GENERIC_PROBE_SCHEMA,
        "target_host": target_host.strip(),
        "target_ownership": target_ownership,
        "evidence_mode": evidence_mode,
        "recorded_at": ts,
        "policy_digest": policy_digest,
        "probe_checks": ordered_checks,
        "probe_set_sha256": computed_set_sha,
        "probed_providers": provider_list,
        "results": results,
        "od7_clearances": dict(od7_clearances or {}),
    }
    body["receipt_sha256"] = hashlib.sha256(rfc8785.dumps(body)).hexdigest()
    return body


def verify_probe_receipt(
    receipt: Mapping[str, Any] | None,
    *,
    target_ownership: str,
    declared_providers: Sequence[str],
    expected_target_host: str | None = None,
    expected_policy_digest: str | None = None,
    expected_probe_set_sha256: str | None = None,
    required_checks: Sequence[str] = REQUIRED_GENERIC_PROBE_CHECKS,
    require_live_evidence: bool = True,
    now: datetime | None = None,
) -> ProbeReceiptVerdict:
    """Verify an ``activate_generic_probe_receipt.v1`` record (``EC-ACTIVATE-2``).

    - Binds the receipt to ``expected_target_host`` and ``expected_probe_set_sha256`` + required checks.
    - Owned-host routes refuse any declared provider outside the receipt's passing ``probed_providers``.
    - Third-party cloud routes require current, unexpired per-provider ``OD-7`` clearance for EVERY
      declared provider in addition to passing probe evidence.
    - Rejects offline-fixture evidence when ``require_live_evidence=True`` and rejects any credential sentinel.
    """
    if target_ownership not in TARGET_OWNERSHIPS:
        return ProbeReceiptVerdict(False, "invalid_target_ownership")
    if not isinstance(receipt, Mapping):
        return ProbeReceiptVerdict(False, "probe_receipt_missing")
    if _contains_credential_sentinel(receipt):
        return ProbeReceiptVerdict(False, "probe_credential_sentinel")
    if receipt.get("schema") != GENERIC_PROBE_SCHEMA:
        return ProbeReceiptVerdict(False, "probe_receipt_schema_invalid")
    if receipt.get("target_ownership") != target_ownership:
        return ProbeReceiptVerdict(False, "probe_target_ownership_mismatch")
    receipt_host = receipt.get("target_host")
    if not isinstance(receipt_host, str) or not receipt_host.strip():
        return ProbeReceiptVerdict(False, "probe_target_host_missing")
    if expected_target_host is not None and receipt_host != expected_target_host:
        return ProbeReceiptVerdict(False, "probe_target_host_mismatch")
    if require_live_evidence and receipt.get("evidence_mode") != "live":
        return ProbeReceiptVerdict(False, "probe_offline_evidence_refused")
    if expected_policy_digest is not None and receipt.get("policy_digest") != expected_policy_digest:
        return ProbeReceiptVerdict(False, "probe_policy_digest_mismatch")

    receipt_checks = receipt.get("probe_checks")
    receipt_set_sha = receipt.get("probe_set_sha256")
    if not isinstance(receipt_checks, list) or not all(isinstance(c, str) and c for c in receipt_checks):
        return ProbeReceiptVerdict(False, "probe_set_coverage_incomplete")
    try:
        recomputed_set_sha = probe_set_digest(receipt_checks)
    except ValueError:
        return ProbeReceiptVerdict(False, "probe_set_coverage_incomplete")
    if not isinstance(receipt_set_sha, str) or receipt_set_sha != recomputed_set_sha:
        return ProbeReceiptVerdict(False, "probe_set_digest_mismatch")
    if expected_probe_set_sha256 is not None and receipt_set_sha != expected_probe_set_sha256:
        return ProbeReceiptVerdict(False, "probe_set_digest_mismatch")
    req_checks = tuple(sorted(set(required_checks)))
    if not set(req_checks) <= set(receipt_checks):
        return ProbeReceiptVerdict(False, "probe_set_coverage_incomplete")

    claimed_sha = receipt.get("receipt_sha256")
    without_sha = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    try:
        recomputed = hashlib.sha256(rfc8785.dumps(without_sha)).hexdigest()
    except Exception:
        return ProbeReceiptVerdict(False, "probe_receipt_schema_invalid")
    if not isinstance(claimed_sha, str) or claimed_sha != recomputed:
        return ProbeReceiptVerdict(False, "probe_receipt_digest_mismatch")

    declared = tuple(sorted(set(declared_providers)))
    if not declared:
        return ProbeReceiptVerdict(False, "declared_providers_empty")
    probed = receipt.get("probed_providers")
    results = receipt.get("results")
    if not isinstance(probed, list) or not isinstance(results, Mapping):
        return ProbeReceiptVerdict(False, "probe_receipt_schema_invalid")
    probed_set = set(probed)
    for provider in declared:
        if provider not in probed_set:
            return ProbeReceiptVerdict(False, "probe_provider_not_covered", receipt_sha256=recomputed)
        outcome = results.get(provider)
        if not isinstance(outcome, Mapping) or outcome.get("passed") is not True:
            return ProbeReceiptVerdict(False, "probe_provider_failed", receipt_sha256=recomputed)
        for check_name in req_checks:
            if outcome.get(check_name) is not True:
                return ProbeReceiptVerdict(False, "probe_provider_failed", receipt_sha256=recomputed)

    if target_ownership == "third_party_cloud":
        check_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        clearances = receipt.get("od7_clearances")
        if not isinstance(clearances, Mapping):
            return ProbeReceiptVerdict(False, "third_party_od7_missing", receipt_sha256=recomputed)
        for provider in declared:
            entry = clearances.get(provider)
            if not isinstance(entry, Mapping) or entry.get("status") != "approved":
                return ProbeReceiptVerdict(False, "third_party_od7_missing", receipt_sha256=recomputed)
            expires = _parse_iso_utc(entry.get("expires_at"))
            if expires is None or expires <= check_now:
                return ProbeReceiptVerdict(False, "third_party_od7_expired", receipt_sha256=recomputed)

    return ProbeReceiptVerdict(
        valid=True,
        code=None,
        receipt_sha256=recomputed,
        probed_providers=tuple(sorted(probed_set)),
    )


@dataclass(frozen=True)
class ReadinessReport:
    schema: str
    ready: bool
    refusals: tuple[str, ...]
    pin_check: ReviewRunnerPinCheck
    cgroup_check: CgroupReadinessVerdict
    policy_pin_check: PolicyPinVerdict
    probe_check: ProbeReceiptVerdict


def evaluate_readiness(
    *,
    repo_root: str | os.PathLike[str],
    ext_gates: Mapping[str, Mapping[str, Any]],
    reservation_identity: Mapping[str, str],
    expected_identity: Mapping[str, str],
    probe_receipt: Mapping[str, Any] | None,
    expected_target_host: str,
    target_ownership: str = "owned_host",
    declared_providers: Sequence[str] = (),
    required_probe_checks: Sequence[str] = REQUIRED_GENERIC_PROBE_CHECKS,
    config_record: Mapping[str, Any] | None = None,
    readiness_code_fn: Callable[[], str | None] | None = None,
    require_live_evidence: bool = True,
    now: datetime | None = None,
) -> ReadinessReport:
    """Evaluate all ``EC-ACTIVATE-1`` and ``EC-ACTIVATE-2`` production readiness invariants.

    Fails closed on any missing/stale ``EXT-*`` gate, missing ``XREQ-SEATS-LOCAL-CGROUP-1``
    delegation/controllers, invalid/stale/mismatched canonical review-runner pin, reservation
    identity digest drift, ``policy_vectors.sha256`` contract mismatch, or invalid/uncovered
    generic probe receipt.
    """
    refusals: list[str] = []
    check_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    # 1. All five EXT-* gates must be present, passed, non-stale, and live (unless explicitly offline).
    for gate_name in EXT_GATE_NAMES:
        record = ext_gates.get(gate_name)
        if not isinstance(record, Mapping):
            refusals.append(f"ext_gate_missing:{gate_name}")
            continue
        if _contains_credential_sentinel(record):
            refusals.append(f"ext_gate_credential_sentinel:{gate_name}")
            continue
        if record.get("status") != "passed":
            refusals.append(f"ext_gate_not_passed:{gate_name}")
            continue
        if require_live_evidence and record.get("evidence_mode") != "live":
            refusals.append(f"ext_gate_offline_evidence_refused:{gate_name}")
            continue
        evidence_sha = record.get("evidence_sha256")
        if not isinstance(evidence_sha, str) or not _HEX64.fullmatch(evidence_sha):
            refusals.append(f"ext_gate_evidence_digest_invalid:{gate_name}")
            continue
        expires_at = _parse_iso_utc(record.get("expires_at"))
        if expires_at is None or expires_at <= check_now:
            refusals.append(f"ext_gate_stale:{gate_name}")
            continue

    # 2. XREQ-SEATS-LOCAL-CGROUP-1 delegated cgroup check.
    cgroup_check = check_seats_local_cgroup_readiness(readiness_code_fn=readiness_code_fn)
    if not cgroup_check.ready:
        refusals.append(cgroup_check.code or seat_resource_caps.CODE)

    # 3. Canonical review-runner pin + sibling stale marker + config-record identity.
    pin_check = validate_production_review_runner_pin(repo_root, config_record=config_record)
    if not pin_check.valid:
        refusals.append(pin_check.code or "pin_not_pinned")

    # 4. Reservation identity drift checks across all independently resolved digests.
    for field in _RESERVATION_IDENTITY_KEYS:
        actual = reservation_identity.get(field)
        expected = expected_identity.get(field)
        if not actual or not expected or actual != expected:
            refusals.append(f"reservation_identity_drift:{field}")
    if pin_check.valid:
        if reservation_identity.get("image_manifest_digest") != pin_check.manifest_digest:
            refusals.append("reservation_identity_drift:pin_manifest_digest")
        if reservation_identity.get("image_config_digest") != pin_check.config_digest:
            refusals.append("reservation_identity_drift:pin_config_digest")
        if reservation_identity.get("helper_path") != pin_check.helper_path:
            refusals.append("reservation_identity_drift:pin_helper_path")
        if reservation_identity.get("helper_sha256") != pin_check.helper_sha256:
            refusals.append("reservation_identity_drift:pin_helper_sha256")

    # 5. Contract policy_vectors.sha256 pin check across both schema copies.
    policy_pin_check = verify_policy_vectors_contract_pin(repo_root)
    if not policy_pin_check.valid:
        refusals.append(policy_pin_check.code or "policy_vectors_pin_mismatch")

    # 6. Generic egress-and-credential probe receipt check (EC-ACTIVATE-2), bound to
    #    expected_target_host and expected_identity["probe_set_sha256"] + required checks.
    probe_check = verify_probe_receipt(
        probe_receipt,
        target_ownership=target_ownership,
        declared_providers=declared_providers,
        expected_target_host=expected_target_host,
        expected_policy_digest=expected_identity.get("policy_digest"),
        expected_probe_set_sha256=expected_identity.get("probe_set_sha256"),
        required_checks=required_probe_checks,
        require_live_evidence=require_live_evidence,
        now=check_now,
    )
    if not probe_check.valid:
        refusals.append(probe_check.code or "probe_receipt_invalid")

    return ReadinessReport(
        schema=READINESS_SCHEMA,
        ready=not refusals,
        refusals=tuple(dict.fromkeys(refusals)),
        pin_check=pin_check,
        cgroup_check=cgroup_check,
        policy_pin_check=policy_pin_check,
        probe_check=probe_check,
    )
