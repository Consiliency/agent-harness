"""Option A Stage 4A Codex qualification wiring: unified worker claims,
disabled-by-default standing-grant authority, RFC 8785 JCS
``seat_qualification_receipt.v1`` construction & verification, and durable
``0700``/``0600`` upstream outbox sharing.

Implements the Codex portion of Option A Stage 4A
(``docs/proposals/option-a-automated-qualification-plan.md`` §§5.2, 6, 8.1, 10):

- **Authoritative channel**: ``npm:@openai/codex@latest`` (canonical ``MAJOR.MINOR.PATCH``)
  with optional GitHub ``openai/codex`` secondary advisory corroboration via
  :mod:`phase_loop_runtime.seat_release_watcher`.
- **Unified multi-user worker**: callers submit only a fixed-interface claim
  ``(vendor="codex", release_version_or_selector_event_id)`` via
  :mod:`phase_loop_runtime.seat_qualify_worker`.
- **Disabled-by-default live fence**: all live Codex qualification probes fail closed
  unless explicitly authorized by a signed owner standing grant through
  :func:`phase_loop_runtime.live_qualification_fence.require_live_qualification_authority`
  with atomic budget reservation (``reserve_usage=True``) performed **only after**
  completed-qualification deduplication and full CI/OIDC portable-bundle validation.
- **Mandatory upstream sharing**: completed qualifications enqueue durably into a
  ``0700``/``0600`` :class:`~phase_loop_runtime.seat_qualification_receipt.QualificationOutboxSpool`
  and record deduplication metadata under ``<outbox_dir>/.state/`` (never colliding
  with top-level ``*.json`` spool entries).

Zero live or credentialed Codex requests are performed by this module unless an
explicitly enabled owner standing grant and probe callback are supplied.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
from typing import Any, Callable, Mapping, Sequence

from . import live_qualification_fence as _fence
from . import seat_qualification_receipt as _receipt
from . import seat_qualify_worker as _worker
from . import seat_release_watcher as _watcher

CODEX_VENDOR = "codex"
CODEX_OPTION_A_ROUTE = "seat"
CODEX_OPTION_A_ARCH = "x86_64"
CODEX_COMPLETED_STATE_SCHEMA = "codex_option_a_completed_qualifications.v1"
CODEX_STANDING_GRANT_SCHEMA = "codex_standing_grant.v1"
CODEX_STANDING_GRANT_SIGNATURE_NAMESPACE = "consiliency-codex-standing-grant-v1"

_CODEX_PROBE_HARNESS_SEMANTICS = "codex_seat_qualification_probe.v1:identity,completion,cancel,owner-loss"
_CODEX_TOOL_EXTRACTOR_SEMANTICS = "codex_json_stream_evidence.v1"
_CODEX_VERIFIER_SEMANTICS = "codex_option_a_receipt_verifier.v1"

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_SEMVER_RE = re.compile(r"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z", re.ASCII)
_MAX_COMPLETED_STATE_BYTES = 1024 * 1024
_READ_CHUNK_BYTES = 65_536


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


def _require_positive_int(name: str, value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"codex qualification: {name} must be a positive integer")
    return value


def _parse_now_epoch(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("codex qualification: invalid now_epoch")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("codex qualification: invalid now_epoch")
    epoch = int(value)
    if epoch <= 0:
        raise ValueError("codex qualification: invalid now_epoch")
    return epoch


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_host_id(host_id: str | None) -> str:
    if host_id is not None:
        return host_id
    return socket.gethostname().strip() or "unknown"


def _is_refused_host(host_id: str) -> bool:
    lowered = host_id.strip().lower()
    short_host = lowered.split(".", 1)[0]
    return (
        lowered in _fence.EXPLICITLY_REFUSED_QUALIFICATION_HOSTS
        or short_host in _fence.EXPLICITLY_REFUSED_QUALIFICATION_HOSTS
        or "display" in lowered
    )


def default_disabled_codex_standing_grant(
    *,
    authorized_hosts: Sequence[str] = ("dev0",),
    sandbox_rule_digests: Mapping[str, str] | None = None,
    max_requests_per_version: int = 3,
    max_requests_per_utc_day: int = 12,
    activated_at: str = "2026-12-01T00:00:00Z",
    expires_at: str = "2026-12-31T00:00:00Z",
    owner_approval_id: str = "unapproved-default-disabled",
) -> dict[str, Any]:
    """Build the canonical disabled-by-default ``codex_standing_grant.v1`` document."""
    return {
        "schema": CODEX_STANDING_GRANT_SCHEMA,
        "vendor": CODEX_VENDOR,
        "enabled": False,
        "owner_approval_id": owner_approval_id,
        "authorized_hosts": list(authorized_hosts),
        "activated_at": activated_at,
        "expires_at": expires_at,
        "max_requests_per_version": _require_positive_int(
            "max_requests_per_version", max_requests_per_version
        ),
        "max_requests_per_utc_day": _require_positive_int(
            "max_requests_per_utc_day", max_requests_per_utc_day
        ),
        "sandbox_rule_digests": dict(sandbox_rule_digests or {}),
    }


def _validate_hex64(field_name: str, value: object) -> str:
    if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
        raise ValueError(f"codex qualification: invalid {field_name}")
    return value


def _validate_semver(value: object) -> str:
    if not isinstance(value, str) or _SEMVER_RE.fullmatch(value) is None:
        raise ValueError(f"codex qualification: invalid canonical release_version {value!r}")
    return value


def codex_compatibility_digest(
    *,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
) -> str:
    """Compute cross-runtime ``compatibility_digest`` for Codex Option A receipts."""
    return _receipt.compute_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
        probe_harness_digest=_sha256_text(_CODEX_PROBE_HARNESS_SEMANTICS),
        tool_extractor_digest=_sha256_text(_CODEX_TOOL_EXTRACTOR_SEMANTICS),
        verifier_semantics_digest=_sha256_text(_CODEX_VERIFIER_SEMANTICS),
    )


def resolve_codex_release(
    *,
    npm_latest_version: str,
    npm_signature_verified: bool,
    github_release_version: str | None = None,
    primary_is_prerelease: bool = False,
    arch: str = "linux-x64",
) -> _watcher.ReleaseResolution:
    """Resolve Codex release provenance via ``npm:@openai/codex@latest`` (§8.1).

    A disagreeing GitHub ``openai/codex`` tag emits an advisory warning without
    overriding verified npm provenance.
    """
    obs = _watcher.ChannelObservation(
        vendor=CODEX_VENDOR,
        primary_version=npm_latest_version,
        primary_signature_verified=npm_signature_verified,
        secondary_version=github_release_version,
        primary_is_prerelease=primary_is_prerelease,
        arch=arch,
    )
    return _watcher.resolve_channel_observation(obs)


def submit_codex_qualification_claim(
    release_version_or_selector_event_id: str,
    *,
    mode: str = "offline_preflight",
    socket_path: Path | None = None,
    enqueue_fn: Callable[[_worker.ClaimSubmission], Mapping[str, Any]] | None = None,
    host_id: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Submit a fixed-interface Codex qualification claim to the unified host worker.

    Refuses unauthorized qualification hosts (``ai`` / ``display``) before touching
    the worker socket and accepts strictly ``(vendor="codex", release_version_or_selector_event_id)``.
    """
    resolved_host = _resolve_host_id(host_id)
    if _is_refused_host(resolved_host):
        raise _worker.WorkerBoundaryError(
            "live_qualification_host_unauthorized",
            f"host {resolved_host!r} is unauthorized for Codex qualification claims",
        )
    claim = _worker.parse_claim_submission(
        {
            "vendor": CODEX_VENDOR,
            "release_version_or_selector_event_id": release_version_or_selector_event_id,
            "mode": mode,
        }
    )
    if enqueue_fn is not None:
        return dict(enqueue_fn(claim))
    if socket_path is None:
        raise ValueError("codex qualification: socket_path or enqueue_fn is required")
    return _worker.submit_claim_over_socket(
        socket_path,
        claim.to_payload(),
        timeout_s=timeout_s,
    )


def codex_live_qualification_permitted(
    *,
    release_version: str,
    binary_sha256: str,
    host_id: str | None = None,
    standing_grant: Mapping[str, Any] | None = None,
    owner_allowed_signers_path: Path | None = None,
    expected_owner_principal: str | None = None,
    usage_ledger_path: Path | None = None,
    requested_count: int = 1,
    reserve_usage: bool = True,
    current_sandbox_rule_digests: Mapping[str, str] | None = None,
    now_epoch: int | None = None,
    runner: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Fail-closed disabled-by-default authority check for live Codex qualification.

    Verifies the owner Ed25519 SSH signature over RFC 8785 JCS bytes on the
    ``codex_standing_grant.v1`` BEFORE checking or reserving budget, and keys the
    per-version spend counter strictly by canonical ``(vendor, release_version)``
    (never including ``binary_sha256``).
    """
    _validate_semver(release_version)
    _validate_hex64("binary_sha256", binary_sha256)
    resolved_host = _resolve_host_id(host_id)
    if _is_refused_host(resolved_host):
        return False, "live_qualification_host_unauthorized"
    if standing_grant is None:
        return False, "live_qualification_grant_disabled"
    if not isinstance(standing_grant, Mapping) or standing_grant.get("schema") != CODEX_STANDING_GRANT_SCHEMA:
        return False, "codex_standing_grant_schema_invalid"
    if owner_allowed_signers_path is None:
        return False, "codex_standing_grant_signers_missing"
    runner_kwargs = {"runner": runner} if runner is not None else {}
    sig_ok, sig_reason, _ = _receipt.verify_jcs_signature(
        standing_grant,
        allowed_signers_path=owner_allowed_signers_path,
        expected_namespace=CODEX_STANDING_GRANT_SIGNATURE_NAMESPACE,
        expected_principal=expected_owner_principal,
        **runner_kwargs,
    )
    if not sig_ok:
        return False, f"codex_standing_grant_{sig_reason}"
    if not isinstance(current_sandbox_rule_digests, Mapping) or not current_sandbox_rule_digests:
        return False, "codex_sandbox_rule_digests_missing"

    try:
        parsed_now = _parse_now_epoch(now_epoch)
    except ValueError:
        return False, "codex_now_epoch_invalid"
    ref_now = (
        datetime.fromtimestamp(parsed_now, tz=timezone.utc)
        if parsed_now is not None
        else None
    )
    verified_grant_body = {k: v for k, v in standing_grant.items() if k != "signature"}
    try:
        _fence.require_live_qualification_authority(
            CODEX_VENDOR,
            host=resolved_host,
            kind="codex_option_a_live_qualification",
            version_key=f"codex:{release_version}",
            requested_count=requested_count,
            reserve_usage=reserve_usage,
            usage_ledger_path=usage_ledger_path,
            standing_grant=verified_grant_body,
            current_sandbox_rule_digests=current_sandbox_rule_digests,
            now=ref_now,
        )
    except _fence.LiveQualificationFenceError as exc:
        return False, exc.code
    return True, "ok"


def _validate_codex_portable_bundle_bindings(
    *,
    portable_bundle: Mapping[str, Any],
    release_version: str,
    arch: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    argv_digest: str,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    compatibility_digest: str,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    pinned_workflow_ref: str | None = None,
    pinned_commit_sha: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> None:
    runner_kwargs = {"runner": runner} if runner is not None else {}
    pb_ok, pb_reason = _receipt.verify_portable_bundle(
        portable_bundle,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        expected_workflow_ref=pinned_workflow_ref,
        expected_commit_sha=pinned_commit_sha,
        **runner_kwargs,
    )
    if not pb_ok:
        raise ValueError(f"codex qualification: portable_bundle_invalid:{pb_reason}")
    for key_name, expected_val in (
        ("vendor", CODEX_VENDOR),
        ("release_version", release_version),
        ("arch", arch),
        ("upstream_artifact_sha256", upstream_artifact_sha256),
        ("binary_sha256", binary_sha256),
        ("argv_digest", argv_digest),
        ("policy_version", policy_version),
        ("policy_context_digest", policy_context_digest),
        ("launch_digest", launch_digest),
        ("compatibility_digest", compatibility_digest),
    ):
        if portable_bundle.get(key_name) != expected_val:
            raise ValueError(f"codex qualification: portable_bundle_{key_name}_mismatch")


def build_codex_option_a_receipt(
    *,
    release_version: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    version_sha256: str,
    portable_bundle: Mapping[str, Any],
    qualifier_key_path: Path,
    qualifier_principal: str,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
    runtime_digest: str,
    tools: Sequence[str],
    requests_used: int,
    qualified_at: int,
    route: str = CODEX_OPTION_A_ROUTE,
    arch: str = CODEX_OPTION_A_ARCH,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    pinned_workflow_ref: str | None = None,
    pinned_commit_sha: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Assemble and sign an Option A ``seat_qualification_receipt.v1`` for Codex."""
    _validate_semver(release_version)
    for field_name, digest_val in (
        ("upstream_artifact_sha256", upstream_artifact_sha256),
        ("binary_sha256", binary_sha256),
        ("version_sha256", version_sha256),
        ("policy_context_digest", policy_context_digest),
        ("launch_digest", launch_digest),
        ("argv_digest", argv_digest),
    ):
        _validate_hex64(field_name, digest_val)
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise ValueError("codex qualification: policy_version must be nonempty")
    if not isinstance(runtime_digest, str) or not runtime_digest.strip():
        raise ValueError("codex qualification: runtime_digest must be nonempty")
    if not isinstance(route, str) or not route.strip():
        raise ValueError("codex qualification: route must be nonempty")
    if not isinstance(arch, str) or not arch.strip():
        raise ValueError("codex qualification: arch must be nonempty")
    if type(requests_used) is not int or requests_used < 1:
        raise ValueError("codex qualification: requests_used must be a positive integer")
    if type(qualified_at) is not int or qualified_at <= 0:
        raise ValueError("codex qualification: qualified_at must be a positive integer")

    compat_digest = codex_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
    )
    _validate_codex_portable_bundle_bindings(
        portable_bundle=portable_bundle,
        release_version=release_version,
        arch=arch,
        upstream_artifact_sha256=upstream_artifact_sha256,
        binary_sha256=binary_sha256,
        argv_digest=argv_digest,
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        compatibility_digest=compat_digest,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        pinned_workflow_ref=pinned_workflow_ref,
        pinned_commit_sha=pinned_commit_sha,
        runner=runner,
    )

    cleaned_tools = sorted({str(t) for t in tools if isinstance(t, str) and t.strip()})
    if not cleaned_tools:
        raise ValueError("codex qualification: tools must be non-empty")

    unsigned_record: dict[str, Any] = {
        "schema": _receipt.TOOL_SURFACE_RECORD_SCHEMA,
        "vendor": CODEX_VENDOR,
        "release_version": release_version,
        "arch": arch,
        "route": route,
        "binary_sha256": binary_sha256,
        "argv_digest": argv_digest,
        "policy_version": policy_version,
        "policy_context_digest": policy_context_digest,
        "launch_digest": launch_digest,
        "compatibility_digest": compat_digest,
        "boundary_proof_digest": portable_bundle["boundary_proof_digest"],
        "offline_preflight_digest": portable_bundle["offline_preflight_digest"],
        "qualifier_id": qualifier_principal,
        "runtime_digest": runtime_digest,
        "version_sha256": version_sha256,
        "tools": cleaned_tools,
        "surface_digest": _receipt.compute_surface_digest(cleaned_tools),
        "requests_used": requests_used,
        "qualified_at": qualified_at,
    }
    runner_kwargs = {"runner": runner} if runner is not None else {}
    signed_record = _receipt.sign_jcs_payload(
        unsigned_record,
        key_path=qualifier_key_path,
        principal=qualifier_principal,
        namespace=_receipt.TOOL_SURFACE_SIGNATURE_NAMESPACE,
        **runner_kwargs,
    )
    return {
        "schema": _receipt.QUALIFICATION_RECEIPT_SCHEMA,
        "portable_bundle": dict(portable_bundle),
        "tool_surface_record": signed_record,
    }


def verify_codex_option_a_receipt(
    receipt: Mapping[str, Any],
    *,
    release_version: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    argv_digest: str,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    revocation_doc: Mapping[str, Any] | None,
    revocation_allowed_signers_path: Path,
    revocation_watermark_path: Path,
    qualifier_allowed_signers_path: Path,
    route: str = CODEX_OPTION_A_ROUTE,
    arch: str = CODEX_OPTION_A_ARCH,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    pinned_workflow_ref: str | None = None,
    pinned_commit_sha: str | None = None,
    now_epoch: int | None = None,
    runner: Callable[..., Any] | None = None,
) -> _receipt.ReceiptVerificationResult:
    """Verify a Codex ``seat_qualification_receipt.v1`` with exact-key + revocation binding."""
    compat_digest = codex_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
    )
    expected = _receipt.ExpectedQualificationKey(
        vendor=CODEX_VENDOR,
        release_version=release_version,
        arch=arch,
        route=route,
        upstream_artifact_sha256=upstream_artifact_sha256,
        binary_sha256=binary_sha256,
        argv_digest=argv_digest,
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        compatibility_digest=compat_digest,
        pinned_workflow_ref=pinned_workflow_ref,
        pinned_commit_sha=pinned_commit_sha,
    )
    runner_kwargs = {"runner": runner} if runner is not None else {}
    return _receipt.verify_qualification_receipt(
        receipt,
        expected=expected,
        revocation_doc=revocation_doc,
        revocation_allowed_signers_path=revocation_allowed_signers_path,
        revocation_watermark_path=revocation_watermark_path,
        qualifier_allowed_signers_path=qualifier_allowed_signers_path,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        now_epoch=now_epoch,
        **runner_kwargs,
    )


def publish_codex_option_a_receipt(
    receipt: Mapping[str, Any],
    *,
    spool_dir: Path,
    publish_fn: Callable[[str, Mapping[str, Any]], bool] | None = None,
    now_fn: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Durably enqueue a Codex ``seat_qualification_receipt.v1`` into the ``0700``/``0600``
    upstream sharing outbox spool and optionally flush authenticated publication."""
    if not isinstance(receipt, Mapping) or receipt.get("schema") != _receipt.QUALIFICATION_RECEIPT_SCHEMA:
        raise ValueError("codex qualification: receipt_schema_invalid")
    spool = _receipt.QualificationOutboxSpool(spool_dir, now_fn=now_fn)
    receipt_id = spool.enqueue(receipt)
    result: dict[str, Any] = {
        "receipt_id": receipt_id,
        "pending": spool.pending_ids(),
    }
    if publish_fn is not None:
        flush_res = spool.flush(publish_fn)
        result.update(flush_res)
    return result


def _completed_state_path(outbox_dir: Path) -> Path:
    return outbox_dir / ".state" / "codex_completed_qualifications.json"


def _completed_dedup_key(
    *,
    release_version: str,
    arch: str,
    route: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    compatibility_digest: str,
    portable_bundle_digest: str,
) -> str:
    return (
        f"{CODEX_VENDOR}:{release_version}:{arch}:{route}:"
        f"{upstream_artifact_sha256}:{binary_sha256}:{compatibility_digest}:"
        f"{portable_bundle_digest}"
    )


def _load_completed_qualifications(outbox_dir: Path) -> dict[str, str]:
    state_path = _completed_state_path(outbox_dir)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(os.fspath(state_path), flags)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError("codex qualification: completed_state_corrupt") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("codex qualification: completed_state_corrupt")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("codex qualification: completed_state_corrupt")
        if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            raise ValueError("codex qualification: completed_state_corrupt")
        if info.st_size > _MAX_COMPLETED_STATE_BYTES:
            raise ValueError("codex qualification: completed_state_corrupt")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, _MAX_COMPLETED_STATE_BYTES - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_COMPLETED_STATE_BYTES:
                raise ValueError("codex qualification: completed_state_corrupt")
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError("codex qualification: completed_state_corrupt") from exc
    finally:
        os.close(fd)
    try:
        raw = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("codex qualification: completed_state_corrupt") from exc
    if not isinstance(raw, Mapping) or raw.get("schema") != CODEX_COMPLETED_STATE_SCHEMA:
        raise ValueError("codex qualification: completed_state_corrupt")
    entries = raw.get("completed")
    if not isinstance(entries, Mapping):
        raise ValueError("codex qualification: completed_state_corrupt")
    result: dict[str, str] = {}
    for k, v in entries.items():
        if not isinstance(k, str) or not k or not isinstance(v, str) or not v:
            raise ValueError("codex qualification: completed_state_corrupt")
        result[k] = v
    return result


def _ensure_private_dir(target: Path) -> None:
    """Create missing ancestors at 0700 and tighten ``target`` itself to 0700 (refusing symlinks)."""
    _mkdir_private_tree(target)
    if target.is_symlink() or not target.is_dir():
        raise ValueError("codex qualification: completed_state_corrupt")
    os.chmod(target, 0o700)


def _record_completed_qualification(outbox_dir: Path, dedup_key: str, receipt_id: str) -> None:
    _ensure_private_dir(outbox_dir)
    state_path = _completed_state_path(outbox_dir)
    _ensure_private_dir(state_path.parent)
    completed = _load_completed_qualifications(outbox_dir)
    completed[dedup_key] = receipt_id
    _receipt._atomic_write_private_json(
        state_path,
        {
            "schema": CODEX_COMPLETED_STATE_SCHEMA,
            "completed": completed,
        },
    )


def qualify_and_publish_codex_release(
    *,
    release_version: str,
    upstream_artifact_sha256: str,
    binary_sha256: str,
    version_sha256: str,
    portable_bundle: Mapping[str, Any],
    qualifier_key_path: Path,
    qualifier_principal: str,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
    runtime_digest: str,
    outbox_dir: Path,
    probe_fn: Callable[[], tuple[Sequence[str], int]],
    standing_grant: Mapping[str, Any] | None = None,
    owner_allowed_signers_path: Path | None = None,
    expected_owner_principal: str | None = None,
    usage_ledger_path: Path | None = None,
    host_id: str | None = None,
    requested_count: int = 1,
    current_sandbox_rule_digests: Mapping[str, str] | None = None,
    portable_allowed_signers_path: Path | None = None,
    oidc_verifier: Callable[[Mapping[str, Any], bytes], tuple[bool, str]] | None = None,
    pinned_workflow_ref: str | None = None,
    pinned_commit_sha: str | None = None,
    publish_fn: Callable[[str, Mapping[str, Any]], bool] | None = None,
    now_epoch: int | None = None,
    route: str = CODEX_OPTION_A_ROUTE,
    arch: str = CODEX_OPTION_A_ARCH,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run one Option A Codex qualification with strict ordering:

    1. Validate canonical release/digests and compute ``compatibility_digest``.
    2. Short-circuit cleanly at 0 live spend if already completed in ``.state/``.
    3. Validate CI/OIDC portable bundle & ALL 10 exact bindings BEFORE reserving budget.
    4. Check disabled-by-default Codex standing grant and atomically reserve live
       budget (``reserve_usage=True``) in the single authoritative Codex spending ledger
       (independent of ``outbox_dir``).
    5. Run ``probe_fn()`` -> sign ``seat_qualification_receipt.v1`` -> durably enqueue
       to ``QualificationOutboxSpool`` -> record completed dedup entry.
    """
    _validate_semver(release_version)
    for field_name, digest_val in (
        ("upstream_artifact_sha256", upstream_artifact_sha256),
        ("binary_sha256", binary_sha256),
        ("version_sha256", version_sha256),
        ("policy_context_digest", policy_context_digest),
        ("launch_digest", launch_digest),
        ("argv_digest", argv_digest),
    ):
        _validate_hex64(field_name, digest_val)
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise ValueError("codex qualification: policy_version must be nonempty")
    if not isinstance(runtime_digest, str) or not runtime_digest.strip():
        raise ValueError("codex qualification: runtime_digest must be nonempty")
    if not isinstance(route, str) or not route.strip():
        raise ValueError("codex qualification: route must be nonempty")
    if not isinstance(arch, str) or not arch.strip():
        raise ValueError("codex qualification: arch must be nonempty")
    if type(requested_count) is not int or requested_count < 1:
        raise ValueError("codex qualification: requested_count must be a positive integer")

    compat_digest = codex_compatibility_digest(
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
    )

    # Validate portable bundle, issuer pins, & ALL 10 policy bindings BEFORE dedup or budget reservation.
    _validate_codex_portable_bundle_bindings(
        portable_bundle=portable_bundle,
        release_version=release_version,
        arch=arch,
        upstream_artifact_sha256=upstream_artifact_sha256,
        binary_sha256=binary_sha256,
        argv_digest=argv_digest,
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        compatibility_digest=compat_digest,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        pinned_workflow_ref=pinned_workflow_ref,
        pinned_commit_sha=pinned_commit_sha,
        runner=runner,
    )

    portable_bundle_digest = _receipt.jcs_sha256(portable_bundle)
    dedup_key = _completed_dedup_key(
        release_version=release_version,
        arch=arch,
        route=route,
        upstream_artifact_sha256=upstream_artifact_sha256,
        binary_sha256=binary_sha256,
        compatibility_digest=compat_digest,
        portable_bundle_digest=portable_bundle_digest,
    )
    parsed_now = _parse_now_epoch(now_epoch)
    completed = _load_completed_qualifications(outbox_dir)
    if dedup_key in completed:
        cached_result: dict[str, Any] = {
            "status": "already_qualified",
            "receipt_id": completed[dedup_key],
            "live_probe_ran": False,
        }
        if publish_fn is not None:
            spool = _receipt.QualificationOutboxSpool(
                outbox_dir,
                now_fn=(lambda: parsed_now) if parsed_now is not None else None,
            )
            cached_result.update(spool.flush(publish_fn))
        return cached_result

    _ensure_private_dir(outbox_dir)

    permitted, reason = codex_live_qualification_permitted(
        release_version=release_version,
        binary_sha256=binary_sha256,
        host_id=host_id,
        standing_grant=standing_grant,
        owner_allowed_signers_path=owner_allowed_signers_path,
        expected_owner_principal=expected_owner_principal,
        usage_ledger_path=usage_ledger_path,
        requested_count=requested_count,
        reserve_usage=True,
        current_sandbox_rule_digests=current_sandbox_rule_digests,
        now_epoch=now_epoch,
        runner=runner,
    )
    if not permitted:
        return {
            "status": "refused",
            "reason": reason,
            "live_probe_ran": False,
        }

    tools, requests_used = probe_fn()
    if type(requests_used) is not int or requests_used < 1:
        raise ValueError("codex qualification: requests_used must be a positive integer")
    if requests_used > requested_count:
        raise ValueError(
            f"codex qualification: option_a_probe_budget_exceeded ({requests_used} > {requested_count})"
        )

    qualified_ts = int(now_epoch) if now_epoch is not None else int(datetime.now(timezone.utc).timestamp())
    receipt = build_codex_option_a_receipt(
        release_version=release_version,
        upstream_artifact_sha256=upstream_artifact_sha256,
        binary_sha256=binary_sha256,
        version_sha256=version_sha256,
        portable_bundle=portable_bundle,
        qualifier_key_path=qualifier_key_path,
        qualifier_principal=qualifier_principal,
        policy_version=policy_version,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
        runtime_digest=runtime_digest,
        tools=tools,
        requests_used=requests_used,
        qualified_at=qualified_ts,
        route=route,
        arch=arch,
        portable_allowed_signers_path=portable_allowed_signers_path,
        oidc_verifier=oidc_verifier,
        pinned_workflow_ref=pinned_workflow_ref,
        pinned_commit_sha=pinned_commit_sha,
        runner=runner,
    )
    pub = publish_codex_option_a_receipt(
        receipt,
        spool_dir=outbox_dir,
        publish_fn=publish_fn,
        now_fn=(lambda: qualified_ts) if now_epoch is not None else None,
    )
    _record_completed_qualification(outbox_dir, dedup_key, pub["receipt_id"])
    return {
        "status": "qualified",
        "live_probe_ran": True,
        "receipt": receipt,
        **pub,
    }
