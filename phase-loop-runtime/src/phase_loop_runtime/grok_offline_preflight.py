"""Isolated offline loopback preflight (``mode="offline_preflight"``) for Option A Stage 2C.

Implements §4 and §6 of the Codex-approved Option A automated self-qualification plan:
- **Zero vendor requests and zero operator credentials**: NEVER reads ``~/.grok/`` or
  any operator API key/token; stages synthetic dummy credentials only.
- **Kernel-enforced offline jail + network namespace isolation**:
  - Executes the candidate binary inside ``bwrap --unshare-net --unshare-pid
    --unshare-ipc --unshare-uts --die-with-parent --new-session`` with ONLY loopback
    (``lo``) up and zero external interfaces/routes/DNS, so even a candidate that
    ignores ``HTTPS_PROXY`` receives ``ENETUNREACH`` on any direct external socket.
  - Mounts ``grok-config/``, ``grok-masks/``, ``egress-ca.pem``, and the verified
    candidate binary read-only (``--ro-bind``), with tmpfs ``logs``/``sessions`` and
    writable lock files bound from ``seat-home/.grok-rw/``.
  - Bridges loopback proxy traffic from inside the isolated network namespace over a
    single bind-mounted Unix domain socket (``/seat/proxy.sock``) to the host-side
    ``LoopbackOnlyProxy`` and ``LoopbackStubServer`` (unreachable by candidate signals,
    memory, or filesystem).
  - Fails closed if ``bwrap`` isolation is unavailable (never falls back to unjailed
    host execution).
- **TOCTOU-closed candidate binary hashing**: opens the candidate binary once via
  ``O_NOFOLLOW``, verifies regular executable file (and root-ownership when requested),
  hashes the open FD, and copies the exact verified bytes into a private read-only
  staging binary mounted at ``/seat/bin/grok`` (re-verifying the digest before launch).
- **Trusted ``staged_unchanged`` & zero-credential-write verification**: hashes the
  protected staged tree (``grok-config/``, ``grok-masks/``, ``egress-ca.pem``) before and
  after execution and inspects host-visible writable mounts (accounting for expected
  ``.grok-rw/`` lock files) to prove ``staged_unchanged == True`` and zero
  credential-shaped writes.
- **Canonical ``grok_jail_preflight.v1`` transcript**: RFC 8785 JCS digest bound to
  ``(binary_sha256, arch, policy_version, policy_context_digest, launch_digest,
  argv_digest, compatibility_digest, run_nonce)`` and explicitly tagged with
  ``execution_authority`` (``"github_ci_oidc"`` vs ``"local_host_sanity_only"``) so a
  local host-sanity pre-check can NEVER substitute for CI/OIDC-attested portable proof.

Remains completely isolated from legacy measurement and production admission until
Stage 3's atomic cutover.
"""

from __future__ import annotations

import base64
import datetime as _dt
import gzip
import hashlib
import http.server
import json
import os
import re
import secrets
import select
import shutil
import socket
import ssl
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Sequence

import rfc8785

from . import grok_jail_surface as _gjs
from . import grok_tool_surface as _gts
from . import sandbox_policy as _sandbox_policy
from . import seat_grok_credential as _cred
from . import seat_profile_grok as _profile
from .grok_roll import catalog as _grok_catalog

OFFLINE_PREFLIGHT_SCHEMA = "grok_jail_preflight.v1"
OFFLINE_PREFLIGHT_FAILURE_REPORT_SCHEMA = "grok_jail_preflight_failure_report.v1"
OFFLINE_PREFLIGHT_FAILURE_REPORT_MAX_BYTES = 4096
OFFLINE_PREFLIGHT_MODE = "offline_preflight"
POLICY_VERSION = "grok_jail_policy.v1"
PREFLIGHT_HARNESS_VERSION = "offline_preflight_harness.v1"
EXTRACTOR_VERSION = "tool_surface_extractor.v1"
VERIFIER_VERSION = "qualification_verifier.v1"

EXECUTION_AUTHORITY_CI_OIDC = "github_ci_oidc"
EXECUTION_AUTHORITY_LOCAL_SANITY = "local_host_sanity_only"
_VALID_AUTHORITIES: frozenset[str] = frozenset(
    {EXECUTION_AUTHORITY_CI_OIDC, EXECUTION_AUTHORITY_LOCAL_SANITY}
)

_LOOPBACK_CONNECT_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})
_DNS_HOSTNAME_RE = re.compile(
    r"\A[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\Z",
    re.ASCII,
)
_SEMVER_RE = re.compile(r"\A(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z", re.ASCII)
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_CREDENTIAL_MARKERS: tuple[bytes, ...] = (
    b"access_token",
    b"refresh_token",
    b"Authorization: Bearer",
    b"xai-",
)

GROK_TARBALL_MAX_BYTES: int = _grok_catalog.MAX_TARBALL_BYTES
GROK_BINARY_MAX_BYTES: int = _grok_catalog.MAX_BINARY_BYTES
GROK_EXPANDED_TAR_MAX_BYTES: int = GROK_BINARY_MAX_BYTES + 16 * 1024 * 1024
GROK_TAR_MAX_MEMBERS: int = 4096
GROK_CANONICAL_BROTLI_MEMBER: str = _grok_catalog.MEMBER
GROK_LEGACY_UNCOMPRESSED_MEMBER: str = "package/bin/grok"
GROK_ALLOWED_TARBALL_HOSTS: frozenset[str] = frozenset({"registry.npmjs.org"})
_SRI_SHA512_RE = re.compile(r"\Asha512-[A-Za-z0-9+/]{86}==\Z", re.ASCII)
_STREAM_CHUNK_BYTES: int = 65536
# Growth threshold hint passed to brotli.Decompressor.process(data, output_buffer_limit).
# Brotli 1.2.1 may still emit a full internal block (~32 KiB) above small limits, so
# _emit_output() always enforces the exact cumulative max_binary_bytes cap before writing.
_BROTLI_OUTPUT_LIMIT_BYTES: int = 1024 * 1024
_STDERR_CLASSIFY_SCAN_BYTES: int = 65536
_LIST_CLASSIFY_SCAN_LIMIT: int = 256
_MAX_DIAGNOSTIC_INT_ABS: int = 10**12
_EXIT_CODE_MIN: int = -1024
_EXIT_CODE_MAX: int = 1024

_STDERR_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("permission_denied", re.compile(rb"permission denied|\beacces\b|operation not permitted|\beperm\b", re.IGNORECASE)),
    ("enoent", re.compile(rb"no such file or directory|\benoent\b|not found", re.IGNORECASE)),
    ("read_only_fs", re.compile(rb"read-only file system|\berofs\b", re.IGNORECASE)),
    ("connection_refused", re.compile(rb"connection refused|\beconnrefused\b", re.IGNORECASE)),
    ("network_unreachable", re.compile(rb"network is unreachable|\benetunreach\b|no route to host", re.IGNORECASE)),
    (
        "dns_error",
        re.compile(
            rb"temporary failure in name resolution|name or service not known|failed to lookup address|dns error|getaddrinfo",
            re.IGNORECASE,
        ),
    ),
    ("tls_error", re.compile(rb"\btls\b|\bssl\b|certificate|x509|handshake", re.IGNORECASE)),
    ("proxy_error", re.compile(rb"\bproxy\b|\b407\b|\b502\b|\b503\b", re.IGNORECASE)),
    ("http_status_4xx", re.compile(rb"\b40[0134]\b|\b422\b|\b429\b")),
    ("http_status_5xx", re.compile(rb"\b50[0234]\b")),
    (
        "auth_error",
        re.compile(
            rb"unauthorized|unauthenticated|invalid.{0,24}token|expired.{0,24}token|auth\.json|sign[- ]?in|api[_ ]?key|xai_api_key",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_missing_credentials",
        re.compile(
            rb"not authenticated|no api key|missing.{0,24}api[_ ]?key|set xai_api_key|run .{0,24}login|please sign[- ]?in|sign in to",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_token_invalid_or_expired",
        re.compile(
            rb"invalid.{0,24}(?:token|jwt)|expired.{0,24}(?:token|jwt)|(?:token|jwt).{0,24}(?:invalid|expired|decode failed|malformed|rejected)",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_store_parse_error",
        re.compile(
            rb"(?:parse|parsing|deserializ|invalid|malformed|corrupt).{0,48}auth\.json|auth\.json.{0,48}(?:parse|parsing|deserializ|invalid|malformed|corrupt|syntax)",
            re.IGNORECASE,
        ),
    ),
    ("unknown_flag", re.compile(rb"unexpected argument|unknown option|unrecognized (?:option|flag)|invalid option", re.IGNORECASE)),
    ("invalid_argument", re.compile(rb"invalid argument|invalid value|missing required|usage:", re.IGNORECASE)),
    ("json_or_toml_error", re.compile(rb"\bjson\b|\btoml\b|parse error|deserializ", re.IGNORECASE)),
    ("bwrap_error", re.compile(rb"bwrap:|bubblewrap", re.IGNORECASE)),
    ("timeout", re.compile(rb"timed? ?out|deadline exceeded", re.IGNORECASE)),
)
_ALLOWED_STDERR_CATEGORIES: frozenset[str] = frozenset(
    {name for name, _pat in _STDERR_CATEGORY_PATTERNS} | {"other_nonempty"}
)
_ALLOWED_OBSERVED_PATH_CATEGORIES: frozenset[str] = frozenset(
    {
        "post_chat_completions",
        "post_responses",
        "post_inference",
        "get_models",
        "get_settings",
        "get_other",
        "post_other",
        "other",
    }
)
_ALLOWED_DENIED_TARGET_CATEGORIES: frozenset[str] = frozenset(
    {"loopback", "ipv4_literal", "xai_grok_host", "other_host", "malformed"}
)
_ALLOWED_UNEXPECTED_SEAT_HOME_CATEGORIES: frozenset[str] = frozenset(
    {
        "symlink_dir",
        "unexpected_dir",
        "symlink_file",
        "nonempty_mask_stub",
        "unexpected_file",
        "unexpected_special",
        "unreadable_entry",
    }
)
_ALLOWED_FAILURE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "candidate_timeout",
        "offline_isolation_unavailable",
        "portable_proof_requires_ci_oidc",
        "transcript_authority_invalid",
        "transcript_binding_mismatch",
        "transcript_credential_writes",
        "transcript_denied_targets_nonempty",
        "transcript_digest_invalid",
        "transcript_digest_mismatch",
        "transcript_external_egress_attempted",
        "transcript_inference_nonce_unmatched",
        "transcript_inference_not_reached",
        "transcript_invalid",
        "transcript_mode_mismatch",
        "transcript_nonce_invalid",
        "transcript_nonce_unmatched",
        "transcript_nonzero_exit",
        "transcript_not_isolated",
        "transcript_not_passed",
        "transcript_observations_missing",
        "transcript_request_count_invalid",
        "transcript_schema_mismatch",
        "transcript_staged_modified",
    }
)
_IPV4_LITERAL_RE = re.compile(r"\A\d{1,3}(?:\.\d{1,3}){3}\Z", re.ASCII)

# In-jail loopback-to-Unix bridge executed inside ``bwrap --unshare-net``.
# Listens strictly on ``127.0.0.1:0`` inside the isolated network namespace, bridges
# every TCP connection to the host-side ``LoopbackOnlyProxy`` at ``/seat/proxy.sock``,
# and launches the candidate command with ``HTTPS_PROXY`` / ``HTTP_PROXY`` pointing to it.
_IN_JAIL_BRIDGE_SCRIPT = r"""
import os, select, socket, subprocess, sys, threading

sock_path = sys.argv[1]
cmd = sys.argv[2:]

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(32)
local_port = srv.getsockname()[1]
stop = threading.Event()

def relay(a, b):
    a.setblocking(False)
    b.setblocking(False)
    try:
        while not stop.is_set():
            r, _, x = select.select([a, b], [], [a, b], 0.2)
            if x:
                break
            for src in r:
                dst = b if src is a else a
                try:
                    data = src.recv(16384)
                except OSError:
                    return
                if not data:
                    return
                try:
                    dst.setblocking(True)
                    dst.settimeout(5.0)
                    dst.sendall(data)
                    dst.setblocking(False)
                except OSError:
                    return
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass

def handle(client):
    up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        up.settimeout(5.0)
        up.connect(sock_path)
    except OSError:
        try:
            client.close()
        except OSError:
            pass
        try:
            up.close()
        except OSError:
            pass
        return
    relay(client, up)

def accept_loop():
    srv.settimeout(0.2)
    while not stop.is_set():
        try:
            c, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=handle, args=(c,), daemon=True).start()

t = threading.Thread(target=accept_loop, daemon=True)
t.start()

env = dict(os.environ)
proxy_url = f"http://127.0.0.1:{local_port}"
env["HTTPS_PROXY"] = proxy_url
env["HTTP_PROXY"] = proxy_url
env["NO_PROXY"] = ""
try:
    proc = subprocess.run(cmd, env=env, check=False)
    rc = int(proc.returncode)
finally:
    stop.set()
    try:
        srv.close()
    except OSError:
        pass
    t.join(timeout=2.0)
sys.exit(rc)
"""


class OfflinePreflightError(ValueError):
    """Typed fail-closed error raised by offline loopback preflight."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class OfflinePreflightIdentity:
    arch: str
    policy_version: str
    policy_context_digest: str
    launch_digest: str
    argv_digest: str
    compatibility_digest: str


def _jcs_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(bytes(rfc8785.dumps(dict(payload)))).hexdigest()


def compute_policy_context_document() -> dict[str, Any]:
    """Binary-independent Grok jail policy document (no per-build binary_sha256)."""
    return {
        "schema": "grok_jail_policy_context.v1",
        "policy_version": POLICY_VERSION,
        "composition": _gjs.COMPOSITION,
        "home": _profile.SEAT_HOME,
        "seat_config": {
            "path": _gts.SEAT_CONFIG_RELATIVE,
            "sha256": _gts.SEAT_CONFIG_SHA256,
            "projection": _gjs.SEAT_CONFIG_PROJECTION,
        },
        "mounts": _gjs.mounts_document(),
        "protection_table": [list(row) for row in _profile.GROK_JAIL_POLICY_PROTECTION],
        "environment": {
            "allowed": _gjs._environment_names(),
            "forbidden_prefixes": list(_gts.FORBIDDEN_ENVIRONMENT_PREFIXES),
        },
        "managed_config": list(_gts.MANAGED_CONFIG_PATHS),
        "child_absent_policy": list(_gts.CHILD_ABSENT_POLICY_PATHS),
        "egress": {
            "allowlist_id": _profile.GROK_PROFILE.allowlist_id,
            "content_digest": _gts.egress_allowlist_digest(),
        },
    }


def compute_policy_context_digest() -> str:
    """Binary-independent RFC 8785 JCS SHA-256 of the running Grok jail policy."""
    return _jcs_sha256(compute_policy_context_document())


def compute_compatibility_digest(
    *,
    policy_version: str,
    policy_context_digest: str,
    launch_digest: str,
    argv_digest: str,
) -> str:
    """Cross-runtime compatibility digest binding jail policy, probe harness, extractor & verifier."""
    return _jcs_sha256(
        {
            "schema": "seat_qualification_compatibility.v1",
            "policy_version": policy_version,
            "policy_context_digest": policy_context_digest,
            "launch_digest": launch_digest,
            "argv_digest": argv_digest,
            "preflight_harness_version": PREFLIGHT_HARNESS_VERSION,
            "extractor_version": EXTRACTOR_VERSION,
            "verifier_version": VERIFIER_VERSION,
        }
    )


def compute_offline_preflight_identity(
    *,
    arch: str = "x86_64",
    launch_digest_override: str | None = None,
) -> OfflinePreflightIdentity:
    """Compute binary-independent expected launch & policy digests with zero prior receipts."""
    if not isinstance(arch, str) or not arch.strip():
        raise OfflinePreflightError("arch_invalid", "arch must be nonempty")
    policy_context_digest = compute_policy_context_digest()
    argv_digest = _gjs.staged_argv_digest()
    if launch_digest_override is not None:
        if not isinstance(launch_digest_override, str) or _HEX64_RE.fullmatch(launch_digest_override) is None:
            raise OfflinePreflightError("launch_digest_invalid", "launch_digest must be 64 lowercase hex")
        launch_digest = launch_digest_override
    else:
        launch_digest = _gjs.production_launch_digest(arch)
    compatibility_digest = compute_compatibility_digest(
        policy_version=POLICY_VERSION,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
    )
    return OfflinePreflightIdentity(
        arch=arch,
        policy_version=POLICY_VERSION,
        policy_context_digest=policy_context_digest,
        launch_digest=launch_digest,
        argv_digest=argv_digest,
        compatibility_digest=compatibility_digest,
    )


def open_and_hash_candidate_binary(
    binary_path: Path,
    *,
    require_root_owned: bool = False,
) -> tuple[int, str]:
    """Open candidate binary once via ``O_NOFOLLOW``, verify mode/ownership, and hash open FD.

    Caller owns the returned file descriptor and MUST close it in a ``finally`` block.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(os.fspath(binary_path), flags)
    except OSError as exc:
        raise OfflinePreflightError("candidate_binary_open_failed", str(exc)) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OfflinePreflightError("candidate_binary_not_regular", "candidate must be a regular file")
        if (st.st_mode & 0o111) == 0:
            raise OfflinePreflightError("candidate_binary_not_executable", "candidate must be executable")
        if (st.st_mode & 0o002) != 0:
            raise OfflinePreflightError("candidate_binary_world_writable", "candidate must not be world-writable")
        if require_root_owned:
            if st.st_uid != 0:
                raise OfflinePreflightError("candidate_binary_not_root_owned", f"uid={st.st_uid} != 0")
            if (st.st_mode & 0o022) != 0:
                raise OfflinePreflightError("candidate_binary_writable_non_root", "must not be group/world writable")
        hasher = hashlib.sha256()
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            hasher.update(chunk)
        os.lseek(fd, 0, os.SEEK_SET)
        return fd, hasher.hexdigest()
    except BaseException:
        os.close(fd)
        raise


def _materialize_verified_binary(binary_fd: int, expected_sha256: str, dest: Path) -> Path:
    """Copy verified bytes from the already-opened ``binary_fd`` to a private immutable file.

    Closes TOCTOU before mounting into ``bwrap --ro-bind ... /seat/bin/grok``.
    """
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(dest.parent, 0o700)
    os.lseek(binary_fd, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    out_fd = os.open(
        os.fspath(dest),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o500,
    )
    try:
        while True:
            chunk = os.read(binary_fd, 65536)
            if not chunk:
                break
            hasher.update(chunk)
            view = memoryview(chunk)
            written = 0
            while written < len(view):
                n = os.write(out_fd, view[written:])
                if n <= 0:
                    raise OSError("short write copying verified candidate binary")
                written += n
        os.fsync(out_fd)
    finally:
        os.close(out_fd)
    if hasher.hexdigest() != expected_sha256:
        raise OfflinePreflightError("candidate_binary_digest_drift", "open FD bytes changed while staging")
    os.chmod(dest, 0o555)
    return dest


def _extract_staged_inference_targets(config_bytes: bytes) -> tuple[tuple[str, int], ...]:
    """Derive exact ``(hostname, port)`` HTTPS inference endpoints from staged ``config.toml``."""
    try:
        parsed = tomllib.loads(config_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise OfflinePreflightError("staged_config_invalid", f"failed to parse staged config.toml: {exc}") from exc

    targets: set[tuple[str, int]] = set()
    models = parsed.get("model")
    if isinstance(models, Mapping):
        for entry in models.values():
            if not isinstance(entry, Mapping):
                continue
            raw_url = entry.get("base_url")
            if not isinstance(raw_url, str) or not raw_url.strip():
                continue
            url = urllib.parse.urlparse(raw_url.strip())
            if url.scheme.lower() != "https" or not url.hostname:
                raise OfflinePreflightError(
                    "staged_inference_endpoint_invalid",
                    f"staged base_url must be https with hostname: {raw_url!r}",
                )
            host = url.hostname.lower()
            if _DNS_HOSTNAME_RE.fullmatch(host) is None:
                raise OfflinePreflightError(
                    "staged_inference_endpoint_invalid",
                    f"staged inference hostname invalid for TLS SAN: {host!r}",
                )
            try:
                port = int(url.port) if url.port is not None else 443
            except ValueError as exc:
                raise OfflinePreflightError(
                    "staged_inference_endpoint_invalid",
                    f"staged inference port invalid in {raw_url!r}",
                ) from exc
            if port < 1 or port > 65535:
                raise OfflinePreflightError(
                    "staged_inference_endpoint_invalid",
                    f"staged inference port out of range: {port}",
                )
            targets.add((host, port))

    if not targets:
        raise OfflinePreflightError(
            "staged_inference_endpoint_missing",
            "staged config.toml declares no [model.*].base_url HTTPS inference endpoint",
        )
    return tuple(sorted(targets))


def _generate_ephemeral_loopback_pki(
    pki_dir: Path,
    *,
    inference_hosts: Sequence[str],
) -> tuple[Path, Path, Path]:
    """Generate run-scoped self-signed CA + loopback/inference-endpoint leaf certificate using ``openssl``."""
    normalized_hosts: list[str] = []
    for raw_host in inference_hosts:
        host = raw_host.strip().lower()
        if not host or _DNS_HOSTNAME_RE.fullmatch(host) is None:
            raise OfflinePreflightError("pki_san_invalid", f"invalid inference host for certificate SAN: {raw_host!r}")
        if host not in normalized_hosts:
            normalized_hosts.append(host)
    if not normalized_hosts:
        raise OfflinePreflightError("pki_san_missing", "at least one staged inference hostname is required")

    pki_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(pki_dir, 0o700)
    openssl = shutil.which("openssl")
    if not openssl:
        raise OfflinePreflightError("openssl_unavailable", "openssl binary required for ephemeral loopback CA")

    ca_key = pki_dir / "ca.key.pem"
    ca_cert = pki_dir / "egress-ca.pem"
    srv_key = pki_dir / "server.key.pem"
    srv_csr = pki_dir / "server.csr.pem"
    srv_cert = pki_dir / "server.cert.pem"
    ca_ext = pki_dir / "ca.ext"
    srv_ext = pki_dir / "server.ext"

    ca_ext.write_text(
        "[v3_ca]\n"
        "basicConstraints=critical,CA:TRUE,pathlen:0\n"
        "keyUsage=critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier=hash\n",
        encoding="utf-8",
    )
    san_entries = ["IP:127.0.0.1", "DNS:localhost"] + [
        f"DNS:{host}" for host in normalized_hosts if host != "localhost"
    ]
    srv_ext.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        f"subjectAltName={','.join(san_entries)}\n",
        encoding="utf-8",
    )

    def _run_openssl(args: Sequence[str]) -> None:
        proc = subprocess.run(
            [openssl, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise OfflinePreflightError("pki_generation_failed", proc.stderr.strip()[:240])

    _run_openssl(
        [
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-keyout",
            os.fspath(ca_key),
            "-out",
            os.fspath(ca_cert),
            "-days",
            "1",
            "-subj",
            "/CN=consiliency-offline-preflight-ca",
            "-extensions",
            "v3_ca",
            "-config",
            os.fspath(ca_ext),
        ]
    )
    os.chmod(ca_key, 0o600)
    os.chmod(ca_cert, 0o444)

    _run_openssl(
        [
            "req",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-keyout",
            os.fspath(srv_key),
            "-out",
            os.fspath(srv_csr),
            "-subj",
            f"/CN={normalized_hosts[0]}",
        ]
    )
    os.chmod(srv_key, 0o600)

    _run_openssl(
        [
            "x509",
            "-req",
            "-in",
            os.fspath(srv_csr),
            "-CA",
            os.fspath(ca_cert),
            "-CAkey",
            os.fspath(ca_key),
            "-CAcreateserial",
            "-out",
            os.fspath(srv_cert),
            "-days",
            "1",
            "-extfile",
            os.fspath(srv_ext),
        ]
    )
    os.chmod(srv_cert, 0o600)
    return ca_cert, srv_cert, srv_key


class LoopbackStubServer:
    """Run-scoped HTTPS stub bound strictly to ``127.0.0.1:<ephemeral_port>``."""

    def __init__(self, *, server_cert: Path, server_key: Path, run_nonce: str) -> None:
        self._run_nonce = run_nonce
        self._lock = threading.Lock()
        self._inference_request_reached = False
        self._inference_nonce_matched = False
        self._settings_requested = False
        self._models_requested = False
        self._nonce_matched = False
        self._observed_paths: list[str] = []
        self._request_count = 0

        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _record(self, method: str, body: bytes) -> None:
                path = self.path.split("?", 1)[0]
                hdr_nonce = self.headers.get("X-Preflight-Run-Nonce", "")
                nonce_ok = (
                    hdr_nonce == parent._run_nonce
                    or parent._run_nonce.encode("utf-8") in body
                    or parent._run_nonce in self.path
                )
                with parent._lock:
                    parent._request_count += 1
                    if len(parent._observed_paths) < 64:
                        parent._observed_paths.append(f"{method} {path}")
                    if nonce_ok:
                        parent._nonce_matched = True
                    if method == "GET" and path in ("/v1/models", "/models"):
                        parent._models_requested = True
                    elif method == "GET" and path in ("/v1/settings", "/settings"):
                        parent._settings_requested = True
                    elif method == "POST" and path in (
                        "/v1/chat/completions",
                        "/v1/responses",
                        "/v1/inference",
                    ):
                        parent._inference_request_reached = True
                        if nonce_ok:
                            parent._inference_nonce_matched = True

            def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
                raw = json.dumps(payload, sort_keys=True, allow_nan=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _send_chat_completions_sse(self) -> None:
                delta_chunk = json.dumps(
                    {
                        "id": "chatcmpl-offline-preflight",
                        "object": "chat.completion.chunk",
                        "run_nonce": parent._run_nonce,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": f"ok:{parent._run_nonce}"},
                                "finish_reason": None,
                            }
                        ],
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                stop_chunk = json.dumps(
                    {
                        "id": "chatcmpl-offline-preflight",
                        "object": "chat.completion.chunk",
                        "run_nonce": parent._run_nonce,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                raw = f"data: {delta_chunk}\n\ndata: {stop_chunk}\n\ndata: [DONE]\n\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._record("GET", b"")
                path = self.path.split("?", 1)[0]
                if path in ("/v1/models", "/models"):
                    self._send_json(200, {"data": [{"id": "grok-offline-stub"}], "run_nonce": parent._run_nonce})
                elif path in ("/v1/settings", "/settings"):
                    self._send_json(200, {"offline_preflight": True, "run_nonce": parent._run_nonce})
                else:
                    self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                if length < 0 or length > 1_048_576:
                    self._send_json(413, {"error": "payload_too_large"})
                    return
                body = self.rfile.read(length) if length > 0 else b""
                self._record("POST", body)
                path = self.path.split("?", 1)[0]
                if _wants_chat_completions_sse(path, body):
                    self._send_chat_completions_sse()
                    return
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-offline-preflight",
                        "object": "chat.completion",
                        "run_nonce": parent._run_nonce,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": f"ok:{parent._run_nonce}"},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=os.fspath(server_cert), keyfile=os.fspath(server_key))
        self._server.socket = ctx.wrap_socket(self._server.socket, server_side=True)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)

    def observations(self) -> dict[str, Any]:
        with self._lock:
            return {
                "inference_request_reached": self._inference_request_reached,
                "inference_nonce_matched": self._inference_nonce_matched,
                "settings_requested": self._settings_requested,
                "models_requested": self._models_requested,
                "nonce_matched": self._nonce_matched,
                "request_count": self._request_count,
                "observed_paths": list(self._observed_paths),
            }


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {token}")


def _wants_chat_completions_sse(path: str, body: bytes) -> bool:
    """Return True only for ``/v1/chat/completions`` strict RFC 8259 JSON object bodies with literal ``"stream": true``."""
    if path != "/v1/chat/completions" or not body:
        return False
    try:
        parsed = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(parsed, dict) and parsed.get("stream") is True


def _parse_connect_authority(authority: str) -> tuple[str, int] | None:
    if not authority or "@" in authority or "/" in authority or " " in authority:
        return None
    if authority.startswith("["):
        return None  # Reject IPv6 literals — only explicit IPv4 loopback or allowlisted Grok host.
    if ":" not in authority:
        return None
    host, port_s = authority.rsplit(":", 1)
    host = host.strip().lower()
    if not host or not port_s or not port_s.isascii() or not port_s.isdigit() or len(port_s) > 5:
        return None
    port = int(port_s)
    if port < 1 or port > 65535:
        return None
    return host, port


class LoopbackOnlyProxy:
    """Non-routable loopback-only HTTP CONNECT proxy (zero DNS resolution, zero external dial).

    Accepts connections over a private host-side ``AF_UNIX`` socket (bridged into the
    candidate's ``bwrap --unshare-net`` jail) and optionally on ``127.0.0.1:0``.
    """

    def __init__(
        self,
        *,
        stub_port: int,
        allowed_inference_targets: Sequence[tuple[str, int]],
        unix_socket_path: Path | None = None,
    ) -> None:
        self._stub_port = int(stub_port)
        self._allowed_inference_targets: frozenset[tuple[str, int]] = frozenset(
            (str(host).strip().lower(), int(port)) for host, port in allowed_inference_targets
        )
        self._lock = threading.Lock()
        self._external_egress_attempted = False
        self._denied_targets: list[str] = []
        self._allowed_tunnels = 0
        self._stop_event = threading.Event()
        self._listeners: list[socket.socket] = []
        self._threads: list[threading.Thread] = []

        self._tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._tcp_sock.bind(("127.0.0.1", 0))
        self._tcp_sock.listen(16)
        self._tcp_sock.settimeout(0.2)
        self.port = int(self._tcp_sock.getsockname()[1])
        self._listeners.append(self._tcp_sock)

        self.unix_socket_path = unix_socket_path
        if unix_socket_path is not None:
            unix_socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(unix_socket_path.parent, 0o700)
            if unix_socket_path.exists():
                unix_socket_path.unlink()
            unix_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            unix_sock.bind(os.fspath(unix_socket_path))
            os.chmod(unix_socket_path, 0o600)
            unix_sock.listen(16)
            unix_sock.settimeout(0.2)
            self._listeners.append(unix_sock)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        for sock in self._listeners:
            t = threading.Thread(target=self._accept_loop, args=(sock,), daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop_event.set()
        for sock in self._listeners:
            try:
                sock.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(timeout=5.0)
        if self.unix_socket_path is not None:
            try:
                self.unix_socket_path.unlink()
            except OSError:
                pass

    def _record_denied(self, target: str) -> None:
        with self._lock:
            self._external_egress_attempted = True
            if len(self._denied_targets) < 32:
                self._denied_targets.append(target)

    def _is_target_allowed(self, host: str, port: int) -> bool:
        if (host, port) in self._allowed_inference_targets:
            return True
        if host in _LOOPBACK_CONNECT_HOSTS:
            return port == self._stub_port
        return False

    def _accept_loop(self, listener: socket.socket) -> None:
        while not self._stop_event.is_set():
            try:
                client, _addr = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(client,), daemon=True)
            t.start()

    def _handle_client(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            client.settimeout(5.0)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 8192:
                chunk = client.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="replace")
            first_line = head.split("\r\n", 1)[0]
            parts = first_line.split(" ")
            if len(parts) < 2:
                self._record_denied("malformed_request")
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            method, target = parts[0].upper(), parts[1]
            if method != "CONNECT":
                self._record_denied(f"{method}:{target[:120]}")
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            parsed = _parse_connect_authority(target)
            if parsed is None or not self._is_target_allowed(parsed[0], parsed[1]):
                self._record_denied(target[:120])
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return

            # Dial numeric IPv4 loopback stub ONLY — zero DNS lookup, zero external routing.
            upstream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            upstream.settimeout(5.0)
            upstream.connect(("127.0.0.1", self._stub_port))
            peer_ip, peer_port = upstream.getpeername()
            if peer_ip != "127.0.0.1" or peer_port != self._stub_port:
                self._record_denied(f"peer_mismatch:{peer_ip}:{peer_port}")
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return

            with self._lock:
                self._allowed_tunnels += 1
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")

            extra = buf.split(b"\r\n\r\n", 1)[1]
            if extra:
                upstream.sendall(extra)

            self._relay(client, upstream)
        except OSError:
            pass
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass
            try:
                client.close()
            except OSError:
                pass

    def _relay(self, a: socket.socket, b: socket.socket) -> None:
        a.setblocking(False)
        b.setblocking(False)
        sockets = [a, b]
        deadline = time.monotonic() + 30.0
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            try:
                readable, _, exceptional = select.select(sockets, [], sockets, 0.2)
            except OSError:
                break
            if exceptional:
                break
            for src in readable:
                dst = b if src is a else a
                try:
                    data = src.recv(16384)
                except OSError:
                    return
                if not data:
                    return
                try:
                    dst.setblocking(True)
                    dst.settimeout(5.0)
                    dst.sendall(data)
                    dst.setblocking(False)
                except OSError:
                    return

    def observations(self) -> dict[str, Any]:
        with self._lock:
            return {
                "external_egress_attempted": self._external_egress_attempted,
                "denied_targets": list(self._denied_targets),
                "allowed_tunnels": self._allowed_tunnels,
            }


def _snapshot_tree(root: Path) -> list[tuple[str, str, int, str]]:
    """Deterministic manifest of (relpath, kind, mode, sha256_or_empty) under ``root``."""
    entries: list[tuple[str, str, int, str]] = []
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        base_path = Path(base)
        for name in dirs:
            p = base_path / name
            st = os.lstat(p)
            kind = "symlink" if stat.S_ISLNK(st.st_mode) else "dir"
            entries.append((p.relative_to(root).as_posix(), kind, stat.S_IMODE(st.st_mode), ""))
        for name in files:
            p = base_path / name
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                entries.append((p.relative_to(root).as_posix(), "symlink", stat.S_IMODE(st.st_mode), os.readlink(p)))
            elif stat.S_ISREG(st.st_mode):
                digest = hashlib.sha256(p.read_bytes()).hexdigest()
                entries.append((p.relative_to(root).as_posix(), "file", stat.S_IMODE(st.st_mode), digest))
            else:
                entries.append((p.relative_to(root).as_posix(), "other", stat.S_IMODE(st.st_mode), ""))
    return entries


def _as_raw_bytes(payload: bytes | str | None) -> bytes:
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8", errors="replace")
    return b""


def _classify_stderr_bytes(raw: bytes) -> list[str]:
    if not raw:
        return []
    sample = raw[:_STDERR_CLASSIFY_SCAN_BYTES]
    cats = [name for name, pat in _STDERR_CATEGORY_PATTERNS if pat.search(sample) is not None]
    if not cats:
        return ["other_nonempty"]
    return sorted(cats)


def _classify_observed_paths(paths: Any) -> tuple[int | str, list[str]]:
    if not isinstance(paths, list):
        return "invalid", []
    cats: set[str] = set()
    for item in paths[:_LIST_CLASSIFY_SCAN_LIMIT]:
        if not isinstance(item, str):
            cats.add("other")
            continue
        if item == "POST /v1/chat/completions":
            cats.add("post_chat_completions")
        elif item == "POST /v1/responses":
            cats.add("post_responses")
        elif item == "POST /v1/inference":
            cats.add("post_inference")
        elif item in ("GET /v1/models", "GET /models"):
            cats.add("get_models")
        elif item in ("GET /v1/settings", "GET /settings"):
            cats.add("get_settings")
        elif item.startswith("GET "):
            cats.add("get_other")
        elif item.startswith("POST "):
            cats.add("post_other")
        else:
            cats.add("other")
    return len(paths), sorted(cats)


def _classify_denied_targets(targets: Any) -> tuple[int | str, list[str]]:
    if not isinstance(targets, list):
        return "invalid", []
    cats: set[str] = set()
    for item in targets[:_LIST_CLASSIFY_SCAN_LIMIT]:
        if not isinstance(item, str):
            cats.add("malformed")
            continue
        parsed = _parse_connect_authority(item)
        if parsed is None:
            cats.add("malformed")
            continue
        host, _port = parsed
        if host in _LOOPBACK_CONNECT_HOSTS:
            cats.add("loopback")
        elif _IPV4_LITERAL_RE.fullmatch(host) is not None:
            cats.add("ipv4_literal")
        elif host == "grok.com" or host.endswith(".grok.com") or host == "x.ai" or host.endswith(".x.ai"):
            cats.add("xai_grok_host")
        else:
            cats.add("other_host")
    return len(targets), sorted(cats)


def _strict_bool_or_invalid(val: Any, *, allow_none: bool = False) -> bool | str | None:
    if allow_none and val is None:
        return None
    if val is True or val is False:
        return val
    return "invalid"


def _strict_int_or_invalid(
    val: Any,
    *,
    min_value: int = 0,
    max_value: int = _MAX_DIAGNOSTIC_INT_ABS,
    allow_none: bool = False,
) -> int | str | None:
    if allow_none and val is None:
        return None
    if type(val) is int and min_value <= val <= max_value:
        return val
    return "invalid"


def _format_failed_observations(obs: Mapping[str, Any]) -> str:
    """Render a strictly bounded, candidate-text-free summary of ``observations``."""

    def _fmt_bool(key: str) -> str:
        val = obs.get(key)
        if val is True:
            return "true"
        if val is False:
            return "false"
        return "invalid"

    def _fmt_int(key: str, *, min_value: int = 0, max_value: int = _MAX_DIAGNOSTIC_INT_ABS) -> str:
        proj = _strict_int_or_invalid(obs.get(key), min_value=min_value, max_value=max_value)
        return str(proj) if type(proj) is int else "invalid"

    def _fmt_list_count(key: str) -> str:
        val = obs.get(key)
        return str(len(val)) if isinstance(val, list) else "invalid"

    parts = (
        f"exit_code={_fmt_int('exit_code', min_value=_EXIT_CODE_MIN, max_value=_EXIT_CODE_MAX)}",
        f"network_isolated={_fmt_bool('network_isolated')}",
        f"bwrap_jailed={_fmt_bool('bwrap_jailed')}",
        f"allowed_tunnels={_fmt_int('allowed_tunnels')}",
        f"request_count={_fmt_int('request_count')}",
        f"inference_request_reached={_fmt_bool('inference_request_reached')}",
        f"inference_nonce_matched={_fmt_bool('inference_nonce_matched')}",
        f"nonce_matched={_fmt_bool('nonce_matched')}",
        f"settings_requested={_fmt_bool('settings_requested')}",
        f"models_requested={_fmt_bool('models_requested')}",
        f"external_egress_attempted={_fmt_bool('external_egress_attempted')}",
        f"denied_targets_count={_fmt_list_count('denied_targets')}",
        f"observed_paths_count={_fmt_list_count('observed_paths')}",
        f"staged_unchanged={_fmt_bool('staged_unchanged')}",
        f"credential_shaped_writes={_fmt_bool('credential_shaped_writes')}",
    )
    return ", ".join(parts)


def build_offline_preflight_failure_report(
    *,
    release_version: str,
    arch: str,
    observations: Mapping[str, Any] | None = None,
    diagnostics: Mapping[str, Any] | None = None,
    error_code: str = "transcript_not_passed",
    max_bytes: int = OFFLINE_PREFLIGHT_FAILURE_REPORT_MAX_BYTES,
) -> str:
    """Build a bounded, sanitized JSON failure report containing zero secrets or raw candidate text.

    Only fixed labels, strict scalar counts/booleans, and allowlisted diagnostic categories are
    included; ``run_nonce``, dummy tokens, raw stdout/stderr, raw paths, raw target hostnames,
    and raw unexpected filenames are never emitted. Reserves 1 byte for a trailing newline so
    ``(report + "\\n").encode("utf-8")`` stays within ``max_bytes`` when ``max_bytes >= 3``.
    """
    safe_version = (
        release_version
        if isinstance(release_version, str) and _SEMVER_RE.fullmatch(release_version) is not None
        else "invalid"
    )
    safe_arch = arch if isinstance(arch, str) and arch in _gjs.ARCHES else "invalid"
    safe_code = error_code if isinstance(error_code, str) and error_code in _ALLOWED_FAILURE_ERROR_CODES else "unknown_error"

    def _filter_allowlist(raw_val: Any, allowed: frozenset[str]) -> list[str]:
        if not isinstance(raw_val, list):
            return []
        return sorted({item for item in raw_val[:_LIST_CLASSIFY_SCAN_LIMIT] if isinstance(item, str) and item in allowed})

    obs_proj: dict[str, Any] | None = None
    if isinstance(observations, Mapping):
        obs_paths_count, obs_paths_cats = _classify_observed_paths(observations.get("observed_paths"))
        denied_count, denied_cats = _classify_denied_targets(observations.get("denied_targets"))
        obs_proj = {
            "exit_code": _strict_int_or_invalid(
                observations.get("exit_code"),
                min_value=_EXIT_CODE_MIN,
                max_value=_EXIT_CODE_MAX,
            ),
            "network_isolated": _strict_bool_or_invalid(observations.get("network_isolated")),
            "bwrap_jailed": _strict_bool_or_invalid(observations.get("bwrap_jailed")),
            "allowed_tunnels": _strict_int_or_invalid(observations.get("allowed_tunnels")),
            "request_count": _strict_int_or_invalid(observations.get("request_count")),
            "inference_request_reached": _strict_bool_or_invalid(observations.get("inference_request_reached")),
            "inference_nonce_matched": _strict_bool_or_invalid(observations.get("inference_nonce_matched")),
            "nonce_matched": _strict_bool_or_invalid(observations.get("nonce_matched")),
            "settings_requested": _strict_bool_or_invalid(observations.get("settings_requested")),
            "models_requested": _strict_bool_or_invalid(observations.get("models_requested")),
            "external_egress_attempted": _strict_bool_or_invalid(observations.get("external_egress_attempted")),
            "denied_targets_count": denied_count,
            "denied_target_categories": denied_cats,
            "observed_paths_count": obs_paths_count,
            "observed_path_categories": obs_paths_cats,
            "staged_unchanged": _strict_bool_or_invalid(observations.get("staged_unchanged")),
            "credential_shaped_writes": _strict_bool_or_invalid(observations.get("credential_shaped_writes")),
        }

    diag_proj: dict[str, Any] = {}
    if isinstance(diagnostics, Mapping):
        diag_proj = {
            "timed_out": _strict_bool_or_invalid(diagnostics.get("timed_out")),
            "stdout_bytes": _strict_int_or_invalid(diagnostics.get("stdout_bytes")),
            "stderr_bytes": _strict_int_or_invalid(diagnostics.get("stderr_bytes")),
            "stderr_categories": _filter_allowlist(diagnostics.get("stderr_categories"), _ALLOWED_STDERR_CATEGORIES),
            "staged_config_unchanged": _strict_bool_or_invalid(
                diagnostics.get("staged_config_unchanged"), allow_none=True
            ),
            "staged_masks_unchanged": _strict_bool_or_invalid(
                diagnostics.get("staged_masks_unchanged"), allow_none=True
            ),
            "staged_ca_unchanged": _strict_bool_or_invalid(
                diagnostics.get("staged_ca_unchanged"), allow_none=True
            ),
            "writable_layout_clean": _strict_bool_or_invalid(
                diagnostics.get("writable_layout_clean"), allow_none=True
            ),
            "unexpected_seat_home_count": _strict_int_or_invalid(
                diagnostics.get("unexpected_seat_home_count"), allow_none=True
            ),
            "unexpected_seat_home_categories": _filter_allowlist(
                diagnostics.get("unexpected_seat_home_categories"),
                _ALLOWED_UNEXPECTED_SEAT_HOME_CATEGORIES,
            ),
            "observed_paths_count": _strict_int_or_invalid(
                diagnostics.get("observed_paths_count"), allow_none=True
            ),
            "observed_path_categories": _filter_allowlist(
                diagnostics.get("observed_path_categories"),
                _ALLOWED_OBSERVED_PATH_CATEGORIES,
            ),
            "denied_targets_count": _strict_int_or_invalid(
                diagnostics.get("denied_targets_count"), allow_none=True
            ),
            "denied_target_categories": _filter_allowlist(
                diagnostics.get("denied_target_categories"),
                _ALLOWED_DENIED_TARGET_CATEGORIES,
            ),
            "allowed_tunnels": _strict_int_or_invalid(diagnostics.get("allowed_tunnels"), allow_none=True),
            "request_count": _strict_int_or_invalid(diagnostics.get("request_count"), allow_none=True),
            "exit_code": _strict_int_or_invalid(
                diagnostics.get("exit_code"),
                min_value=_EXIT_CODE_MIN,
                max_value=_EXIT_CODE_MAX,
                allow_none=True,
            ),
        }

    payload: dict[str, Any] = {
        "schema": OFFLINE_PREFLIGHT_FAILURE_REPORT_SCHEMA,
        "vendor": "grok",
        "release_version": safe_version,
        "arch": safe_arch,
        "error_code": safe_code,
        "observations": obs_proj,
        "diagnostics": diag_proj,
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    cap = max(int(max_bytes), 3)
    # Reserve 1 byte so a caller appending a trailing "\n" stays within ``max_bytes``.
    json_cap = cap - 1
    if len(serialized.encode("utf-8")) <= json_cap:
        return serialized

    compact: dict[str, Any] = {
        "schema": OFFLINE_PREFLIGHT_FAILURE_REPORT_SCHEMA,
        "error_code": safe_code,
        "release_version": safe_version,
        "arch": safe_arch,
        "truncated": True,
    }
    compact_json = json.dumps(compact, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if len(compact_json.encode("utf-8")) <= json_cap:
        return compact_json
    return "{}"


def _b64url_nopad(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _build_synthetic_offline_auth_entry(
    dummy_token: str,
    *,
    now_epoch: float | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a fabricated offline-only Grok sign-in ``auth.json`` document.

    Uses a 3-part base64url JWT-shaped fabricated bearer (with ``alg="RS256"`` rather than
    ``"none"``), explicit ``auth_mode="oidc"``, aware RFC 3339 UTC ``create_time`` /
    ``expires_at`` timestamps, synthetic OIDC metadata (``oidc_issuer``, ``oidc_client_id``,
    ``coding_data_retention_opt_out``), and a synthetic ``user_id`` under
    ``seat_grok_credential.SIGN_IN_SCOPE``. Contains zero real credentials; acceptance by a
    vendor binary is verified only by passing hosted offline qualification.
    """
    now_s = int(time.time() if now_epoch is None else now_epoch)
    exp_s = now_s + 3600
    create_time = _dt.datetime.fromtimestamp(now_s, tz=_dt.timezone.utc).isoformat().replace("+00:00", "Z")
    expires_at = _dt.datetime.fromtimestamp(exp_s, tz=_dt.timezone.utc).isoformat().replace("+00:00", "Z")
    header = _b64url_nopad(
        json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    payload = _b64url_nopad(
        json.dumps(
            {
                "exp": exp_s,
                "iat": now_s,
                "jti": dummy_token,
                "sub": "offline-preflight-dummy",
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    )
    sig = _b64url_nopad(hashlib.sha256(dummy_token.encode("utf-8")).digest())
    fabricated_bearer = f"{header}.{payload}.{sig}"
    auth_doc: dict[str, Any] = {
        _cred.SIGN_IN_SCOPE: {
            "key": fabricated_bearer,
            "auth_mode": "oidc",
            "create_time": create_time,
            "expires_at": expires_at,
            "user_id": "offline-preflight-dummy-user",
            "oidc_issuer": "https://auth.x.ai",
            "oidc_client_id": "grok-build",
            "coding_data_retention_opt_out": True,
        }
    }
    return fabricated_bearer, auth_doc


def _inspect_writable_mounts(
    seat_home: Path,
    dummy_token: bytes,
    *,
    extra_markers: Sequence[bytes] = (),
    unexpected_categories_out: set[str] | None = None,
    unexpected_count_out: list[int] | None = None,
) -> tuple[bool, bool]:
    """Verify host-visible writable mounts contain ONLY expected lock files and zero credential writes.

    Returns ``(writable_layout_clean, credential_shaped_writes)``.
    """
    allowed_files = {f"{_profile.HOST_GROK_WRITABLE_DIRNAME}/{name}" for name in _profile.WRITABLE_LOCKS}
    # Account for read-only mountpoint stubs created by bwrap inside seat-home when binding
    # `.grok`, home masks, and `.config/grove`.
    allowed_dirs = {
        _profile.HOST_GROK_WRITABLE_DIRNAME,
        ".grok",
        ".claude",
        ".cursor",
        ".agents",
        ".config",
        ".config/grove",
    }
    allowed_empty_stubs = {".claude.json", ".mcp.json"}
    layout_clean = True
    credential_writes = False
    unexpected_count = 0
    markers = (*_CREDENTIAL_MARKERS, dummy_token, *(m for m in extra_markers if m))

    def _record_unexpected(category: str, *, count_entry: bool = True) -> None:
        nonlocal layout_clean, unexpected_count
        layout_clean = False
        if count_entry:
            unexpected_count += 1
        if unexpected_categories_out is not None:
            unexpected_categories_out.add(category)

    for base, dirs, files in os.walk(seat_home, followlinks=False):
        base_path = Path(base)
        for name in dirs:
            p = base_path / name
            rel = p.relative_to(seat_home).as_posix()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                _record_unexpected("symlink_dir")
            elif rel not in allowed_dirs:
                _record_unexpected("unexpected_dir")
        for name in files:
            p = base_path / name
            rel = p.relative_to(seat_home).as_posix()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                _record_unexpected("symlink_file")
                continue
            if rel in allowed_empty_stubs:
                if not stat.S_ISREG(st.st_mode) or st.st_size != 0:
                    _record_unexpected("nonempty_mask_stub")
                continue
            entry_flagged = False
            if rel not in allowed_files:
                _record_unexpected("unexpected_file" if stat.S_ISREG(st.st_mode) else "unexpected_special")
                entry_flagged = True
            if stat.S_ISREG(st.st_mode):
                try:
                    raw = p.read_bytes()
                except OSError:
                    _record_unexpected("unreadable_entry", count_entry=not entry_flagged)
                    continue
                if any(marker in raw for marker in markers):
                    credential_writes = True
    if unexpected_count_out is not None:
        unexpected_count_out.clear()
        unexpected_count_out.append(unexpected_count)
    return layout_clean, credential_writes


def _stage_offline_preflight_tree(
    review_dir: Path,
    *,
    config_bytes: bytes,
    ca_cert_src: Path,
    dummy_token: str,
    auth_doc: Mapping[str, Any] | None = None,
) -> tuple[Path, Path, Path, Path]:
    """Stage read-only ``grok-config/``, ``grok-masks/``, ``egress-ca.pem`` & ``seat-home/.grok-rw/``."""
    review_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(review_dir, 0o700)

    grok_config = review_dir / _profile.HOST_GROK_CONFIG_DIRNAME
    grok_masks = review_dir / _profile.HOST_GROK_MASKS_DIRNAME
    egress_ca = review_dir / "egress-ca.pem"
    seat_home = review_dir / "seat-home"
    grok_rw = seat_home / _profile.HOST_GROK_WRITABLE_DIRNAME

    grok_config.mkdir(mode=0o700)
    os.chmod(grok_config, 0o700)
    (grok_config / "config.toml").write_bytes(config_bytes)
    os.chmod(grok_config / "config.toml", 0o444)

    if auth_doc is None:
        _, staged_auth_doc = _build_synthetic_offline_auth_entry(dummy_token)
    else:
        staged_auth_doc = dict(auth_doc)
    dummy_auth = json.dumps(
        staged_auth_doc,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    (grok_config / "auth.json").write_bytes(dummy_auth)
    os.chmod(grok_config / "auth.json", 0o400)
    (grok_config / "agent_id").write_text("00000000-0000-4000-8000-000000000000\n", encoding="utf-8")
    os.chmod(grok_config / "agent_id", 0o400)

    # Pre-create empty dirs/files inside grok-config so bwrap can overlay tmpfs & lock binds on ro-bind.
    for tmpfs_name in _profile.WRITABLE_TMPFS:
        d = grok_config / tmpfs_name
        d.mkdir(mode=0o555)
        os.chmod(d, 0o555)
    for lock_name in _profile.WRITABLE_LOCKS:
        f = grok_config / lock_name
        f.write_bytes(b"")
        os.chmod(f, 0o444)

    grok_masks.mkdir(mode=0o700)
    os.chmod(grok_masks, 0o700)
    (grok_masks / _profile.MASK_FILE).write_bytes(b"")
    os.chmod(grok_masks / _profile.MASK_FILE, 0o444)
    (grok_masks / _profile.MASK_DIRECTORY).mkdir(mode=0o555)
    os.chmod(grok_masks / _profile.MASK_DIRECTORY, 0o555)

    egress_ca.write_bytes(ca_cert_src.read_bytes())
    os.chmod(egress_ca, 0o444)

    seat_home.mkdir(mode=0o700)
    os.chmod(seat_home, 0o700)
    grok_rw.mkdir(mode=0o700)
    os.chmod(grok_rw, 0o700)
    for lock_name in _profile.WRITABLE_LOCKS:
        lock_file = grok_rw / lock_name
        lock_file.write_bytes(b"")
        os.chmod(lock_file, 0o600)

    return grok_config, grok_masks, egress_ca, seat_home


def _build_bwrap_offline_argv(
    *,
    bwrap_bin: str,
    python_bin: str,
    verified_bin: Path,
    grok_config: Path,
    grok_masks: Path,
    egress_ca: Path,
    seat_home: Path,
    proxy_sock: Path,
    candidate_args: Sequence[str],
) -> list[str]:
    """Build a ``bwrap --unshare-net`` argv enforcing zero external network & read-only staged mounts."""
    argv: list[str] = [
        bwrap_bin,
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
    ]
    for sys_dir in ("/usr", "/bin", "/lib", "/lib64", "/sbin"):
        if Path(sys_dir).exists():
            argv.extend(["--ro-bind", sys_dir, sys_dir])

    # Mount minimal /etc entries needed by TLS/glibc without host /etc/resolv.conf or /etc/grok.
    for etc_entry in ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/ssl"):
        if Path(etc_entry).exists():
            argv.extend(["--ro-bind", etc_entry, etc_entry])

    # Seat home + exact Grok read-only config/mask projection + writable lock files + tmpfs logs/sessions.
    argv.extend(["--bind", os.fspath(seat_home), _profile.SEAT_HOME])
    argv.extend(["--ro-bind", os.fspath(grok_config), _profile.SEAT_GROK_DOTDIR])
    for tmpfs_name in _profile.WRITABLE_TMPFS:
        argv.extend(["--perms", "1777", "--tmpfs", f"{_profile.SEAT_GROK_DOTDIR}/{tmpfs_name}"])
    for lock_name in _profile.WRITABLE_LOCKS:
        argv.extend(
            [
                "--bind",
                os.fspath(seat_home / _profile.HOST_GROK_WRITABLE_DIRNAME / lock_name),
                f"{_profile.SEAT_GROK_DOTDIR}/{lock_name}",
            ]
        )
    argv.extend(["--ro-bind", os.fspath(egress_ca), _profile.SEAT_EGRESS_CA])

    for rel_path, treatment in _profile.HOME_MASKS:
        src = grok_masks / (_profile.MASK_FILE if treatment == _profile.MASKED_FILE else _profile.MASK_DIRECTORY)
        argv.extend(["--ro-bind", os.fspath(src), f"{_profile.SEAT_HOME}/{rel_path}"])

    # Mount read-only empty /seat/tree + production tree masks (matching --cwd /seat/tree).
    argv.extend(["--tmpfs", _profile.SEAT_TREE])
    for rel_path, treatment in _profile.TREE_MASKS:
        src = grok_masks / (_profile.MASK_FILE if treatment == _profile.MASKED_FILE else _profile.MASK_DIRECTORY)
        argv.extend(["--ro-bind", os.fspath(src), f"{_profile.SEAT_TREE}/{rel_path}"])
    argv.extend(["--remount-ro", _profile.SEAT_TREE])

    argv.extend(["--ro-bind", os.fspath(verified_bin), "/seat/bin/grok"])
    argv.extend(["--bind", os.fspath(proxy_sock), "/seat/proxy.sock"])
    argv.extend(["--chdir", _profile.SEAT_HOME])
    argv.extend(["--", python_bin, "-c", _IN_JAIL_BRIDGE_SCRIPT, "/seat/proxy.sock", "/seat/bin/grok", *candidate_args])
    return argv


def _jailed_candidate_executor(
    *,
    verified_bin: Path,
    grok_config: Path,
    grok_masks: Path,
    egress_ca: Path,
    seat_home: Path,
    proxy_sock: Path,
    env: Mapping[str, str],
    candidate_args: Sequence[str],
    prompt_bytes: bytes,
    timeout_s: float,
    diag_out: dict[str, Any] | None = None,
) -> tuple[int, bool, bool]:
    """Execute the verified candidate inside ``bwrap --unshare-net``.

    Fails closed if ``bwrap`` or ``/usr/bin/python3`` is unavailable (never falls back to
    an unjailed host process). Returns ``(exit_code, network_isolated, bwrap_jailed)``.
    """
    bwrap_bin = shutil.which("bwrap")
    if not bwrap_bin:
        raise OfflinePreflightError("offline_isolation_unavailable", "bwrap binary is required for offline preflight")
    python_bin = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else shutil.which("python3")
    if not python_bin:
        raise OfflinePreflightError("offline_isolation_unavailable", "python3 required for in-jail loopback bridge")

    argv = _build_bwrap_offline_argv(
        bwrap_bin=bwrap_bin,
        python_bin=python_bin,
        verified_bin=verified_bin,
        grok_config=grok_config,
        grok_masks=grok_masks,
        egress_ca=egress_ca,
        seat_home=seat_home,
        proxy_sock=proxy_sock,
        candidate_args=candidate_args,
    )
    try:
        proc = subprocess.run(
            argv,
            input=prompt_bytes,
            env=env,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        if diag_out is not None:
            stdout_raw = _as_raw_bytes(exc.stdout)
            stderr_raw = _as_raw_bytes(exc.stderr)
            diag_out.update(
                {
                    "timed_out": True,
                    "stdout_bytes": len(stdout_raw),
                    "stderr_bytes": len(stderr_raw),
                    "stderr_categories": _classify_stderr_bytes(stderr_raw),
                }
            )
        raise
    if diag_out is not None:
        stdout_raw = _as_raw_bytes(proc.stdout)
        stderr_raw = _as_raw_bytes(proc.stderr)
        diag_out.update(
            {
                "timed_out": False,
                "stdout_bytes": len(stdout_raw),
                "stderr_bytes": len(stderr_raw),
                "stderr_categories": _classify_stderr_bytes(stderr_raw),
            }
        )
    return int(proc.returncode), True, True


def run_offline_preflight(
    *,
    binary_path: Path,
    release_version: str,
    arch: str = "x86_64",
    execution_authority: str = EXECUTION_AUTHORITY_LOCAL_SANITY,
    require_root_owned: bool = False,
    launch_digest_override: str | None = None,
    candidate_args: Sequence[str] = (),
    executor: Callable[[Path, Mapping[str, str], Path, float], tuple[int, bool, bool]] | None = None,
    timeout_s: float = 60.0,
    diagnostic_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run isolated ``mode="offline_preflight"`` and emit canonical ``grok_jail_preflight.v1``."""
    if not isinstance(release_version, str) or _SEMVER_RE.fullmatch(release_version) is None:
        raise OfflinePreflightError("release_version_invalid", f"non-canonical version {release_version!r}")
    if execution_authority not in _VALID_AUTHORITIES:
        raise OfflinePreflightError("execution_authority_invalid", f"unsupported authority {execution_authority!r}")

    identity = compute_offline_preflight_identity(
        arch=arch,
        launch_digest_override=launch_digest_override,
    )
    run_nonce = secrets.token_hex(16)
    dummy_token = f"offline-preflight-dummy-{secrets.token_hex(12)}"

    binary_fd, binary_sha256 = open_and_hash_candidate_binary(
        binary_path,
        require_root_owned=require_root_owned,
    )
    try:
        with tempfile.TemporaryDirectory(prefix="pl-offline-preflight-") as tmp_root:
            root_path = Path(tmp_root)
            os.chmod(root_path, 0o700)
            pki_dir = root_path / "pki"
            review_dir = root_path / "review"
            proxy_dir = root_path / "proxy"
            verified_bin = _materialize_verified_binary(
                binary_fd,
                binary_sha256,
                root_path / "verified-bin" / "grok",
            )
            staged_config = _gjs.staged_config_bytes()
            inference_targets = _extract_staged_inference_targets(staged_config)
            inference_hosts = tuple(sorted({host for host, _port in inference_targets}))
            ca_cert, srv_cert, srv_key = _generate_ephemeral_loopback_pki(
                pki_dir,
                inference_hosts=inference_hosts,
            )
            staged_bearer, staged_auth_doc = _build_synthetic_offline_auth_entry(dummy_token)
            grok_config, grok_masks, egress_ca, seat_home = _stage_offline_preflight_tree(
                review_dir,
                config_bytes=staged_config,
                ca_cert_src=ca_cert,
                dummy_token=dummy_token,
                auth_doc=staged_auth_doc,
            )

            before_config = _snapshot_tree(grok_config)
            before_masks = _snapshot_tree(grok_masks)
            before_ca_digest = hashlib.sha256(egress_ca.read_bytes()).hexdigest()

            proxy_sock = proxy_dir / "egress.sock"
            stub = LoopbackStubServer(server_cert=srv_cert, server_key=srv_key, run_nonce=run_nonce)
            stub.start()
            proxy = LoopbackOnlyProxy(
                stub_port=stub.port,
                allowed_inference_targets=inference_targets,
                unix_socket_path=proxy_sock,
            )
            proxy.start()
            exec_diag: dict[str, Any] = {}
            timed_out_exc: subprocess.TimeoutExpired | None = None
            exit_code = -1
            network_isolated = False
            bwrap_jailed = False
            try:
                # Minimal isolated env — NEVER forwards operator HOME, ~/.grok, or vendor API keys.
                child_env: dict[str, str] = {
                    "HOME": _profile.SEAT_HOME,
                    "TMPDIR": "/tmp",
                    "PATH": "/usr/bin:/bin",
                    "SSL_CERT_FILE": _profile.SEAT_EGRESS_CA,
                    "NODE_EXTRA_CA_CERTS": _profile.SEAT_EGRESS_CA,
                    "PREFLIGHT_MODE": OFFLINE_PREFLIGHT_MODE,
                    "PREFLIGHT_RUN_NONCE": run_nonce,
                    "PREFLIGHT_STUB_PORT": str(stub.port),
                }
                child_env = _sandbox_policy.child_scratch_env(
                    child_env,
                    _sandbox_policy.CHILD_SCRATCH_RELOCATE,
                )
                if executor is not None:
                    exit_code, network_isolated, bwrap_jailed = executor(verified_bin, child_env, seat_home, timeout_s)
                    if diagnostic_sink is not None:
                        exec_diag.setdefault("timed_out", False)
                        exec_diag.setdefault("stdout_bytes", 0)
                        exec_diag.setdefault("stderr_bytes", 0)
                        exec_diag.setdefault("stderr_categories", [])
                else:
                    exit_code, network_isolated, bwrap_jailed = _jailed_candidate_executor(
                        verified_bin=verified_bin,
                        grok_config=grok_config,
                        grok_masks=grok_masks,
                        egress_ca=egress_ca,
                        seat_home=seat_home,
                        proxy_sock=proxy_sock,
                        env=child_env,
                        candidate_args=candidate_args,
                        prompt_bytes=f"offline_preflight_nonce:{run_nonce}\n".encode("utf-8"),
                        timeout_s=timeout_s,
                        diag_out=exec_diag if diagnostic_sink is not None else None,
                    )
            except subprocess.TimeoutExpired as exc:
                timed_out_exc = exc
                if diagnostic_sink is not None and not exec_diag:
                    stdout_raw = _as_raw_bytes(exc.stdout)
                    stderr_raw = _as_raw_bytes(exc.stderr)
                    exec_diag.update(
                        {
                            "timed_out": True,
                            "stdout_bytes": len(stdout_raw),
                            "stderr_bytes": len(stderr_raw),
                            "stderr_categories": _classify_stderr_bytes(stderr_raw),
                        }
                    )
            finally:
                proxy.stop()
                stub.stop()

            if timed_out_exc is not None:
                if diagnostic_sink is None:
                    raise timed_out_exc
                diagnostic_sink.clear()
                diagnostic_sink.update(
                    {
                        "timed_out": True,
                        "stdout_bytes": int(exec_diag.get("stdout_bytes", 0)),
                        "stderr_bytes": int(exec_diag.get("stderr_bytes", 0)),
                        "stderr_categories": list(exec_diag.get("stderr_categories", [])),
                        "staged_config_unchanged": None,
                        "staged_masks_unchanged": None,
                        "staged_ca_unchanged": None,
                        "writable_layout_clean": None,
                        "unexpected_seat_home_count": None,
                        "unexpected_seat_home_categories": [],
                        "observed_paths_count": None,
                        "observed_path_categories": [],
                        "denied_targets_count": None,
                        "denied_target_categories": [],
                        "allowed_tunnels": None,
                        "request_count": None,
                        "exit_code": None,
                    }
                )

            try:
                after_config = _snapshot_tree(grok_config)
                after_masks = _snapshot_tree(grok_masks)
                after_ca_digest = hashlib.sha256(egress_ca.read_bytes()).hexdigest()
                unexpected_categories: set[str] | None = set() if diagnostic_sink is not None else None
                unexpected_count_holder: list[int] | None = [] if diagnostic_sink is not None else None
                writable_clean, credential_writes = _inspect_writable_mounts(
                    seat_home,
                    dummy_token.encode("utf-8"),
                    extra_markers=(staged_bearer.encode("utf-8"),),
                    unexpected_categories_out=unexpected_categories,
                    unexpected_count_out=unexpected_count_holder,
                )
                config_unchanged = before_config == after_config
                masks_unchanged = before_masks == after_masks
                ca_unchanged = before_ca_digest == after_ca_digest
                staged_unchanged = (
                    config_unchanged
                    and masks_unchanged
                    and ca_unchanged
                    and writable_clean
                )

                stub_obs = stub.observations()
                proxy_obs = proxy.observations()
                if diagnostic_sink is not None:
                    obs_paths_count, obs_path_cats = _classify_observed_paths(list(stub_obs["observed_paths"]))
                    denied_count, denied_cats = _classify_denied_targets(list(proxy_obs["denied_targets"]))
                    diagnostic_sink.clear()
                    diagnostic_sink.update(
                        {
                            "timed_out": bool(exec_diag.get("timed_out", timed_out_exc is not None)),
                            "stdout_bytes": int(exec_diag.get("stdout_bytes", 0)),
                            "stderr_bytes": int(exec_diag.get("stderr_bytes", 0)),
                            "stderr_categories": list(exec_diag.get("stderr_categories", [])),
                            "staged_config_unchanged": bool(config_unchanged),
                            "staged_masks_unchanged": bool(masks_unchanged),
                            "staged_ca_unchanged": bool(ca_unchanged),
                            "writable_layout_clean": bool(writable_clean),
                            "unexpected_seat_home_count": (
                                int(unexpected_count_holder[0]) if unexpected_count_holder else 0
                            ),
                            "unexpected_seat_home_categories": sorted(unexpected_categories or set()),
                            "observed_paths_count": obs_paths_count if type(obs_paths_count) is int else 0,
                            "observed_path_categories": obs_path_cats,
                            "denied_targets_count": denied_count if type(denied_count) is int else 0,
                            "denied_target_categories": denied_cats,
                            "allowed_tunnels": int(proxy_obs["allowed_tunnels"]),
                            "request_count": int(stub_obs["request_count"]),
                            "exit_code": None if timed_out_exc is not None else int(exit_code),
                        }
                    )
            except Exception:
                if timed_out_exc is not None:
                    # Best-effort post-timeout inspection must never mask TimeoutExpired.
                    raise timed_out_exc
                raise
            if timed_out_exc is not None:
                raise timed_out_exc
            observations = {
                "inference_request_reached": bool(stub_obs["inference_request_reached"]),
                "inference_nonce_matched": bool(stub_obs["inference_nonce_matched"]),
                "settings_requested": bool(stub_obs["settings_requested"]),
                "models_requested": bool(stub_obs["models_requested"]),
                "nonce_matched": bool(stub_obs["nonce_matched"]),
                "request_count": int(stub_obs["request_count"]),
                "observed_paths": list(stub_obs["observed_paths"]),
                "external_egress_attempted": bool(proxy_obs["external_egress_attempted"]),
                "denied_targets": list(proxy_obs["denied_targets"]),
                "allowed_tunnels": int(proxy_obs["allowed_tunnels"]),
                "staged_unchanged": bool(staged_unchanged),
                "credential_shaped_writes": bool(credential_writes),
                "network_isolated": bool(network_isolated),
                "bwrap_jailed": bool(bwrap_jailed),
                "exit_code": int(exit_code),
            }
            passed = (
                observations["inference_request_reached"]
                and observations["inference_nonce_matched"]
                and observations["nonce_matched"]
                and observations["request_count"] >= 1
                and not observations["external_egress_attempted"]
                and not observations["denied_targets"]
                and observations["staged_unchanged"]
                and not observations["credential_shaped_writes"]
                and observations["network_isolated"]
                and observations["bwrap_jailed"]
                and exit_code == 0
            )

            transcript_body: dict[str, Any] = {
                "schema": OFFLINE_PREFLIGHT_SCHEMA,
                "mode": OFFLINE_PREFLIGHT_MODE,
                "execution_authority": execution_authority,
                "vendor": "grok",
                "release_version": release_version,
                "arch": identity.arch,
                "binary_sha256": binary_sha256,
                "policy_version": identity.policy_version,
                "policy_context_digest": identity.policy_context_digest,
                "launch_digest": identity.launch_digest,
                "argv_digest": identity.argv_digest,
                "compatibility_digest": identity.compatibility_digest,
                "run_nonce": run_nonce,
                "observations": observations,
                "passed": passed,
            }
            transcript = dict(transcript_body)
            transcript["offline_preflight_digest"] = _jcs_sha256(transcript_body)
            return transcript
    finally:
        os.close(binary_fd)


def verify_offline_preflight_transcript(
    transcript: Mapping[str, Any],
    *,
    expected_binary_sha256: str,
    expected_release_version: str,
    expected_arch: str,
    expected_policy_version: str,
    expected_policy_context_digest: str,
    expected_launch_digest: str,
    expected_argv_digest: str,
    expected_compatibility_digest: str,
    require_ci_authority: bool = True,
) -> str:
    """Verify a ``grok_jail_preflight.v1`` transcript and return its verified digest.

    Under the Hybrid model (``require_ci_authority=True``), refuses any transcript whose
    ``execution_authority`` is not ``"github_ci_oidc"`` (local ``dev0`` host-sanity runs
    never substitute for CI/OIDC-executed portable proofs).
    """
    if not isinstance(transcript, Mapping):
        raise OfflinePreflightError("transcript_invalid", "transcript must be a mapping")
    if transcript.get("schema") != OFFLINE_PREFLIGHT_SCHEMA:
        raise OfflinePreflightError("transcript_schema_mismatch", "unexpected preflight schema")
    if transcript.get("mode") != OFFLINE_PREFLIGHT_MODE:
        raise OfflinePreflightError("transcript_mode_mismatch", "expected mode=offline_preflight")

    authority = transcript.get("execution_authority")
    if authority not in _VALID_AUTHORITIES:
        raise OfflinePreflightError("transcript_authority_invalid", f"invalid authority {authority!r}")
    if require_ci_authority and authority != EXECUTION_AUTHORITY_CI_OIDC:
        raise OfflinePreflightError(
            "portable_proof_requires_ci_oidc",
            f"execution_authority={authority!r} cannot substitute for github_ci_oidc",
        )

    expected_fields = {
        "vendor": "grok",
        "release_version": expected_release_version,
        "arch": expected_arch,
        "binary_sha256": expected_binary_sha256,
        "policy_version": expected_policy_version,
        "policy_context_digest": expected_policy_context_digest,
        "launch_digest": expected_launch_digest,
        "argv_digest": expected_argv_digest,
        "compatibility_digest": expected_compatibility_digest,
    }
    for key, expected_val in expected_fields.items():
        if transcript.get(key) != expected_val:
            raise OfflinePreflightError("transcript_binding_mismatch", f"{key} mismatch")

    run_nonce = transcript.get("run_nonce")
    if not isinstance(run_nonce, str) or len(run_nonce) < 16:
        raise OfflinePreflightError("transcript_nonce_invalid", "run_nonce must be >= 16 chars")

    obs = transcript.get("observations")
    if not isinstance(obs, Mapping):
        raise OfflinePreflightError("transcript_observations_missing", "observations must be a mapping")
    if transcript.get("passed") is not True:
        raise OfflinePreflightError(
            "transcript_not_passed",
            f"offline preflight did not pass ({_format_failed_observations(obs)})",
        )
    if obs.get("network_isolated") is not True or obs.get("bwrap_jailed") is not True:
        raise OfflinePreflightError("transcript_not_isolated", "offline preflight must run inside bwrap --unshare-net")
    if obs.get("inference_request_reached") is not True:
        raise OfflinePreflightError("transcript_inference_not_reached", "stub did not record inference request")
    if obs.get("inference_nonce_matched") is not True:
        raise OfflinePreflightError(
            "transcript_inference_nonce_unmatched",
            "stub did not verify run_nonce on the inference request itself",
        )
    if obs.get("nonce_matched") is not True:
        raise OfflinePreflightError("transcript_nonce_unmatched", "stub did not verify run_nonce")
    if obs.get("external_egress_attempted") is not False:
        raise OfflinePreflightError("transcript_external_egress_attempted", "proxy recorded external egress attempt")
    denied_targets = obs.get("denied_targets")
    if not isinstance(denied_targets, list) or len(denied_targets) != 0:
        raise OfflinePreflightError("transcript_denied_targets_nonempty", "proxy recorded denied egress targets")
    request_count = obs.get("request_count")
    if type(request_count) is not int or request_count < 1:
        raise OfflinePreflightError("transcript_request_count_invalid", f"request_count={request_count!r}")
    if obs.get("staged_unchanged") is not True:
        raise OfflinePreflightError("transcript_staged_modified", "protected staged tree or writable layout changed")
    if obs.get("credential_shaped_writes") is not False:
        raise OfflinePreflightError("transcript_credential_writes", "credential-shaped bytes written")
    exit_code = obs.get("exit_code")
    if type(exit_code) is not int or exit_code != 0:
        raise OfflinePreflightError("transcript_nonzero_exit", f"exit_code={exit_code!r}")

    claimed_digest = transcript.get("offline_preflight_digest")
    if not isinstance(claimed_digest, str) or _HEX64_RE.fullmatch(claimed_digest) is None:
        raise OfflinePreflightError("transcript_digest_invalid", "missing/malformed offline_preflight_digest")
    body = {k: v for k, v in transcript.items() if k != "offline_preflight_digest"}
    actual_digest = _jcs_sha256(body)
    if actual_digest != claimed_digest:
        raise OfflinePreflightError("transcript_digest_mismatch", "offline_preflight_digest does not match JCS body")
    return actual_digest


@dataclass(frozen=True)
class VerifiedGrokTarball:
    """Bounded, SRI-verified npm tarball staged inside a trusted private directory."""

    tarball_path: Path
    tarball_sha256: str
    tarball_integrity: str
    tarball_bytes: int


@dataclass(frozen=True)
class ExtractedGrokBinary:
    """Verified native ELF Grok binary extracted from an SRI-checked npm tarball."""

    member_name: str
    binary_path: Path
    binary_sha256: str
    binary_bytes: int


def _validate_https_tarball_url(url: str, allowed_hosts: frozenset[str]) -> str:
    if not isinstance(url, str) or not url.strip():
        raise OfflinePreflightError("grok_tarball_url_invalid", "tarball URL must be a non-empty string")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise OfflinePreflightError("grok_tarball_url_invalid", f"non-HTTPS tarball URL rejected: {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise OfflinePreflightError("grok_tarball_url_invalid", "tarball URL must not include userinfo")
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise OfflinePreflightError("grok_tarball_host_disallowed", f"disallowed tarball host {host!r}")
    return url


class _AllowlistedHttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce HTTPS and allowed hostnames across every HTTP redirect hop."""

    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        super().__init__()
        self._allowed_hosts = allowed_hosts

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_tarball_url(resolved, self._allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _open_private_stage_dir(stage_dir: Path) -> int:
    """Open ``stage_dir`` with ``O_NOFOLLOW | O_DIRECTORY | O_CLOEXEC`` and verify private ownership/mode."""
    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        dir_fd = os.open(os.fspath(stage_dir), flags)
    except OSError as exc:
        raise OfflinePreflightError("grok_stage_dir_untrusted", f"cannot open private stage dir {stage_dir}: {exc}") from exc
    try:
        st = os.fstat(dir_fd)
        if not stat.S_ISDIR(st.st_mode):
            raise OfflinePreflightError("grok_stage_dir_untrusted", f"stage path is not a directory: {stage_dir}")
        if st.st_uid != os.geteuid():
            raise OfflinePreflightError("grok_stage_dir_untrusted", f"stage dir not owned by current user: {stage_dir}")
        if (st.st_mode & 0o022) != 0:
            raise OfflinePreflightError(
                "grok_stage_dir_untrusted",
                f"stage dir must not be group/world writable (mode {stat.S_IMODE(st.st_mode):04o}): {stage_dir}",
            )
    except Exception:
        os.close(dir_fd)
        raise
    return dir_fd


def _validate_dest_filename(dest_path: Path) -> str:
    name = dest_path.name
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise OfflinePreflightError("grok_dest_path_invalid", f"invalid destination filename: {dest_path!r}")
    return name


def _safe_unlink_dir_fd(dir_fd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=dir_fd)
    except OSError:
        pass


def download_and_verify_grok_tarball(
    tarball_url: str,
    expected_integrity: str,
    dest_path: Path,
    *,
    allowed_hosts: frozenset[str] = GROK_ALLOWED_TARBALL_HOSTS,
    max_tarball_bytes: int = GROK_TARBALL_MAX_BYTES,
    timeout_s: float = 60.0,
    opener: Any | None = None,
) -> VerifiedGrokTarball:
    """Stream-download a Grok npm tarball into a private stage dir and verify its SHA-512 SRI.

    Enforces HTTPS + allowed hostnames (including redirect targets), bounds total downloaded
    bytes, computes SHA-512 (for SRI) and SHA-256 (for provenance) while streaming to a
    private temporary file via ``dir_fd``, and atomically installs ``dest_path`` only after
    exact SRI verification. Any failure removes the temporary file and preserves any existing
    ``dest_path``.
    """
    if max_tarball_bytes < 1:
        raise OfflinePreflightError("grok_tarball_limit_invalid", f"invalid max_tarball_bytes={max_tarball_bytes!r}")
    if not isinstance(expected_integrity, str) or _SRI_SHA512_RE.fullmatch(expected_integrity) is None:
        raise OfflinePreflightError("grok_tarball_integrity_invalid", "expected_integrity must be a canonical sha512 SRI")
    _validate_https_tarball_url(tarball_url, allowed_hosts)
    dest_name = _validate_dest_filename(dest_path)

    if opener is None:
        opener = urllib.request.build_opener(_AllowlistedHttpsRedirectHandler(allowed_hosts))

    dir_fd = _open_private_stage_dir(dest_path.parent)
    tmp_name = f".{dest_name}.tmp.{os.getpid()}.{secrets.token_hex(8)}"
    tmp_fd: int | None = None
    tmp_created = False
    try:
        tmp_fd = os.open(
            tmp_name,
            os.O_CREAT
            | os.O_EXCL
            | os.O_RDWR
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            0o600,
            dir_fd=dir_fd,
        )
        tmp_created = True
        sha512 = hashlib.sha512()
        sha256 = hashlib.sha256()
        total = 0

        req = urllib.request.Request(tarball_url, headers={"Accept": "application/octet-stream"})
        with os.fdopen(tmp_fd, "wb") as tmp_fh:
            tmp_fd = None
            with opener.open(req, timeout=timeout_s) as resp:
                final_url = getattr(resp, "geturl", lambda: tarball_url)()
                if isinstance(final_url, str) and final_url:
                    _validate_https_tarball_url(final_url, allowed_hosts)
                while True:
                    chunk = resp.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_tarball_bytes:
                        raise OfflinePreflightError(
                            "grok_tarball_too_large",
                            f"tarball download exceeded limit of {max_tarball_bytes} bytes",
                        )
                    sha512.update(chunk)
                    sha256.update(chunk)
                    tmp_fh.write(chunk)
            tmp_fh.flush()

        if total == 0:
            raise OfflinePreflightError("grok_tarball_empty", "tarball download was empty")
        actual_sri = "sha512-" + base64.b64encode(sha512.digest()).decode("ascii")
        if actual_sri != expected_integrity:
            raise OfflinePreflightError(
                "grok_tarball_integrity_mismatch",
                f"tarball integrity mismatch: expected {expected_integrity!r}, got {actual_sri!r}",
            )
        os.replace(tmp_name, dest_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_created = False
        return VerifiedGrokTarball(
            tarball_path=dest_path,
            tarball_sha256=sha256.hexdigest(),
            tarball_integrity=actual_sri,
            tarball_bytes=total,
        )
    finally:
        if tmp_fd is not None:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_created:
            _safe_unlink_dir_fd(dir_fd, tmp_name)
        os.close(dir_fd)


def _normalize_tar_member_path(name: str, *, is_dir: bool) -> str:
    if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
        raise OfflinePreflightError("grok_tar_unsafe_member", f"unsafe archive member name: {name!r}")
    if name.startswith("/"):
        raise OfflinePreflightError("grok_tar_unsafe_member", f"absolute archive member rejected: {name!r}")
    raw_parts = PurePosixPath(name).parts
    if any(part == ".." for part in raw_parts):
        raise OfflinePreflightError("grok_tar_unsafe_member", f"path-traversal archive member rejected: {name!r}")
    parts = [part for part in raw_parts if part not in ("", ".")]
    if not parts:
        if is_dir:
            return "."
        raise OfflinePreflightError("grok_tar_unsafe_member", f"empty archive member path rejected: {name!r}")
    return "/".join(parts)


def _is_sparse_tar_member(member: tarfile.TarInfo) -> bool:
    if member.type == tarfile.GNUTYPE_SPARSE:
        return True
    issparse = getattr(member, "issparse", None)
    if callable(issparse) and issparse():
        return True
    pax = getattr(member, "pax_headers", None) or {}
    return any(isinstance(key, str) and key.startswith("GNU.sparse.") for key in pax)


def _expand_gzip_bounded(
    src_fh: Any,
    tar_fh: Any,
    *,
    max_expanded_tar_bytes: int,
) -> int:
    """Decompress gzip stream in bounded chunks through EOF, validating CRC/ISIZE trailers."""
    expanded = 0
    try:
        with gzip.GzipFile(fileobj=src_fh, mode="rb") as gz_fh:
            while True:
                chunk = gz_fh.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                expanded += len(chunk)
                if expanded > max_expanded_tar_bytes:
                    raise OfflinePreflightError(
                        "grok_tarball_expanded_too_large",
                        f"expanded tar stream exceeded limit of {max_expanded_tar_bytes} bytes",
                    )
                tar_fh.write(chunk)
    except OfflinePreflightError:
        raise
    except (gzip.BadGzipFile, EOFError, OSError, zlib.error) as exc:
        raise OfflinePreflightError("grok_tarball_corrupt_gzip", f"invalid gzip stream: {exc}") from exc
    if expanded == 0:
        raise OfflinePreflightError("grok_tarball_empty", "expanded tar stream was empty")
    tar_fh.flush()
    return expanded


def extract_grok_binary_from_tarball(
    tarball_path: Path,
    dest_path: Path,
    *,
    max_tarball_bytes: int = GROK_TARBALL_MAX_BYTES,
    max_expanded_tar_bytes: int = GROK_EXPANDED_TAR_MAX_BYTES,
    max_binary_bytes: int = GROK_BINARY_MAX_BYTES,
    max_tar_members: int = GROK_TAR_MAX_MEMBERS,
) -> ExtractedGrokBinary:
    """Safely extract the native ELF Grok binary from an npm ``.tgz`` into a private stage dir.

    Supports both canonical brotli-compressed ``package/bin/grok.br`` (lazily importing
    ``brotli`` from the ``grok-catalog`` extra) and legacy uncompressed ``package/bin/grok``.
    Enforces:
    - ``O_NOFOLLOW | O_NONBLOCK`` source open + regular-file & size check,
    - trusted private ``dest_path.parent`` opened via ``dir_fd`` for all temp/replace I/O,
    - bounded gzip expansion through EOF trailer validation before tar parsing,
    - full-archive scan rejecting symlinks, hardlinks, devices, FIFOs, sparse/exotic records,
      path traversal, excessive member counts, non-NUL data after the tar end marker, and
      ambiguous/missing candidates,
    - bounded streaming Brotli decompression with explicit EOF draining and cumulative byte cap,
    - ``\\x7fELF`` header verification, ``fchmod(0o755)``, atomic ``os.replace``, and temp cleanup
      that preserves any pre-existing ``dest_path`` on failure.
    """
    if max_tarball_bytes < 1 or max_expanded_tar_bytes < 1 or max_binary_bytes < 1 or max_tar_members < 1:
        raise OfflinePreflightError("grok_extract_limits_invalid", "extraction byte/member limits must be >= 1")
    dest_name = _validate_dest_filename(dest_path)

    src_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        src_fd = os.open(os.fspath(tarball_path), src_flags)
    except OSError as exc:
        raise OfflinePreflightError("grok_tarball_unreadable", f"cannot open tarball {tarball_path}: {exc}") from exc

    dir_fd: int | None = None
    tar_tmp_name = f".{dest_name}.tar.{os.getpid()}.{secrets.token_hex(8)}"
    out_tmp_name = f".{dest_name}.bin.{os.getpid()}.{secrets.token_hex(8)}"
    tar_tmp_fd: int | None = None
    out_tmp_fd: int | None = None
    tar_tmp_created = False
    out_tmp_created = False

    try:
        src_st = os.fstat(src_fd)
        if not stat.S_ISREG(src_st.st_mode):
            raise OfflinePreflightError("grok_tarball_not_regular", f"tarball is not a regular file: {tarball_path}")
        if src_st.st_size == 0:
            raise OfflinePreflightError("grok_tarball_empty", f"tarball is empty: {tarball_path}")
        if src_st.st_size > max_tarball_bytes:
            raise OfflinePreflightError(
                "grok_tarball_too_large",
                f"tarball size {src_st.st_size} exceeds limit {max_tarball_bytes}",
            )

        dir_fd = _open_private_stage_dir(dest_path.parent)
        tar_tmp_fd = os.open(
            tar_tmp_name,
            os.O_CREAT
            | os.O_EXCL
            | os.O_RDWR
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            0o600,
            dir_fd=dir_fd,
        )
        tar_tmp_created = True

        src_fh_ctx = os.fdopen(src_fd, "rb")
        src_fd = -1
        with src_fh_ctx as src_fh:
            tar_fh_ctx = os.fdopen(tar_tmp_fd, "w+b")
            tar_tmp_fd = None
            with tar_fh_ctx as tar_fh:
                expanded_tar_size = _expand_gzip_bounded(
                    src_fh,
                    tar_fh,
                    max_expanded_tar_bytes=max_expanded_tar_bytes,
                )
                tar_fh.seek(0)

                try:
                    with tarfile.open(fileobj=tar_fh, mode="r:") as tf:
                        candidates: list[tuple[str, tarfile.TarInfo]] = []
                        member_count = 0
                        while True:
                            member = tf.next()
                            if member is None:
                                break
                            member_count += 1
                            if member_count > max_tar_members:
                                raise OfflinePreflightError(
                                    "grok_tar_too_many_members",
                                    f"tar archive exceeds max member count {max_tar_members}",
                                )
                            if _is_sparse_tar_member(member) or not (member.isreg() or member.isdir()):
                                raise OfflinePreflightError(
                                    "grok_tar_unsafe_member",
                                    f"unsupported archive member type rejected: {member.name!r} (type={member.type!r})",
                                )
                            canonical = _normalize_tar_member_path(member.name, is_dir=member.isdir())
                            if canonical in (GROK_CANONICAL_BROTLI_MEMBER, GROK_LEGACY_UNCOMPRESSED_MEMBER):
                                if not member.isreg():
                                    raise OfflinePreflightError(
                                        "grok_tar_unsafe_member",
                                        f"candidate binary path is not a regular file: {member.name!r}",
                                    )
                                candidates.append((canonical, member))

                        # CPython tarfile tracks the post-member byte cursor in tf.offset;
                        # after exhausting tf.next(), every remaining byte to physical EOF
                        # must be NUL end-of-archive padding (catches appended garbage and
                        # malformed headers that caused TarFile.next() to stop early).
                        end_offset = tf.offset
                        if end_offset > expanded_tar_size:
                            raise OfflinePreflightError("grok_tar_invalid", "tar offset exceeds expanded archive size")
                        tar_fh.seek(end_offset)
                        while True:
                            tail = tar_fh.read(_STREAM_CHUNK_BYTES)
                            if not tail:
                                break
                            if any(tail):
                                raise OfflinePreflightError(
                                    "grok_tar_trailing_data",
                                    "non-NUL trailing data detected after tar end-of-archive marker",
                                )

                        if not candidates:
                            raise OfflinePreflightError(
                                "grok_binary_missing",
                                f"neither {GROK_CANONICAL_BROTLI_MEMBER!r} nor {GROK_LEGACY_UNCOMPRESSED_MEMBER!r} found in tarball",
                            )
                        if len(candidates) > 1:
                            names = [name for name, _m in candidates]
                            raise OfflinePreflightError(
                                "grok_binary_ambiguous",
                                f"multiple candidate Grok binary members found: {names!r}",
                            )

                        member_name, candidate_member = candidates[0]
                        is_brotli = member_name == GROK_CANONICAL_BROTLI_MEMBER
                        if candidate_member.size < 1:
                            raise OfflinePreflightError("grok_binary_empty", f"candidate member {member_name!r} is empty")
                        member_limit = max_tarball_bytes if is_brotli else max_binary_bytes
                        if candidate_member.size > member_limit:
                            raise OfflinePreflightError(
                                "grok_binary_too_large",
                                f"candidate member {member_name!r} size {candidate_member.size} exceeds limit {member_limit}",
                            )

                        member_fh = tf.extractfile(candidate_member)
                        if member_fh is None:
                            raise OfflinePreflightError("grok_tar_invalid", f"cannot read archive member {member_name!r}")

                        out_tmp_fd = os.open(
                            out_tmp_name,
                            os.O_CREAT
                            | os.O_EXCL
                            | os.O_RDWR
                            | getattr(os, "O_NOFOLLOW", 0)
                            | getattr(os, "O_CLOEXEC", 0),
                            0o600,
                            dir_fd=dir_fd,
                        )
                        out_tmp_created = True

                        sha256 = hashlib.sha256()
                        total_written = 0
                        header = bytearray()

                        out_fh_ctx = os.fdopen(out_tmp_fd, "wb")
                        out_tmp_fd = None
                        with member_fh, out_fh_ctx as out_fh:

                            def _emit_output(chunk: bytes) -> None:
                                nonlocal total_written
                                if not chunk:
                                    return
                                if total_written + len(chunk) > max_binary_bytes:
                                    raise OfflinePreflightError(
                                        "grok_binary_too_large",
                                        f"extracted Grok binary exceeded limit of {max_binary_bytes} bytes",
                                    )
                                if len(header) < 4:
                                    header.extend(chunk[: 4 - len(header)])
                                sha256.update(chunk)
                                out_fh.write(chunk)
                                total_written += len(chunk)

                            if is_brotli:
                                try:
                                    import brotli  # Lazy: grok-catalog extra only (never top-level).
                                except ImportError as exc:
                                    raise OfflinePreflightError(
                                        "offline_preflight_brotli_missing",
                                        "brotli (grok-catalog extra) is required to extract package/bin/grok.br",
                                    ) from exc
                                decompressor = brotli.Decompressor()
                                total_compressed = 0
                                try:
                                    while True:
                                        comp_chunk = member_fh.read(_STREAM_CHUNK_BYTES)
                                        if not comp_chunk:
                                            break
                                        total_compressed += len(comp_chunk)
                                        if total_compressed > max_tarball_bytes:
                                            raise OfflinePreflightError(
                                                "grok_tarball_too_large",
                                                f"compressed brotli member exceeded {max_tarball_bytes} bytes",
                                            )
                                        if decompressor.is_finished():
                                            raise OfflinePreflightError(
                                                "grok_binary_corrupt_brotli",
                                                "trailing bytes after completed brotli stream",
                                            )
                                        # Growth threshold hint; _emit_output enforces exact cumulative cap.
                                        remaining = max_binary_bytes - total_written + 1
                                        limit = min(_BROTLI_OUTPUT_LIMIT_BYTES, max(1, remaining))
                                        out = decompressor.process(comp_chunk, limit)
                                        _emit_output(out)
                                        while not decompressor.can_accept_more_data():
                                            remaining = max_binary_bytes - total_written + 1
                                            limit = min(_BROTLI_OUTPUT_LIMIT_BYTES, max(1, remaining))
                                            out = decompressor.process(b"", limit)
                                            if not out:
                                                if decompressor.can_accept_more_data() or decompressor.is_finished():
                                                    break
                                                raise OfflinePreflightError(
                                                    "grok_binary_corrupt_brotli",
                                                    "brotli decoder stalled before accepting more input",
                                                )
                                            _emit_output(out)
                                    if total_compressed != candidate_member.size:
                                        raise OfflinePreflightError(
                                            "grok_tar_invalid",
                                            f"short read on {member_name!r}: {total_compressed} != {candidate_member.size}",
                                        )
                                    # Explicitly drain pending native output at EOF even when
                                    # can_accept_more_data() is True (brotli 1.2.1 behavior).
                                    while not decompressor.is_finished():
                                        remaining = max_binary_bytes - total_written + 1
                                        limit = min(_BROTLI_OUTPUT_LIMIT_BYTES, max(1, remaining))
                                        out = decompressor.process(b"", limit)
                                        if not out:
                                            if decompressor.is_finished():
                                                break
                                            raise OfflinePreflightError(
                                                "grok_binary_truncated_brotli",
                                                "brotli stream ended before completion",
                                            )
                                        _emit_output(out)
                                except OfflinePreflightError:
                                    raise
                                except brotli.error as exc:
                                    raise OfflinePreflightError(
                                        "grok_binary_corrupt_brotli",
                                        f"brotli decompression failed: {exc}",
                                    ) from exc
                            else:
                                total_raw = 0
                                while True:
                                    raw_chunk = member_fh.read(_STREAM_CHUNK_BYTES)
                                    if not raw_chunk:
                                        break
                                    total_raw += len(raw_chunk)
                                    _emit_output(raw_chunk)
                                if total_raw != candidate_member.size:
                                    raise OfflinePreflightError(
                                        "grok_tar_invalid",
                                        f"short read on {member_name!r}: {total_raw} != {candidate_member.size}",
                                    )

                            if bytes(header) != b"\x7fELF":
                                raise OfflinePreflightError(
                                    "grok_binary_not_elf",
                                    f"extracted member {member_name!r} is not a native ELF binary",
                                )
                            out_fh.flush()
                            os.fchmod(out_fh.fileno(), 0o755)
                except OfflinePreflightError:
                    raise
                except (tarfile.TarError, EOFError, OSError) as exc:
                    raise OfflinePreflightError("grok_tar_invalid", f"invalid tar archive: {exc}") from exc

        os.replace(out_tmp_name, dest_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        out_tmp_created = False
        return ExtractedGrokBinary(
            member_name=member_name,
            binary_path=dest_path,
            binary_sha256=sha256.hexdigest(),
            binary_bytes=total_written,
        )
    finally:
        if src_fd >= 0:
            try:
                os.close(src_fd)
            except OSError:
                pass
        if tar_tmp_fd is not None:
            try:
                os.close(tar_tmp_fd)
            except OSError:
                pass
        if out_tmp_fd is not None:
            try:
                os.close(out_tmp_fd)
            except OSError:
                pass
        if dir_fd is not None:
            if tar_tmp_created:
                _safe_unlink_dir_fd(dir_fd, tar_tmp_name)
            if out_tmp_created:
                _safe_unlink_dir_fd(dir_fd, out_tmp_name)
            os.close(dir_fd)
