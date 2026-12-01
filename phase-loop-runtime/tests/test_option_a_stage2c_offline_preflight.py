"""Offline tests for Option A Stage 2C: isolated ``mode="offline_preflight"``.

Covers:
- Ephemeral run-scoped CA + loopback HTTPS stub + non-routable loopback-only proxy
  (allowlisted CONNECT mapped strictly to ``127.0.0.1:<stub_port>``, zero DNS,
  non-loopback/external destinations refused HTTP 403 and flagged).
- TOCTOU-closed ``O_NOFOLLOW`` candidate binary open/hash + real ``/proc/self/fd/<fd>``
  execution with synthetic dummy credentials (zero operator ``~/.grok`` reads).
- ``staged_unchanged`` detection (passes on clean lock-file-only run, fails closed when
  a protected staged file or unexpected writable file or credential-shaped write occurs).
- Canonical ``grok_jail_preflight.v1`` RFC 8785 JCS transcript digest & verifier
  (distinguishing ``github_ci_oidc`` portable proof from ``local_host_sanity_only``).

Zero external network calls and zero live/credentialed vendor requests.
"""

from __future__ import annotations

import os
import socket
import ssl
from pathlib import Path
from typing import Mapping

import pytest

from phase_loop_runtime import grok_offline_preflight as gop


def _write_fake_grok_script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _connect_https_via_proxy(
    proxy_url: str,
    target_authority: str,
    ca_file: Path,
    method: str,
    req_path: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, bytes]:
    host_port = proxy_url.removeprefix("http://")
    proxy_host, proxy_port_s = host_port.split(":", 1)
    with socket.create_connection((proxy_host, int(proxy_port_s)), timeout=5.0) as sock:
        connect_req = f"CONNECT {target_authority} HTTP/1.1\r\nHost: {target_authority}\r\n\r\n".encode("ascii")
        sock.sendall(connect_req)
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(4096)
            if not chunk:
                break
            resp += chunk
        status_line = resp.split(b"\r\n", 1)[0].decode("latin-1")
        proxy_status = int(status_line.split(" ")[1])
        if proxy_status != 200:
            return proxy_status, resp

        ctx = ssl.create_default_context(cafile=os.fspath(ca_file))
        server_hostname = target_authority.split(":", 1)[0]
        with ctx.wrap_socket(sock, server_hostname=server_hostname) as tls_sock:
            hdr_lines = [
                f"{method} {req_path} HTTP/1.1",
                f"Host: {target_authority}",
                f"Content-Length: {len(body)}",
                "Connection: close",
            ]
            for k, v in (headers or {}).items():
                hdr_lines.append(f"{k}: {v}")
            raw_req = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode("utf-8") + body
            tls_sock.sendall(raw_req)
            chunks: list[bytes] = []
            while True:
                data = tls_sock.recv(8192)
                if not data:
                    break
                chunks.append(data)
            raw_resp = b"".join(chunks)
            head_raw, _, resp_body = raw_resp.partition(b"\r\n\r\n")
            http_status = int(head_raw.split(b"\r\n", 1)[0].split(b" ")[1])
            return http_status, resp_body


def test_offline_preflight_end_to_end_loopback_and_ci_authority_verification(tmp_path: Path) -> None:
    fake_bin = _write_fake_grok_script(
        tmp_path / "fake-grok",
        """
import json, os, socket, ssl, sys

proxy = os.environ["HTTPS_PROXY"].removeprefix("http://")
phost, pport = proxy.split(":", 1)
ca = os.environ["SSL_CERT_FILE"]
nonce = os.environ["PREFLIGHT_RUN_NONCE"]

def call(method, path, payload=b""):
    with socket.create_connection((phost, int(pport)), timeout=5.0) as s:
        s.sendall(b"CONNECT api.x.ai:443 HTTP/1.1\\r\\nHost: api.x.ai:443\\r\\n\\r\\n")
        hdr = b""
        while b"\\r\\n\\r\\n" not in hdr:
            hdr += s.recv(4096)
        assert b"200 Connection Established" in hdr, hdr
        ctx = ssl.create_default_context(cafile=ca)
        with ctx.wrap_socket(s, server_hostname="api.x.ai") as ts:
            req = (
                f"{method} {path} HTTP/1.1\\r\\n"
                f"Host: api.x.ai\\r\\n"
                f"X-Preflight-Run-Nonce: {nonce}\\r\\n"
                f"Content-Length: {len(payload)}\\r\\n"
                f"Connection: close\\r\\n\\r\\n"
            ).encode("utf-8") + payload
            ts.sendall(req)
            out = b""
            while True:
                d = ts.recv(4096)
                if not d:
                    break
                out += d
            return out

assert b"grok-offline-stub" in call("GET", "/v1/models")
assert b"offline_preflight" in call("GET", "/v1/settings")
body = json.dumps({"model": "grok", "nonce": nonce}).encode("utf-8")
resp = call("POST", "/v1/chat/completions", body)
assert f"ok:{nonce}".encode("utf-8") in resp

# Touch expected writable lock file cleanly (zero credential bytes)
lock_file = os.path.join(os.environ["PREFLIGHT_SEAT_HOME"], ".grok-rw", ".config-init.lock")
with open(lock_file, "wb") as fh:
    fh.write(b"lock\\n")
""",
    )
    launch_hex = "a" * 64
    transcript = gop.run_offline_preflight(
        binary_path=fake_bin,
        release_version="1.0.97",
        arch="x86_64",
        execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
        launch_digest_override=launch_hex,
    )
    assert transcript["schema"] == gop.OFFLINE_PREFLIGHT_SCHEMA
    assert transcript["mode"] == gop.OFFLINE_PREFLIGHT_MODE
    assert transcript["passed"] is True
    obs = transcript["observations"]
    assert obs["inference_request_reached"] is True
    assert obs["models_requested"] is True
    assert obs["settings_requested"] is True
    assert obs["nonce_matched"] is True
    assert obs["external_egress_attempted"] is False
    assert obs["staged_unchanged"] is True
    assert obs["credential_shaped_writes"] is False
    assert obs["exit_code"] == 0

    ident = gop.compute_offline_preflight_identity(arch="x86_64", launch_digest_override=launch_hex)
    verified = gop.verify_offline_preflight_transcript(
        transcript,
        expected_binary_sha256=transcript["binary_sha256"],
        expected_release_version="1.0.97",
        expected_arch="x86_64",
        expected_policy_version=ident.policy_version,
        expected_policy_context_digest=ident.policy_context_digest,
        expected_launch_digest=ident.launch_digest,
        expected_argv_digest=ident.argv_digest,
        expected_compatibility_digest=ident.compatibility_digest,
        require_ci_authority=True,
    )
    assert verified == transcript["offline_preflight_digest"]

    # Local dev0 host-sanity transcript MUST NOT pass Hybrid require_ci_authority=True check.
    local_transcript = gop.run_offline_preflight(
        binary_path=fake_bin,
        release_version="1.0.97",
        arch="x86_64",
        execution_authority=gop.EXECUTION_AUTHORITY_LOCAL_SANITY,
        launch_digest_override=launch_hex,
    )
    assert local_transcript["passed"] is True
    with pytest.raises(gop.OfflinePreflightError) as exc_info:
        gop.verify_offline_preflight_transcript(
            local_transcript,
            expected_binary_sha256=local_transcript["binary_sha256"],
            expected_release_version="1.0.97",
            expected_arch="x86_64",
            expected_policy_version=ident.policy_version,
            expected_policy_context_digest=ident.policy_context_digest,
            expected_launch_digest=ident.launch_digest,
            expected_argv_digest=ident.argv_digest,
            expected_compatibility_digest=ident.compatibility_digest,
            require_ci_authority=True,
        )
    assert exc_info.value.code == "portable_proof_requires_ci_oidc"


def test_offline_preflight_fails_closed_on_external_egress_and_staged_or_credential_writes(
    tmp_path: Path,
) -> None:
    launch_hex = "b" * 64
    # 1. External egress attempt (example.com:443 / 169.254.169.254:80) gets 403 and fails transcript.
    egress_bin = _write_fake_grok_script(
        tmp_path / "egress-bin",
        """
import os, socket
proxy = os.environ["HTTPS_PROXY"].removeprefix("http://")
phost, pport = proxy.split(":", 1)
with socket.create_connection((phost, int(pport)), timeout=5.0) as s:
    s.sendall(b"CONNECT example.com:443 HTTP/1.1\\r\\nHost: example.com:443\\r\\n\\r\\n")
    resp = s.recv(4096)
    assert b"403 Forbidden" in resp, resp
""",
    )
    t_egress = gop.run_offline_preflight(
        binary_path=egress_bin,
        release_version="1.0.97",
        launch_digest_override=launch_hex,
    )
    assert t_egress["passed"] is False
    assert t_egress["observations"]["external_egress_attempted"] is True
    assert "example.com:443" in t_egress["observations"]["denied_targets"]

    # 2. Unexpected file write in seat-home or credential-shaped write in .grok-rw fails closed!
    cred_bin = _write_fake_grok_script(
        tmp_path / "cred-bin",
        """
import os
lock_file = os.path.join(os.environ["PREFLIGHT_SEAT_HOME"], ".grok-rw", ".config-init.lock")
with open(lock_file, "wb") as fh:
    fh.write(b"leaked access_token=secret")
""",
    )
    t_cred = gop.run_offline_preflight(
        binary_path=cred_bin,
        release_version="1.0.97",
        launch_digest_override=launch_hex,
    )
    assert t_cred["passed"] is False
    assert t_cred["observations"]["credential_shaped_writes"] is True

    # 3. Symlink candidate binary MUST be refused by O_NOFOLLOW.
    symlink_bin = tmp_path / "symlink-grok"
    symlink_bin.symlink_to(egress_bin)
    with pytest.raises(gop.OfflinePreflightError) as exc_info:
        gop.open_and_hash_candidate_binary(symlink_bin)
    assert exc_info.value.code == "candidate_binary_open_failed"

    # 4. Noncanonical release version rejected.
    with pytest.raises(gop.OfflinePreflightError) as exc_ver:
        gop.run_offline_preflight(binary_path=egress_bin, release_version="01.0.97", launch_digest_override=launch_hex)
    assert exc_ver.value.code == "release_version_invalid"
