"""Tests for Consiliency/agent-harness#2297: governed projection of bare
``uvx``/``pmcp`` and paired ``node``/``npx`` research runtimes outside
``/usr/bin:/bin`` into the owned seat profile.
"""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from phase_loop_runtime import (
    panel_invoker as pi,
    sandbox_egress,
    seat_research_runtime as srr,
)
from phase_loop_runtime.advisor_board.research import (
    ResearchUnavailable,
    materialize_research_run,
    probe_research_capability,
)
from phase_loop_runtime.advisor_board.schema import ResearchPolicy

_LINUX_BWRAP = pytest.mark.skipif(
    not (sys.platform.startswith("linux") and Path("/usr/bin/bwrap").is_file()),
    reason="requires Linux with /usr/bin/bwrap",
)

_CAPABILITIES_JSON = json.dumps(
    {
        "pmcp_version": "1.20.0",
        "capabilities": [
            {
                "name": "scoped_advisor_audit.v1",
                "activation_requires": [
                    "explicit_policy",
                    "gateway_tool_filtering",
                    "typed_correlations",
                    "explicit_audit_jsonl",
                    "unique_lock_dir",
                    "terminal_completion_fsync",
                ],
            }
        ],
    }
)


def _bwrap_usable() -> bool:
    if not (sys.platform.startswith("linux") and Path("/usr/bin/bwrap").is_file()):
        return False
    cmd = ["/usr/bin/bwrap", "--ro-bind", "/usr", "/usr", "--ro-bind", "/bin", "/bin"]
    for lib in ("/lib", "/lib64", "/lib32", "/libx32"):
        if Path(lib).exists():
            cmd.extend(("--ro-bind", lib, lib))
    cmd.extend(("--unshare-user", "--", "/bin/true"))
    res = subprocess.run(cmd, capture_output=True, check=False)
    return res.returncode == 0


def _make_fake_elf(path: Path) -> None:
    """Create a minimal ELF-magic regular file (not executed; used for admission/layout tests)."""
    path.write_bytes(b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 56)
    path.chmod(0o700)


def _make_fake_npm_release(root: Path) -> tuple[Path, Path, Path]:
    """Build a trusted dev0-shaped node-release + npm package tree under ``root``."""
    node_bin = root / "node-release" / "bin"
    node_bin.mkdir(parents=True, mode=0o700)
    npm_pkg = root / "npm" / "node_modules" / "npm"
    (npm_pkg / "bin").mkdir(parents=True, mode=0o700)
    (npm_pkg / "lib").mkdir(parents=True, mode=0o700)
    (npm_pkg / "node_modules" / ".bin").mkdir(parents=True, mode=0o700)
    (npm_pkg / "node_modules" / "helper").mkdir(parents=True, mode=0o700)

    (npm_pkg / "package.json").write_text(json.dumps({"name": "npm", "version": "11.0.0"}), encoding="utf-8")
    (npm_pkg / "package.json").chmod(0o600)
    npx_cli = npm_pkg / "bin" / "npx-cli.js"
    npx_cli.write_text("#!/usr/bin/env node\nrequire('../lib/cli.js')\n", encoding="utf-8")
    npx_cli.chmod(0o700)
    (npm_pkg / "lib" / "cli.js").write_text("console.log('ok');\n", encoding="utf-8")
    (npm_pkg / "lib" / "cli.js").chmod(0o600)
    helper_js = npm_pkg / "node_modules" / "helper" / "index.js"
    helper_js.write_text("module.exports = 1;\n", encoding="utf-8")
    helper_js.chmod(0o600)
    os.symlink("../helper/index.js", npm_pkg / "node_modules" / ".bin" / "helper")

    node_exe = node_bin / "node"
    _make_fake_elf(node_exe)
    os.symlink(str(npx_cli), node_bin / "npx")
    return node_bin, node_exe, npm_pkg


def _make_dev0_wrapper_tree(root: Path, *, with_sibling_uv: bool = True) -> tuple[Path, Path, Path]:
    """Build a dev0-shaped ``current/bin/uvx`` wrapper -> ``python/bin/{uvx,uv}`` + paired node/npm."""
    node_bin, _node_exe, npm_pkg = _make_fake_npm_release(root)
    py_bin = root / "python" / "bin"
    py_bin.mkdir(parents=True, mode=0o700)
    _make_fake_elf(py_bin / "uvx")
    if with_sibling_uv:
        _make_fake_elf(py_bin / "uv")

    current_bin = root / "current" / "bin"
    current_bin.mkdir(parents=True, mode=0o700)
    uvx_wrap = current_bin / "uvx"
    uvx_wrap.write_text(
        f'#!/bin/sh\nexport PATH={node_bin}:"$PATH"\nexec {py_bin / "uvx"} "$@"\n',
        encoding="utf-8",
    )
    uvx_wrap.chmod(0o700)
    return current_bin, py_bin, npm_pkg


# --- Unit & admission invariant tests ---------------------------------------------------------

def test_dev0_wrapper_projects_paired_uvx_uv_in_private_libexec_and_immutable_npm_snapshot(tmp_path):
    current_bin, _py_bin, npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
    staging = tmp_path / "staging"
    rt = srr.open_research_runtime(
        pmcp_command=("uvx", "--from", "pmcp==1.20.0", "pmcp"),
        env={"PATH": f"{current_bin}:/usr/bin:/bin"},
        staging_root=staging,
    )
    assert rt is not None
    try:
        assert rt.identity.layout == "paired_uvx_uv"
        assert rt.identity.helper_layout == "paired_release"
        assert rt.identity.sibling_uv_sha256 is not None
        assert rt.identity.npm_snapshot_digest is not None
        assert rt.npm_snapshot_dir is not None

        dests = {f.destination for f in rt.files}
        # uvx and uv live in private libexec/; ONLY uvx is symlinked into public bin/
        assert f"{srr.RESEARCH_RUNTIME_LIBEXEC}/uvx" in dests
        assert f"{srr.RESEARCH_RUNTIME_LIBEXEC}/uv" in dests
        assert f"{srr.RESEARCH_RUNTIME_BIN}/uv" not in dests
        assert f"{srr.RESEARCH_RUNTIME_BIN}/node" in dests
        assert (f"{srr.RESEARCH_RUNTIME_LIBEXEC}/uvx", f"{srr.RESEARCH_RUNTIME_BIN}/uvx") in rt.symlinks
        assert (f"{srr.RESEARCH_RUNTIME_NPM_DIR}/bin/npx-cli.js", f"{srr.RESEARCH_RUNTIME_BIN}/npx") in rt.symlinks

        # Immutable npm snapshot is decoupled from later edits to the host source tree.
        host_cli = npm_pkg / "lib" / "cli.js"
        host_cli.write_text("console.log('HOST_MUTATED');\n", encoding="utf-8")
        assert (rt.npm_snapshot_dir / "lib" / "cli.js").read_text(encoding="utf-8") == "console.log('ok');\n"
        # Snapshot revalidation still passes because the host mutation did not touch the snapshot.
        rt.revalidate()

        # Tampering with the snapshot itself fails revalidation closed.
        os.chmod(rt.npm_snapshot_dir / "lib", 0o700)
        os.chmod(rt.npm_snapshot_dir / "lib" / "cli.js", 0o600)
        (rt.npm_snapshot_dir / "lib" / "cli.js").write_text("console.log('SNAP_TAMPERED');\n", encoding="utf-8")
        os.chmod(rt.npm_snapshot_dir / "lib" / "cli.js", 0o444)
        os.chmod(rt.npm_snapshot_dir / "lib", 0o555)
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
            rt.revalidate()
    finally:
        rt.close()
        assert rt.npm_snapshot_holder is None


def test_elf_uvx_without_sibling_uv_is_refused_fail_closed(tmp_path):
    """Deterministic paired layout: ELF uvx without a trusted sibling uv ELF is refused."""
    current_bin, _py_bin, _npm_pkg = _make_dev0_wrapper_tree(tmp_path / "no-uv", with_sibling_uv=False)
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        srr.open_research_runtime(
            pmcp_command=("uvx", "--from", "pmcp==1.20.0", "pmcp"),
            env={"PATH": f"{current_bin}:/usr/bin:/bin"},
            staging_root=tmp_path / "staging",
        )


def test_untrusted_first_match_stops_admission_without_falling_through(tmp_path):
    """An untrusted first executable match on PATH refuses even if a trusted match follows."""
    bad_dir = tmp_path / "world-writable"
    bad_dir.mkdir(mode=0o777)
    os.chmod(bad_dir, 0o777)
    bad_uvx = bad_dir / "uvx"
    bad_uvx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bad_uvx.chmod(0o755)

    good_dir, _, _ = _make_dev0_wrapper_tree(tmp_path / "good")
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        srr.open_research_runtime(
            pmcp_command=("uvx", "--from", "pmcp==1.20.0", "pmcp"),
            env={"PATH": f"{bad_dir}:{good_dir}:/usr/bin:/bin"},
            staging_root=tmp_path / "staging",
        )


def test_unsupported_project_runtime_dispatcher_for_npx_is_refused(tmp_path):
    """dev0's top-level `/opt/consiliency/tooling/current/bin/npx` invokes project_runtime.py
    and must be refused rather than silently accepted."""
    bin_dir = tmp_path / "dispatcher-bin"
    bin_dir.mkdir(mode=0o700)
    uvx = bin_dir / "uvx"
    uvx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    uvx.chmod(0o700)
    npx = bin_dir / "npx"
    npx.write_text(
        '#!/bin/sh\nexec /usr/bin/python3 /opt/consiliency/tooling/releases/sync/source/lib/project_runtime.py /a /b npx "$@"\n',
        encoding="utf-8",
    )
    npx.chmod(0o700)

    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        srr.open_research_runtime(
            pmcp_command=("uvx", "--from", "pmcp==1.20.0", "pmcp"),
            env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
            staging_root=tmp_path / "staging",
        )


@pytest.mark.parametrize("bad_name", ["sh", "rg", "codex", "python3", "uv", "../uvx"])
def test_forbidden_bare_launcher_names_are_refused(tmp_path, bad_name):
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        srr.open_research_runtime(
            pmcp_command=(bad_name,),
            env={"PATH": "/usr/bin:/bin"},
            staging_root=tmp_path / "staging",
        )


@pytest.mark.parametrize("attack", ["escape", "cycle", "dangling", "hardlink"])
def test_npm_snapshot_rejects_symlink_attacks_and_hardlinks(tmp_path, attack):
    current_bin, _py_bin, npm_pkg = _make_dev0_wrapper_tree(tmp_path / f"attack-{attack}")
    if attack == "escape":
        os.symlink("../../../../../../etc/passwd", npm_pkg / "lib" / "bad-link")
    elif attack == "cycle":
        os.symlink("b", npm_pkg / "lib" / "a")
        os.symlink("a", npm_pkg / "lib" / "b")
    elif attack == "dangling":
        os.symlink("does-not-exist.js", npm_pkg / "lib" / "broken")
    elif attack == "hardlink":
        os.link(npm_pkg / "lib" / "cli.js", npm_pkg / "lib" / "cli-hardlink.js")

    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        srr.open_research_runtime(
            pmcp_command=("uvx", "--from", "pmcp==1.20.0", "pmcp"),
            env={"PATH": f"{current_bin}:/usr/bin:/bin"},
            staging_root=tmp_path / "staging",
        )


def test_probe_execution_unit_runs_from_verified_snapshot_and_binds_identity(tmp_path):
    """Host capability probe runs from a private verified snapshot (not the mutable host path)
    with snapshotted helper paths on PATH, and binds launcher_identity onto ResearchSeatConfig."""
    bin_dir = tmp_path / "probe-bin"
    bin_dir.mkdir(mode=0o700)
    marker_file = tmp_path / "probe-observed.json"
    uvx = bin_dir / "uvx"
    uvx.write_text(
        "#!/bin/sh\n"
        f'printf \'{{"argv0":"%s","path":"%s","npx":"%s"}}\\n\' "$0" "$PATH" "$(command -v npx)" > {marker_file}\n'
        f"printf '%s\\n' '{_CAPABILITIES_JSON}'\n",
        encoding="utf-8",
    )
    uvx.chmod(0o700)
    npx = bin_dir / "npx"
    npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    npx.chmod(0o700)

    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c")],
        env=env,
        root=tmp_path / "run",
    )
    try:
        seat = run.seats[0]
        assert seat.launcher_identity is not None
        assert seat.launcher_identity.layout == "standalone"
        assert seat.launcher_identity.helper_layout == "standalone_npx"
        assert seat.require_provider_helpers is True
        assert seat.allow_unprobed_fixture is False

        observed = json.loads(marker_file.read_text(encoding="utf-8"))
        # Host probe executes directly via /proc/self/fd/<exec_fd> (never reopening host path).
        assert observed["argv0"].startswith("/proc/self/fd/")
        assert str(bin_dir) not in observed["argv0"]
        assert "pl-research-probe-" in observed["npx"]
        assert str(bin_dir) not in observed["path"]
    finally:
        run.close()


def test_provider_review_refuses_missing_launcher_identity_or_drift_and_preserves_absolute_1524(tmp_path):
    """Under PROVIDER_REVIEW:
    1. A bare-launcher ResearchSeatConfig without launcher_identity (and allow_unprobed_fixture=False)
       fails closed.
    2. A tampered launcher after host probe fails closed on identity mismatch.
    3. An explicit absolute pmcp_command stays on the Consiliency/agent-harness#1524 path
       through production materialization even when ambient PATH starts with a dev0-style
       project_runtime.py npx dispatcher."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(mode=0o700)
    uvx = bin_dir / "uvx"
    uvx.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    uvx.chmod(0o700)
    npx = bin_dir / "npx"
    npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    npx.chmod(0o700)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c")],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        root=tmp_path / "run",
    )
    try:
        seat = run.seats[0]
        # 1. Missing launcher_identity under PROVIDER_REVIEW fails closed.
        unprobed = replace(seat, launcher_identity=None, allow_unprobed_fixture=False)
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
            with pi._seat_command_profile(
                ["/bin/sh", "-c", "true"],
                env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
                cwd=out_dir,
                role=pi.SeatLaunchRole.PROVIDER_REVIEW,
                research_seat=unprobed,
            ):
                pytest.fail("unprobed bare launcher was admitted under PROVIDER_REVIEW")

        # 2. Mutating uvx after probe fails closed on identity mismatch.
        uvx.write_text("#!/bin/sh\necho tampered\n", encoding="utf-8")
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
            with pi._seat_command_profile(
                ["/bin/sh", "-c", "true"],
                env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
                cwd=out_dir,
                role=pi.SeatLaunchRole.PROVIDER_REVIEW,
                research_seat=seat,
            ):
                pytest.fail("drifted launcher was admitted")
    finally:
        run.close()

    # 3. Explicit absolute pmcp_command through production materialize_research_run stays
    # admitted even when ambient PATH has a dev0-style project_runtime.py npx dispatcher.
    dispatcher_bin = tmp_path / "dispatcher-bin"
    dispatcher_bin.mkdir(mode=0o700)
    disp_npx = dispatcher_bin / "npx"
    disp_npx.write_text(
        "#!/bin/sh\nexec /usr/bin/python3 -I /opt/consiliency/tooling/lib/project_runtime.py npx \"$@\"\n",
        encoding="utf-8",
    )
    disp_npx.chmod(0o700)
    abs_pmcp = tmp_path / "custom-pmcp"
    abs_pmcp.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    abs_pmcp.chmod(0o700)

    abs_env = {"PATH": f"{dispatcher_bin}:/usr/bin:/bin"}
    abs_run = materialize_research_run(
        ResearchPolicy(enabled=True, pmcp_command=(str(abs_pmcp),)),
        [("codex", "codex:m:high:c")],
        env=abs_env,
        root=tmp_path / "abs-run",
    )
    try:
        abs_seat = abs_run.seats[0]
        assert abs_seat.require_provider_helpers is False
        assert abs_seat.launcher_identity is None
        with pi._seat_command_profile(
            ["/bin/sh", "-c", "true"],
            env=abs_env,
            cwd=out_dir,
            role=pi.SeatLaunchRole.PROVIDER_REVIEW,
            research_seat=abs_seat,
        ) as (_owned, profile):
            assert abs_pmcp in profile.readonly_files
            assert profile.research_runtime is None
    finally:
        abs_run.close()


def test_probe_research_capability_fails_closed_on_untrusted_bare_launcher(tmp_path):
    bad_dir = tmp_path / "bad-bin"
    bad_dir.mkdir(mode=0o777)
    os.chmod(bad_dir, 0o777)
    bad_uvx = bad_dir / "uvx"
    bad_uvx.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    bad_uvx.chmod(0o755)
    with pytest.raises(ResearchUnavailable, match="pmcp_capability_probe_failed"):
        probe_research_capability(
            ResearchPolicy(enabled=True),
            env={"PATH": f"{bad_dir}:/usr/bin:/bin"},
        )


def test_launch_owned_rejects_forged_research_runtime_profile_fields():
    forged = pi.SeatProfile(
        env={"HOME": "/home/phase-loop-seat", "PATH": "/usr/bin:/bin"},
        research_runtime_projection_digest="deadbeef",
    )
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        pi.launch_owned(
            ["/bin/true"],
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
            profile=forged,
        )


# --- Real bubblewrap integration tests --------------------------------------------------------

@_LINUX_BWRAP
def test_real_bwrap_seat_runs_bare_uvx_wrapper_and_npx_stdio_handshake(tmp_path):
    """End-to-end real bubblewrap proof: a bare `uvx` shell wrapper outside `/usr/bin:/bin`
    is projected into `/run/phase-loop-seat/research-runtime/bin`, launches inside the
    owned seat profile, invokes projected `npx`, writes lock/audit files, uses private
    seat-home caches, and cannot see sibling seat directories or the host tooling tree."""
    if not _bwrap_usable():
        pytest.skip("unprivileged bubblewrap user namespaces unavailable")

    tooling_root = tmp_path / "host-tooling"
    real_bin = tooling_root / "python" / "bin"
    real_bin.mkdir(parents=True, mode=0o700)
    npx_bin = tooling_root / "node-release" / "bin"
    npx_bin.mkdir(parents=True, mode=0o700)
    wrap_bin = tooling_root / "current" / "bin"
    wrap_bin.mkdir(parents=True, mode=0o700)

    npx_script = npx_bin / "npx"
    npx_script.write_text("#!/bin/sh\nprintf 'NPX_OK:%s\\n' \"$*\"\n", encoding="utf-8")
    npx_script.chmod(0o700)

    uvx_impl = real_bin / "uvx"
    uvx_impl.write_text(
        "#!/bin/sh\n"
        'if [ "$*" = "--from pmcp==1.20.0 pmcp capabilities --json" ]; then\n'
        f"  printf '%s\\n' '{_CAPABILITIES_JSON}'\n"
        "  exit 0\n"
        "fi\n"
        'npx_out=$(npx -y firecrawl-mcp)\n'
        'lock_dir=""\n'
        'audit_path=""\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  case "$1" in\n'
        '    --lock-dir) lock_dir="$2"; shift 2 ;;\n'
        '    --audit-jsonl) audit_path="$2"; shift 2 ;;\n'
        '    *) shift ;;\n'
        '  esac\n'
        'done\n'
        'printf "locked\\n" > "$lock_dir/probe.lock"\n'
        'printf \'{"manifest":"%s","npx":"%s","uv_cache":"%s","npm_cache":"%s"}\\n\' '
        '"$PMCP_MANIFEST_PATH" "$npx_out" "$UV_CACHE_DIR" "$NPM_CONFIG_CACHE" > "$audit_path"\n'
        'printf \'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\\n\'\n',
        encoding="utf-8",
    )
    uvx_impl.chmod(0o700)

    uvx_wrap = wrap_bin / "uvx"
    uvx_wrap.write_text(
        f'#!/bin/sh\nexport PATH={npx_bin}:"$PATH"\nexec {uvx_impl} "$@"\n',
        encoding="utf-8",
    )
    uvx_wrap.chmod(0o700)

    env = {"PATH": f"{wrap_bin}:/usr/bin:/bin"}
    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c"), ("claude", "claude:m:high:c")],
        env=env,
        root=tmp_path / "bwrap-research-run",
    )
    try:
        seat0, seat1 = run.seats
        sibling_marker = seat1.lock_dir / "sibling.marker"
        sibling_marker.write_text("SIBLING_PRIVATE\n", encoding="utf-8")

        out_dir = tmp_path / "seat-cwd"
        out_dir.mkdir()
        driver = (
            'set -e\n'
            f'[ ! -e "{tooling_root}" ]\n'
            f'[ ! -e "{sibling_marker}" ]\n'
            f'PMCP_MANIFEST_PATH="{seat0.manifest_path}" '
            + " ".join(
                [seat0.pmcp_command[0], *seat0.pmcp_args]
            )
            + "\n"
        )
        with pi._seat_command_profile(
            ["/bin/sh", "-c", driver],
            env=env,
            cwd=out_dir,
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
            research_seat=seat0,
        ) as (owned_cmd, profile):
            assert profile.research_runtime is not None
            assert profile.env["PATH"].startswith(f"{srr.RESEARCH_RUNTIME_BIN}:")
            assert profile.env["UV_CACHE_DIR"] == "/home/phase-loop-seat/.cache/uv"
            assert profile.env["NPM_CONFIG_CACHE"] == "/home/phase-loop-seat/.cache/npm"
            proc = pi.launch_owned(
                owned_cmd,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                profile=profile,
                cwd=out_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, (out, err)
        assert '"ok":true' in out
        audit_record = json.loads(seat0.audit_path.read_text(encoding="utf-8"))
        assert audit_record["manifest"] == str(seat0.manifest_path)
        assert audit_record["npx"] == "NPX_OK:-y firecrawl-mcp"
        assert audit_record["uv_cache"] == "/home/phase-loop-seat/.cache/uv"
        assert audit_record["npm_cache"] == "/home/phase-loop-seat/.cache/npm"
        assert (seat0.lock_dir / "probe.lock").read_text(encoding="utf-8").strip() == "locked"
    finally:
        run.close()


@_LINUX_BWRAP
def test_real_bwrap_seat_runs_host_dev0_uvx_node_and_npx_versions(tmp_path):
    """On hosts with `/opt/consiliency/tooling/current/bin/uvx` (such as dev0), verify the
    real ELF `uvx` (via private sibling `uv`), real `node`, and real immutable-snapshot
    `npx` execute inside the production owned bubblewrap seat while `uv` stays off PATH
    and `/opt/consiliency/tooling` is absent from the seat view."""
    dev0_uvx = Path("/opt/consiliency/tooling/current/bin/uvx")
    if not (dev0_uvx.is_file() and _bwrap_usable()):
        pytest.skip("requires dev0 /opt/consiliency/tooling/current/bin/uvx and usable bwrap")

    env = {"PATH": "/opt/consiliency/tooling/current/bin:/usr/bin:/bin"}
    # Build a synthetic research run with fake probe (no network) while testing real host binaries.
    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c")],
        env=env,
        root=tmp_path / "dev0-real-run",
        probe_run=lambda *_a, **_k: subprocess.CompletedProcess([], 0, _CAPABILITIES_JSON, ""),
    )
    try:
        seat = run.seats[0]
        out_dir = tmp_path / "seat-cwd"
        out_dir.mkdir()
        script = (
            "set -e\n"
            "[ ! -e /opt/consiliency/tooling ]\n"
            "if command -v uv >/dev/null 2>&1; then echo 'UV_LEAKED_ON_PATH'; exit 9; fi\n"
            'echo "UVX=$(uvx --version)"\n'
            'echo "NODE=$(node --version)"\n'
            'echo "NPX=$(npx --version)"\n'
        )
        with pi._seat_command_profile(
            ["/bin/sh", "-c", script],
            env=env,
            cwd=out_dir,
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
            research_seat=seat,
        ) as (owned_cmd, profile):
            assert profile.research_runtime is not None
            assert profile.research_runtime.identity.layout == "paired_uvx_uv"
            assert profile.research_runtime.identity.helper_layout == "paired_release"
            proc = pi.launch_owned(
                owned_cmd,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                profile=profile,
                cwd=out_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, (out, err)
        assert "UVX=uvx " in out, out
        assert "NODE=v" in out, out
        assert "NPX=" in out and len(out.splitlines()) >= 3, out
    finally:
        run.close()


def test_untrusted_staging_root_refused_for_npm_snapshot_and_probe(tmp_path):
    """P1 #1: non-sticky group- or world-writable staging_root ancestry is refused by both
    open_research_runtime (npm snapshot) and open_probe_execution_unit."""
    current_bin, _py_bin, _npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
    bad_parent = tmp_path / "world-writable-parent"
    bad_parent.mkdir(mode=0o777)
    os.chmod(bad_parent, 0o777)
    bad_staging = bad_parent / "staging"

    env = {"PATH": f"{current_bin}:/usr/bin:/bin"}
    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        srr.open_research_runtime(
            pmcp_command=("uvx", "pmcp"),
            env=env,
            staging_root=bad_staging,
        )
    assert not bad_staging.exists()

    with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
        with srr.open_probe_execution_unit(
            pmcp_command=("uvx", "pmcp"),
            env=env,
            staging_root=bad_staging,
        ):
            pytest.fail("untrusted staging root was admitted for host probe")


def test_rejected_escaping_npm_directory_symlink_preserves_external_dir_mode(tmp_path):
    """P1 #2: rejecting an escaping symlink-to-directory in npm MUST NOT chmod the external
    host directory during snapshot cleanup."""
    current_bin, _py_bin, npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
    outside_dir = tmp_path / "outside-target-dir"
    outside_dir.mkdir(mode=0o555)
    os.chmod(outside_dir, 0o555)
    try:
        rel_escape = os.path.relpath(outside_dir, npm_pkg)
        os.symlink(rel_escape, npm_pkg / "escape-dir")
        staging = tmp_path / "staging"
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_bind_source_unavailable"):
            srr.open_research_runtime(
                pmcp_command=("uvx", "pmcp"),
                env={"PATH": f"{current_bin}:/usr/bin:/bin"},
                staging_root=staging,
            )
        assert stat.S_IMODE(outside_dir.stat().st_mode) == 0o555
        if staging.exists():
            assert list(staging.iterdir()) == []
    finally:
        os.chmod(outside_dir, 0o700)


def test_verify_research_projection_rejects_ancestor_shadow_ro_bind_try_and_npm_path_tampering(tmp_path):
    """P1 #1 & P1 #3: verify_research_projection anchors npm to /proc/self/fd/<fd>, parses
    all bwrap options fail-closed, rejects later ancestor shadowing and --ro-bind-try overlap,
    and allows shared parent declarations before the research block plus --remount-ro / after."""
    current_bin, _py_bin, _npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
    rt = srr.open_research_runtime(
        pmcp_command=("uvx", "pmcp"),
        env={"PATH": f"{current_bin}:/usr/bin:/bin"},
        staging_root=tmp_path / "staging",
    )
    assert rt is not None
    try:
        with rt.reopen_projection() as proj:
            margs = proj.mount_args(include_shared_parents=True)
            pfds = proj.pass_fds
            # npm snapshot mount must be FD-anchored via /proc/self/fd/<npm_dir_fd>.
            assert proj.npm_dir_fd is not None
            assert proj.npm_dir_fd in pfds
            assert f"/proc/self/fd/{proj.npm_dir_fd}" in margs

            # Valid full bwrap argv with --ro-bind-try and --remount-ro / passes.
            valid_argv = (
                "/usr/bin/bwrap",
                "--unshare-pid",
                "--ro-bind", "/usr", "/usr",
                "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
                "--tmpfs", "/tmp",
                *margs,
                "--remount-ro", "/",
                "--chdir", "/tmp",
                "--",
                "/bin/sh",
            )
            srr.verify_research_projection(
                rt, margs, pfds, rt.projection_digest, container_argv=valid_argv,
            )

            # Reject later ancestor mounts that hide RESEARCH_RUNTIME_ROOT.
            for bad_tail in (
                ("--tmpfs", "/run"),
                ("--tmpfs", "/run/phase-loop-seat"),
                ("--ro-bind", "/tmp", "/run"),
                ("--ro-bind-try", "/tmp", "/run/phase-loop-seat"),
            ):
                bad_argv = (
                    "/usr/bin/bwrap",
                    "--ro-bind", "/usr", "/usr",
                    *margs,
                    *bad_tail,
                    "--remount-ro", "/",
                    "--",
                )
                with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                    srr.verify_research_projection(
                        rt, margs, pfds, rt.projection_digest, container_argv=bad_argv,
                    )

            # Reject --ro-bind-try targeting inside RESEARCH_RUNTIME_ROOT.
            bad_overlap = (
                "/usr/bin/bwrap",
                "--ro-bind-try", "/tmp", f"{srr.RESEARCH_RUNTIME_BIN}/uvx",
                *margs,
                "--",
            )
            with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                srr.verify_research_projection(
                    rt, margs, pfds, rt.projection_digest, container_argv=bad_overlap,
                )

            # Reject --args FD smuggling or unrecognized bwrap option.
            for bad_opt in (("--args", "4"), ("--unknown-bwrap-flag", "/run")):
                with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                    srr.verify_research_projection(
                        rt, margs, pfds, rt.projection_digest,
                        container_argv=("/usr/bin/bwrap", *bad_opt, *margs, "--"),
                    )

            # Reject tampering npm mount back to a raw pathname or dropping npm_dir_fd from pass_fds.
            tampered_margs = tuple(
                str(rt.npm_snapshot_dir) if tok == f"/proc/self/fd/{proj.npm_dir_fd}" else tok
                for tok in margs
            )
            with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                srr.verify_research_projection(
                    rt, tampered_margs, pfds, rt.projection_digest,
                )
            with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                srr.verify_research_projection(
                    rt, margs, tuple(fd for fd in pfds if fd != proj.npm_dir_fd),
                    rt.projection_digest,
                )
    finally:
        rt.close()


def test_native_system_runtime_preserves_fds_and_revalidates_before_spawn(tmp_path, monkeypatch):
    """P1 #4: all-native and mixed native-launcher research seats preserve open verified FDs,
    execute host probe via /proc/self/fd/<fd>, and revalidate native tools & mounts pre-spawn."""
    sys_bin = tmp_path / "sysbin"
    sys_bin.mkdir(mode=0o700)
    uvx = sys_bin / "uvx"
    uvx.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    uvx.chmod(0o700)
    node = sys_bin / "node"
    node.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    node.chmod(0o700)
    npx = sys_bin / "npx"
    npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    npx.chmod(0o700)

    monkeypatch.setattr(srr, "_SYSTEM_BASE_PATH_DIRS", (str(sys_bin),))
    monkeypatch.setattr(srr, "_SYSTEM_VIEW_PREFIXES", (str(sys_bin), "/usr", "/bin"))

    env = {"PATH": f"{sys_bin}:/usr/bin:/bin"}
    with srr.open_probe_execution_unit(
        pmcp_command=("uvx", "pmcp"), env=env, staging_root=tmp_path / "staging",
    ) as unit:
        assert unit.executable.startswith("/proc/self/fd/")
        assert len(unit.pass_fds) == 1
        assert unit.identity.layout == "native_system"
        assert unit.identity.helper_layout == "native_system"
        probed_identity = unit.identity

    rt = srr.open_research_runtime(
        pmcp_command=("uvx", "pmcp"),
        env=env,
        expected_identity=probed_identity,
        staging_root=tmp_path / "staging",
    )
    assert rt is not None
    try:
        assert rt.has_projection is False
        assert rt.needs_bin_on_path is False
        assert len(rt.native_tools) == 3  # uvx, npx, node
        with rt.reopen_projection() as proj:
            assert proj.mount_args() == ()
            assert proj.pass_fds == ()
            valid_bwrap = (
                "/usr/bin/bwrap",
                "--ro-bind", str(sys_bin), str(sys_bin),
                "--remount-ro", "/",
                "--",
            )
            srr.verify_research_projection(
                rt, (), (), rt.projection_digest, container_argv=valid_bwrap,
            )
            # Reject a container argv that shadows the native directory.
            shadowed_bwrap = (
                "/usr/bin/bwrap",
                "--ro-bind", str(sys_bin), str(sys_bin),
                "--tmpfs", str(sys_bin),
                "--remount-ro", "/",
                "--",
            )
            with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                srr.verify_research_projection(
                    rt, (), (), rt.projection_digest, container_argv=shadowed_bwrap,
                )
            # Mutating the native launcher on disk causes pre-spawn revalidation to fail closed.
            uvx.write_text("#!/bin/sh\necho tampered\n", encoding="utf-8")
            with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                srr.verify_research_projection(
                    rt, (), (), rt.projection_digest, container_argv=valid_bwrap,
                )
    finally:
        rt.close()


def test_failure_paths_do_not_leak_descriptors_or_snapshots(tmp_path, monkeypatch):
    """P2: failed npm snapshot materialization (after opening paired node) and failed
    transcript precreation inside _seat_command_profile must not leak FDs or snapshot dirs."""
    current_bin, _py_bin, npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)

    # 1. Fail npm snapshot AFTER paired node is opened -> zero FD leak and zero leftover dirs.
    os.symlink("../does-not-exist", npm_pkg / "dangling-leak-test")
    fds_before = set(os.listdir("/proc/self/fd"))
    with pytest.raises(sandbox_egress.SeatIdentityUnverified):
        srr.open_research_runtime(
            pmcp_command=("uvx", "pmcp"),
            env={"PATH": f"{current_bin}:/usr/bin:/bin"},
            staging_root=staging,
        )
    fds_after = set(os.listdir("/proc/self/fd"))
    assert fds_after == fds_before
    assert list(staging.iterdir()) == []
    (npm_pkg / "dangling-leak-test").unlink()

    # 2. Fail transcript precreation inside _seat_command_profile AFTER research_runtime opens
    # (including a materialized npm snapshot): verify zero FD leak and zero leftover snapshot dirs.
    out_dir = tmp_path / "out"
    out_dir.mkdir(mode=0o700)
    sh_bin = tmp_path / "sh-bin"
    sh_bin.mkdir(mode=0o700)
    sh_uvx = sh_bin / "uvx"
    sh_uvx.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    sh_uvx.chmod(0o700)
    sh_npx = sh_bin / "npx"
    sh_npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sh_npx.chmod(0o700)
    sh_env = {"PATH": f"{sh_bin}:/usr/bin:/bin"}
    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c")],
        env=sh_env,
        root=tmp_path / "run",
    )
    try:
        seat = run.seats[0]
        monkeypatch.setattr(pi._sandbox_policy, "staging_root", lambda: staging)
        # Also test with the npm-snapshot-carrying dev0 tree via allow_unprobed_fixture=True
        # so the transcript failure proves BOTH FDs and npm snapshot dirs are cleaned up.
        snap_seat = replace(seat, launcher_identity=None, allow_unprobed_fixture=True)
        bad_transcript = tmp_path / "transcript-is-a-dir"
        bad_transcript.mkdir(mode=0o700)
        fds_before_2 = set(os.listdir("/proc/self/fd"))
        with pytest.raises(Exception):
            with pi._seat_command_profile(
                ["/bin/sh", "-c", "true"],
                env={"PATH": f"{current_bin}:/usr/bin:/bin"},
                cwd=out_dir,
                transcript_path=bad_transcript,
                role=pi.SeatLaunchRole.PROVIDER_REVIEW,
                research_seat=snap_seat,
            ):
                pytest.fail("should have failed precreating transcript directory")
        fds_after_2 = set(os.listdir("/proc/self/fd"))
        assert fds_after_2 == fds_before_2
        assert list(staging.iterdir()) == []
    finally:
        run.close()


def test_verify_research_projection_rejects_double_slash_and_earlier_host_ancestor_binds(tmp_path):
    """R2 P1 #1: reject Linux //path evasion and earlier host-backed binds on research ancestors
    (/, /run, /run/phase-loop-seat), while allowing private earlier --dir/--tmpfs setup."""
    current_bin, _py_bin, _npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
    rt = srr.open_research_runtime(
        pmcp_command=("uvx", "pmcp"),
        env={"PATH": f"{current_bin}:/usr/bin:/bin"},
        staging_root=tmp_path / "staging",
    )
    assert rt is not None
    try:
        with rt.reopen_projection() as proj:
            margs = proj.mount_args(include_shared_parents=False)
            pfds = proj.pass_fds

            # Valid earlier private setup (--tmpfs /run, --dir /run/phase-loop-seat) passes.
            valid_private = (
                "/usr/bin/bwrap",
                "--ro-bind", "/usr", "/usr",
                "--tmpfs", "/run",
                "--perms", "0755", "--dir", "/run/phase-loop-seat",
                *margs,
                "--remount-ro", "/",
                "--",
            )
            srr.verify_research_projection(
                rt, margs, pfds, rt.projection_digest,
                container_argv=valid_private, include_shared_parents=False,
            )

            # Reject earlier host-backed binds over research ancestors.
            for bad_prefix in (
                ("--ro-bind", "/tmp", "/run/phase-loop-seat"),
                ("--bind", "/tmp", "/run"),
                ("--ro-bind-try", "/tmp", "/run/phase-loop-seat"),
                ("--symlink", "/tmp", "/run/phase-loop-seat"),
                ("--ro-bind", "/tmp", "//run/phase-loop-seat"),
            ):
                bad_argv = (
                    "/usr/bin/bwrap",
                    "--ro-bind", "/usr", "/usr",
                    *bad_prefix,
                    *margs,
                    "--remount-ro", "/",
                    "--",
                )
                with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                    srr.verify_research_projection(
                        rt, margs, pfds, rt.projection_digest,
                        container_argv=bad_argv, include_shared_parents=False,
                    )

            # Reject double-slash //path evasion targeting RESEARCH_RUNTIME_ROOT or later ancestors.
            for bad_double_slash in (
                ("--ro-bind", "/tmp", f"/{srr.RESEARCH_RUNTIME_BIN}/uvx"),
                ("--tmpfs", "//run"),
                ("--tmpfs", "//run/phase-loop-seat"),
                ("--ro-bind-try", "/tmp", f"/{srr.RESEARCH_RUNTIME_ROOT}"),
            ):
                bad_argv = (
                    "/usr/bin/bwrap",
                    "--ro-bind", "/usr", "/usr",
                    "--tmpfs", "/run",
                    "--dir", "/run/phase-loop-seat",
                    *margs,
                    *bad_double_slash,
                    "--remount-ro", "/",
                    "--",
                )
                with pytest.raises(sandbox_egress.SeatIdentityUnverified):
                    srr.verify_research_projection(
                        rt, margs, pfds, rt.projection_digest,
                        container_argv=bad_argv, include_shared_parents=False,
                    )
    finally:
        rt.close()


def test_native_admission_verifies_complete_intermediate_symlink_chain(tmp_path, monkeypatch):
    """R2 P1 #2:
    1. A system launcher whose symlink chain hops outside _SYSTEM_VIEW_PREFIXES and back into
       _SYSTEM_VIEW_PREFIXES must NOT be admitted as native (it is projected instead).
    2. A native launcher whose symlink chain stays inside _SYSTEM_VIEW_PREFIXES must protect
       every intermediate symlink/directory path in verify_research_projection."""
    sys_bin = tmp_path / "sysbin"
    sys_sub = sys_bin / "sub"
    outside = tmp_path / "outside"
    sys_sub.mkdir(parents=True, mode=0o700)
    outside.mkdir(mode=0o700)

    real_uvx = sys_sub / "real-uvx"
    real_uvx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    real_uvx.chmod(0o700)
    node = sys_bin / "node"
    node.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    node.chmod(0o700)
    npx = sys_bin / "npx"
    npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    npx.chmod(0o700)

    monkeypatch.setattr(srr, "_SYSTEM_BASE_PATH_DIRS", (str(sys_bin),))
    monkeypatch.setattr(srr, "_SYSTEM_VIEW_PREFIXES", (str(sys_bin), "/usr", "/bin"))

    # Case 1: sysbin/uvx -> outside/hop -> sysbin/sub/real-uvx (leaves system view mid-chain).
    outside_hop = outside / "hop"
    os.symlink(str(real_uvx), outside_hop)
    uvx_link = sys_bin / "uvx"
    os.symlink(str(outside_hop), uvx_link)

    rt_proj = srr.open_research_runtime(
        pmcp_command=("uvx", "pmcp"),
        env={"PATH": f"{sys_bin}:/usr/bin:/bin"},
        staging_root=tmp_path / "staging",
    )
    assert rt_proj is not None
    try:
        # Must NOT be native_system: must project uvx so the seat doesn't hit ENOENT on outside/hop.
        assert rt_proj.identity.layout == "standalone"
        assert rt_proj.has_projection is True
    finally:
        rt_proj.close()

    # Case 2: sysbin/uvx -> sysbin/sub/mid-link -> sysbin/sub/real-uvx (stays inside system view).
    uvx_link.unlink()
    mid_link = sys_sub / "mid-link"
    os.symlink(str(real_uvx), mid_link)
    os.symlink(str(mid_link), uvx_link)

    rt_native = srr.open_research_runtime(
        pmcp_command=("uvx", "pmcp"),
        env={"PATH": f"{sys_bin}:/usr/bin:/bin"},
        staging_root=tmp_path / "staging",
    )
    assert rt_native is not None
    try:
        assert rt_native.identity.layout == "native_system"
        assert rt_native.has_projection is False
        # Shadowing the intermediate symlink directory must be refused.
        bad_shadow = (
            "/usr/bin/bwrap",
            "--ro-bind", str(sys_bin), str(sys_bin),
            "--tmpfs", str(sys_sub),
            "--remount-ro", "/",
            "--",
        )
        with pytest.raises(sandbox_egress.SeatIdentityUnverified):
            srr.verify_research_projection(
                rt_native, (), (), rt_native.projection_digest, container_argv=bad_shadow,
            )
    finally:
        rt_native.close()


def test_absolute_launcher_needs_no_staging_root_when_no_holder_needed(tmp_path, monkeypatch):
    """R2 P2: an explicit absolute pmcp_command with no replaceable outputs needs no usable
    staging_root. An exposed one is refused for every seat, with or without a holder."""
    ro_input = tmp_path / "ro-input"
    exposed_staging = ro_input / "staging"
    exposed_staging.mkdir(parents=True, mode=0o700)
    out_dir = tmp_path / "out"
    out_dir.mkdir(mode=0o700)

    abs_pmcp = tmp_path / "custom-pmcp"
    abs_pmcp.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    abs_pmcp.chmod(0o700)

    monkeypatch.setattr(pi._sandbox_policy, "staging_root", lambda: exposed_staging)
    abs_run = materialize_research_run(
        ResearchPolicy(enabled=True, pmcp_command=(str(abs_pmcp),)),
        [("codex", "codex:m:high:c")],
        env={"PATH": "/usr/bin:/bin"},
        root=tmp_path / "abs-run",
    )
    try:
        launch = dict(env={"PATH": "/usr/bin:/bin"}, cwd=out_dir, readonly_paths=(ro_input,),
                      role=pi.SeatLaunchRole.PROVIDER_REVIEW, research_seat=abs_run.seats[0])

        def unusable():
            raise OSError("no folder")

        with monkeypatch.context() as patch:
            patch.setattr(pi._sandbox_policy, "staging_root", unusable)
            with pi._seat_command_profile(["/bin/sh", "-c", "true"], **launch) as (_owned, profile):
                assert abs_pmcp in profile.readonly_files
                assert profile.research_runtime is None
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_output_inside_readonly_input"):
            with pi._seat_command_profile(["/bin/sh", "-c", "true"], **launch):
                pytest.fail("exposed staging root was admitted")

        # Bare launcher needing an npm snapshot holder MUST still refuse exposed staging.
        current_bin, _py_bin, _npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
        bare_seat = replace(
            abs_run.seats[0],
            pmcp_command=("uvx", "pmcp"),
            launcher_identity=None,
            require_provider_helpers=True,
            allow_unprobed_fixture=True,
        )
        with pytest.raises(sandbox_egress.SeatIdentityUnverified, match="seat_output_inside_readonly_input"):
            with pi._seat_command_profile(
                ["/bin/sh", "-c", "true"],
                env={"PATH": f"{current_bin}:/usr/bin:/bin"},
                cwd=out_dir,
                readonly_paths=(ro_input,),
                role=pi.SeatLaunchRole.PROVIDER_REVIEW,
                research_seat=bare_seat,
            ):
                pytest.fail("exposed staging root was admitted for npm snapshot holder")
    finally:
        abs_run.close()


def test_regular_codex_vendor_runtime_path_precedence_and_staging_exposure(tmp_path, monkeypatch):
    """R3 P1 & P2:
    1. Regular Codex vendor runtime launches (`vendor/x86_64-unknown-linux-musl/bin/codex`
       with `codex-path/`) share the same `codex-path` directory across research admission
       and `seat_profile`: a conflicting `uvx` inside `codex-path` forces projection of the
       probe-verified launcher and `RESEARCH_RUNTIME_BIN` precedes `codex-path` on `PATH`.
    2. If `staging_root()` sits inside the Codex vendor runtime directory, admission refuses
       with `seat_output_inside_readonly_input` before creating any snapshot holder."""
    vendor_runtime = tmp_path / "vendor" / "x86_64-unknown-linux-musl"
    vendor_bin = vendor_runtime / "bin"
    vendor_codex_path = vendor_runtime / "codex-path"
    vendor_bin.mkdir(parents=True, mode=0o700)
    vendor_codex_path.mkdir(parents=True, mode=0o700)

    codex_exe = vendor_bin / "codex"
    codex_exe.write_text("#!/bin/sh\necho \"WHICH_UVX=$(command -v uvx)\"\n", encoding="utf-8")
    codex_exe.chmod(0o700)
    # Plant a conflicting `uvx` inside codex-path that must NEVER win over the verified launcher.
    shadow_uvx = vendor_codex_path / "uvx"
    shadow_uvx.write_text("#!/bin/sh\necho SHADOW_CODEX_PATH_UVX\n", encoding="utf-8")
    shadow_uvx.chmod(0o700)

    # Set up a controlled native system dir with verified uvx/node/npx.
    sys_bin = tmp_path / "sysbin"
    sys_bin.mkdir(mode=0o700)
    verified_uvx = sys_bin / "uvx"
    verified_uvx.write_text(f"#!/bin/sh\nprintf '%s\\n' '{_CAPABILITIES_JSON}'\n", encoding="utf-8")
    verified_uvx.chmod(0o700)
    (sys_bin / "node").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (sys_bin / "node").chmod(0o700)
    (sys_bin / "npx").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (sys_bin / "npx").chmod(0o700)

    monkeypatch.setattr(srr, "_SYSTEM_BASE_PATH_DIRS", (str(sys_bin),))
    monkeypatch.setattr(srr, "_SYSTEM_VIEW_PREFIXES", (str(sys_bin), "/usr", "/bin"))

    codex_home = tmp_path / "fake-home"
    (codex_home / ".codex").mkdir(parents=True, mode=0o700)
    (codex_home / ".codex" / "auth.json").write_text('{"tokens":{"access_token":"x"}}', encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir(mode=0o700)

    env = {"HOME": str(codex_home), "PATH": f"{sys_bin}:/usr/bin:/bin"}
    run = materialize_research_run(
        ResearchPolicy(enabled=True),
        [("codex", "codex:m:high:c")],
        env=env,
        root=tmp_path / "run",
    )
    try:
        seat = run.seats[0]
        assert seat.launcher_identity is not None
        assert seat.launcher_identity.layout == "native_system"

        # 1. Regular Codex vendor runtime launch: shadow uvx in codex-path forces projection
        # of the verified uvx into RESEARCH_RUNTIME_BIN AHEAD of codex-path on PATH!
        with pi._seat_command_profile(
            [str(codex_exe), "exec"],
            env=env,
            cwd=out_dir,
            role=pi.SeatLaunchRole.PROVIDER_REVIEW,
            research_seat=seat,
        ) as (_owned_cmd, profile):
            assert profile.research_runtime is not None
            assert profile.research_runtime.has_projection is True
            assert profile.research_runtime.identity.canonical_source == str(verified_uvx)
            assert profile.research_runtime.identity.launcher_sha256 == seat.launcher_identity.launcher_sha256
            assert profile.env["PATH"] == (
                f"{srr.RESEARCH_RUNTIME_BIN}:/run/phase-loop-seat/codex-runtime/codex-path:/usr/bin:/bin"
            )
            assert "/run/phase-loop-seat/codex-runtime" in profile.mount_args

        # 1b. R4 P2: codex-path collision on `node` alone (no codex-path/uvx or npx)
        # projects the verified system `node` ahead of codex-path while keeping npx native.
        shadow_uvx.unlink()
        shadow_node = vendor_codex_path / "node"
        shadow_node.write_text("#!/bin/sh\necho SHADOW_CODEX_PATH_NODE\n", encoding="utf-8")
        shadow_node.chmod(0o700)
        with pi._seat_command_profile(
            [str(codex_exe), "exec"],
            env=env,
            cwd=out_dir,
            role=pi.SeatLaunchRole.PROVIDER_REVIEW,
            research_seat=seat,
        ) as (_owned_cmd, profile):
            assert profile.research_runtime is not None
            assert profile.research_runtime.has_projection is True
            assert profile.research_runtime.identity.layout == "native_system"
            assert profile.research_runtime.identity.helper_layout == "projected_node_native_npx"
            assert profile.research_runtime.identity.node_sha256 == seat.launcher_identity.node_sha256
            assert profile.research_runtime.identity.npx_sha256 == seat.launcher_identity.npx_sha256
            assert profile.env["PATH"] == (
                f"{srr.RESEARCH_RUNTIME_BIN}:/run/phase-loop-seat/codex-runtime/codex-path:/usr/bin:/bin"
            )
        shadow_node.unlink()

        # 1c. R4 P1: codex-path/npx collision forcing native JS npm package projection MUST
        # fail closed because the native host probe never digested the npm package tree.
        assert not srr._identity_matches_probe(
            replace(
                seat.launcher_identity,
                helper_layout="paired_release",
                npm_snapshot_digest="a" * 64,
            ),
            seat.launcher_identity,
            has_codex_path_dirs=True,
        )

        # 2. P2: staging_root sitting inside the Codex vendor runtime dir must be refused
        # before creating any npm snapshot holder inside the vendor runtime tree.
        vendor_staging = vendor_runtime / "staging"
        vendor_staging.mkdir(mode=0o700)
        monkeypatch.setattr(pi._sandbox_policy, "staging_root", lambda: vendor_staging)
        current_bin, _py_bin, _npm_pkg = _make_dev0_wrapper_tree(tmp_path / "tooling")
        dev0_seat = replace(seat, launcher_identity=None, allow_unprobed_fixture=True)
        with pytest.raises(
            sandbox_egress.SeatIdentityUnverified,
            match="seat_output_inside_readonly_input",
        ):
            with pi._seat_command_profile(
                [str(codex_exe), "exec"],
                env={"HOME": str(codex_home), "PATH": f"{current_bin}:/usr/bin:/bin"},
                cwd=out_dir,
                role=pi.SeatLaunchRole.PROVIDER_REVIEW,
                research_seat=dev0_seat,
            ):
                pytest.fail("staging inside Codex vendor runtime was admitted")
        assert list(vendor_staging.iterdir()) == []
    finally:
        run.close()


def test_research_runtime_strict_json_and_bounded_fd_helpers(tmp_path, monkeypatch):
    from phase_loop_runtime import seat_research_runtime as srr

    for raw in (b'{"name": "npm", "name": "npm"}', b'{"v": NaN}',
                b'{"v": Infinity}', b'{"v": -Infinity}', b'{"v": 1e400}'):
        with pytest.raises(ValueError):
            srr._loads_strict_json(raw)
    assert srr._loads_strict_json(b'{"name": "npm"}') == {"name": "npm"}

    target = tmp_path / "package.json"
    target.write_bytes(b'{"name": "npm", "version": "10.0.0"}')
    real_read = os.read
    monkeypatch.setattr(srr.os, "read", lambda fd, n: real_read(fd, min(n, 3)))
    fd = os.open(target, os.O_RDONLY)
    try:
        assert srr._read_fd_bounded(fd, 100) == target.read_bytes()
    finally:
        os.close(fd)
    fd = os.open(target, os.O_RDONLY)
    try:
        assert srr._read_fd_bounded(fd, 10) is None
    finally:
        os.close(fd)
