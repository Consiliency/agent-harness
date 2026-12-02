"""Canonical ``seat_qualification_receipt.v1``, CI/OIDC portable bundle verification,
cross-runtime ``compatibility_digest``, fresh rollback-resistant revocations, and
durable ``0700``/``0600`` upstream outbox spool (Option A Stage 3A).

Implements §5.2 of the Codex-approved Option A automated self-qualification plan:
- Single canonical encoding: RFC 8785 (JCS) via ``rfc8785`` for every signed payload
  and digest.
- Hybrid trust model verification:
  1. Portable bundle (``seat_portable_qualification_bundle.v1``) attested by pinned
     GitHub Actions repository + workflow path + ref/SHA, carrying verified upstream
     artifact digest, native ELF ``binary_sha256``, hosted ``boundary_proof``
     (``BA-J1``/``BA-J5``, ``skipped == 0``), and CI-executed ``offline_preflight``
     transcript (``external_egress_attempted is False``, ``staged_unchanged is True``).
  2. Live tool-surface record (``seat_tool_surface_record.v1``) signed by the
     dedicated qualifier Ed25519 key (``ssh-keygen -Y sign``/``verify``) binding the
     exact ``boundary_proof_digest``, ``offline_preflight_digest``, ``binary_sha256``,
     and ``compatibility_digest`` from the portable bundle.
- Cross-runtime portability via ``compatibility_digest``: a receipt may be reused
  across a newer ``phase-loop-runtime`` wheel ONLY when ``compatibility_digest``
  (hashing jail config + probe harness + tool extractor + verifier semantics) is
  byte-equal.
- Fresh, rollback-resistant, equivocation-resistant ``seat_qualification_revocations.v1``
  with 6-hour max TTL and persistent highest-seen sequence watermark.
- Mandatory upstream sharing durable ``0700``/``0600`` outbox spool that retries
  authenticated publication until explicitly acknowledged.

Zero live/credentialed vendor requests or network calls are performed by this module.
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows import compatibility
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import rfc8785

PORTABLE_BUNDLE_SCHEMA = "seat_portable_qualification_bundle.v1"
TOOL_SURFACE_RECORD_SCHEMA = "seat_tool_surface_record.v1"
QUALIFICATION_RECEIPT_SCHEMA = "seat_qualification_receipt.v1"
REVOCATIONS_SCHEMA = "seat_qualification_revocations.v1"
REVOCATION_WATERMARK_SCHEMA = "seat_revocation_watermark.v1"
OUTBOX_ENTRY_SCHEMA = "seat_qualification_outbox_entry.v1"

PORTABLE_SIGNATURE_NAMESPACE = "consiliency-seat-portable-v1"
TOOL_SURFACE_SIGNATURE_NAMESPACE = "consiliency-seat-qualification-v1"
REVOCATION_SIGNATURE_NAMESPACE = "consiliency-seat-revocations-v1"

PINNED_ISSUER_REPOSITORY = "Consiliency/agent-harness"
PINNED_ISSUER_WORKFLOW_PATH = ".github/workflows/seat-portable-qualify.yml"

MAX_REVOCATION_TTL_S = 6 * 3600  # 6 hours per §5.2
REVOCATION_PRE_EXPIRY_WARNING_S = 2 * 3600  # 2-hour pre-expiry warning window per §5.2
REVOCATION_FRESHNESS_ALARM_CAUSE = "revocation_freshness_unavailable"
_SSH_TIMEOUT_S = 10
_ARMOR = "-----BEGIN SSH SIGNATURE-----"
_MAX_SIGNATURE_CHARS = 8192
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_PRINCIPAL_RE = re.compile(r"^[A-Za-z0-9._:@/-]{1,128}$")
_REQUIRED_BOUNDARY_CHECKS: frozenset[str] = frozenset({"BA-J1", "BA-J5"})
SUPPORTED_VENDORS: frozenset[str] = frozenset({"grok", "codex", "agy", "claude"})


class ReceiptError(ValueError):
    """Typed fail-closed error raised on signing, revocation, or verification failures."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class ExpectedQualificationKey:
    vendor: str
    release_version: str
    arch: str
    route: str
    upstream_artifact_sha256: str
    binary_sha256: str
    argv_digest: str
    policy_version: str
    policy_context_digest: str
    launch_digest: str
    compatibility_digest: str
    pinned_workflow_ref: str | None = None
    pinned_commit_sha: str | None = None


@dataclass(frozen=True)
class ReceiptVerificationResult:
    valid: bool
    reason: str
    vendor: str | None = None
    release_version: str | None = None
    binary_sha256: str | None = None
    qualifier_id: str | None = None
    tools: tuple[str, ...] = ()
    surface_digest: str | None = None
    revocation_sequence: int | None = None
    revocation_expires_at: int | None = None
    revocation_remaining_ttl_s: int | None = None
    revocation_expiring_soon: bool = False


@dataclass(frozen=True)
class RevocationCheckResult:
    valid: bool
    reason: str
    sequence: int | None = None
    revoked_binary_sha256s: frozenset[str] = frozenset()
    revoked_qualifier_ids: frozenset[str] = frozenset()
    expires_at: int | None = None
    remaining_ttl_s: int | None = None
    expiring_soon: bool = False


@dataclass(frozen=True)
class RevocationFreshnessAlarm:
    """Typed revocation freshness alarm per §5.2 (pre-expiry <= 2h or expired/unusable)."""

    cause: str
    severity: str
    reason: str
    sequence: int | None = None
    expires_at: int | None = None
    remaining_ttl_s: int | None = None


def jcs_bytes(obj: Mapping[str, Any]) -> bytes:
    """Encode an object strictly using RFC 8785 (JCS)."""
    return bytes(rfc8785.dumps(obj))


def jcs_sha256(obj: Mapping[str, Any]) -> str:
    """Compute lowercase 64-hex SHA-256 over RFC 8785 (JCS) encoding."""
    return hashlib.sha256(jcs_bytes(obj)).hexdigest()


def compute_compatibility_digest(
    *,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
    probe_harness_digest: str,
    tool_extractor_digest: str,
    verifier_semantics_digest: str,
) -> str:
    """Compute cross-runtime ``compatibility_digest`` per §5.2.

    A receipt may be reused across a newer ``phase-loop-runtime`` wheel ONLY when
    this digest is byte-equal; any change to jail config, probe harness, tool
    extractor, or verifier semantics immediately invalidates reuse.
    """
    fields = {
        "policy_version": policy_version,
        "policy_context_digest": policy_context_digest,
        "launch_digest": launch_digest,
        "argv_digest": argv_digest,
        "probe_harness_digest": probe_harness_digest,
        "tool_extractor_digest": tool_extractor_digest,
        "verifier_semantics_digest": verifier_semantics_digest,
    }
    for key, val in fields.items():
        if not isinstance(val, str) or not val.strip():
            raise ReceiptError("compatibility_digest_input_invalid", f"{key} must be a nonempty string")
    return jcs_sha256(fields)


def compute_surface_digest(tools: Sequence[str]) -> str:
    """Deterministic JCS SHA-256 over the sorted unique admitted tool surface."""
    cleaned = sorted({str(t) for t in tools if isinstance(t, str) and t.strip()})
    return jcs_sha256({"tools": cleaned})


def _unsigned_body(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ReceiptError("record_not_object", "record must be a mapping")
    return {k: v for k, v in record.items() if k != "signature"}


def _ssh_keygen_path() -> str:
    prog = shutil.which("ssh-keygen")
    if not prog:
        raise ReceiptError("signing_unavailable", "ssh-keygen binary not found")
    return prog


def sign_jcs_payload(
    record: Mapping[str, Any],
    *,
    key_path: Path,
    principal: str,
    namespace: str,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Attach an ``ssh-keygen -Y sign`` Ed25519 signature over RFC 8785 JCS bytes."""
    if not isinstance(principal, str) or not _PRINCIPAL_RE.fullmatch(principal):
        raise ReceiptError("signing_principal_invalid", f"invalid principal {principal!r}")
    if not isinstance(namespace, str) or not namespace.strip():
        raise ReceiptError("signing_namespace_invalid", "namespace must be nonempty")
    try:
        st = os.stat(key_path, follow_symlinks=False)
    except OSError:
        raise ReceiptError("signing_key_unreadable", "key file missing or inaccessible") from None
    if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o077):
        raise ReceiptError("signing_key_unsafe_permissions", "key file must be a regular 0600 file")
    prog = _ssh_keygen_path()
    payload = jcs_bytes(_unsigned_body(record))
    try:
        done = runner(
            [prog, "-Y", "sign", "-n", namespace, "-f", os.fspath(key_path)],
            input=payload,
            capture_output=True,
            check=False,
            timeout=_SSH_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        raise ReceiptError("signing_failed", "ssh-keygen invocation failed") from None
    armored = done.stdout.decode("ascii", "replace") if isinstance(done.stdout, bytes) else str(done.stdout or "")
    if done.returncode != 0 or not armored.startswith(_ARMOR) or len(armored) > _MAX_SIGNATURE_CHARS:
        raise ReceiptError("signing_failed", f"ssh-keygen sign returned rc={done.returncode}")
    return {
        **_unsigned_body(record),
        "signature": {
            "principal": principal,
            "namespace": namespace,
            "armored": armored,
        },
    }


def verify_jcs_signature(
    record: Mapping[str, Any],
    *,
    allowed_signers_path: Path,
    expected_namespace: str,
    expected_principal: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[bool, str, str | None]:
    """Verify ``ssh-keygen -Y verify`` Ed25519 signature over RFC 8785 JCS bytes."""
    sig = record.get("signature") if isinstance(record, Mapping) else None
    if not isinstance(sig, Mapping):
        return False, "signature_missing", None
    if set(sig.keys()) != {"principal", "namespace", "armored"}:
        return False, "signature_malformed", None
    principal = sig.get("principal")
    namespace = sig.get("namespace")
    armored = sig.get("armored")
    if not isinstance(principal, str) or not _PRINCIPAL_RE.fullmatch(principal):
        return False, "signature_principal_invalid", None
    if expected_principal is not None and principal != expected_principal:
        return False, "signature_principal_mismatch", None
    if namespace != expected_namespace:
        return False, "signature_namespace_mismatch", None
    if not isinstance(armored, str) or not armored.startswith(_ARMOR) or len(armored) > _MAX_SIGNATURE_CHARS:
        return False, "signature_armored_invalid", None
    try:
        st = os.stat(allowed_signers_path, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode):
            return False, "allowed_signers_invalid", None
    except OSError:
        return False, "allowed_signers_missing", None
    try:
        prog = _ssh_keygen_path()
        payload = jcs_bytes(_unsigned_body(record))
    except ReceiptError as exc:
        return False, exc.code, None
    with tempfile.TemporaryDirectory(prefix="seat-verify-") as scratch:
        sig_file = Path(scratch) / "sig"
        sig_file.write_text(armored, encoding="ascii")
        try:
            done = runner(
                [
                    prog,
                    "-Y",
                    "verify",
                    "-f",
                    os.fspath(allowed_signers_path),
                    "-I",
                    principal,
                    "-n",
                    expected_namespace,
                    "-s",
                    os.fspath(sig_file),
                ],
                input=payload,
                capture_output=True,
                check=False,
                timeout=_SSH_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError):
            return False, "signature_verification_error", None
    if done.returncode != 0:
        return False, "signature_verification_failed", None
    return True, "ok", principal


def _fsync_dir(directory: Path) -> None:
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        dir_fd = os.open(os.fspath(directory), dir_flags)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    total = len(view)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write: zero bytes written")
        written += n


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _parse_finite_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite JSON float: {token!r}")
    return value


def _load_strict_json(fh: Any) -> Any:
    return json.load(
        fh,
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
    )


def _mkdir_private_tree(target: Path) -> None:
    """Create ``target`` and any missing parents at mode 0700 (never ``0777 & ~umask``)."""
    missing: list[Path] = []
    current = target
    while not current.exists() and not current.is_symlink():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            continue
        os.chmod(directory, 0o700)


def _atomic_write_private_json(path: Path, payload: Mapping[str, Any]) -> None:
    _mkdir_private_tree(path.parent)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    encoded = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(
        os.fspath(tmp_path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        _write_all(fd, encoded)
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    os.close(fd)
    os.replace(tmp_path, path)
    _fsync_dir(path.parent)


def verify_and_record_revocation_list(
    revocation_doc: Mapping[str, Any] | None,
    *,
    allowed_signers_path: Path,
    watermark_path: Path,
    now_epoch: int | None = None,
    expected_principal: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> RevocationCheckResult:
    """Verify signed ``seat_qualification_revocations.v1`` freshness & monotonicity.

    Fails closed whenever revocation data is missing, invalidly signed, expired,
    exceeds the 6-hour bounded TTL, rolls back ``sequence``, or equivocates with
    a different payload digest at the same ``sequence``.
    """
    if not isinstance(revocation_doc, Mapping):
        return RevocationCheckResult(False, "revocation_freshness_unavailable")
    if revocation_doc.get("schema") != REVOCATIONS_SCHEMA:
        return RevocationCheckResult(False, "revocation_schema_invalid")

    sig_ok, sig_reason, _ = verify_jcs_signature(
        revocation_doc,
        allowed_signers_path=allowed_signers_path,
        expected_namespace=REVOCATION_SIGNATURE_NAMESPACE,
        expected_principal=expected_principal,
        runner=runner,
    )
    if not sig_ok:
        return RevocationCheckResult(False, f"revocation_{sig_reason}")

    seq = revocation_doc.get("sequence")
    issued_at = revocation_doc.get("issued_at")
    expires_at = revocation_doc.get("expires_at")
    if type(seq) is not int or seq < 1:
        return RevocationCheckResult(False, "revocation_sequence_invalid")
    if type(issued_at) is not int or type(expires_at) is not int or issued_at <= 0:
        return RevocationCheckResult(False, "revocation_timestamps_invalid")
    ttl = expires_at - issued_at
    if ttl <= 0 or ttl > MAX_REVOCATION_TTL_S:
        return RevocationCheckResult(False, "revocation_ttl_invalid")
    now = int(time.time()) if now_epoch is None else int(now_epoch)
    if now >= expires_at:
        return RevocationCheckResult(
            False,
            "revocation_expired",
            sequence=seq,
            expires_at=expires_at,
            remaining_ttl_s=0,
            expiring_soon=True,
        )
    if issued_at > now + 300:
        return RevocationCheckResult(False, "revocation_issued_in_future")

    raw_bins = revocation_doc.get("revoked_binary_sha256s")
    raw_quals = revocation_doc.get("revoked_qualifier_ids")
    if not isinstance(raw_bins, list) or not isinstance(raw_quals, list):
        return RevocationCheckResult(False, "revocation_lists_invalid")
    if any(not isinstance(b, str) or not _HEX64_RE.match(b) for b in raw_bins):
        return RevocationCheckResult(False, "revocation_binary_digest_invalid")
    if any(not isinstance(q, str) or not q.strip() for q in raw_quals):
        return RevocationCheckResult(False, "revocation_qualifier_id_invalid")

    body_digest = jcs_sha256(_unsigned_body(revocation_doc))
    if fcntl is None:
        return RevocationCheckResult(False, "revocation_lock_unavailable")
    _mkdir_private_tree(watermark_path.parent)
    lock_path = watermark_path.parent / f".{watermark_path.name}.lock"
    try:
        lock_fd = os.open(
            os.fspath(lock_path),
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except OSError:
        return RevocationCheckResult(False, "revocation_watermark_corrupt")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if watermark_path.exists():
            try:
                wm_fd = os.open(
                    os.fspath(watermark_path),
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                )
                with os.fdopen(wm_fd, "r", encoding="utf-8") as fh:
                    wm = _load_strict_json(fh)
            except (OSError, ValueError, UnicodeDecodeError, RecursionError):
                return RevocationCheckResult(False, "revocation_watermark_corrupt")
            if not isinstance(wm, Mapping) or wm.get("schema") != REVOCATION_WATERMARK_SCHEMA:
                return RevocationCheckResult(False, "revocation_watermark_corrupt")
            highest_seq = wm.get("highest_sequence")
            highest_digest = wm.get("highest_body_digest")
            if type(highest_seq) is not int or highest_seq < 1 or not isinstance(highest_digest, str):
                return RevocationCheckResult(False, "revocation_watermark_corrupt")
            if seq < highest_seq:
                return RevocationCheckResult(False, "revocation_rollback_detected", sequence=seq)
            if seq == highest_seq and body_digest != highest_digest:
                return RevocationCheckResult(False, "revocation_equivocation_detected", sequence=seq)
        _atomic_write_private_json(
            watermark_path,
            {
                "schema": REVOCATION_WATERMARK_SCHEMA,
                "highest_sequence": seq,
                "highest_body_digest": body_digest,
                "updated_at": now,
            },
        )
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)

    remaining_ttl_s = expires_at - now
    return RevocationCheckResult(
        valid=True,
        reason="ok",
        sequence=seq,
        revoked_binary_sha256s=frozenset(raw_bins),
        revoked_qualifier_ids=frozenset(raw_quals),
        expires_at=expires_at,
        remaining_ttl_s=remaining_ttl_s,
        expiring_soon=remaining_ttl_s <= REVOCATION_PRE_EXPIRY_WARNING_S,
    )


def evaluate_revocation_freshness_alarm(
    result: RevocationCheckResult,
    *,
    warning_threshold_s: int = REVOCATION_PRE_EXPIRY_WARNING_S,
) -> RevocationFreshnessAlarm | None:
    """Evaluate §5.2 pre-expiry / fail-closed revocation freshness alarm state.

    Returns ``None`` when the revocation list is valid with strictly more than
    ``warning_threshold_s`` (default 2 hours) of remaining TTL. Returns a
    ``warning`` alarm under typed cause ``revocation_freshness_unavailable`` when
    remaining TTL is ``<= warning_threshold_s`` (pre-expiry cliff warning), and a
    ``critical`` alarm when verification failed (expired, missing, invalid, or
    rolled back).
    """
    if type(warning_threshold_s) is not int or warning_threshold_s < 0:
        raise ValueError(f"warning_threshold_s must be a non-negative int, got {warning_threshold_s!r}")
    if not result.valid:
        return RevocationFreshnessAlarm(
            cause=REVOCATION_FRESHNESS_ALARM_CAUSE,
            severity="critical",
            reason=result.reason,
            sequence=result.sequence,
            expires_at=result.expires_at,
            remaining_ttl_s=result.remaining_ttl_s,
        )
    if result.remaining_ttl_s is None or result.remaining_ttl_s <= warning_threshold_s:
        return RevocationFreshnessAlarm(
            cause=REVOCATION_FRESHNESS_ALARM_CAUSE,
            severity="warning",
            reason="revocation_expiring_soon",
            sequence=result.sequence,
            expires_at=result.expires_at,
            remaining_ttl_s=result.remaining_ttl_s,
        )
    return None


def check_revocation_freshness_for_alarm(
    revocation_doc: Mapping[str, Any] | None,
    *,
    allowed_signers_path: Path,
    watermark_path: Path,
    now_epoch: int | None = None,
    expected_principal: str | None = None,
    warning_threshold_s: int = REVOCATION_PRE_EXPIRY_WARNING_S,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> tuple[RevocationCheckResult, RevocationFreshnessAlarm | None]:
    """Verify revocation freshness and evaluate the §5.2 pre-expiry alarm."""
    kwargs: dict[str, Any] = {
        "allowed_signers_path": allowed_signers_path,
        "watermark_path": watermark_path,
        "now_epoch": now_epoch,
        "expected_principal": expected_principal,
    }
    if runner is not None:
        kwargs["runner"] = runner
    result = verify_and_record_revocation_list(revocation_doc, **kwargs)
    alarm = evaluate_revocation_freshness_alarm(result, warning_threshold_s=warning_threshold_s)
    return result, alarm


def verify_portable_bundle(
    bundle: Mapping[str, Any],
    *,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    expected_repository: str = PINNED_ISSUER_REPOSITORY,
    expected_workflow_path: str = PINNED_ISSUER_WORKFLOW_PATH,
    expected_workflow_ref: str | None = None,
    expected_commit_sha: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[bool, str]:
    """Verify CI/OIDC-attested ``seat_portable_qualification_bundle.v1``."""
    if not isinstance(bundle, Mapping) or bundle.get("schema") != PORTABLE_BUNDLE_SCHEMA:
        return False, "portable_bundle_schema_invalid"
    issuer = bundle.get("issuer")
    if not isinstance(issuer, Mapping):
        return False, "portable_bundle_issuer_missing"
    if issuer.get("repository") != expected_repository:
        return False, "portable_bundle_repository_mismatch"
    if issuer.get("workflow_path") != expected_workflow_path:
        return False, "portable_bundle_workflow_mismatch"
    if expected_workflow_ref is not None and issuer.get("workflow_ref") != expected_workflow_ref:
        return False, "portable_bundle_ref_mismatch"
    if expected_commit_sha is not None and issuer.get("commit_sha") != expected_commit_sha:
        return False, "portable_bundle_commit_sha_mismatch"

    # Cryptographic attestation check (CI/OIDC verifier and/or pinned workflow allowed_signers).
    if oidc_verifier is None and portable_allowed_signers_path is None:
        return False, "portable_bundle_verifier_missing"
    if oidc_verifier is not None:
        ok, reason = oidc_verifier(bundle, jcs_bytes(_unsigned_body(bundle)))
        if not ok:
            return False, f"portable_bundle_oidc_{reason}"
    if portable_allowed_signers_path is not None:
        sig_ok, sig_reason, _ = verify_jcs_signature(
            bundle,
            allowed_signers_path=portable_allowed_signers_path,
            expected_namespace=PORTABLE_SIGNATURE_NAMESPACE,
            runner=runner,
        )
        if not sig_ok:
            return False, f"portable_bundle_{sig_reason}"

    if bundle.get("vendor") not in SUPPORTED_VENDORS:
        return False, "portable_bundle_vendor_invalid"
    for hex_field in ("upstream_artifact_sha256", "binary_sha256"):
        val = bundle.get(hex_field)
        if not isinstance(val, str) or not _HEX64_RE.match(val):
            return False, f"portable_bundle_{hex_field}_invalid"

    boundary = bundle.get("boundary_proof")
    if not isinstance(boundary, Mapping):
        return False, "portable_bundle_boundary_proof_missing"
    if (
        boundary.get("passed") is not True
        or type(boundary.get("skipped")) is not int
        or boundary.get("skipped") != 0
    ):
        return False, "portable_bundle_boundary_proof_not_clean"
    checks = boundary.get("checks")
    if (
        not isinstance(checks, list)
        or not all(type(c) is str for c in checks)
        or not _REQUIRED_BOUNDARY_CHECKS.issubset(set(checks))
    ):
        return False, "portable_bundle_boundary_checks_incomplete"
    if bundle.get("boundary_proof_digest") != jcs_sha256(boundary):
        return False, "portable_bundle_boundary_digest_mismatch"

    preflight = bundle.get("offline_preflight")
    if not isinstance(preflight, Mapping):
        return False, "portable_bundle_offline_preflight_missing"
    if (
        preflight.get("external_egress_attempted") is not False
        or preflight.get("staged_unchanged") is not True
        or preflight.get("inference_request_reached") is not True
        or preflight.get("binary_sha256") != bundle.get("binary_sha256")
        or not isinstance(preflight.get("run_nonce"), str)
        or len(preflight["run_nonce"]) < 16
    ):
        return False, "portable_bundle_offline_preflight_not_clean"
    if bundle.get("offline_preflight_digest") != jcs_sha256(preflight):
        return False, "portable_bundle_offline_preflight_digest_mismatch"

    return True, "ok"


def verify_qualification_receipt(
    receipt: Mapping[str, Any],
    *,
    expected: ExpectedQualificationKey,
    revocation_doc: Mapping[str, Any] | None,
    revocation_allowed_signers_path: Path,
    revocation_watermark_path: Path,
    qualifier_allowed_signers_path: Path,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    now_epoch: int | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> ReceiptVerificationResult:
    """Verify a complete ``seat_qualification_receipt.v1`` against §5.2 rules."""
    if not isinstance(receipt, Mapping) or receipt.get("schema") != QUALIFICATION_RECEIPT_SCHEMA:
        return ReceiptVerificationResult(False, "receipt_schema_invalid")

    # 1. Fresh, rollback-resistant revocation check FIRST (fail closed).
    rev = verify_and_record_revocation_list(
        revocation_doc,
        allowed_signers_path=revocation_allowed_signers_path,
        watermark_path=revocation_watermark_path,
        now_epoch=now_epoch,
        runner=runner,
    )
    if not rev.valid:
        return ReceiptVerificationResult(
            False,
            rev.reason,
            revocation_sequence=rev.sequence,
            revocation_expires_at=rev.expires_at,
            revocation_remaining_ttl_s=rev.remaining_ttl_s,
            revocation_expiring_soon=rev.expiring_soon,
        )

    # 2. Portable CI/OIDC bundle verification.
    portable = receipt.get("portable_bundle")
    if not isinstance(portable, Mapping):
        return ReceiptVerificationResult(False, "portable_bundle_missing")
    pb_ok, pb_reason = verify_portable_bundle(
        portable,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        expected_workflow_ref=expected.pinned_workflow_ref,
        expected_commit_sha=expected.pinned_commit_sha,
        runner=runner,
    )
    if not pb_ok:
        return ReceiptVerificationResult(False, pb_reason)

    # 3. Live tool-surface record signature verification.
    live = receipt.get("tool_surface_record")
    if not isinstance(live, Mapping) or live.get("schema") != TOOL_SURFACE_RECORD_SCHEMA:
        return ReceiptVerificationResult(False, "tool_surface_record_schema_invalid")
    qualifier_id = live.get("qualifier_id")
    if not isinstance(qualifier_id, str) or not _PRINCIPAL_RE.fullmatch(qualifier_id):
        return ReceiptVerificationResult(False, "qualifier_id_invalid")
    live_sig_ok, live_sig_reason, _ = verify_jcs_signature(
        live,
        allowed_signers_path=qualifier_allowed_signers_path,
        expected_namespace=TOOL_SURFACE_SIGNATURE_NAMESPACE,
        expected_principal=qualifier_id,
        runner=runner,
    )
    if not live_sig_ok:
        return ReceiptVerificationResult(False, f"tool_surface_{live_sig_reason}")

    # 4. Revocation enforcement on binary_sha256 and qualifier_id.
    binary_sha256 = str(live.get("binary_sha256", ""))
    if binary_sha256 in rev.revoked_binary_sha256s:
        return ReceiptVerificationResult(
            False,
            "binary_revoked",
            binary_sha256=binary_sha256,
            qualifier_id=qualifier_id,
            revocation_sequence=rev.sequence,
        )
    if qualifier_id in rev.revoked_qualifier_ids:
        return ReceiptVerificationResult(
            False,
            "qualifier_revoked",
            binary_sha256=binary_sha256,
            qualifier_id=qualifier_id,
            revocation_sequence=rev.sequence,
        )

    # 5. Cross-binding between CI/OIDC portable bundle and live tool-surface record.
    for cross_field in (
        "vendor",
        "release_version",
        "arch",
        "binary_sha256",
        "argv_digest",
        "policy_version",
        "policy_context_digest",
        "launch_digest",
        "compatibility_digest",
        "boundary_proof_digest",
        "offline_preflight_digest",
    ):
        if portable.get(cross_field) != live.get(cross_field):
            return ReceiptVerificationResult(False, f"portable_live_{cross_field}_mismatch")

    # 6. Exact consumer key match (runtime_digest intentionally allowed to vary when
    #    compatibility_digest is byte-equal).
    expected_pairs = (
        ("vendor", expected.vendor),
        ("release_version", expected.release_version),
        ("arch", expected.arch),
        ("route", expected.route),
        ("binary_sha256", expected.binary_sha256),
        ("argv_digest", expected.argv_digest),
        ("policy_version", expected.policy_version),
        ("policy_context_digest", expected.policy_context_digest),
        ("launch_digest", expected.launch_digest),
        ("compatibility_digest", expected.compatibility_digest),
    )
    for field_name, want in expected_pairs:
        if live.get(field_name) != want:
            return ReceiptVerificationResult(False, f"expected_{field_name}_mismatch")
    if portable.get("upstream_artifact_sha256") != expected.upstream_artifact_sha256:
        return ReceiptVerificationResult(False, "expected_upstream_artifact_sha256_mismatch")

    # 7. Validate tool surface integrity, runtime/version metadata & spend caps.
    for meta_field in ("runtime_digest", "version_sha256"):
        val = live.get(meta_field)
        if not isinstance(val, str) or not val.strip():
            return ReceiptVerificationResult(False, f"tool_surface_{meta_field}_invalid")
    qualified_at = live.get("qualified_at")
    if type(qualified_at) is not int or qualified_at <= 0:
        return ReceiptVerificationResult(False, "tool_surface_qualified_at_invalid")
    tools = live.get("tools")
    if not isinstance(tools, list) or any(not isinstance(t, str) or not t.strip() for t in tools):
        return ReceiptVerificationResult(False, "tool_surface_tools_invalid")
    expected_surface_digest = compute_surface_digest(tools)
    if live.get("surface_digest") != expected_surface_digest:
        return ReceiptVerificationResult(False, "tool_surface_digest_mismatch")
    requests_used = live.get("requests_used")
    if type(requests_used) is not int or requests_used < 1:
        return ReceiptVerificationResult(False, "tool_surface_requests_used_invalid")
    if expected.vendor == "grok" and requests_used > 4:
        return ReceiptVerificationResult(False, "grok_requests_cap_exceeded")

    return ReceiptVerificationResult(
        valid=True,
        reason="ok",
        vendor=expected.vendor,
        release_version=expected.release_version,
        binary_sha256=binary_sha256,
        qualifier_id=qualifier_id,
        tools=tuple(sorted(set(tools))),
        surface_digest=expected_surface_digest,
        revocation_sequence=rev.sequence,
        revocation_expires_at=rev.expires_at,
        revocation_remaining_ttl_s=rev.remaining_ttl_s,
        revocation_expiring_soon=rev.expiring_soon,
    )


class QualificationOutboxSpool:
    """Durable ``0700``/``0600`` outbox spool guaranteeing mandatory upstream publication."""

    def __init__(self, spool_dir: Path, *, now_fn: Callable[[], int] | None = None) -> None:
        self.spool_dir = spool_dir
        self._now = now_fn or (lambda: int(time.time()))
        _mkdir_private_tree(self.spool_dir)
        os.chmod(self.spool_dir, 0o700)

    def _spool_lock_fd(self) -> int:
        lock_path = self.spool_dir / ".outbox.lock"
        fd = os.open(
            os.fspath(lock_path),
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def enqueue(self, receipt: Mapping[str, Any]) -> str:
        """Persist a completed qualification receipt durably in the ``0700``/``0600`` spool."""
        receipt_id = jcs_sha256(receipt)
        entry_path = self.spool_dir / f"{receipt_id}.json"
        lock_fd = self._spool_lock_fd()
        try:
            if entry_path.exists():
                return receipt_id
            entry = {
                "schema": OUTBOX_ENTRY_SCHEMA,
                "receipt_id": receipt_id,
                "enqueued_at": self._now(),
                "attempts": 0,
                "next_retry_at": 0,
                "last_error": None,
                "receipt": dict(receipt),
            }
            _atomic_write_private_json(entry_path, entry)
            return receipt_id
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)

    def pending_ids(self) -> tuple[str, ...]:
        ids: list[str] = []
        for path in sorted(self.spool_dir.glob("*.json")):
            if path.name.startswith("."):
                continue
            ids.append(path.stem)
        return tuple(ids)

    def flush(
        self,
        publish_fn: Callable[[str, Mapping[str, Any]], bool],
        *,
        base_backoff_s: int = 30,
        max_backoff_s: int = 900,
    ) -> dict[str, Any]:
        """Retry authenticated upstream publication; remove ONLY on explicit acknowledgment."""
        now = self._now()
        published: list[str] = []
        deferred: list[str] = []
        failed: list[str] = []
        lock_fd = self._spool_lock_fd()
        try:
            for receipt_id in self.pending_ids():
                entry_path = self.spool_dir / f"{receipt_id}.json"
                raw_fd = os.open(
                    os.fspath(entry_path),
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                )
                with os.fdopen(raw_fd, "r", encoding="utf-8") as fh:
                    entry = _load_strict_json(fh)
                if int(entry.get("next_retry_at", 0)) > now:
                    deferred.append(receipt_id)
                    continue
                try:
                    acknowledged = bool(publish_fn(receipt_id, entry["receipt"]))
                except Exception as exc:
                    acknowledged = False
                    err_text = f"{type(exc).__name__}: {exc}"
                else:
                    err_text = None if acknowledged else "upstream_not_acknowledged"

                if acknowledged:
                    entry_path.unlink()
                    _fsync_dir(self.spool_dir)
                    published.append(receipt_id)
                else:
                    attempts = int(entry.get("attempts", 0)) + 1
                    delay = min(max_backoff_s, base_backoff_s * (2 ** (attempts - 1)))
                    entry["attempts"] = attempts
                    entry["last_error"] = err_text
                    entry["next_retry_at"] = now + delay
                    _atomic_write_private_json(entry_path, entry)
                    failed.append(receipt_id)
            remaining = self.pending_ids()
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
        return {
            "published": tuple(published),
            "deferred": tuple(deferred),
            "failed": tuple(failed),
            "remaining": remaining,
        }
