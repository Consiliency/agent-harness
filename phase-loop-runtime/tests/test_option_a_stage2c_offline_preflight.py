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
import os
import shutil
import stat
from pathlib import Path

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
assert isinstance(sign_in_entry.get("key"), str) and sign_in_entry["key"].startswith("offline-preflight-dummy-")
assert isinstance(sign_in_entry.get("expires_at"), int) and sign_in_entry["expires_at"] > 0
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
