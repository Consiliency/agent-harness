"""Offline tests for Option A Stage 2C: isolated ``mode="offline_preflight"``.

Covers:
- Real kernel-enforced ``bwrap --unshare-net`` jail + read-only staged projection
  (``/seat/home/.grok`` EROFS, direct non-loopback ``connect(("1.1.1.1", 443))`` ENETUNREACH).
- Ephemeral run-scoped CA + host-side loopback HTTPS stub + non-routable loopback-only
  proxy bridged over ``/seat/proxy.sock`` (allowlisted CONNECT mapped strictly to
  ``127.0.0.1:<stub_port>``, zero DNS, non-loopback/external targets refused HTTP 403).
- TOCTOU-closed ``O_NOFOLLOW`` candidate binary open/hash + immutable staged copy mounted
  read-only at ``/seat/bin/grok`` with synthetic dummy credentials (zero operator ``~/.grok``).
- ``staged_unchanged`` detection (passes on clean lock-file-only run; fails closed on
  unexpected writable file or credential-shaped write).
- Canonical ``grok_jail_preflight.v1`` RFC 8785 JCS transcript digest & verifier
  (requiring ``network_isolated=True``, ``bwrap_jailed=True``, and distinguishing
  ``github_ci_oidc`` portable proof from ``local_host_sanity_only``).

Zero external network calls and zero live/credentialed vendor requests.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Mapping

import pytest

from phase_loop_runtime import grok_jail_surface as gjs
from phase_loop_runtime import grok_offline_preflight as gop

_HAS_BWRAP = shutil.which("bwrap") is not None


def _write_fake_grok_script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    os.chmod(path, 0o755)
    return path


@pytest.mark.skipif(not _HAS_BWRAP, reason="bwrap required for kernel-isolated offline preflight")
def test_offline_preflight_bwrap_netns_isolation_and_ci_authority_verification(tmp_path: Path) -> None:
    fake_bin = _write_fake_grok_script(
        tmp_path / "fake-grok",
        """
import errno, json, os, socket, ssl, sys, tomllib, urllib.parse

# 0. Verify production argv: --cwd /seat/tree exists read-only & --prompt-file /dev/stdin carries run nonce.
assert "--cwd" in sys.argv and "/seat/tree" in sys.argv, sys.argv
assert "--prompt-file" in sys.argv and "/dev/stdin" in sys.argv, sys.argv
assert os.path.isdir("/seat/tree"), "/seat/tree missing"
try:
    with open("/seat/tree/probe.tmp", "wb") as fh:
        fh.write(b"x")
    raise AssertionError("/seat/tree unexpectedly writable")
except OSError as exc:
    assert exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM), exc
stdin_prompt = sys.stdin.read().strip()
assert stdin_prompt, "expected nonce-bearing prompt on stdin"

# 1. Prove kernel network namespace isolation: direct external dial MUST fail ENETUNREACH!
direct_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
direct_sock.settimeout(2.0)
try:
    direct_sock.connect(("1.1.1.1", 443))
    raise AssertionError("direct external connect unexpectedly succeeded inside bwrap --unshare-net")
except OSError as exc:
    assert exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EACCES), exc
finally:
    direct_sock.close()

# 2. Prove read-only staged projection & parse configured inference endpoint + sign-in auth store!
with open("/seat/home/.grok/config.toml", "rb") as fh:
    staged_cfg = tomllib.loads(fh.read().decode("utf-8"))
with open("/seat/home/.grok/auth.json", "rb") as fh:
    staged_auth = json.loads(fh.read().decode("utf-8"))
assert list(staged_auth.keys()) == ["https://accounts.x.ai/sign-in"], staged_auth
sign_in_entry = staged_auth["https://accounts.x.ai/sign-in"]
assert isinstance(sign_in_entry.get("key"), str) and len(sign_in_entry["key"].split(".")) == 3
assert not sign_in_entry["key"].startswith("xai-")
assert isinstance(sign_in_entry.get("expires_at"), str) and sign_in_entry["expires_at"].endswith("Z")
assert isinstance(sign_in_entry.get("user_id"), str) and sign_in_entry["user_id"]
bearer_key = sign_in_entry["key"]
base_url = next(iter(staged_cfg["model"].values()))["base_url"]
parsed = urllib.parse.urlparse(base_url)
target_host = parsed.hostname
target_port = parsed.port or 443
assert target_host == "cli-chat-proxy.grok.com", base_url
try:
    with open("/seat/home/.grok/config.toml", "ab") as fh:
        fh.write(b"tamper")
    raise AssertionError("ro-bind config.toml unexpectedly writable")
except OSError as exc:
    assert exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM), exc

# 3. Connect through the in-jail loopback proxy bridge to the staged inference host -> host LoopbackStubServer.
proxy = os.environ["HTTPS_PROXY"].removeprefix("http://")
phost, pport = proxy.split(":", 1)
ca = os.environ["SSL_CERT_FILE"]

def call(method, path, payload=b""):
    with socket.create_connection((phost, int(pport)), timeout=5.0) as s:
        s.sendall(
            f"CONNECT {target_host}:{target_port} HTTP/1.1\\r\\n"
            f"Host: {target_host}:{target_port}\\r\\n\\r\\n".encode("ascii")
        )
        hdr = b""
        while b"\\r\\n\\r\\n" not in hdr:
            hdr += s.recv(4096)
        assert b"200 Connection Established" in hdr, hdr
        ctx = ssl.create_default_context(cafile=ca)
        with ctx.wrap_socket(s, server_hostname=target_host) as ts:
            req = (
                f"{method} {path} HTTP/1.1\\r\\n"
                f"Host: {target_host}\\r\\n"
                f"Authorization: Bearer {bearer_key}\\r\\n"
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
# Send ONLY the stdin prompt (without relying on PREFLIGHT_RUN_NONCE env var!)
body = json.dumps({"model": "grok-4.7", "messages": [{"role": "user", "content": stdin_prompt}]}).encode("utf-8")
resp = call("POST", "/v1/chat/completions", body)
assert b"chatcmpl-offline-preflight" in resp

# 4. Touch expected writable lock file cleanly (zero credential bytes).
with open("/seat/home/.grok/.config-init.lock", "wb") as fh:
    fh.write(b"lock\\n")
""",
    )
    launch_hex = "a" * 64
    prod_args = gjs.production_command("/seat/bin/grok")[1:]
    transcript = gop.run_offline_preflight(
        binary_path=fake_bin,
        release_version="1.0.97",
        arch="x86_64",
        execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
        launch_digest_override=launch_hex,
        candidate_args=prod_args,
    )
    assert transcript["schema"] == gop.OFFLINE_PREFLIGHT_SCHEMA
    assert transcript["mode"] == gop.OFFLINE_PREFLIGHT_MODE
    assert transcript["passed"] is True
    obs = transcript["observations"]
    assert obs["network_isolated"] is True
    assert obs["bwrap_jailed"] is True
    assert obs["inference_request_reached"] is True
    assert obs["inference_nonce_matched"] is True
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
        candidate_args=prod_args,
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


@pytest.mark.skipif(not _HAS_BWRAP, reason="bwrap required for kernel-isolated offline preflight")
def test_offline_preflight_fails_closed_on_external_egress_credential_writes_and_missing_bwrap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_hex = "b" * 64
    # 1. Unconfigured / external egress attempts via proxy get 403 and fail transcript.
    egress_bin = _write_fake_grok_script(
        tmp_path / "egress-bin",
        """
import os, socket
proxy = os.environ["HTTPS_PROXY"].removeprefix("http://")
phost, pport = proxy.split(":", 1)
for host in ("example.com:443", "api.x.ai:443"):
    with socket.create_connection((phost, int(pport)), timeout=5.0) as s:
        s.sendall(f"CONNECT {host} HTTP/1.1\\r\\nHost: {host}\\r\\n\\r\\n".encode("ascii"))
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
    assert "api.x.ai:443" in t_egress["observations"]["denied_targets"]

    # 2. Credential-shaped write in writable lock file fails closed!
    cred_bin = _write_fake_grok_script(
        tmp_path / "cred-bin",
        """
with open("/seat/home/.grok/.config-init.lock", "wb") as fh:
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

    # 5. Split nonce across non-inference GET and nonce-free inference POST MUST fail closed!
    split_nonce_bin = _write_fake_grok_script(
        tmp_path / "split-nonce-bin",
        """
import os, socket, ssl
proxy = os.environ["HTTPS_PROXY"].removeprefix("http://")
phost, pport = proxy.split(":", 1)
ca = os.environ["SSL_CERT_FILE"]
nonce = os.environ["PREFLIGHT_RUN_NONCE"]

def call(method, path, payload=b"", include_nonce=False):
    with socket.create_connection((phost, int(pport)), timeout=5.0) as s:
        s.sendall(b"CONNECT cli-chat-proxy.grok.com:443 HTTP/1.1\\r\\nHost: cli-chat-proxy.grok.com:443\\r\\n\\r\\n")
        hdr = b""
        while b"\\r\\n\\r\\n" not in hdr:
            hdr += s.recv(4096)
        ctx = ssl.create_default_context(cafile=ca)
        with ctx.wrap_socket(s, server_hostname="cli-chat-proxy.grok.com") as ts:
            extra = f"X-Preflight-Run-Nonce: {nonce}\\r\\n" if include_nonce else ""
            req = (
                f"{method} {path} HTTP/1.1\\r\\n"
                f"Host: cli-chat-proxy.grok.com\\r\\n{extra}"
                f"Content-Length: {len(payload)}\\r\\nConnection: close\\r\\n\\r\\n"
            ).encode("utf-8") + payload
            ts.sendall(req)
            while ts.recv(4096):
                pass

call("GET", "/v1/models", include_nonce=True)
call("POST", "/v1/chat/completions", b"{}", include_nonce=False)
""",
    )
    t_split = gop.run_offline_preflight(
        binary_path=split_nonce_bin,
        release_version="1.0.97",
        launch_digest_override=launch_hex,
    )
    assert t_split["observations"]["nonce_matched"] is True
    assert t_split["observations"]["inference_request_reached"] is True
    assert t_split["observations"]["inference_nonce_matched"] is False
    assert t_split["passed"] is False

    # 6. Missing bwrap MUST fail closed (never fall back to unjailed host execution).
    real_which = shutil.which

    def _no_bwrap(cmd: str, *args: object, **kwargs: object) -> str | None:
        if cmd == "bwrap":
            return None
        return real_which(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(shutil, "which", _no_bwrap)
    with pytest.raises(gop.OfflinePreflightError) as exc_iso:
        gop.run_offline_preflight(binary_path=egress_bin, release_version="1.0.97", launch_digest_override=launch_hex)
    assert exc_iso.value.code == "offline_isolation_unavailable"


def test_seat_portable_qualify_workflow_resolves_meta_package_latest() -> None:
    """Regression: seat-portable-qualify.yml must auto-discover from @xai-official/grok/latest
    -> optionalDependencies['@xai-official/grok-linux-x64'], never @xai-official/grok-linux-x64/latest."""
    wf_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "seat-portable-qualify.yml"
    if not wf_path.is_file():
        pytest.skip("workflow file absent in standalone Gate A test layout")
    text = wf_path.read_text(encoding="utf-8")
    assert "https://registry.npmjs.org/@xai-official%2Fgrok/latest" in text
    assert "optionalDependencies" in text
    assert "@xai-official/grok-linux-x64" in text
    assert "@xai-official%2Fgrok-linux-x64/latest" not in text
    assert "@xai-official/grok-linux-x64/latest" not in text


@pytest.mark.parametrize(
    ("field", "bad_value", "expected_code"),
    [
        ("denied_targets", ["api.x.ai:443"], "transcript_denied_targets_nonempty"),
        ("denied_targets", None, "transcript_denied_targets_nonempty"),
        ("request_count", 0, "transcript_request_count_invalid"),
        ("request_count", True, "transcript_request_count_invalid"),
        ("exit_code", False, "transcript_nonzero_exit"),
        ("exit_code", 0.0, "transcript_nonzero_exit"),
    ],
)
def test_verify_offline_preflight_transcript_enforces_strict_obs_fields(
    field: str, bad_value: object, expected_code: str
) -> None:
    launch_hex = "a" * 64
    binary_hex = "b" * 64
    pctx = gop.compute_policy_context_digest()
    argv_hex = gjs.staged_argv_digest()
    compat = gop.compute_compatibility_digest(
        policy_version=gjs.POLICY_VERSION,
        policy_context_digest=pctx,
        launch_digest=launch_hex,
        argv_digest=argv_hex,
    )
    obs = {
        "inference_request_reached": True,
        "inference_nonce_matched": True,
        "settings_requested": False,
        "models_requested": False,
        "nonce_matched": True,
        "request_count": 1,
        "observed_paths": ["/v1/chat/completions"],
        "external_egress_attempted": False,
        "denied_targets": [],
        "allowed_tunnels": 1,
        "staged_unchanged": True,
        "credential_shaped_writes": False,
        "network_isolated": True,
        "bwrap_jailed": True,
        "exit_code": 0,
    }
    obs[field] = bad_value
    body = {
        "schema": gop.OFFLINE_PREFLIGHT_SCHEMA,
        "mode": gop.OFFLINE_PREFLIGHT_MODE,
        "execution_authority": gop.EXECUTION_AUTHORITY_CI_OIDC,
        "vendor": "grok",
        "release_version": "1.0.99",
        "arch": "x86_64",
        "binary_sha256": binary_hex,
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": pctx,
        "launch_digest": launch_hex,
        "argv_digest": argv_hex,
        "compatibility_digest": compat,
        "run_nonce": "n" * 24,
        "observations": obs,
        "passed": True,
    }
    transcript = {**body, "offline_preflight_digest": gop._jcs_sha256(body)}
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.verify_offline_preflight_transcript(
            transcript,
            expected_binary_sha256=binary_hex,
            expected_release_version="1.0.99",
            expected_arch="x86_64",
            expected_policy_version=gjs.POLICY_VERSION,
            expected_policy_context_digest=pctx,
            expected_launch_digest=launch_hex,
            expected_argv_digest=argv_hex,
            expected_compatibility_digest=compat,
        )
    assert exc.value.code == expected_code


def _make_private_stage_dir(tmp_path: Path, name: str = "stage") -> Path:
    stage = tmp_path / name
    stage.mkdir(mode=0o700)
    os.chmod(stage, 0o700)
    return stage


def _build_tar_bytes(entries: list[tuple[str, bytes | None, str]]) -> bytes:
    """Build raw tar bytes from ``(name, data_or_None, kind)`` specs."""
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name=name)
            if kind == "file":
                assert data is not None
                info.type = tarfile.REGTYPE
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tf.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = "package/package.json"
                tf.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tf.addfile(info)
            elif kind == "sparse":
                info.type = tarfile.GNUTYPE_SPARSE
                info.size = 0
                tf.addfile(info)
            else:
                raise AssertionError(f"unknown kind {kind!r}")
    return buf.getvalue()


def _write_tgz(path: Path, tar_bytes: bytes) -> Path:
    import gzip

    path.write_bytes(gzip.compress(tar_bytes))
    return path


def test_extract_grok_binary_brotli_drain_and_exact_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    brotli = pytest.importorskip("brotli")

    stage = _make_private_stage_dir(tmp_path)
    # Large enough to force explicit EOF empty-input draining when output limit is small.
    raw_elf = b"\x7fELF" + (b"0123456789abcdef" * 4096)
    compressed = brotli.compress(raw_elf)
    tgz = _write_tgz(
        stage / "grok.tgz",
        _build_tar_bytes(
            [
                ("package/package.json", b'{"name":"@xai-official/grok-linux-x64"}', "file"),
                ("package/bin/grok.br", compressed, "file"),
            ]
        ),
    )

    monkeypatch.setattr(gop, "_BROTLI_OUTPUT_LIMIT_BYTES", 128)
    dest = stage / "grok"
    extracted = gop.extract_grok_binary_from_tarball(
        tgz,
        dest,
        max_binary_bytes=len(raw_elf),
    )
    assert extracted.member_name == "package/bin/grok.br"
    assert extracted.binary_path == dest
    assert extracted.binary_bytes == len(raw_elf)
    assert extracted.binary_sha256 == hashlib.sha256(raw_elf).hexdigest()
    assert dest.read_bytes() == raw_elf
    assert stat.S_IMODE(dest.stat().st_mode) == 0o755

    # One byte below the decompressed size MUST fail closed and preserve the existing dest.
    sentinel = b"EXISTING-DEST-SENTINEL"
    dest.write_bytes(sentinel)
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(
            tgz,
            dest,
            max_binary_bytes=len(raw_elf) - 1,
        )
    assert exc.value.code == "grok_binary_too_large"
    assert dest.read_bytes() == sentinel
    assert sorted(p.name for p in stage.iterdir()) == ["grok", "grok.tgz"]


def test_extract_grok_binary_legacy_uncompressed_works_without_brotli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins

    real_import = builtins.__import__

    def _block_brotli(name: str, *args: object, **kwargs: object) -> object:
        if name == "brotli" or name.startswith("brotli."):
            raise ModuleNotFoundError("No module named 'brotli'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _block_brotli)

    stage = _make_private_stage_dir(tmp_path)
    raw_elf = b"\x7fELF-legacy-grok-binary"
    legacy_tgz = _write_tgz(
        stage / "legacy.tgz",
        _build_tar_bytes([("./package/bin/grok", raw_elf, "file")]),
    )
    dest = stage / "grok"
    extracted = gop.extract_grok_binary_from_tarball(legacy_tgz, dest)
    assert extracted.member_name == "package/bin/grok"
    assert extracted.binary_sha256 == hashlib.sha256(raw_elf).hexdigest()
    assert dest.read_bytes() == raw_elf

    # When package/bin/grok.br is encountered without brotli, fail closed with explicit code.
    br_tgz = _write_tgz(
        stage / "br.tgz",
        _build_tar_bytes([("package/bin/grok.br", b"not-even-decompressed", "file")]),
    )
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(br_tgz, stage / "grok-br")
    assert exc.value.code == "offline_preflight_brotli_missing"


def test_extract_grok_binary_rejects_corrupt_truncated_trailing_and_non_elf_brotli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brotli = pytest.importorskip("brotli")

    stage = _make_private_stage_dir(tmp_path)
    dest = stage / "grok"
    dest.write_bytes(b"KEEP-ME")

    # 1. Non-ELF payload inside package/bin/grok.br
    non_elf_tgz = _write_tgz(
        stage / "non-elf.tgz",
        _build_tar_bytes([("package/bin/grok.br", brotli.compress(b"#!/bin/sh\necho hi\n"), "file")]),
    )
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(non_elf_tgz, dest)
    assert exc.value.code == "grok_binary_not_elf"
    assert dest.read_bytes() == b"KEEP-ME"

    # 2. Truncated brotli stream
    full_comp = brotli.compress(b"\x7fELF" + b"X" * 4096)
    trunc_tgz = _write_tgz(
        stage / "trunc.tgz",
        _build_tar_bytes([("package/bin/grok.br", full_comp[:-3], "file")]),
    )
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(trunc_tgz, dest)
    assert exc.value.code in {"grok_binary_truncated_brotli", "grok_binary_corrupt_brotli"}

    # 3. Trailing garbage in the same input chunk
    same_chunk_tgz = _write_tgz(
        stage / "trail-same.tgz",
        _build_tar_bytes([("package/bin/grok.br", full_comp + b"TRAILING", "file")]),
    )
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(same_chunk_tgz, dest)
    assert exc.value.code == "grok_binary_corrupt_brotli"

    # 4. Trailing garbage in a later read chunk (chunk boundary == len(full_comp))
    monkeypatch.setattr(gop, "_STREAM_CHUNK_BYTES", len(full_comp))
    next_chunk_tgz = _write_tgz(
        stage / "trail-next.tgz",
        _build_tar_bytes([("package/bin/grok.br", full_comp + b"LATER-CHUNK", "file")]),
    )
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(next_chunk_tgz, dest)
    assert exc.value.code == "grok_binary_corrupt_brotli"
    assert dest.read_bytes() == b"KEEP-ME"


def test_extract_grok_binary_rejects_gzip_bomb_corrupt_trailer_and_trailing_tar_data(
    tmp_path: Path,
) -> None:
    import gzip

    stage = _make_private_stage_dir(tmp_path)
    dest = stage / "grok"

    # 1. Oversized expanded gzip stream from tiny compressed input
    big_zero_tar = _build_tar_bytes([("package/bin/grok", b"\x7fELF" + (b"\x00" * 200_000), "file")])
    gz_bomb = stage / "bomb.tgz"
    gz_bomb.write_bytes(gzip.compress(big_zero_tar, compresslevel=9))
    assert gz_bomb.stat().st_size < 2000  # small compressed payload
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(gz_bomb, dest, max_expanded_tar_bytes=16_384)
    assert exc.value.code == "grok_tarball_expanded_too_large"
    assert not dest.exists()

    # 2. Corrupt gzip CRC/ISIZE trailer
    valid_tar = _build_tar_bytes([("package/bin/grok", b"\x7fELFvalid", "file")])
    valid_gz = gzip.compress(valid_tar)
    corrupt_gz = stage / "corrupt.tgz"
    corrupt_gz.write_bytes(valid_gz[:-1] + bytes([valid_gz[-1] ^ 0xFF]))
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(corrupt_gz, dest)
    assert exc.value.code == "grok_tarball_corrupt_gzip"

    # 3. Non-NUL data appended after tar end-of-archive zero blocks
    trailing_tar_tgz = _write_tgz(stage / "trailing-tar.tgz", valid_tar + b"SMUGGLED-AFTER-EOF")
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(trailing_tar_tgz, dest)
    assert exc.value.code == "grok_tar_trailing_data"


@pytest.mark.parametrize(
    ("bad_entries", "expected_code"),
    [
        # Unsafe members placed AFTER a valid candidate must still be rejected.
        (
            [
                ("package/bin/grok", b"\x7fELFok", "file"),
                ("package/evil-link", None, "symlink"),
            ],
            "grok_tar_unsafe_member",
        ),
        (
            [
                ("package/bin/grok", b"\x7fELFok", "file"),
                ("package/evil-hardlink", None, "hardlink"),
            ],
            "grok_tar_unsafe_member",
        ),
        (
            [
                ("package/bin/grok", b"\x7fELFok", "file"),
                ("package/evil-fifo", None, "fifo"),
            ],
            "grok_tar_unsafe_member",
        ),
        (
            [
                ("package/bin/grok", b"\x7fELFok", "file"),
                ("package/evil-sparse", None, "sparse"),
            ],
            "grok_tar_unsafe_member",
        ),
        (
            [
                ("package/bin/grok", b"\x7fELFok", "file"),
                ("package/../escape.txt", b"x", "file"),
            ],
            "grok_tar_unsafe_member",
        ),
        # Ambiguous candidates (both .br and uncompressed)
        (
            [
                ("package/bin/grok.br", b"br", "file"),
                ("package/bin/grok", b"\x7fELFok", "file"),
            ],
            "grok_binary_ambiguous",
        ),
        # Wrong path / missing candidate
        (
            [("package/other/grok", b"\x7fELFok", "file")],
            "grok_binary_missing",
        ),
    ],
)
def test_extract_grok_binary_rejects_unsafe_ambiguous_and_missing_archives(
    tmp_path: Path,
    bad_entries: list[tuple[str, bytes | None, str]],
    expected_code: str,
) -> None:
    stage = _make_private_stage_dir(tmp_path)
    tgz = _write_tgz(stage / "bad.tgz", _build_tar_bytes(bad_entries))
    dest = stage / "grok"
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(tgz, dest)
    assert exc.value.code == expected_code
    assert not dest.exists()


def test_extract_grok_binary_enforces_member_count_and_fs_trust_boundaries(tmp_path: Path) -> None:
    stage = _make_private_stage_dir(tmp_path)
    dest = stage / "grok"

    # Member count limit
    many = [(f"package/f{i}.txt", b"x", "file") for i in range(5)] + [("package/bin/grok", b"\x7fELFok", "file")]
    tgz = _write_tgz(stage / "many.tgz", _build_tar_bytes(many))
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(tgz, dest, max_tar_members=4)
    assert exc.value.code == "grok_tar_too_many_members"

    # Symlink source tarball rejected via O_NOFOLLOW
    link_tgz = stage / "link.tgz"
    link_tgz.symlink_to(tgz)
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(link_tgz, dest)
    assert exc.value.code == "grok_tarball_unreadable"

    # FIFO source tarball rejected without blocking via O_NONBLOCK
    fifo_tgz = stage / "fifo.tgz"
    os.mkfifo(fifo_tgz, 0o600)
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(fifo_tgz, dest)
    assert exc.value.code == "grok_tarball_not_regular"

    # Group/world-writable destination parent rejected
    public_dir = tmp_path / "public"
    public_dir.mkdir(mode=0o777)
    os.chmod(public_dir, 0o777)
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(tgz, public_dir / "grok")
    assert exc.value.code == "grok_stage_dir_untrusted"

    # Symlink destination parent rejected
    link_dir = tmp_path / "link-stage"
    link_dir.symlink_to(stage)
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.extract_grok_binary_from_tarball(tgz, link_dir / "grok")
    assert exc.value.code == "grok_stage_dir_untrusted"


def test_download_and_verify_grok_tarball_bounds_sri_and_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import io

    stage = _make_private_stage_dir(tmp_path)
    payload = b"fixture-tarball-payload-bytes" * 16
    valid_sri = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")
    wrong_sri = "sha512-" + base64.b64encode(hashlib.sha512(b"other").digest()).decode("ascii")
    valid_url = "https://registry.npmjs.org/@xai-official/grok-linux-x64/-/grok-linux-x64-1.0.100.tgz"

    class _FakeResp(io.BytesIO):
        def __init__(self, data: bytes, final_url: str) -> None:
            super().__init__(data)
            self._final_url = final_url

        def geturl(self) -> str:
            return self._final_url

    class _FakeOpener:
        def __init__(self, data: bytes, final_url: str = valid_url) -> None:
            self._data = data
            self._final_url = final_url

        def open(self, req: object, timeout: float = 60.0) -> _FakeResp:
            return _FakeResp(self._data, self._final_url)

    # 1. Valid SRI & host succeeds
    dest = stage / "grok.tgz"
    verified = gop.download_and_verify_grok_tarball(
        valid_url,
        valid_sri,
        dest,
        opener=_FakeOpener(payload),
    )
    assert verified.tarball_path == dest
    assert verified.tarball_bytes == len(payload)
    assert verified.tarball_sha256 == hashlib.sha256(payload).hexdigest()
    assert dest.read_bytes() == payload

    # 2. SRI mismatch preserves existing dest, removes temp file, and never invokes extractor
    extractor_called = False

    def _fail_if_called(*args: object, **kwargs: object) -> object:
        nonlocal extractor_called
        extractor_called = True
        raise AssertionError("extractor must not be called on rejected tarball")

    monkeypatch.setattr(gop, "extract_grok_binary_from_tarball", _fail_if_called)
    dest.write_bytes(b"KEEP-OLD-TARBALL")
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.download_and_verify_grok_tarball(valid_url, wrong_sri, dest, opener=_FakeOpener(payload))
    assert exc.value.code == "grok_tarball_integrity_mismatch"
    assert dest.read_bytes() == b"KEEP-OLD-TARBALL"
    assert not extractor_called
    assert sorted(p.name for p in stage.iterdir()) == ["grok.tgz"]

    # 3. Oversized response rejected before SRI/extraction
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.download_and_verify_grok_tarball(
            valid_url,
            valid_sri,
            dest,
            max_tarball_bytes=len(payload) - 1,
            opener=_FakeOpener(payload),
        )
    assert exc.value.code == "grok_tarball_too_large"
    assert not extractor_called

    # 4. Non-HTTPS, disallowed host, userinfo, and disallowed redirect target rejected
    for bad_url, expected in [
        ("http://registry.npmjs.org/foo.tgz", "grok_tarball_url_invalid"),
        ("https://user:pass@registry.npmjs.org/foo.tgz", "grok_tarball_url_invalid"),
        ("https://evil.example.com/foo.tgz", "grok_tarball_host_disallowed"),
    ]:
        with pytest.raises(gop.OfflinePreflightError) as exc:
            gop.download_and_verify_grok_tarball(bad_url, valid_sri, dest, opener=_FakeOpener(payload))
        assert exc.value.code == expected

    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.download_and_verify_grok_tarball(
            valid_url,
            valid_sri,
            dest,
            opener=_FakeOpener(payload, final_url="https://evil.example.com/redirect.tgz"),
        )
    assert exc.value.code == "grok_tarball_host_disallowed"


def test_allowlisted_https_redirect_handler_blocks_downgrade_and_foreign_hosts() -> None:
    import urllib.request

    handler = gop._AllowlistedHttpsRedirectHandler(gop.GROK_ALLOWED_TARBALL_HOSTS)
    req = urllib.request.Request(
        "https://registry.npmjs.org/@xai-official/grok-linux-x64/-/grok-linux-x64-1.0.100.tgz"
    )

    # HTTP scheme downgrade rejected
    with pytest.raises(gop.OfflinePreflightError) as exc:
        handler.redirect_request(
            req, None, 302, "Found", {}, "http://registry.npmjs.org/downgraded.tgz"
        )
    assert exc.value.code == "grok_tarball_url_invalid"

    # Foreign HTTPS host rejected
    with pytest.raises(gop.OfflinePreflightError) as exc:
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://evil.example.com/redirected.tgz"
        )
    assert exc.value.code == "grok_tarball_host_disallowed"

    # Relative redirect on the same allowlisted HTTPS host succeeds
    redirected = handler.redirect_request(
        req, None, 302, "Found", {}, "/@xai-official/grok-linux-x64/-/canonical.tgz"
    )
    assert redirected is not None
    assert redirected.full_url == "https://registry.npmjs.org/@xai-official/grok-linux-x64/-/canonical.tgz"


def test_seat_portable_qualify_workflow_uses_grok_catalog_and_brotli_extractor() -> None:
    """Regression: seat-portable-qualify.yml must install [grok-catalog] and use the bounded
    download + brotli tarball extractor via ``python``."""
    wf_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "seat-portable-qualify.yml"
    if not wf_path.is_file():
        pytest.skip("workflow file absent in standalone Gate A test layout")
    text = wf_path.read_text(encoding="utf-8")
    assert 'python -m pip install -e "./phase-loop-runtime[grok-catalog]" pytest' in text
    assert 'python - "$STAGE_DIR"' in text
    assert "download_and_verify_grok_tarball(" in text
    assert "extract_grok_binary_from_tarball(" in text
    assert 'Path(member.name).name == "grok"' not in text


def test_diagnostic_sink_preserves_exact_transcript_and_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabling diagnostic_sink must not change a single field or digest of grok_jail_preflight.v1."""
    cand = tmp_path / "fake-grok"
    cand.write_bytes(b"\x7fELF" + b"\x00" * 60)
    os.chmod(cand, 0o755)
    launch_hex = "c" * 64

    def _passing_executor(
        verified_bin: Path, env: Mapping[str, str], seat_home: Path, timeout_s: float
    ) -> tuple[int, bool, bool]:
        import ssl
        import urllib.request

        ctx = ssl.create_default_context(cafile=os.fspath(seat_home.parent / "egress-ca.pem"))
        req = urllib.request.Request(
            f"https://127.0.0.1:{env['PREFLIGHT_STUB_PORT']}/v1/chat/completions",
            data=json.dumps({"nonce": env["PREFLIGHT_RUN_NONCE"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, context=ctx, timeout=5.0) as resp:
            assert resp.status == 200
        return 0, True, True

    tokens_run1 = iter(["11" * 16, "22" * 12])
    monkeypatch.setattr(gop.secrets, "token_hex", lambda n: next(tokens_run1))
    t_without = gop.run_offline_preflight(
        binary_path=cand,
        release_version="1.0.100",
        execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
        launch_digest_override=launch_hex,
        executor=_passing_executor,
    )

    tokens_run2 = iter(["11" * 16, "22" * 12])
    monkeypatch.setattr(gop.secrets, "token_hex", lambda n: next(tokens_run2))
    sink: dict[str, object] = {}
    t_with = gop.run_offline_preflight(
        binary_path=cand,
        release_version="1.0.100",
        execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
        launch_digest_override=launch_hex,
        executor=_passing_executor,
        diagnostic_sink=sink,
    )

    assert t_with == t_without
    assert t_with["offline_preflight_digest"] == t_without["offline_preflight_digest"]
    assert t_with["passed"] is True
    assert sink["timed_out"] is False
    assert sink["staged_config_unchanged"] is True
    assert sink["staged_masks_unchanged"] is True
    assert sink["staged_ca_unchanged"] is True
    assert sink["writable_layout_clean"] is True
    assert sink["unexpected_seat_home_count"] == 0
    assert sink["unexpected_seat_home_categories"] == []
    assert sink["observed_path_categories"] == ["post_chat_completions"]


def test_verify_transcript_not_passed_formats_only_safe_scalars_and_handles_malformed_obs() -> None:
    launch_hex = "a" * 64
    binary_hex = "b" * 64
    pctx = gop.compute_policy_context_digest()
    argv_hex = gjs.staged_argv_digest()
    compat = gop.compute_compatibility_digest(
        policy_version=gjs.POLICY_VERSION,
        policy_context_digest=pctx,
        launch_digest=launch_hex,
        argv_digest=argv_hex,
    )
    candidate_secret = "SECRET-CANDIDATE-TEXT-99999"
    obs = {
        "inference_request_reached": False,
        "inference_nonce_matched": "not-a-bool",
        "settings_requested": 1,  # int, not bool -> invalid
        "models_requested": False,
        "nonce_matched": False,
        "request_count": True,  # bool is not accepted as int -> invalid
        "observed_paths": [f"GET /{candidate_secret}"],
        "external_egress_attempted": True,
        "denied_targets": [f"{candidate_secret}.example.com:443"],
        "allowed_tunnels": "bad-int",
        "staged_unchanged": 1,  # int, not bool -> invalid
        "credential_shaped_writes": False,
        "network_isolated": True,
        "bwrap_jailed": True,
        "exit_code": f"evil-{candidate_secret}",
    }
    body = {
        "schema": gop.OFFLINE_PREFLIGHT_SCHEMA,
        "mode": gop.OFFLINE_PREFLIGHT_MODE,
        "execution_authority": gop.EXECUTION_AUTHORITY_CI_OIDC,
        "vendor": "grok",
        "release_version": "1.0.100",
        "arch": "x86_64",
        "binary_sha256": binary_hex,
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": pctx,
        "launch_digest": launch_hex,
        "argv_digest": argv_hex,
        "compatibility_digest": compat,
        "run_nonce": "n" * 24,
        "observations": obs,
        "passed": False,
    }
    transcript = {**body, "offline_preflight_digest": gop._jcs_sha256(body)}
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.verify_offline_preflight_transcript(
            transcript,
            expected_binary_sha256=binary_hex,
            expected_release_version="1.0.100",
            expected_arch="x86_64",
            expected_policy_version=gjs.POLICY_VERSION,
            expected_policy_context_digest=pctx,
            expected_launch_digest=launch_hex,
            expected_argv_digest=argv_hex,
            expected_compatibility_digest=compat,
        )
    assert exc.value.code == "transcript_not_passed"
    msg = str(exc.value)
    assert candidate_secret not in msg
    assert "exit_code=invalid" in msg
    assert "request_count=invalid" in msg
    assert "allowed_tunnels=invalid" in msg
    assert "staged_unchanged=invalid" in msg
    assert "denied_targets_count=1" in msg
    assert "observed_paths_count=1" in msg


def test_diagnostic_sink_and_failure_report_isolate_oversized_candidate_text_and_staged_state(
    tmp_path: Path,
) -> None:
    cand = tmp_path / "fake-grok"
    cand.write_bytes(b"\x7fELF" + b"\x00" * 60)
    os.chmod(cand, 0o755)
    launch_hex = "d" * 64
    weird_filename = "SUPER-SECRET-CANDIDATE-FILENAME-" + ("X" * 120)

    def _dirty_seat_home_executor(
        verified_bin: Path, env: Mapping[str, str], seat_home: Path, timeout_s: float
    ) -> tuple[int, bool, bool]:
        (seat_home / weird_filename).write_text("harmless\n", encoding="utf-8")
        (seat_home / "unexpected-subdir").mkdir()
        return 2, True, True

    sink: dict[str, object] = {}
    transcript = gop.run_offline_preflight(
        binary_path=cand,
        release_version="1.0.100",
        execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
        launch_digest_override=launch_hex,
        executor=_dirty_seat_home_executor,
        diagnostic_sink=sink,
    )
    assert transcript["passed"] is False
    assert sink["staged_config_unchanged"] is True
    assert sink["staged_masks_unchanged"] is True
    assert sink["staged_ca_unchanged"] is True
    assert sink["writable_layout_clean"] is False
    assert sink["unexpected_seat_home_count"] == 2
    assert sink["unexpected_seat_home_categories"] == ["unexpected_dir", "unexpected_file"]

    huge_candidate_str = "CANDIDATE_LEAK_" + ("Z" * 10000)
    tampered_diag = dict(sink)
    tampered_diag["stderr_categories"] = ["permission_denied", huge_candidate_str]
    tampered_diag["unexpected_seat_home_categories"] = ["unexpected_file", huge_candidate_str]
    tampered_obs = dict(transcript["observations"])
    tampered_obs["observed_paths"] = [f"GET /{huge_candidate_str}"]
    tampered_obs["denied_targets"] = [f"{huge_candidate_str}.evil.example:443"]

    report_str = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=tampered_obs,
        diagnostics=tampered_diag,
        error_code="transcript_not_passed",
    )
    assert len(report_str.encode("utf-8")) <= gop.OFFLINE_PREFLIGHT_FAILURE_REPORT_MAX_BYTES
    assert weird_filename not in report_str
    assert huge_candidate_str not in report_str
    assert transcript["run_nonce"] not in report_str
    assert "offline-preflight-dummy-" not in report_str
    parsed = json.loads(report_str)
    assert parsed["schema"] == gop.OFFLINE_PREFLIGHT_FAILURE_REPORT_SCHEMA
    assert parsed["diagnostics"]["stderr_categories"] == ["permission_denied"]
    assert parsed["diagnostics"]["unexpected_seat_home_categories"] == ["unexpected_file"]
    assert parsed["diagnostics"]["staged_config_unchanged"] is True
    assert parsed["diagnostics"]["writable_layout_clean"] is False
    assert parsed["observations"]["observed_path_categories"] == ["get_other"]
    assert parsed["observations"]["denied_target_categories"] == ["other_host"]

    # Enforced byte cap fallback when max_bytes is tiny
    capped = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=tampered_obs,
        diagnostics=tampered_diag,
        error_code="transcript_not_passed",
        max_bytes=200,
    )
    assert len(capped.encode("utf-8")) <= 200
    assert json.loads(capped)["truncated"] is True


def test_run_offline_preflight_timeout_populates_diagnostic_sink_and_reraises(
    tmp_path: Path,
) -> None:
    cand = tmp_path / "fake-grok"
    cand.write_bytes(b"\x7fELF" + b"\x00" * 60)
    os.chmod(cand, 0o755)
    launch_hex = "e" * 64
    raw_secret = b"SECRET_STDERR_LINE: TLS certificate handshake failed; unauthorized xai-secret-token-value\n" + (b"A" * 80000)

    def _timing_out_executor(
        verified_bin: Path, env: Mapping[str, str], seat_home: Path, timeout_s: float
    ) -> tuple[int, bool, bool]:
        raise subprocess.TimeoutExpired(cmd=["/seat/bin/grok"], timeout=timeout_s, output=b"out", stderr=raw_secret)

    sink: dict[str, object] = {}
    with pytest.raises(subprocess.TimeoutExpired):
        gop.run_offline_preflight(
            binary_path=cand,
            release_version="1.0.100",
            execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
            launch_digest_override=launch_hex,
            executor=_timing_out_executor,
            diagnostic_sink=sink,
        )

    assert sink["timed_out"] is True
    assert sink["exit_code"] is None
    assert sink["stdout_bytes"] == 3
    assert sink["stderr_bytes"] == len(raw_secret)
    assert "tls_error" in sink["stderr_categories"]
    assert "auth_error" in sink["stderr_categories"]
    assert sink["staged_config_unchanged"] is True
    assert sink["writable_layout_clean"] is True

    report_str = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=None,
        diagnostics=sink,
        error_code="candidate_timeout",
    )
    assert "SECRET_STDERR_LINE" not in report_str
    assert "xai-secret-token-value" not in report_str
    parsed = json.loads(report_str)
    assert parsed["error_code"] == "candidate_timeout"
    assert parsed["diagnostics"]["timed_out"] is True
    assert parsed["observations"] is None


def test_seat_portable_qualify_workflow_failure_upload_publication_boundary() -> None:
    """Verify failure diagnostics are isolated from the passing provenance artifact and raw transcript."""
    wf_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "seat-portable-qualify.yml"
    if not wf_path.is_file():
        pytest.skip("workflow file absent in standalone Gate A test layout")
    text = wf_path.read_text(encoding="utf-8")

    # Bundle creation stays strictly behind successful verification.
    verify_idx = text.index("verify_offline_preflight_transcript(")
    bundle_idx = text.index("bundle_out.write_text(")
    assert verify_idx < bundle_idx

    # Split out the two upload-artifact steps to check exact conditions, names, and paths.
    pass_marker = "- name: Upload candidate-bound portable qualification evidence artifact"
    fail_marker = "- name: Upload sanitized offline preflight failure report"
    assert pass_marker in text and fail_marker in text
    pass_block = text[text.index(pass_marker) : text.index(fail_marker)]
    fail_block = text[text.index(fail_marker) :]

    # Passing artifact upload runs only on success (no always/failure override).
    assert "if:" not in pass_block
    assert "portable-provenance-bundle.json" in pass_block

    # Failure upload runs strictly on failure(), includes run_id + run_attempt,
    # and never uploads raw grok-jail-preflight.json or portable-provenance-bundle.json.
    assert "if: failure()" in fail_block
    assert "${{ github.run_id }}-${{ github.run_attempt }}" in fail_block
    assert "${{ runner.temp }}/grok-jail-boundary.xml" in fail_block
    assert "${{ runner.temp }}/grok-jail-preflight-failure-report.json" in fail_block
    assert "grok-jail-preflight.json" not in fail_block
    assert "portable-provenance-bundle.json" not in fail_block


def test_classify_denied_targets_handles_unicode_digits_and_proxy_non_connect_records() -> None:
    """Regression: Unicode superscript digits and proxy-recorded non-CONNECT targets must
    classify as 'malformed' without raising ValueError or leaking candidate text."""
    import socket

    assert gop._parse_connect_authority("evil.example:²") is None
    assert gop._parse_connect_authority("evil.example:999999999999") is None
    assert gop._classify_denied_targets(["evil.example:²", "evil.example:999999999999"]) == (
        2,
        ["malformed"],
    )

    proxy = gop.LoopbackOnlyProxy(
        stub_port=65535,
        allowed_inference_targets=[("cli-chat-proxy.grok.com", 443)],
    )
    proxy.start()
    try:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0) as sock:
            sock.sendall(b"GET http://secret-candidate.example:\xc2\xb2/leak-path HTTP/1.1\r\nHost: secret-candidate.example\r\n\r\n")
            resp = sock.recv(4096)
        assert b"403" in resp
    finally:
        proxy.stop()

    obs = proxy.observations()
    assert obs["external_egress_attempted"] is True
    assert obs["denied_targets"]

    count, cats = gop._classify_denied_targets(obs["denied_targets"])
    assert count == len(obs["denied_targets"])
    assert cats == ["malformed"]

    report_str = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations={
            "denied_targets": obs["denied_targets"],
            "observed_paths": [],
            "external_egress_attempted": True,
            "exit_code": 1,
        },
        diagnostics={"denied_targets_count": count, "denied_target_categories": cats},
        error_code="transcript_not_passed",
    )
    assert "secret-candidate.example" not in report_str
    assert "leak-path" not in report_str
    assert json.loads(report_str)["observations"]["denied_target_categories"] == ["malformed"]


def test_timeout_preserves_exact_exception_identity_even_if_post_timeout_inspection_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: post-timeout inspection must be best-effort and never mask TimeoutExpired."""
    cand = tmp_path / "fake-grok"
    cand.write_bytes(b"\x7fELF" + b"\x00" * 60)
    os.chmod(cand, 0o755)
    launch_hex = "f" * 64

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise OSError("post-timeout inspection boom")

    monkeypatch.setattr(gop, "_inspect_writable_mounts", _boom)

    # 1. Without diagnostic_sink: exact TimeoutExpired preserved without running post-timeout inspection.
    exc_no_sink = subprocess.TimeoutExpired(cmd=["/seat/bin/grok"], timeout=1.0, output=b"", stderr=b"")

    def _raise_no_sink(
        verified_bin: Path, env: Mapping[str, str], seat_home: Path, timeout_s: float
    ) -> tuple[int, bool, bool]:
        raise exc_no_sink

    with pytest.raises(subprocess.TimeoutExpired) as caught_no_sink:
        gop.run_offline_preflight(
            binary_path=cand,
            release_version="1.0.100",
            execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
            launch_digest_override=launch_hex,
            executor=_raise_no_sink,
        )
    assert caught_no_sink.value is exc_no_sink

    # 2. With diagnostic_sink: exact TimeoutExpired still preserved and sink records timed_out=True.
    exc_with_sink = subprocess.TimeoutExpired(
        cmd=["/seat/bin/grok"],
        timeout=1.0,
        output=b"abc",
        stderr=b"connection refused",
    )

    def _raise_with_sink(
        verified_bin: Path, env: Mapping[str, str], seat_home: Path, timeout_s: float
    ) -> tuple[int, bool, bool]:
        raise exc_with_sink

    sink: dict[str, object] = {}
    with pytest.raises(subprocess.TimeoutExpired) as caught_with_sink:
        gop.run_offline_preflight(
            binary_path=cand,
            release_version="1.0.100",
            execution_authority=gop.EXECUTION_AUTHORITY_CI_OIDC,
            launch_digest_override=launch_hex,
            executor=_raise_with_sink,
            diagnostic_sink=sink,
        )
    assert caught_with_sink.value is exc_with_sink
    assert sink["timed_out"] is True
    assert sink["stderr_categories"] == ["connection_refused"]
    assert sink["staged_config_unchanged"] is None
    assert sink["writable_layout_clean"] is None

    report_str = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=None,
        diagnostics=sink,
        error_code="candidate_timeout",
    )
    parsed = json.loads(report_str)
    assert parsed["diagnostics"]["timed_out"] is True
    assert parsed["diagnostics"]["staged_config_unchanged"] is None


def test_oversized_integers_and_newline_cap_in_failure_formatter_and_report() -> None:
    """Regression: giant ints like 10**5000 must not trigger ValueError before cap/formatting,
    and report + trailing newline must fit within max_bytes."""
    giant = 10**5000
    launch_hex = "a" * 64
    binary_hex = "b" * 64
    pctx = gop.compute_policy_context_digest()
    argv_hex = gjs.staged_argv_digest()
    compat = gop.compute_compatibility_digest(
        policy_version=gjs.POLICY_VERSION,
        policy_context_digest=pctx,
        launch_digest=launch_hex,
        argv_digest=argv_hex,
    )
    obs = {
        "inference_request_reached": False,
        "inference_nonce_matched": False,
        "settings_requested": False,
        "models_requested": False,
        "nonce_matched": False,
        "request_count": giant,
        "observed_paths": [],
        "external_egress_attempted": False,
        "denied_targets": [],
        "allowed_tunnels": giant,
        "staged_unchanged": True,
        "credential_shaped_writes": False,
        "network_isolated": True,
        "bwrap_jailed": True,
        "exit_code": giant,
    }
    body = {
        "schema": gop.OFFLINE_PREFLIGHT_SCHEMA,
        "mode": gop.OFFLINE_PREFLIGHT_MODE,
        "execution_authority": gop.EXECUTION_AUTHORITY_CI_OIDC,
        "vendor": "grok",
        "release_version": "1.0.100",
        "arch": "x86_64",
        "binary_sha256": binary_hex,
        "policy_version": gjs.POLICY_VERSION,
        "policy_context_digest": pctx,
        "launch_digest": launch_hex,
        "argv_digest": argv_hex,
        "compatibility_digest": compat,
        "run_nonce": "n" * 24,
        "observations": obs,
        "passed": False,
    }
    # Pass a placeholder digest; verifier reaches transcript_not_passed before digest check.
    transcript = {**body, "offline_preflight_digest": "0" * 64}
    with pytest.raises(gop.OfflinePreflightError) as exc:
        gop.verify_offline_preflight_transcript(
            transcript,
            expected_binary_sha256=binary_hex,
            expected_release_version="1.0.100",
            expected_arch="x86_64",
            expected_policy_version=gjs.POLICY_VERSION,
            expected_policy_context_digest=pctx,
            expected_launch_digest=launch_hex,
            expected_argv_digest=argv_hex,
            expected_compatibility_digest=compat,
        )
    assert exc.value.code == "transcript_not_passed"
    msg = str(exc.value)
    assert "exit_code=invalid" in msg
    assert "request_count=invalid" in msg
    assert "allowed_tunnels=invalid" in msg

    diag_payload = {
        "timed_out": False,
        "stdout_bytes": giant,
        "stderr_bytes": -5,
        "exit_code": giant,
        "request_count": giant,
    }
    full_report = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=obs,
        diagnostics=diag_payload,
        error_code="transcript_not_passed",
    )
    assert len((full_report + "\n").encode("utf-8")) <= gop.OFFLINE_PREFLIGHT_FAILURE_REPORT_MAX_BYTES
    parsed = json.loads(full_report)
    assert parsed["observations"]["exit_code"] == "invalid"
    assert parsed["observations"]["request_count"] == "invalid"
    assert parsed["observations"]["allowed_tunnels"] == "invalid"
    assert parsed["diagnostics"]["stdout_bytes"] == "invalid"
    assert parsed["diagnostics"]["stderr_bytes"] == "invalid"
    assert parsed["diagnostics"]["exit_code"] == "invalid"

    # Boundary: if max_bytes equals len(full_report) exactly, reserving 1 byte for "\n"
    # must trigger the compact fallback so (report + "\n") still fits within max_bytes.
    exact_cap = len(full_report.encode("utf-8"))
    bounded = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=obs,
        diagnostics=diag_payload,
        error_code="transcript_not_passed",
        max_bytes=exact_cap,
    )
    assert len((bounded + "\n").encode("utf-8")) <= exact_cap
    assert json.loads(bounded)["truncated"] is True


def test_synthetic_offline_auth_entry_passes_seat_grok_credential_and_has_rfc3339_jwt_shape(
    tmp_path: Path,
) -> None:
    """Verify the fabricated offline auth.json matches the RFC 3339 + 3-part JWT OIDC sign-in shape."""
    import base64
    import stat
    import time

    from phase_loop_runtime import seat_grok_credential as cred

    now_s = int(time.time())
    dummy_token = "offline-preflight-dummy-deadbeef1234"
    bearer, auth_doc = gop._build_synthetic_offline_auth_entry(dummy_token, now_epoch=now_s)
    parts = bearer.split(".")
    assert len(parts) == 3
    assert all(parts)
    assert not bearer.startswith("xai-")

    def _dec_b64url(seg: str) -> dict[str, object]:
        pad = "=" * ((4 - len(seg) % 4) % 4)
        return json.loads(base64.urlsafe_b64decode(seg + pad).decode("utf-8"))

    hdr = _dec_b64url(parts[0])
    claims = _dec_b64url(parts[1])
    assert hdr["alg"] == "RS256" and hdr["alg"] != "none"
    assert hdr["typ"] == "JWT"
    assert claims["exp"] == now_s + 3600
    assert claims["iat"] == now_s
    assert claims["jti"] == dummy_token

    raw = json.dumps(auth_doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    parsed = cred._sign_in_entry(raw)
    assert parsed is not None
    _doc, entry = parsed
    assert entry["key"] == bearer
    assert entry["auth_mode"] == "oidc"
    assert isinstance(entry["create_time"], str) and entry["create_time"].endswith("Z")
    assert cred._expiry(entry["create_time"]) == claims["iat"]
    assert isinstance(entry["expires_at"], str) and entry["expires_at"].endswith("Z")
    assert entry["user_id"] == "offline-preflight-dummy-user"
    assert entry["oidc_issuer"] == "https://auth.x.ai"
    assert entry["oidc_client_id"] == "grok-build"
    assert entry["coding_data_retention_opt_out"] is True
    expiry_epoch = cred._expiry(entry["expires_at"])
    assert expiry_epoch == now_s + 3600

    # Also verify the bytes actually staged on disk by _stage_offline_preflight_tree().
    ca_src = tmp_path / "dummy-ca.pem"
    ca_src.write_bytes(b"-----BEGIN CERTIFICATE-----\nDUMMY\n-----END CERTIFICATE-----\n")
    grok_config, _masks, _ca, _seat_home = gop._stage_offline_preflight_tree(
        tmp_path / "review",
        config_bytes=gjs.staged_config_bytes(),
        ca_cert_src=ca_src,
        dummy_token=dummy_token,
    )
    staged_auth = grok_config / "auth.json"
    assert stat.S_IMODE(staged_auth.stat().st_mode) == 0o400
    staged_parsed = cred._sign_in_entry(staged_auth.read_bytes())
    assert staged_parsed is not None
    _staged_doc, staged_entry = staged_parsed
    assert staged_entry["auth_mode"] == "oidc"
    assert staged_entry["oidc_issuer"] == "https://auth.x.ai"
    assert staged_entry["oidc_client_id"] == "grok-build"
    assert staged_entry["coding_data_retention_opt_out"] is True
    staged_exp = cred._expiry(staged_entry["expires_at"])
    assert staged_exp is not None and staged_exp > now_s


def test_inspect_writable_mounts_catches_each_marker_independently(tmp_path: Path) -> None:
    """Prove raw dummy_token and fabricated staged bearer each trigger (True, True) alone
    when written into an expected writable lock file."""
    from phase_loop_runtime import seat_profile_grok as profile

    dummy_token = "offline-preflight-dummy-0123456789abcdef"
    staged_bearer, _ = gop._build_synthetic_offline_auth_entry(dummy_token, now_epoch=1796000000)

    def _make_clean_seat_home(name: str) -> tuple[Path, Path]:
        seat_home = tmp_path / name
        grok_rw = seat_home / profile.HOST_GROK_WRITABLE_DIRNAME
        grok_rw.mkdir(parents=True)
        for lock_name in profile.WRITABLE_LOCKS:
            (grok_rw / lock_name).write_bytes(b"")
        return seat_home, grok_rw / profile.WRITABLE_LOCKS[0]

    # 1. Clean lock files -> (True, False)
    home_clean, _ = _make_clean_seat_home("clean")
    assert gop._inspect_writable_mounts(
        home_clean,
        dummy_token.encode("utf-8"),
        extra_markers=(staged_bearer.encode("utf-8"),),
    ) == (True, False)

    # 2. Raw dummy_token alone inside an expected lock file -> (True, True)
    home_nonce, lock_nonce = _make_clean_seat_home("nonce_only")
    lock_nonce.write_bytes(dummy_token.encode("utf-8"))
    assert gop._inspect_writable_mounts(
        home_nonce,
        dummy_token.encode("utf-8"),
        extra_markers=(staged_bearer.encode("utf-8"),),
    ) == (True, True)

    # 3. Fabricated staged bearer alone inside an expected lock file -> (True, True)
    home_bearer, lock_bearer = _make_clean_seat_home("bearer_only")
    lock_bearer.write_bytes(staged_bearer.encode("utf-8"))
    assert gop._inspect_writable_mounts(
        home_bearer,
        dummy_token.encode("utf-8"),
        extra_markers=(staged_bearer.encode("utf-8"),),
    ) == (True, True)


def test_stderr_classifier_distinguishes_auth_subcategories() -> None:
    """Verify allowlisted auth subcategories sharpen CI failure reports without leaking raw text."""
    cats_missing = gop._classify_stderr_bytes(b"Error: Not authenticated. Set XAI_API_KEY or run grok login. SECRET_RAW_TEXT")
    assert "auth_error" in cats_missing
    assert "auth_missing_credentials" in cats_missing

    cats_token = gop._classify_stderr_bytes(b"JWT decode failed: expired token SECRET_RAW_TEXT")
    assert "auth_error" in cats_token
    assert "auth_token_invalid_or_expired" in cats_token

    cats_store = gop._classify_stderr_bytes(b"Failed to parse /seat/home/.grok/auth.json SECRET_RAW_TEXT")
    assert "auth_error" in cats_store
    assert "auth_store_parse_error" in cats_store

    # Negative cases: benign status or permission error must not trigger parse/token-invalid labels.
    cats_benign = gop._classify_stderr_bytes(b"Loaded JWT from /seat/home/.grok/auth.json successfully")
    assert "auth_token_invalid_or_expired" not in cats_benign
    assert "auth_store_parse_error" not in cats_benign

    cats_perm = gop._classify_stderr_bytes(b"Permission denied reading /seat/home/.grok/auth.json")
    assert "permission_denied" in cats_perm
    assert "auth_store_parse_error" not in cats_perm
    assert "auth_token_invalid_or_expired" not in cats_perm

    report_str = gop.build_offline_preflight_failure_report(
        release_version="1.0.100",
        arch="x86_64",
        observations=None,
        diagnostics={"timed_out": False, "stderr_categories": cats_missing + cats_token + cats_store},
        error_code="transcript_not_passed",
    )
    assert "SECRET_RAW_TEXT" not in report_str
    parsed = json.loads(report_str)
    assert set(parsed["diagnostics"]["stderr_categories"]) == {
        "auth_error",
        "auth_missing_credentials",
        "auth_store_parse_error",
        "auth_token_invalid_or_expired",
        "json_or_toml_error",
    }


def test_loopback_stub_server_sse_framing_and_strict_scope(tmp_path: Path) -> None:
    """Verify SSE streaming applies only to /v1/chat/completions with literal JSON true,
    using a fresh stub per case and parsing every SSE frame through [DONE]."""
    import ssl
    import urllib.request

    ca_cert, srv_cert, srv_key = gop._generate_ephemeral_loopback_pki(
        tmp_path / "pki",
        inference_hosts=("cli-chat-proxy.grok.com",),
    )
    ctx = ssl.create_default_context(cafile=os.fspath(ca_cert))

    def _post_with_fresh_stub(
        path: str, payload: bytes, nonce: str
    ) -> tuple[str, int, bytes, dict[str, object]]:
        stub = gop.LoopbackStubServer(server_cert=srv_cert, server_key=srv_key, run_nonce=nonce)
        stub.start()
        try:
            req = urllib.request.Request(
                f"https://127.0.0.1:{stub.port}{path}",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, context=ctx, timeout=5.0) as resp:
                assert resp.status == 200
                ctype = resp.headers.get("Content-Type", "")
                clen = int(resp.headers.get("Content-Length", "-1"))
                raw = resp.read()
            return ctype, clen, raw, stub.observations()
        finally:
            stub.stop()

    # 1. /v1/chat/completions with literal "stream": true -> properly framed SSE through [DONE]
    sse_nonce = "a1" * 16
    sse_body = json.dumps({"model": "grok-4.7", "stream": True, "messages": [{"role": "user", "content": sse_nonce}]}).encode("utf-8")
    ctype, clen, raw, obs = _post_with_fresh_stub("/v1/chat/completions", sse_body, sse_nonce)
    assert ctype == "text/event-stream"
    assert clen == len(raw)
    text = raw.decode("utf-8")
    assert text.endswith("\n\n")
    frames = [frame for frame in text.split("\n\n") if frame]
    assert len(frames) == 3
    assert all(frame.startswith("data: ") for frame in frames)
    chunk0 = json.loads(frames[0].removeprefix("data: "))
    chunk1 = json.loads(frames[1].removeprefix("data: "))
    assert frames[2] == "data: [DONE]"
    assert chunk0["object"] == "chat.completion.chunk"
    assert chunk0["choices"][0]["delta"]["content"] == f"ok:{sse_nonce}"
    assert chunk0["choices"][0]["finish_reason"] is None
    assert chunk1["choices"][0]["delta"] == {}
    assert chunk1["choices"][0]["finish_reason"] == "stop"
    assert obs["inference_request_reached"] is True
    assert obs["inference_nonce_matched"] is True
    assert obs["nonce_matched"] is True

    # 2. Non-streaming, non-boolean, malformed, non-object, and other-path POSTs stay application/json
    json_cases = [
        ("/v1/chat/completions", json.dumps({"stream": False, "nonce": "b1" * 16}).encode("utf-8"), "b1" * 16, True),
        ("/v1/chat/completions", json.dumps({"stream": "true", "nonce": "b2" * 16}).encode("utf-8"), "b2" * 16, True),
        ("/v1/chat/completions", json.dumps({"stream": 1, "nonce": "b3" * 16}).encode("utf-8"), "b3" * 16, True),
        ("/v1/chat/completions", json.dumps(["not", "an", "object", "b4" * 16]).encode("utf-8"), "b4" * 16, True),
        ("/v1/chat/completions", b"{malformed " + ("b5" * 16).encode("ascii"), "b5" * 16, True),
        ("/v1/chat/completions", b'{"stream":true,"extra":NaN,"nonce":"' + ("b7" * 16).encode("ascii") + b'"}', "b7" * 16, True),
        ("/v1/chat/completions", b'{"stream":true,"extra":Infinity,"nonce":"' + ("b8" * 16).encode("ascii") + b'"}', "b8" * 16, True),
        ("/v1/chat/completions", (b"[" * 2000) + b'"' + ("b9" * 16).encode("ascii") + b'"' + (b"]" * 2000), "b9" * 16, True),
        ("/v1/responses", json.dumps({"stream": True, "nonce": "b6" * 16}).encode("utf-8"), "b6" * 16, True),
    ]
    for path, body, nonce, expect_nonce in json_cases:
        ctype, clen, raw, obs = _post_with_fresh_stub(path, body, nonce)
        assert ctype == "application/json", (path, body)
        assert clen == len(raw)
        doc = json.loads(raw.decode("utf-8"))
        assert doc["object"] == "chat.completion"
        assert doc["choices"][0]["message"]["content"] == f"ok:{nonce}"
        assert obs["inference_request_reached"] is True
        assert obs["inference_nonce_matched"] is expect_nonce
        assert obs["nonce_matched"] is expect_nonce
