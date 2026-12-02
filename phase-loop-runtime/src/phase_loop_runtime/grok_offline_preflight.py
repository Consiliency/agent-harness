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
import tempfile
import threading
import time
import tomllib
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import rfc8785

from . import grok_jail_surface as _gjs
from . import grok_tool_surface as _gts
from . import sandbox_policy as _sandbox_policy
from . import seat_grok_credential as _cred
from . import seat_profile_grok as _profile

OFFLINE_PREFLIGHT_SCHEMA = "grok_jail_preflight.v1"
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


def _parse_connect_authority(authority: str) -> tuple[str, int] | None:
    if not authority or "@" in authority or "/" in authority or " " in authority:
        return None
    if authority.startswith("["):
        return None  # Reject IPv6 literals — only explicit IPv4 loopback or allowlisted Grok host.
    if ":" not in authority:
        return None
    host, port_s = authority.rsplit(":", 1)
    host = host.strip().lower()
    if not host or not port_s.isdigit():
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


def _inspect_writable_mounts(seat_home: Path, dummy_token: bytes) -> tuple[bool, bool]:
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
    markers = (*_CREDENTIAL_MARKERS, dummy_token)

    for base, dirs, files in os.walk(seat_home, followlinks=False):
        base_path = Path(base)
        for name in dirs:
            p = base_path / name
            rel = p.relative_to(seat_home).as_posix()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode) or rel not in allowed_dirs:
                layout_clean = False
        for name in files:
            p = base_path / name
            rel = p.relative_to(seat_home).as_posix()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                layout_clean = False
                continue
            if rel in allowed_empty_stubs:
                if not stat.S_ISREG(st.st_mode) or st.st_size != 0:
                    layout_clean = False
                continue
            if rel not in allowed_files:
                layout_clean = False
            if stat.S_ISREG(st.st_mode):
                try:
                    raw = p.read_bytes()
                except OSError:
                    layout_clean = False
                    continue
                if any(marker in raw for marker in markers):
                    credential_writes = True
    return layout_clean, credential_writes


def _stage_offline_preflight_tree(
    review_dir: Path,
    *,
    config_bytes: bytes,
    ca_cert_src: Path,
    dummy_token: str,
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

    dummy_auth = json.dumps(
        {
            _cred.SIGN_IN_SCOPE: {
                "key": dummy_token,
                "expires_at": int(time.time()) + 3600,
            }
        },
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    (grok_config / "auth.json").write_bytes(dummy_auth)
    os.chmod(grok_config / "auth.json", 0o400)
    (grok_config / "agent_id").write_text("offline-preflight-dummy-agent\n", encoding="utf-8")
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
    proc = subprocess.run(
        argv,
        input=prompt_bytes,
        env=env,
        capture_output=True,
        timeout=timeout_s,
        check=False,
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
            grok_config, grok_masks, egress_ca, seat_home = _stage_offline_preflight_tree(
                review_dir,
                config_bytes=staged_config,
                ca_cert_src=ca_cert,
                dummy_token=dummy_token,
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
                    )
            finally:
                proxy.stop()
                stub.stop()

            after_config = _snapshot_tree(grok_config)
            after_masks = _snapshot_tree(grok_masks)
            after_ca_digest = hashlib.sha256(egress_ca.read_bytes()).hexdigest()
            writable_clean, credential_writes = _inspect_writable_mounts(
                seat_home,
                dummy_token.encode("utf-8"),
            )
            staged_unchanged = (
                before_config == after_config
                and before_masks == after_masks
                and before_ca_digest == after_ca_digest
                and writable_clean
            )

            stub_obs = stub.observations()
            proxy_obs = proxy.observations()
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
        raise OfflinePreflightError("transcript_not_passed", "offline preflight did not pass")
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
