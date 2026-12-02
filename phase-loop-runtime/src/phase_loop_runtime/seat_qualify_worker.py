"""Multi-user qualification worker boundary, managed cgroup recovery, headroom
gating, and non-circular check-to-exec launch predicates (Option A Stage 2E).

Implements §6 of the Option A automated self-qualification plan:
- Single unprivileged host worker (``phase-loop seat-qualify-worker``) listening on a
  local Unix domain socket authenticated via OS ``SO_PEERCRED`` (uid/gid/pid).
- Fixed launch interface: callers submit ONLY ``(vendor, release_version_or_selector_event_id)``
  plus an optional mode request — NEVER caller-controlled executable paths,
  environments, credential paths, proxy URLs, or signers.
- Full canonical claim identity encoded with RFC 8785 (JCS).
- Managed per-claim cgroup scope recovery: never reclaims solely on TTL; verifies
  both ``cgroup.procs`` is empty and the exclusive claim lock is released, killing
  and reaping surviving descendants before releasing shared-compute admission.
- Shared-compute headroom gating (MemAvailable, loadavg vs cores, swap, memory PSI,
  and effective cgroup v2 memory/CPU caps).
- Separate non-circular check-to-exec predicates for ``offline_preflight``,
  ``live_qualification``, ``production``, and single-use ``board_cost_measurement``.

Zero live/credentialed vendor requests are performed by this module.
"""

from __future__ import annotations

import errno
try:
    import fcntl
except ImportError:  # pragma: no cover - Windows import compatibility
    fcntl = None  # type: ignore[assignment]
import hashlib
import hmac
import json
import math
import os
import re
import signal
import socket
import stat
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import rfc8785

CLAIM_SUBMISSION_SCHEMA = "seat_qualify_claim_submission.v1"
CLAIM_STATE_SCHEMA = "seat_qualify_claim_state.v1"
BOARD_MEASUREMENT_TOKEN_SCHEMA = "seat_board_cost_measurement_token.v1"

SUPPORTED_VENDORS: frozenset[str] = frozenset({"grok", "codex", "agy", "claude"})
SUPPORTED_LAUNCH_MODES: frozenset[str] = frozenset(
    {"offline_preflight", "live_qualification", "production", "board_cost_measurement"}
)
AUTHORIZED_QUALIFICATION_HOSTS: frozenset[str] = frozenset({"dev0"})
FORBIDDEN_DISPLAY_GROK_HOSTS: frozenset[str] = frozenset({"display", "display-host"})

_ALLOWED_SUBMISSION_KEYS: frozenset[str] = frozenset(
    {"schema", "vendor", "release_version_or_selector_event_id", "mode"}
)
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_SAFE_TOKEN_RE = re.compile(r"\A[A-Za-z0-9._:@/+=-]{1,128}\Z", re.ASCII)


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def _parse_finite_json_float(raw: str) -> float:
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"non-finite JSON float: {raw!r}")
    return val


def _loads_strict_json(text: str) -> Any:
    return json.loads(
        text,
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_json_constant,
        parse_float=_parse_finite_json_float,
    )


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _is_strict_int(value: Any) -> bool:
    return type(value) is int

# Shared-compute defer thresholds (Consiliency team host rules).
MIN_MEM_AVAILABLE_BYTES = 6 * 1024 * 1024 * 1024  # 6 GiB
MAX_SWAP_USED_RATIO = 0.80
MAX_MEMORY_PSI_SOME_AVG10 = 20.0
MAX_MEMORY_PSI_FULL_AVG10 = 5.0
MAX_SOCKET_MESSAGE_BYTES = 16 * 1024


class WorkerBoundaryError(ValueError):
    """Typed fail-closed error raised by the multi-user qualification boundary."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class PeerCredentials:
    uid: int
    gid: int
    pid: int


@dataclass(frozen=True)
class ClaimSubmission:
    vendor: str
    release_version_or_selector_event_id: str
    mode: str = "offline_preflight"

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": CLAIM_SUBMISSION_SCHEMA,
            "vendor": self.vendor,
            "release_version_or_selector_event_id": self.release_version_or_selector_event_id,
            "mode": self.mode,
        }


@dataclass(frozen=True)
class QualificationClaimIdentity:
    host_identity: str
    vendor: str
    binary_sha256: str
    runtime_digest: str
    launch_digest: str
    policy_context_digest: str
    policy_version: str
    compatibility_digest: str

    def validate(self) -> None:
        if not isinstance(self.host_identity, str) or not _SAFE_TOKEN_RE.fullmatch(self.host_identity):
            raise WorkerBoundaryError("claim_identity_invalid", "invalid host_identity")
        if not isinstance(self.vendor, str) or self.vendor not in SUPPORTED_VENDORS:
            raise WorkerBoundaryError("claim_identity_invalid", f"unsupported vendor {self.vendor!r}")
        if not isinstance(self.binary_sha256, str) or not _HEX64_RE.fullmatch(self.binary_sha256):
            raise WorkerBoundaryError("claim_identity_invalid", "binary_sha256 must be 64 lowercase hex")
        for field_name in ("runtime_digest", "launch_digest", "policy_context_digest", "compatibility_digest"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise WorkerBoundaryError("claim_identity_invalid", f"{field_name} must be nonempty")
        if not isinstance(self.policy_version, str) or not self.policy_version.strip():
            raise WorkerBoundaryError("claim_identity_invalid", "policy_version must be nonempty")

    def canonical_dict(self) -> dict[str, str]:
        self.validate()
        return {
            "host_identity": self.host_identity,
            "vendor": self.vendor,
            "binary_sha256": self.binary_sha256,
            "runtime_digest": self.runtime_digest,
            "launch_digest": self.launch_digest,
            "policy_context_digest": self.policy_context_digest,
            "policy_version": self.policy_version,
            "compatibility_digest": self.compatibility_digest,
        }

    def claim_id(self) -> str:
        raw = rfc8785.dumps(self.canonical_dict())
        return hashlib.sha256(raw).hexdigest()

    def scope_name(self) -> str:
        return f"seat-qualify-{self.claim_id()[:16]}.scope"


@dataclass(frozen=True)
class HostHeadroomSample:
    mem_available_bytes: int | None
    swap_total_bytes: int | None
    swap_free_bytes: int | None
    load_avg_1m: float | None
    cpu_count: int | None
    psi_some_avg10: float | None = None
    psi_full_avg10: float | None = None
    cgroup_memory_max_bytes: int | None = None
    cgroup_memory_current_bytes: int | None = None
    cgroup_cpu_quota_cores: float | None = None
    cgroup_memory_available_bytes: int | None = None
    cgroup_memory_limit_unreadable: bool = False


@dataclass(frozen=True)
class HeadroomDecision:
    admitted: bool
    reason: str
    detail: str
    effective_mem_available_bytes: int | None
    effective_cpu_cores: float | None


@dataclass(frozen=True)
class BoardMeasurementToken:
    run_id: str
    host_identity: str
    board_composition: tuple[str, ...]
    subject_digests: Mapping[str, str]
    policy_version: str
    policy_context_digest: str
    launch_digest: str
    expires_at: int
    max_process_starts: int
    max_http_posts: int
    signature_hex: str

    def canonical_signing_bytes(self) -> bytes:
        payload = {
            "schema": BOARD_MEASUREMENT_TOKEN_SCHEMA,
            "run_id": self.run_id,
            "host_identity": self.host_identity,
            "board_composition": list(self.board_composition),
            "subject_digests": {k: self.subject_digests[k] for k in sorted(self.subject_digests)},
            "policy_version": self.policy_version,
            "policy_context_digest": self.policy_context_digest,
            "launch_digest": self.launch_digest,
            "expires_at": self.expires_at,
            "max_process_starts": self.max_process_starts,
            "max_http_posts": self.max_http_posts,
        }
        return bytes(rfc8785.dumps(payload))


@dataclass(frozen=True)
class LaunchPredicateDecision:
    admitted: bool
    mode: str
    reason: str
    emits_qualification_receipt: bool
    admits_build: bool


@dataclass(frozen=True)
class ReclaimResult:
    reclaimed: bool
    reason: str
    surviving_pids: tuple[int, ...]
    killed_pids: tuple[int, ...]


def parse_claim_submission(raw_payload: Mapping[str, Any]) -> ClaimSubmission:
    """Parse and strictly validate a caller claim submission.

    Callers may submit ONLY ``vendor``, ``release_version_or_selector_event_id``,
    and optional ``mode``/``schema``. Any extra key (executable path, env,
    credential path, proxy URL, signer, etc.) fails closed immediately.
    """
    if not isinstance(raw_payload, Mapping):
        raise WorkerBoundaryError("submission_invalid", "payload must be a JSON object")
    extra_keys = sorted(set(raw_payload.keys()) - _ALLOWED_SUBMISSION_KEYS)
    if extra_keys:
        raise WorkerBoundaryError(
            "caller_override_forbidden",
            f"unexpected caller-controlled fields: {', '.join(extra_keys)}",
        )
    schema = raw_payload.get("schema", CLAIM_SUBMISSION_SCHEMA)
    if schema != CLAIM_SUBMISSION_SCHEMA:
        raise WorkerBoundaryError("submission_invalid", f"unsupported schema {schema!r}")
    vendor = raw_payload.get("vendor")
    if not isinstance(vendor, str) or vendor not in SUPPORTED_VENDORS:
        raise WorkerBoundaryError("submission_invalid", f"unsupported vendor {vendor!r}")
    selector = raw_payload.get("release_version_or_selector_event_id")
    if not isinstance(selector, str) or not _SAFE_TOKEN_RE.fullmatch(selector):
        raise WorkerBoundaryError(
            "submission_invalid",
            "release_version_or_selector_event_id must be a safe nonempty identifier",
        )
    mode = raw_payload.get("mode", "offline_preflight")
    if not isinstance(mode, str) or mode not in SUPPORTED_LAUNCH_MODES or mode == "production":
        raise WorkerBoundaryError("submission_invalid", f"unsupported worker submission mode {mode!r}")
    return ClaimSubmission(
        vendor=vendor,
        release_version_or_selector_event_id=selector,
        mode=mode,
    )


def enforce_host_vendor_policy(
    *,
    host_identity: str,
    vendor: str,
    authorized_hosts: frozenset[str] = AUTHORIZED_QUALIFICATION_HOSTS,
) -> None:
    """Enforce owner host/vendor scope rules (dev0 only; Display Grok & ai refused)."""
    if not isinstance(host_identity, str) or not host_identity.strip():
        raise WorkerBoundaryError("qualification_host_unauthorized", "invalid host_identity")
    if not isinstance(vendor, str) or vendor not in SUPPORTED_VENDORS:
        raise WorkerBoundaryError("submission_invalid", f"unsupported vendor {vendor!r}")
    normalized_host = host_identity.strip().lower()
    short_host = normalized_host.split(".", 1)[0]
    if vendor == "grok" and (
        normalized_host in FORBIDDEN_DISPLAY_GROK_HOSTS
        or short_host in FORBIDDEN_DISPLAY_GROK_HOSTS
        or "display" in normalized_host
    ):
        raise WorkerBoundaryError(
            "display_grok_unauthorized",
            "managed Grok qualification/admission on Display is not owner-authorized",
        )
    if short_host == "ai" or normalized_host == "ai":
        raise WorkerBoundaryError(
            "qualification_host_unauthorized",
            f"host {host_identity!r} is explicitly unauthorized for qualification",
        )
    if normalized_host not in {h.lower() for h in authorized_hosts}:
        raise WorkerBoundaryError(
            "qualification_host_unauthorized",
            f"host {host_identity!r} is not an authorized qualification host",
        )


def read_peer_credentials(sock: socket.socket) -> PeerCredentials:
    """Read OS-enforced ``SO_PEERCRED`` credentials from a connected AF_UNIX socket."""
    if not hasattr(socket, "SO_PEERCRED"):
        raise WorkerBoundaryError("peer_credentials_unavailable", "SO_PEERCRED not supported on this platform")
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, gid = struct.unpack("3i", raw)
    if pid <= 0 or uid < 0 or gid < 0:
        raise WorkerBoundaryError("peer_credentials_invalid", f"invalid peer credentials pid={pid} uid={uid} gid={gid}")
    return PeerCredentials(uid=uid, gid=gid, pid=pid)


def open_verified_binary_fd(
    binary_path: Path,
    *,
    expected_sha256: str,
    require_root_owned: bool = True,
) -> tuple[int, str]:
    """Open a binary with ``O_NOFOLLOW``, verify ownership/mode/digest on the open FD.

    Returns ``(fd, sha256_hex)``. Caller owns closing ``fd`` (or executing via
    ``fexecve``/``/proc/self/fd/<fd>``) so path TOCTOU between verification and
    exec is closed.
    """
    if not isinstance(expected_sha256, str) or not _HEX64_RE.fullmatch(expected_sha256):
        raise WorkerBoundaryError("binary_digest_invalid", "expected_sha256 must be 64 lowercase hex")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(os.fspath(binary_path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise WorkerBoundaryError("binary_symlink_refused", f"refused symlink {binary_path}") from None
        raise WorkerBoundaryError("binary_open_failed", str(exc)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise WorkerBoundaryError("binary_not_regular_file", f"{binary_path} is not a regular file")
        if st.st_mode & 0o022:
            raise WorkerBoundaryError("binary_writable_refused", f"{binary_path} is group/world writable")
        if require_root_owned and st.st_uid != 0:
            raise WorkerBoundaryError("binary_owner_refused", f"{binary_path} is owned by uid {st.st_uid}, expected 0")
        hasher = hashlib.sha256()
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            hasher.update(chunk)
        actual_sha256 = hasher.hexdigest()
        if actual_sha256 != expected_sha256:
            raise WorkerBoundaryError(
                "binary_digest_mismatch",
                f"expected {expected_sha256}, observed {actual_sha256}",
            )
        os.lseek(fd, 0, os.SEEK_SET)
        return fd, actual_sha256
    except BaseException:
        os.close(fd)
        raise


def _parse_meminfo(text: str) -> tuple[int | None, int | None, int | None]:
    values: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            key = parts[0][:-1]
            if key in ("MemAvailable", "SwapTotal", "SwapFree"):
                try:
                    values[key] = int(parts[1]) * 1024
                except ValueError:
                    pass
    return values.get("MemAvailable"), values.get("SwapTotal"), values.get("SwapFree")


def _parse_psi_memory(text: str) -> tuple[float | None, float | None]:
    some_avg10: float | None = None
    full_avg10: float | None = None
    for line in text.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        kind = tokens[0]
        for token in tokens[1:]:
            if token.startswith("avg10="):
                try:
                    val = float(token.split("=", 1)[1])
                except ValueError:
                    continue
                if not math.isfinite(val) or val < 0.0:
                    continue
                if kind == "some":
                    some_avg10 = val
                elif kind == "full":
                    full_avg10 = val
    return some_avg10, full_avg10


def _cgroup_ancestor_chain(cgroup_dir: Path, cgroup_root: Path | None = None) -> list[Path]:
    """Return ``cgroup_dir`` and its applicable cgroup v2 ancestor directories up to ``cgroup_root``."""
    resolved = cgroup_dir.resolve()
    root_bound: Path | None = None
    if cgroup_root is not None:
        root_bound = cgroup_root.resolve()
    else:
        default_root = Path("/sys/fs/cgroup")
        try:
            resolved.relative_to(default_root)
            root_bound = default_root
        except ValueError:
            root_bound = None

    chain: list[Path] = []
    cur = resolved
    while True:
        if root_bound is not None:
            chain.append(cur)
            if cur == root_bound or cur.parent == cur:
                break
            cur = cur.parent
        else:
            has_cg_files = any(
                (cur / name).exists()
                for name in ("memory.max", "memory.current", "cpu.max", "cgroup.controllers", "cgroup.procs")
            )
            if not has_cg_files and chain:
                break
            chain.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent
    return chain


def sample_host_headroom(
    *,
    proc_root: Path = Path("/proc"),
    cgroup_dir: Path | None = None,
    cgroup_root: Path | None = None,
) -> HostHeadroomSample:
    """Collect Linux host + effective cgroup v2 ancestor headroom metrics."""
    mem_avail = swap_total = swap_free = None
    try:
        mem_avail, swap_total, swap_free = _parse_meminfo((proc_root / "meminfo").read_text(encoding="utf-8"))
    except OSError:
        pass
    load_1m: float | None = None
    try:
        load_text = (proc_root / "loadavg").read_text(encoding="utf-8").strip().split()
        if load_text:
            parsed_load = float(load_text[0])
            if math.isfinite(parsed_load) and parsed_load >= 0.0:
                load_1m = parsed_load
    except (OSError, ValueError):
        pass
    cpu_count = os.cpu_count()
    psi_some = psi_full = None
    try:
        psi_some, psi_full = _parse_psi_memory((proc_root / "pressure" / "memory").read_text(encoding="utf-8"))
    except OSError:
        pass

    cg_mem_max: int | None = None
    cg_mem_cur: int | None = None
    cg_mem_avail: int | None = None
    cg_mem_limit_unreadable = False
    cg_cpu_cores: float | None = None
    if cgroup_dir is not None:
        for ancestor in _cgroup_ancestor_chain(cgroup_dir, cgroup_root=cgroup_root):
            try:
                raw_max = (ancestor / "memory.max").read_text(encoding="utf-8").strip()
            except OSError:
                raw_max = ""
            if raw_max.isascii() and raw_max.isdigit():
                anc_max = int(raw_max)
                try:
                    raw_cur = (ancestor / "memory.current").read_text(encoding="utf-8").strip()
                except OSError:
                    raw_cur = ""
                if not (raw_cur.isascii() and raw_cur.isdigit()):
                    cg_mem_limit_unreadable = True
                else:
                    anc_cur = int(raw_cur)
                    anc_avail = max(0, anc_max - anc_cur)
                    if cg_mem_avail is None or anc_avail < cg_mem_avail:
                        cg_mem_avail = anc_avail
                        cg_mem_max = anc_max
                        cg_mem_cur = anc_cur
            try:
                raw_cpu = (ancestor / "cpu.max").read_text(encoding="utf-8").strip().split()
                if (
                    len(raw_cpu) == 2
                    and raw_cpu[0].isascii()
                    and raw_cpu[0].isdigit()
                    and raw_cpu[1].isascii()
                    and raw_cpu[1].isdigit()
                ):
                    quota = int(raw_cpu[0])
                    period = int(raw_cpu[1])
                    if quota > 0 and period > 0:
                        anc_cores = quota / period
                        if cg_cpu_cores is None or anc_cores < cg_cpu_cores:
                            cg_cpu_cores = anc_cores
            except OSError:
                pass

    return HostHeadroomSample(
        mem_available_bytes=mem_avail,
        swap_total_bytes=swap_total,
        swap_free_bytes=swap_free,
        load_avg_1m=load_1m,
        cpu_count=cpu_count,
        psi_some_avg10=psi_some,
        psi_full_avg10=psi_full,
        cgroup_memory_max_bytes=cg_mem_max,
        cgroup_memory_current_bytes=cg_mem_cur,
        cgroup_cpu_quota_cores=cg_cpu_cores,
        cgroup_memory_available_bytes=cg_mem_avail,
        cgroup_memory_limit_unreadable=cg_mem_limit_unreadable,
    )


def evaluate_headroom(
    sample: HostHeadroomSample,
    *,
    min_mem_available_bytes: int = MIN_MEM_AVAILABLE_BYTES,
    max_swap_used_ratio: float = MAX_SWAP_USED_RATIO,
) -> HeadroomDecision:
    """Fail-closed shared-compute headroom check (host + effective cgroup limits)."""
    if (
        not _is_strict_int(min_mem_available_bytes)
        or min_mem_available_bytes <= 0
        or not _is_finite_number(max_swap_used_ratio)
        or max_swap_used_ratio <= 0.0
        or max_swap_used_ratio > 1.0
    ):
        return HeadroomDecision(
            admitted=False,
            reason="headroom_unknown",
            detail="invalid headroom thresholds",
            effective_mem_available_bytes=None,
            effective_cpu_cores=None,
        )

    if (
        not _is_strict_int(sample.mem_available_bytes)
        or sample.mem_available_bytes < 0
        or not _is_finite_number(sample.load_avg_1m)
        or sample.load_avg_1m < 0.0
        or not _is_strict_int(sample.cpu_count)
        or sample.cpu_count <= 0
    ):
        return HeadroomDecision(
            admitted=False,
            reason="headroom_unknown",
            detail="required memory/load/cpu headroom metrics are unavailable",
            effective_mem_available_bytes=sample.mem_available_bytes if _is_strict_int(sample.mem_available_bytes) else None,
            effective_cpu_cores=float(sample.cpu_count) if _is_strict_int(sample.cpu_count) and sample.cpu_count > 0 else None,
        )

    if sample.cgroup_memory_limit_unreadable:
        return HeadroomDecision(
            admitted=False,
            reason="headroom_unknown",
            detail="cgroup ancestor memory.max set but memory.current unreadable",
            effective_mem_available_bytes=None,
            effective_cpu_cores=float(sample.cpu_count),
        )

    effective_mem = sample.mem_available_bytes
    cg_constrained = False
    if sample.cgroup_memory_available_bytes is not None:
        if not _is_strict_int(sample.cgroup_memory_available_bytes) or sample.cgroup_memory_available_bytes < 0:
            return HeadroomDecision(
                admitted=False,
                reason="headroom_unknown",
                detail="invalid cgroup_memory_available_bytes",
                effective_mem_available_bytes=None,
                effective_cpu_cores=float(sample.cpu_count),
            )
        if sample.cgroup_memory_available_bytes < effective_mem:
            effective_mem = sample.cgroup_memory_available_bytes
            cg_constrained = True
    if sample.cgroup_memory_max_bytes is not None:
        if (
            not _is_strict_int(sample.cgroup_memory_max_bytes)
            or sample.cgroup_memory_max_bytes < 0
            or not _is_strict_int(sample.cgroup_memory_current_bytes)
            or sample.cgroup_memory_current_bytes < 0
        ):
            return HeadroomDecision(
                admitted=False,
                reason="headroom_unknown",
                detail="cgroup memory.max set but memory.current unreadable",
                effective_mem_available_bytes=None,
                effective_cpu_cores=float(sample.cpu_count),
            )
        cg_avail = max(0, sample.cgroup_memory_max_bytes - sample.cgroup_memory_current_bytes)
        if cg_avail < effective_mem:
            effective_mem = cg_avail
            cg_constrained = True

    effective_cores = float(sample.cpu_count)
    if sample.cgroup_cpu_quota_cores is not None:
        if not _is_finite_number(sample.cgroup_cpu_quota_cores) or sample.cgroup_cpu_quota_cores <= 0.0:
            return HeadroomDecision(
                admitted=False,
                reason="headroom_unknown",
                detail="invalid cgroup_cpu_quota_cores",
                effective_mem_available_bytes=effective_mem,
                effective_cpu_cores=None,
            )
        effective_cores = min(effective_cores, float(sample.cgroup_cpu_quota_cores))

    if effective_mem < min_mem_available_bytes:
        reason = "cgroup_memory_headroom_low" if cg_constrained else "mem_available_below_floor"
        return HeadroomDecision(
            admitted=False,
            reason=reason,
            detail=f"effective available memory {effective_mem} < floor {min_mem_available_bytes}",
            effective_mem_available_bytes=effective_mem,
            effective_cpu_cores=effective_cores,
        )

    if sample.load_avg_1m > effective_cores:
        return HeadroomDecision(
            admitted=False,
            reason="load_exceeds_cores",
            detail=f"loadavg {sample.load_avg_1m:.2f} exceeds effective cores {effective_cores:.2f}",
            effective_mem_available_bytes=effective_mem,
            effective_cpu_cores=effective_cores,
        )

    if sample.swap_total_bytes is not None or sample.swap_free_bytes is not None:
        if (
            (sample.swap_total_bytes is not None and (not _is_strict_int(sample.swap_total_bytes) or sample.swap_total_bytes < 0))
            or (sample.swap_free_bytes is not None and (not _is_strict_int(sample.swap_free_bytes) or sample.swap_free_bytes < 0))
            or (
                sample.swap_total_bytes is not None
                and sample.swap_free_bytes is not None
                and sample.swap_free_bytes > sample.swap_total_bytes
            )
        ):
            return HeadroomDecision(
                admitted=False,
                reason="headroom_unknown",
                detail="invalid swap headroom metrics",
                effective_mem_available_bytes=effective_mem,
                effective_cpu_cores=effective_cores,
            )
    if sample.swap_total_bytes and sample.swap_total_bytes > 0 and sample.swap_free_bytes is not None:
        used_ratio = max(0.0, (sample.swap_total_bytes - sample.swap_free_bytes) / sample.swap_total_bytes)
        if used_ratio >= max_swap_used_ratio:
            return HeadroomDecision(
                admitted=False,
                reason="swap_exhausted",
                detail=f"swap usage {used_ratio:.1%} >= {max_swap_used_ratio:.0%}",
                effective_mem_available_bytes=effective_mem,
                effective_cpu_cores=effective_cores,
            )

    if (
        (sample.psi_some_avg10 is not None and (not _is_finite_number(sample.psi_some_avg10) or sample.psi_some_avg10 < 0.0))
        or (sample.psi_full_avg10 is not None and (not _is_finite_number(sample.psi_full_avg10) or sample.psi_full_avg10 < 0.0))
    ):
        return HeadroomDecision(
            admitted=False,
            reason="headroom_unknown",
            detail="invalid memory PSI metrics",
            effective_mem_available_bytes=effective_mem,
            effective_cpu_cores=effective_cores,
        )
    if (
        (sample.psi_some_avg10 is not None and sample.psi_some_avg10 >= MAX_MEMORY_PSI_SOME_AVG10)
        or (sample.psi_full_avg10 is not None and sample.psi_full_avg10 >= MAX_MEMORY_PSI_FULL_AVG10)
    ):
        return HeadroomDecision(
            admitted=False,
            reason="memory_pressure_high",
            detail=f"memory PSI some={sample.psi_some_avg10} full={sample.psi_full_avg10}",
            effective_mem_available_bytes=effective_mem,
            effective_cpu_cores=effective_cores,
        )

    return HeadroomDecision(
        admitted=True,
        reason="ok",
        detail="headroom sufficient",
        effective_mem_available_bytes=effective_mem,
        effective_cpu_cores=effective_cores,
    )


def read_cgroup_pids(cgroup_dir: Path) -> tuple[int, ...]:
    """Read live PIDs recursively from ``cgroup.procs`` across ``cgroup_dir`` and its subtree."""
    if not cgroup_dir.exists():
        return ()
    pids: list[int] = []
    for root, _dirs, files in os.walk(cgroup_dir, followlinks=False):
        if "cgroup.procs" not in files:
            continue
        procs_path = Path(root) / "cgroup.procs"
        try:
            text = procs_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise WorkerBoundaryError("cgroup_procs_unreadable", str(exc)) from None
        for line in text.splitlines():
            token = line.strip()
            if token.isascii() and token.isdigit():
                pid = int(token)
                if pid > 0:
                    pids.append(pid)
    return tuple(sorted(set(pids)))


def is_cgroup_subtree_populated(cgroup_dir: Path) -> bool:
    """Return True if ``cgroup.events`` reports ``populated != 0`` or any descendant PID exists.

    Fails closed (returns True) if ``cgroup.events`` exists and is unreadable or
    lacks an explicit ``populated 0`` entry.
    """
    if not cgroup_dir.exists():
        return False
    events_path = cgroup_dir / "cgroup.events"
    if events_path.exists():
        try:
            events_text = events_path.read_text(encoding="utf-8")
        except OSError:
            return True
        populated_val: str | None = None
        for line in events_text.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "populated":
                populated_val = parts[1]
                break
        if populated_val != "0":
            return True
    return bool(read_cgroup_pids(cgroup_dir))


def _default_kill_cgroup(cgroup_dir: Path, pids: Sequence[int]) -> tuple[int, ...]:
    kill_file = cgroup_dir / "cgroup.kill"
    if kill_file.exists():
        try:
            kill_file.write_text("1\n", encoding="utf-8")
            return tuple(pids)
        except OSError:
            pass
    killed: list[int] = []
    for pid in pids:
        if not _is_strict_int(pid) or pid <= 0:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except ProcessLookupError:
            continue
    return tuple(killed)


def reclaim_managed_cgroup_claim(
    *,
    cgroup_dir: Path,
    lock_path: Path,
    terminate_survivors: bool = False,
    kill_hook: Callable[[Path, Sequence[int]], Sequence[int]] | None = None,
) -> ReclaimResult:
    """Reclaim a claim slot ONLY when both the cgroup subtree is recursively empty
    (``cgroup.events`` ``populated 0`` and recursive ``cgroup.procs`` empty) AND the
    exclusive claim lock is free.

    Never reclaims based on elapsed TTL alone. If surviving descendants exist in the
    scope or any child cgroup, reclamation refuses unless ``terminate_survivors=True``
    kills and confirms an empty subtree AND exclusive lock acquisition succeeds.
    """
    if fcntl is None:
        raise WorkerBoundaryError("claim_lock_unavailable", "POSIX fcntl required")
    killed: tuple[int, ...] = ()
    pids = read_cgroup_pids(cgroup_dir)
    populated = is_cgroup_subtree_populated(cgroup_dir)
    if pids or populated:
        if not terminate_survivors:
            return ReclaimResult(
                reclaimed=False,
                reason="claim_descendants_alive",
                surviving_pids=pids,
                killed_pids=(),
            )
        killer = kill_hook or _default_kill_cgroup
        killed = tuple(killer(cgroup_dir, pids))
        pids = read_cgroup_pids(cgroup_dir)
        populated = is_cgroup_subtree_populated(cgroup_dir)
        if pids or populated:
            return ReclaimResult(
                reclaimed=False,
                reason="claim_descendants_still_alive_after_kill",
                surviving_pids=pids,
                killed_pids=killed,
            )

    _mkdir_private_tree(lock_path.parent)
    fd = os.open(
        os.fspath(lock_path),
        os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return ReclaimResult(
                reclaimed=False,
                reason="claim_lock_still_held",
                surviving_pids=(),
                killed_pids=killed,
            )
        # Re-check recursive cgroup emptiness & cgroup.events while holding the exclusive lock.
        pids_after_lock = read_cgroup_pids(cgroup_dir)
        populated_after_lock = is_cgroup_subtree_populated(cgroup_dir)
        if pids_after_lock or populated_after_lock:
            return ReclaimResult(
                reclaimed=False,
                reason="claim_descendants_alive",
                surviving_pids=pids_after_lock,
                killed_pids=killed,
            )
        return ReclaimResult(
            reclaimed=True,
            reason="reclaimed",
            surviving_pids=(),
            killed_pids=killed,
        )
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def sign_board_measurement_token(token: BoardMeasurementToken, signing_key: bytes) -> str:
    """Compute HMAC-SHA256 hex signature over the RFC 8785 canonical token payload."""
    return hmac.new(signing_key, token.canonical_signing_bytes(), hashlib.sha256).hexdigest()


def verify_board_measurement_token(
    token: BoardMeasurementToken,
    *,
    signing_key: bytes,
    expected_run_id: str,
    expected_host_identity: str,
    expected_board_composition: Sequence[str],
    expected_subject_digests: Mapping[str, str],
    expected_policy_version: str,
    expected_policy_context_digest: str,
    expected_launch_digest: str,
    now_epoch: int | None = None,
) -> tuple[bool, str]:
    """Verify owner-signed single-use ``board_cost_measurement`` token bindings."""
    if not isinstance(signing_key, (bytes, bytearray)) or not signing_key:
        return False, "measurement_token_signing_key_invalid"
    if now_epoch is None:
        now = int(time.time())
    elif _is_strict_int(now_epoch):
        now = now_epoch
    else:
        return False, "measurement_token_clock_invalid"
    if not isinstance(token.signature_hex, str) or not _HEX64_RE.fullmatch(token.signature_hex):
        return False, "measurement_token_signature_invalid"
    if not _is_strict_int(token.expires_at):
        return False, "measurement_token_expired"
    if not _is_strict_int(token.max_process_starts) or not _is_strict_int(token.max_http_posts):
        return False, "measurement_token_budget_invalid"
    expected_sig = sign_board_measurement_token(token, bytes(signing_key))
    if not hmac.compare_digest(token.signature_hex, expected_sig):
        return False, "measurement_token_signature_invalid"
    if token.expires_at <= now:
        return False, "measurement_token_expired"
    if not isinstance(token.run_id, str) or token.run_id != expected_run_id or not token.run_id:
        return False, "measurement_token_run_id_mismatch"
    if not isinstance(token.host_identity, str) or token.host_identity != expected_host_identity:
        return False, "measurement_token_host_mismatch"
    if tuple(token.board_composition) != tuple(expected_board_composition) or not token.board_composition:
        return False, "measurement_token_board_mismatch"
    if len(set(token.board_composition)) != len(token.board_composition):
        return False, "measurement_token_board_duplicate_leg"
    if dict(token.subject_digests) != dict(expected_subject_digests) or not token.subject_digests:
        return False, "measurement_token_subject_digests_mismatch"
    if set(token.subject_digests.keys()) != set(token.board_composition):
        return False, "measurement_token_subject_digests_incomplete"
    if any(not isinstance(v, str) or not _HEX64_RE.fullmatch(v) for v in token.subject_digests.values()):
        return False, "measurement_token_subject_digest_invalid"
    if (
        token.policy_version != expected_policy_version
        or token.policy_context_digest != expected_policy_context_digest
        or token.launch_digest != expected_launch_digest
    ):
        return False, "measurement_token_policy_mismatch"
    if token.max_process_starts <= 0 or token.max_http_posts <= 0:
        return False, "measurement_token_budget_invalid"
    return True, "ok"


def evaluate_launch_predicate(
    *,
    mode: str,
    verified_open_fd_sha256: str,
    expected_binary_sha256: str,
    approved_jail_projection: bool,
    loopback_only_proxy: bool = False,
    synthetic_dummy_credentials: bool = False,
    operator_credentials_staged: bool = False,
    external_route_enabled: bool = False,
    revocation_fresh: bool = False,
    revoked: bool = True,
    ci_oidc_portable_proof_verified: bool = False,
    owner_standing_grant_active: bool = False,
    spend_ledger_reserved: bool = False,
    sign_in_valid: bool = False,
    exact_key_receipt_verified: bool = False,
    local_execfind_passed: bool = False,
    board_measurement_token_verified: bool = False,
    board_measurement_token_consumed: bool = False,
    unqualified_grok_leg_present: bool = False,
) -> LaunchPredicateDecision:
    """Evaluate §6 non-circular mode-specific launch predicates."""
    if mode not in SUPPORTED_LAUNCH_MODES:
        return LaunchPredicateDecision(False, mode, "unsupported_launch_mode", False, False)
    if (
        not isinstance(verified_open_fd_sha256, str)
        or not isinstance(expected_binary_sha256, str)
        or not _HEX64_RE.fullmatch(verified_open_fd_sha256)
        or not _HEX64_RE.fullmatch(expected_binary_sha256)
        or verified_open_fd_sha256 != expected_binary_sha256
    ):
        return LaunchPredicateDecision(False, mode, "binary_fd_digest_unverified", False, False)
    if not approved_jail_projection:
        return LaunchPredicateDecision(False, mode, "jail_projection_unapproved", False, False)

    if mode == "offline_preflight":
        if operator_credentials_staged or not synthetic_dummy_credentials:
            return LaunchPredicateDecision(False, mode, "offline_preflight_requires_dummy_credentials", False, False)
        if external_route_enabled or not loopback_only_proxy:
            return LaunchPredicateDecision(False, mode, "offline_preflight_requires_loopback_only_proxy", False, False)
        return LaunchPredicateDecision(True, mode, "ok", False, False)

    # All non-offline modes require fresh non-revocation and valid sign-in.
    if not revocation_fresh:
        return LaunchPredicateDecision(False, mode, "revocation_freshness_unavailable", False, False)
    if revoked:
        return LaunchPredicateDecision(False, mode, "subject_or_qualifier_revoked", False, False)
    if not sign_in_valid:
        return LaunchPredicateDecision(False, mode, "sign_in_invalid_or_expired", False, False)

    if mode == "live_qualification":
        if not ci_oidc_portable_proof_verified:
            return LaunchPredicateDecision(False, mode, "ci_oidc_portable_proof_missing", False, False)
        if not owner_standing_grant_active:
            return LaunchPredicateDecision(False, mode, "standing_grant_disabled", False, False)
        if not spend_ledger_reserved:
            return LaunchPredicateDecision(False, mode, "spend_ledger_not_reserved", False, False)
        return LaunchPredicateDecision(True, mode, "ok", True, False)

    if mode == "production":
        if not exact_key_receipt_verified:
            return LaunchPredicateDecision(False, mode, "exact_key_receipt_unverified", False, False)
        if not local_execfind_passed:
            return LaunchPredicateDecision(False, mode, "local_execfind_missing", False, False)
        return LaunchPredicateDecision(True, mode, "ok", False, True)

    # mode == "board_cost_measurement": cost telemetry ONLY, never mints receipts or admits builds.
    if not board_measurement_token_verified:
        return LaunchPredicateDecision(False, mode, "board_measurement_token_unverified", False, False)
    if not board_measurement_token_consumed:
        return LaunchPredicateDecision(False, mode, "board_measurement_token_not_consumed", False, False)
    if not local_execfind_passed:
        return LaunchPredicateDecision(False, mode, "local_execfind_missing", False, False)
    if unqualified_grok_leg_present and not ci_oidc_portable_proof_verified:
        return LaunchPredicateDecision(False, mode, "ci_oidc_portable_proof_missing", False, False)
    return LaunchPredicateDecision(True, mode, "ok", False, False)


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
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{os.urandom(6).hex()}.tmp"
    encoded = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(
        os.fspath(tmp_path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            _write_all(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)


class QualificationWorkerService:
    """Service-owned 0700 queue/claim store + ``SO_PEERCRED`` Unix socket listener."""

    def __init__(
        self,
        *,
        state_dir: Path,
        socket_path: Path,
        host_identity: str,
        allowed_uids: frozenset[int] | None = None,
        allowed_gids: frozenset[int] | None = None,
        authorized_hosts: frozenset[str] = AUTHORIZED_QUALIFICATION_HOSTS,
        forbid_root: bool = True,
    ) -> None:
        if forbid_root and os.geteuid() == 0:
            raise WorkerBoundaryError(
                "service_must_not_run_as_root",
                "seat-qualify-worker must run under a dedicated unprivileged account",
            )
        self.state_dir = state_dir
        self.socket_path = socket_path
        self.host_identity = host_identity
        self.allowed_uids = frozenset({os.geteuid()}) if allowed_uids is None else allowed_uids
        self.allowed_gids = frozenset() if allowed_gids is None else allowed_gids
        self.authorized_hosts = authorized_hosts
        self._lock = threading.Lock()
        self._lifecycle_lock_fd: int | None = None
        self._server_sock: socket.socket | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        _mkdir_private_tree(self.state_dir)
        os.chmod(self.state_dir, 0o700)
        self.queue_dir = self.state_dir / "queue"
        _mkdir_private_tree(self.queue_dir)
        os.chmod(self.queue_dir, 0o700)

    def _is_peer_authorized(self, peer: PeerCredentials) -> bool:
        if peer.uid in self.allowed_uids:
            return True
        if peer.gid in self.allowed_gids:
            return True
        return False

    def enqueue_submission(
        self,
        raw_payload: Mapping[str, Any],
        *,
        peer: PeerCredentials,
    ) -> dict[str, Any]:
        if not self._is_peer_authorized(peer):
            raise WorkerBoundaryError(
                "peer_unauthorized",
                f"uid={peer.uid} gid={peer.gid} pid={peer.pid} is not authorized",
            )
        submission = parse_claim_submission(raw_payload)
        enforce_host_vendor_policy(
            host_identity=self.host_identity,
            vendor=submission.vendor,
            authorized_hosts=self.authorized_hosts,
        )
        dedupe_key = hashlib.sha256(
            rfc8785.dumps(
                {
                    "host_identity": self.host_identity,
                    "vendor": submission.vendor,
                    "release_version_or_selector_event_id": submission.release_version_or_selector_event_id,
                    "mode": submission.mode,
                }
            )
        ).hexdigest()
        record_path = self.queue_dir / f"{dedupe_key}.json"
        with self._lock:
            if record_path.exists():
                try:
                    existing = _loads_strict_json(record_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, RecursionError) as exc:
                    raise WorkerBoundaryError("queue_record_corrupt", str(exc)) from None
                if not isinstance(existing, dict):
                    raise WorkerBoundaryError("queue_record_corrupt", "queue record must be a JSON object")
                return {"status": "duplicate", "queue_id": dedupe_key, "record": existing}
            record = {
                "schema": CLAIM_STATE_SCHEMA,
                "queue_id": dedupe_key,
                "state": "queued",
                "host_identity": self.host_identity,
                "vendor": submission.vendor,
                "release_version_or_selector_event_id": submission.release_version_or_selector_event_id,
                "mode": submission.mode,
                "submitted_by": {"uid": peer.uid, "gid": peer.gid, "pid": peer.pid},
                "enqueued_at": int(time.time()),
            }
            _atomic_write_private_json(record_path, record)
            return {"status": "queued", "queue_id": dedupe_key, "record": record}

    def start(self, *, socket_mode: int = 0o660) -> None:
        if fcntl is None:
            raise WorkerBoundaryError("lifecycle_lock_unavailable", "POSIX fcntl required")
        if not _is_strict_int(socket_mode) or socket_mode < 0 or socket_mode > 0o777 or (socket_mode & 0o002):
            raise WorkerBoundaryError("socket_mode_invalid", f"refusing unsafe socket_mode {socket_mode!r}")
        self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        lock_path = self.socket_path.parent / f".{self.socket_path.name}.lock"
        lock_fd = os.open(
            os.fspath(lock_path),
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            raise WorkerBoundaryError(
                "worker_already_running",
                f"another qualification worker already owns {self.socket_path}",
            ) from None
        except BaseException:
            os.close(lock_fd)
            raise

        srv: socket.socket | None = None
        try:
            if self.socket_path.exists() or self.socket_path.is_symlink():
                self.socket_path.unlink()
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            old_umask = os.umask(0o077)
            try:
                srv.bind(os.fspath(self.socket_path))
                os.chmod(self.socket_path, socket_mode)
            finally:
                os.umask(old_umask)
            srv.listen(16)
            srv.settimeout(0.1)
        except BaseException:
            if srv is not None:
                try:
                    srv.close()
                except OSError:
                    pass
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
            raise

        self._lifecycle_lock_fd = lock_fd
        self._server_sock = srv
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        if self._lifecycle_lock_fd is not None:
            if self.socket_path.exists():
                try:
                    self.socket_path.unlink()
                except OSError:
                    pass
            try:
                fcntl.flock(self._lifecycle_lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(self._lifecycle_lock_fd)
            except OSError:
                pass
            self._lifecycle_lock_fd = None

    def _serve_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop_event.is_set():
            try:
                conn, _ = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                self._handle_connection(conn)

    def _handle_connection(self, conn: socket.socket) -> None:
        conn.settimeout(2.0)
        try:
            peer = read_peer_credentials(conn)
            if not self._is_peer_authorized(peer):
                raise WorkerBoundaryError("peer_unauthorized", f"uid={peer.uid} gid={peer.gid} rejected")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SOCKET_MESSAGE_BYTES:
                    raise WorkerBoundaryError("submission_too_large", "payload exceeded 16 KiB limit")
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
            raw_text = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8")
            payload = _loads_strict_json(raw_text)
            response = self.enqueue_submission(payload, peer=peer)
        except WorkerBoundaryError as exc:
            response = {"status": "refused", "code": exc.code, "detail": exc.detail}
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            response = {"status": "refused", "code": "submission_invalid", "detail": str(exc)}
        except OSError as exc:
            response = {"status": "refused", "code": "transport_error", "detail": str(exc)}
        try:
            try:
                encoded_response = (json.dumps(response, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
            except (TypeError, ValueError) as exc:
                fallback = {"status": "refused", "code": "internal_serialization_error", "detail": str(exc)}
                encoded_response = (json.dumps(fallback, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
            conn.sendall(encoded_response)
            try:
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            # Drain any already-buffered client bytes without parsing them so Linux
            # AF_UNIX close() delivers our refusal response instead of ECONNRESET.
            conn.setblocking(False)
            drained = 0
            while drained < MAX_SOCKET_MESSAGE_BYTES:
                try:
                    discarded = conn.recv(4096)
                except (BlockingIOError, OSError):
                    break
                if not discarded:
                    break
                drained += len(discarded)
        except OSError:
            pass


def submit_claim_over_socket(
    socket_path: Path,
    payload: Mapping[str, Any],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    """Send a JSON claim submission over the local ``SO_PEERCRED`` Unix socket."""
    if not _is_finite_number(timeout_s) or timeout_s <= 0.0:
        raise WorkerBoundaryError("timeout_invalid", "timeout_s must be finite and positive")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(float(timeout_s))
        sock.connect(os.fspath(socket_path))
        write_exc: OSError | None = None
        try:
            sock.sendall((json.dumps(payload, sort_keys=True, allow_nan=False) + "\n").encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
        except (BrokenPipeError, ConnectionResetError) as exc:
            # Peer may have immediately written a refusal (e.g., SO_PEERCRED UID mismatch)
            # and closed the socket before the client finished sending; still read response.
            write_exc = exc
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                chunk = sock.recv(4096)
            except ConnectionResetError:
                if chunks:
                    break
                raise
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_SOCKET_MESSAGE_BYTES:
                raise WorkerBoundaryError("response_too_large", "worker response exceeded 16 KiB limit")
            chunks.append(chunk)
        if not chunks and write_exc is not None:
            raise write_exc
    return _loads_strict_json(b"".join(chunks).decode("utf-8"))
