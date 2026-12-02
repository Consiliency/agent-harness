"""Regression tests for Consiliency/agent-harness#1952.

Standalone Codex runtime validation must:
1. Verify every ancestor up to `/` is trusted (owned by root or the operator, not
   group- or other-writable, with the standard root-owned sticky-directory exception for
   strict ancestors only, and descriptor-anchored symlink/lookup-chain validation).
2. Carry validated file identities via held read-only descriptors into both admission
   execution and jail binding (`--ro-bind-data`), verifying live projection descriptors,
   modes, destinations, and zero offsets at each spawn boundary while preserving the
   canonical Codex jail profile digest.
"""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import subprocess
import time
from types import SimpleNamespace

import pytest

from phase_loop_runtime import (
    panel_invoker as pi,
    seat_codex_credential as cred,
    seat_codex_runtime as runtime,
    seat_jail,
    seat_profile_codex,
    seat_subject,
)
from phase_loop_runtime.executable_dependency import ExecutableDependencyError
from phase_loop_runtime.seat_subject import SeatSubject
from test_seat_codex_credential import _claims, _login


IDENTITY = "seat_sandbox_refused:identity"
UNAVAILABLE = "seat_provider_unavailable"


def _make_target(base: Path, layout: str = "npm/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl") -> Path:
    target = base / layout
    for relpath in runtime.CODEX_RUNTIME_FILES:
        path = target / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x7fELFfixture-" + relpath.encode("ascii") if relpath.startswith(("bin/", "codex-path/")) else b'{"name":"codex"}')
        path.chmod(0o755 if relpath.startswith(("bin/", "codex-path/")) else 0o644)
    resources = target / "codex-resources"
    resources.mkdir(exist_ok=True)
    (resources / "bwrap").write_bytes(b"\x7fELF")
    current = target
    while current != base and base in current.parents:
        current.chmod(0o755)
        current = current.parent
    for directory in (target, target / "bin", target / "codex-path", resources):
        directory.chmod(0o755)
    return target


def _make_jail_with_runtime(tmp_path: Path, admitted: runtime.AdmittedStandaloneRuntime) -> seat_jail.SeatJail:
    directory = tmp_path / "jail"
    tree = directory / "reviewed-tree"
    tree.mkdir(parents=True, exist_ok=True)
    ca = tmp_path / "ca.pem"
    ca.write_bytes(b"certificate")
    return seat_jail.build_seat_jail(
        "codex",
        directory,
        Path(admitted.subject_source),
        tree=tree,
        bundle_memfd=seat_jail.memfd_with("b", b"bundle"),
        instructions_memfd=seat_jail.memfd_with("i", b"instructions"),
        seat_ids=(1, 1),
        egress_ca=ca,
        egress_proxy="http://127.0.0.1:3128",
        standalone_runtime=admitted,
    )


# --- 1. Ancestor trust verification --------------------------------------------------


@pytest.mark.parametrize("ancestor_rel", ("npm", "npm/node_modules/@openai", "npm/node_modules/@openai/codex-linux-x64/vendor"))
@pytest.mark.parametrize("mode", (0o775, 0o757, 0o1777))
def test_untrusted_ancestor_directory_is_refused_identity(tmp_path, ancestor_rel, mode):
    """Group-writable, world-writable, and non-root sticky ancestors must all refuse."""
    target = _make_target(tmp_path)
    (tmp_path / ancestor_rel).chmod(mode)
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime.resolve_runtime(target / "bin/codex")
    assert caught.value.code == IDENTITY


def test_target_itself_refuses_sticky_writable_even_if_root_owned(tmp_path, monkeypatch):
    """Root-owned sticky exception applies only to strict ancestors, never target or below."""
    info = os.stat_result((stat.S_IFDIR | 0o1777, 1, 1, 2, 0, 0, 0, 0, 0, 0))
    owners = frozenset({0, os.geteuid()})
    # Strict ancestor passes:
    runtime._require_trusted_ancestor(info, owners, "runtime ancestor '/tmp'")
    # Target or runtime subdir refuses:
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime._require_trusted(info, owners, "runtime target")
    assert caught.value.code == IDENTITY


def test_trusted_operator_symlink_ancestor_resolves_and_validates(tmp_path):
    real_base = tmp_path / "real"
    real_base.mkdir(mode=0o755)
    target = _make_target(real_base)
    link_parent = tmp_path / "links"
    link_parent.mkdir(mode=0o755)
    link = link_parent / "current"
    link.symlink_to(real_base)
    resolved = runtime.resolve_runtime(
        link / "npm/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex"
    )
    assert resolved.target == target.resolve()
    assert resolved.files and resolved.ancestry


def test_symlink_at_runtime_target_itself_is_refused_identity(tmp_path):
    """`strict_leaf=True` refuses even an owned symlink at the runtime target itself."""
    real_base = tmp_path / "real"
    real_base.mkdir(mode=0o755)
    target = _make_target(real_base)
    vendor = tmp_path / "vendor"
    vendor.mkdir(mode=0o755)
    link = vendor / "x86_64-unknown-linux-musl"
    link.symlink_to(target)
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime.resolve_runtime(link / "bin/codex")
    assert caught.value.code == IDENTITY


def test_strict_leaf_dotdot_escape_onto_sticky_dir_is_refused_identity(tmp_path):
    """If a symlink expansion ends in `..` landing on root-owned sticky `/tmp`, `strict_leaf`
    still re-verifies the final directory without the sticky-ancestor exception."""
    sub = tmp_path / "sub"
    sub.mkdir(mode=0o755)
    owners = runtime._trusted_owners()
    # Walk from `/` into `tmp_path` (under `/tmp`) then pop back via `..` to `/tmp` itself:
    depth_under_tmp = len(tmp_path.relative_to("/tmp").parts)
    back_to_tmp = Path("/".join([str(tmp_path), *([".."] * depth_under_tmp)]))
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime._walk_trusted_dir(back_to_tmp, owners, follow_symlinks=True, strict_leaf=True)
    assert caught.value.code == IDENTITY


def test_symlink_inside_untrusted_ancestor_is_refused_identity(tmp_path):
    real_base = tmp_path / "real"
    real_base.mkdir(mode=0o755)
    target = _make_target(real_base)
    untrusted_dir = tmp_path / "untrusted"
    untrusted_dir.mkdir(mode=0o775)
    untrusted_dir.chmod(0o775)
    link = untrusted_dir / "current"
    link.symlink_to(target)
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime.resolve_runtime(link / "bin/codex")
    assert caught.value.code == IDENTITY


def test_symlink_ancestor_loop_is_refused_identity(tmp_path):
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime.resolve_runtime(loop_a / "bin/codex")
    assert caught.value.code == IDENTITY


def test_parent_dotdot_resolves_against_verified_directory_stack(tmp_path):
    """`..` after a symlink inside an untrusted directory cannot escape the ancestor check."""
    real_base = tmp_path / "real"
    real_base.mkdir(mode=0o755)
    target = _make_target(real_base)
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir(mode=0o775)
    untrusted.chmod(0o775)
    # Path traverses `untrusted` then `..` back to trusted `real`:
    tricky = Path(f"{untrusted}/../real/npm/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex")
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime.resolve_runtime(tricky)
    assert caught.value.code == IDENTITY


# --- 2. Lookup-bound standalone Codex discovery --------------------------------------


def test_path_discovery_refuses_symlink_in_untrusted_directory(tmp_path):
    target = _make_target(tmp_path)
    untrusted_bin = tmp_path / "untrusted-bin"
    untrusted_bin.mkdir(mode=0o775)
    untrusted_bin.chmod(0o775)
    (untrusted_bin / "codex").symlink_to(target / "bin/codex")
    with pytest.raises(ExecutableDependencyError, match="subject_mismatch"):
        seat_subject.resolve_seat_subject("codex", {"PATH": str(untrusted_bin)})


def test_path_discovery_wrapper_to_codex_js_binds_lookup_chain(tmp_path):
    machine = os.uname().machine
    suffix = {"x86_64": "x64", "aarch64": "arm64"}.get(machine)
    if suffix is None:
        pytest.skip("unsupported arch")
    triple = f"{machine}-unknown-linux-musl"
    pkg_root = tmp_path / "pkg"
    target = _make_target(
        pkg_root,
        layout=f"node_modules/@openai/codex-linux-{suffix}/vendor/{triple}",
    )
    js_bin = pkg_root / "bin"
    js_bin.mkdir(parents=True, mode=0o755)
    js_bin.chmod(0o755)
    codex_js = js_bin / "codex.js"
    codex_js.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    codex_js.chmod(0o755)
    wrapper_dir = tmp_path / "path-bin"
    wrapper_dir.mkdir(mode=0o755)
    wrapper_dir.chmod(0o755)
    wrapper = wrapper_dir / "codex"
    wrapper.write_text(f'#!/bin/sh\nexec {codex_js} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)

    subject = seat_subject.resolve_seat_subject("codex", {"PATH": str(wrapper_dir)})
    assert subject.source == "standalone"
    assert subject.subject_path == (target / "bin/codex").resolve()
    assert len(subject.lookup_chain) == 3
    assert subject.lookup_chain[0][0] == str(wrapper.resolve())
    assert subject.lookup_chain[1][0] == str(codex_js.resolve())
    assert subject.lookup_chain[2][0] == str((target / "bin/codex").resolve())

    resolved = runtime.subject_runtime(subject)
    assert resolved is not None
    with runtime.admit_runtime(resolved, lookup_chain=subject.lookup_chain) as admitted:
        admitted.revalidate()
        # Mutating the wrapper hop after discovery causes revalidation to fail closed.
        wrapper.write_text("#!/bin/sh\nexec /bin/false \"$@\"\n", encoding="utf-8")
        with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
            admitted.revalidate()
        assert caught.value.code == IDENTITY


def test_session_lease_precedence_preserved_over_standalone_lookup(tmp_path, monkeypatch):
    def _never(*_args, **_kwargs):
        raise AssertionError("standalone lookup must not run when session_lease is active")

    monkeypatch.setattr(runtime, "resolve_trusted_codex_lookup", _never)
    monkeypatch.setattr(seat_subject, "_current_dependency", lambda leg: object() if leg == "codex" else None)
    subject = seat_subject.resolve_seat_subject("codex", {"PATH": str(tmp_path)})
    assert subject.source == "session_lease"
    assert runtime.subject_runtime(subject) is None


# --- 3. Carried validated file identities & jail projection --------------------------


def test_admit_runtime_rejects_forged_codex_runtime_without_identities(tmp_path):
    target = _make_target(tmp_path)
    forged = runtime.CodexRuntime(
        target,
        tuple((rel, str(target / rel)) for rel in runtime.CODEX_RUNTIME_FILES),
    )
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        runtime.admit_runtime(forged)
    assert caught.value.code == IDENTITY


def test_standalone_runtime_jail_binds_descriptors_and_preserves_golden_digest(tmp_path):
    target = _make_target(tmp_path)
    with runtime.open_runtime(target / "bin/codex") as admitted:
        jail = _make_jail_with_runtime(tmp_path, admitted)
        try:
            assert jail.dependency is None
            assert jail.standalone_runtime is admitted
            assert jail.provider_argv0 == runtime.CODEX_RUNTIME_DESTINATIONS[0]
            assert jail.path_map[jail.provider_path] == runtime.CODEX_RUNTIME_DESTINATIONS[0]
            # Zero pathname --ro-bind for runtime files or /seat/bin/codex:
            assert "/seat/bin/codex" not in jail.process_owner
            assert str(target / "bin/codex") not in jail.process_owner
            assert "/seat/bin/codex" not in seat_jail.expected_mount_points(jail)
            for dest in runtime.CODEX_RUNTIME_DESTINATIONS:
                assert dest in seat_jail.expected_mount_points(jail)
            assert jail.profile_digest == seat_jail.jail_profile_digest("codex")
            assert seat_jail.actual_profile_digest(jail) == seat_jail.jail_profile_digest("codex")
        finally:
            seat_jail.close_jail_fds(jail)


@pytest.mark.parametrize("tamper", ("mode", "destination", "fd_missing", "offset", "swapped_fd", "argv0"))
def test_tampered_standalone_projection_refuses_identity(tmp_path, tamper):
    target = _make_target(tmp_path)
    extra_fd = None
    with runtime.open_runtime(target / "bin/codex") as admitted:
        jail = _make_jail_with_runtime(tmp_path, admitted)
        try:
            mutated = jail
            if tamper == "mode":
                mounts = list(jail.standalone_runtime_mount_args)
                mounts[1] = "0777"
                owner = list(jail.process_owner)
                idx = owner.index(runtime.CODEX_RUNTIME_DESTINATIONS[0]) - 4
                owner[idx + 1] = "0777"
                mutated = replace(jail, process_owner=tuple(owner), standalone_runtime_mount_args=tuple(mounts))
            elif tamper == "destination":
                mounts = list(jail.standalone_runtime_mount_args)
                mounts[4] = "/run/phase-loop-seat/codex-runtime/bin/other"
                owner = list(jail.process_owner)
                idx = owner.index(runtime.CODEX_RUNTIME_DESTINATIONS[0])
                owner[idx] = "/run/phase-loop-seat/codex-runtime/bin/other"
                mutated = replace(jail, process_owner=tuple(owner), standalone_runtime_mount_args=tuple(mounts))
            elif tamper == "fd_missing":
                mutated = replace(jail, pass_fds=tuple(fd for fd in jail.pass_fds if fd != jail.standalone_runtime_fds[0]))
            elif tamper == "offset":
                os.lseek(jail.standalone_runtime_fds[0], 1, os.SEEK_SET)
            elif tamper == "swapped_fd":
                other = tmp_path / "other-file"
                other.write_bytes(b"different")
                extra_fd = os.open(other, os.O_RDONLY | os.O_CLOEXEC)
                mounts = list(jail.standalone_runtime_mount_args)
                old_fd = jail.standalone_runtime_fds[0]
                mounts[3] = str(extra_fd)
                owner = list(jail.process_owner)
                idx = owner.index(runtime.CODEX_RUNTIME_DESTINATIONS[0]) - 4
                owner[idx + 3] = str(extra_fd)
                mutated = replace(
                    jail,
                    process_owner=tuple(owner),
                    standalone_runtime_mount_args=tuple(mounts),
                    standalone_runtime_fds=(extra_fd, *jail.standalone_runtime_fds[1:]),
                    pass_fds=tuple(extra_fd if fd == old_fd else fd for fd in jail.pass_fds),
                )
            elif tamper == "argv0":
                mutated = replace(jail, provider_argv0="/seat/bin/codex")
            with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
                seat_jail.actual_profile_digest(mutated)
            assert caught.value.code == IDENTITY
        finally:
            if extra_fd is not None:
                os.close(extra_fd)
            seat_jail.close_jail_fds(jail)


def test_file_replacement_on_disk_refuses_revalidate_and_launch(tmp_path):
    target = _make_target(tmp_path)
    with runtime.open_runtime(target / "bin/codex") as admitted:
        jail = _make_jail_with_runtime(tmp_path, admitted)
        try:
            # Replace bin/codex on disk with a new inode after admission.
            codex_path = target / "bin/codex"
            codex_path.unlink()
            codex_path.write_bytes(b"\x7fELFswapped-binary")
            codex_path.chmod(0o755)
            with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
                seat_jail.verify_standalone_runtime_projection(jail)
            assert caught.value.code == IDENTITY
        finally:
            seat_jail.close_jail_fds(jail)


# --- 4. Fresh per-invocation descriptors in _fresh_window_launch_jails ---------------


def test_fresh_window_launch_jails_reopens_independent_offset_zero_descriptors(tmp_path):
    target = _make_target(tmp_path)
    with runtime.open_runtime(target / "bin/codex") as admitted:
        jail = _make_jail_with_runtime(tmp_path, admitted)
        probe = _make_jail_with_runtime(tmp_path / "probe", admitted)
        seat = SimpleNamespace(jail=jail, probe_jail=probe, token=b"")
        try:
            with pi._fresh_window_launch_jails(seat) as (cloned_jail, cloned_probe):
                assert set(cloned_jail.standalone_runtime_fds).isdisjoint(jail.standalone_runtime_fds)
                assert set(cloned_probe.standalone_runtime_fds).isdisjoint(probe.standalone_runtime_fds)
                assert set(cloned_jail.standalone_runtime_fds).isdisjoint(cloned_probe.standalone_runtime_fds)
                assert seat_jail.actual_profile_digest(cloned_jail) == seat_jail.jail_profile_digest("codex")
                assert seat_jail.actual_profile_digest(cloned_probe) == seat_jail.jail_profile_digest("codex")
                # Advance every cloned fd to EOF to simulate a completed invocation.
                for fd in (*cloned_jail.standalone_runtime_fds, *cloned_probe.standalone_runtime_fds):
                    os.read(fd, 1024)
                stale_fds = (*cloned_jail.standalone_runtime_fds, *cloned_probe.standalone_runtime_fds)
            # Cloned fds must be closed on exit; template fds remain valid at offset 0.
            for fd in stale_fds:
                with pytest.raises(OSError):
                    os.fstat(fd)
            seat_jail.verify_standalone_runtime_projection(jail)
            # A second invocation gets brand-new offset-0 descriptors.
            with pi._fresh_window_launch_jails(seat) as (second_jail, second_probe):
                seat_jail.verify_standalone_runtime_projection(second_jail)
                seat_jail.verify_standalone_runtime_projection(second_probe)
        finally:
            seat_jail.close_jail_fds(jail)
            seat_jail.close_jail_fds(probe)


# --- 5. Owned admission path & nonzero-offset regression test ------------------------


def test_owned_admission_path_refuses_nonzero_projection_offset_without_spawning(tmp_path, monkeypatch):
    """Held runtime stays valid on disk, but a per-invocation projection fd has a nonzero
    offset: `launch_owned` must fail closed before spawning any process."""
    target = _make_target(tmp_path)
    home = tmp_path / "operator"
    home.mkdir(mode=0o700)
    cwd = tmp_path / "work"
    cwd.mkdir(mode=0o755)

    spawned: list[object] = []

    def _forbid_popen(*args, **kwargs):
        spawned.append((args, kwargs))
        raise AssertionError("provider must never spawn when projection fd offset is nonzero")

    monkeypatch.setattr(subprocess, "Popen", _forbid_popen)
    monkeypatch.setattr(pi, "_require_owner_platform", lambda: None)
    monkeypatch.setattr(pi, "_probes_seat", lambda *a, **k: False)

    with runtime.open_runtime(target / "bin/codex") as admitted:
        with pi._seat_command_profile(
            [admitted.subject_source, "exec", "--help"],
            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
            cwd=cwd,
            role=pi.SeatLaunchRole.PROVIDER_ADMIN,
            standalone_runtime=admitted,
        ) as (command, profile):
            assert command[0] == runtime.CODEX_RUNTIME_DESTINATIONS[0]
            assert profile.standalone_runtime is admitted
            assert profile.standalone_runtime_projection is not None
            # No host codex-resources directory or pathname runtime bind in mount_args:
            assert not any("codex-resources" in arg for arg in profile.mount_args)
            assert admitted.subject_source not in profile.mount_args

            # Advance one per-invocation projection fd while held runtime stays valid on disk.
            proj_fd = profile.standalone_runtime_projection.pass_fds[0]
            assert os.lseek(proj_fd, 1, os.SEEK_SET) == 1
            admitted.revalidate()  # held runtime itself is still completely valid

            with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
                pi.launch_owned(
                    command,
                    role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                    profile=profile,
                    cwd=cwd,
                )
            assert caught.value.code == IDENTITY
            assert spawned == []


def test_codex_admission_gate_returns_typed_identity_refusal_not_inventory_failed(tmp_path, monkeypatch):
    target = _make_target(tmp_path)
    # Make an ancestor group-writable so standalone validation refuses identity.
    (tmp_path / "npm").chmod(0o775)
    home = tmp_path / "operator"
    auth = home / ".codex/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps(_login(claims=_claims(exp=int(time.time()) + 7200))), encoding="utf-8")
    auth.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(cred, "auth_path", lambda env=None: auth)
    subject = SeatSubject("codex", "standalone", target / "bin/codex", None, None)
    monkeypatch.setattr(pi, "_resolved_jail_subject", lambda *a: (subject, None))
    verdict = seat_profile_codex.codex_admission_gate("codex", {"HOME": str(home)}, True)
    assert verdict is not None
    assert verdict.status == "refuses"
    assert verdict.code == IDENTITY


def test_prepare_jailed_codex_fails_closed_when_subject_runtime_returns_non_runtime(tmp_path, monkeypatch):
    review = tmp_path / "review"
    tree = review / "reviewed-tree"
    tree.mkdir(parents=True)
    tree_fd = seat_jail.open_dir_nofollow(tree)
    try:
        digest = seat_jail.tree_manifest_sha256_at(tree_fd)
    finally:
        os.close(tree_fd)
    subject = SeatSubject("codex", "standalone", tmp_path / "codex", None, None)
    monkeypatch.setattr(pi, "_resolved_jail_subject", lambda *a: (subject, None))
    monkeypatch.setattr(runtime, "subject_runtime", lambda *a: object())
    proxy = SimpleNamespace(ca_cert=tmp_path / "ca.pem", proxy_url="http://127.0.0.1:3128",
                            private_proxy_token=b"tok")
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        pi._prepare_jailed_codex(
            review,
            tmp_path / "seat",
            SimpleNamespace(staged_tree_sha256=digest),
            1,
            1,
            ("bundle", "instructions"),
            proxy,
            env={"HOME": str(tmp_path)},
        )
    assert caught.value.code == IDENTITY
    assert not (tmp_path / "seat").exists()


def test_owned_admission_path_rejects_conflicting_session_dependency(tmp_path, monkeypatch):
    target = _make_target(tmp_path)
    monkeypatch.setattr(
        "phase_loop_runtime.executable_dependency_startup.current_dependency_for_provider",
        lambda *a, **k: object(),
    )
    with runtime.open_runtime(target / "bin/codex") as admitted:
        with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
            with pi._seat_command_profile(
                [admitted.subject_source, "exec", "--help"],
                env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                cwd=tmp_path,
                role=pi.SeatLaunchRole.PROVIDER_ADMIN,
                standalone_runtime=admitted,
            ):
                pass
        assert caught.value.code == IDENTITY


def test_projection_verification_refuses_writable_same_inode_descriptor(tmp_path):
    target = _make_target(tmp_path)
    with runtime.open_runtime(target / "bin/codex") as admitted:
        with admitted.reopen_projection() as projection:
            rw_fd = os.open(target / "bin/codex", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                mounts = list(projection.mount_args())
                mounts[3] = str(rw_fd)
                pass_fds = (rw_fd, *projection.pass_fds[1:])
                with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
                    runtime.verify_standalone_projection(
                        admitted,
                        mounts,
                        pass_fds,
                        admitted.projection_digest,
                    )
                assert caught.value.code == IDENTITY
            finally:
                os.close(rw_fd)


def test_build_seat_jail_refuses_bare_codex_pathname_without_projection(tmp_path):
    target = _make_target(tmp_path)
    directory = tmp_path / "jail"
    tree = directory / "reviewed-tree"
    tree.mkdir(parents=True)
    ca = tmp_path / "ca.pem"
    ca.write_bytes(b"certificate")
    bundle = seat_jail.memfd_with("b", b"bundle")
    instructions = seat_jail.memfd_with("i", b"instructions")
    try:
        with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
            seat_jail.build_seat_jail(
                "codex",
                directory,
                target / "bin/codex",
                tree=tree,
                bundle_memfd=bundle,
                instructions_memfd=instructions,
                seat_ids=(1, 1),
                egress_ca=ca,
                egress_proxy="http://127.0.0.1:3128",
            )
        assert caught.value.code == IDENTITY
    finally:
        os.close(bundle)
        os.close(instructions)


def test_codex_admission_gate_refuses_explicit_executable_without_projection(tmp_path, monkeypatch):
    target = _make_target(tmp_path)
    home = tmp_path / "operator"
    auth = home / ".codex/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps(_login(claims=_claims(exp=int(time.time()) + 7200))), encoding="utf-8")
    auth.chmod(0o600)
    monkeypatch.setattr(cred, "auth_path", lambda env=None: auth)
    verdict = seat_profile_codex.codex_admission_gate(
        "codex",
        {"HOME": str(home)},
        True,
        executable=target / "bin/codex",
    )
    assert verdict is not None
    assert verdict.status == "refuses"
    assert verdict.code == IDENTITY


def test_managed_dependency_admission_probe_passes_dependency_without_re_resolving(tmp_path, monkeypatch):
    target = _make_target(tmp_path)
    home = tmp_path / "operator"
    home.mkdir(mode=0o700)
    cwd = tmp_path / "work"
    cwd.mkdir(mode=0o755)
    revalidated: list[bool] = []
    reopened: list[bool] = []

    class _FakeProjection:
        def __init__(self, fd: int) -> None:
            self.fd = fd
            self.digest = "a" * 64
            self.pass_fds = (fd,)
            self.destinations = (runtime.CODEX_RUNTIME_DESTINATIONS[0],)
            self.files = (SimpleNamespace(destination=runtime.CODEX_RUNTIME_DESTINATIONS[0], fd=fd),)

        def mount_args(self) -> tuple[str, ...]:
            return ("--perms", "0555", "--ro-bind-data", str(self.fd), runtime.CODEX_RUNTIME_DESTINATIONS[0])

        def close(self) -> None:
            os.close(self.fd)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    class _FakeDependency:
        provider = "codex"
        subject_source = str(target / "bin/codex")
        subject_destination = runtime.CODEX_RUNTIME_DESTINATIONS[0]
        projection_digest = "a" * 64
        authority_sha256 = "b" * 64
        declaration_sha256 = "c" * 64
        _runtime_euid_owned_sources = False
        _runtime_euid_writable_sources = False
        entries = tuple(
            SimpleNamespace(kind="file", destination=dest)
            for dest in runtime.CODEX_RUNTIME_DESTINATIONS
        )

        def revalidate(self) -> None:
            revalidated.append(True)

        def reopen_projection(self) -> _FakeProjection:
            reopened.append(True)
            return _FakeProjection(os.open(target / "bin/codex", os.O_RDONLY | os.O_CLOEXEC))

    dep = _FakeDependency()
    monkeypatch.setattr(pi, "_require_owner_platform", lambda: None)
    monkeypatch.setattr(
        pi,
        "_seat_provider_source",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("pathname resolution must not run")),
    )
    with pi._seat_command_profile(
        [dep.subject_source, "exec", "--help"],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        cwd=cwd,
        role=pi.SeatLaunchRole.PROVIDER_ADMIN,
        dependency=dep,
    ) as (command, profile):
        assert command[0] == dep.subject_destination
        assert profile.dependency is dep
        assert revalidated and reopened


def test_resolve_seat_subject_handles_py312_runtime_error_symlink_loop(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(mode=0o755)
    codex_bin = bin_dir / "codex"
    codex_bin.write_bytes(b"\x7fELF")
    codex_bin.chmod(0o755)
    real_resolve = Path.resolve

    def _boom(self, strict=False):
        if self == codex_bin:
            raise RuntimeError("Symlink loop from codex")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _boom)
    with pytest.raises(ExecutableDependencyError, match="subject_mismatch"):
        seat_subject.resolve_seat_subject("codex", {"PATH": str(bin_dir)})


def test_qualification_closes_memfds_when_direct_codex_build_fails(tmp_path, monkeypatch):
    import contextlib
    from phase_loop_runtime import seat_jail_qualification as qualification

    target = _make_target(tmp_path)
    allocated: list[int] = []
    real_memfd = seat_jail.memfd_with

    def _track_memfd(name: str, data: bytes) -> int:
        fd = real_memfd(name, data)
        allocated.append(fd)
        return fd

    monkeypatch.setattr(seat_jail, "memfd_with", _track_memfd)
    monkeypatch.setattr(qualification.seat_uid, "subordinate_range", lambda _: SimpleNamespace(count=65536))
    monkeypatch.setattr(qualification.seat_uid, "lease_seat_id", lambda _: contextlib.nullcontext(7))
    monkeypatch.setattr(qualification.sandbox_egress, "isolated_network", lambda **k: contextlib.nullcontext(("fixture",)))
    monkeypatch.setattr(qualification.seat_uid, "holder_pid_from_prefix", lambda _: 42)
    subject = SeatSubject("codex", "standalone", target / "bin/codex", None, None)
    monkeypatch.setattr(pi, "_resolved_jail_subject", lambda *a: (subject, None))
    monkeypatch.setattr(
        seat_jail,
        "build_seat_jail",
        lambda *a, **k: (_ for _ in ()).throw(seat_jail.SeatSandboxRefused(IDENTITY, "injected build failure")),
    )
    with pytest.raises(seat_jail.SeatSandboxRefused) as caught:
        qualification._run_probe_in_jail("codex", tmp_path / "qual", {}, None, None)
    assert caught.value.code == IDENTITY
    assert len(allocated) == 2
    for fd in allocated:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_path_discovery_refuses_owned_symlink_at_target_or_bin_dir(tmp_path):
    from phase_loop_runtime.seat_subject import ExecutableDependencyError, resolve_seat_subject

    real_target = _make_target(tmp_path, "real-target")
    good = resolve_seat_subject("codex", {"PATH": str(real_target / "bin")})
    assert good.subject_path == real_target / "bin/codex"

    sym_target = tmp_path / "sym-target"
    os.symlink(real_target, sym_target)
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(sym_target / "bin")})

    target_with_sym_bin = tmp_path / "sym-bin-target"
    target_with_sym_bin.mkdir(mode=0o755)
    os.symlink(real_target / "bin", target_with_sym_bin / "bin")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(target_with_sym_bin / "bin")})

    # Also through the npm codex.js launcher route when vendor/<triple> or bin is a symlink.
    machine = os.uname().machine
    triple = f"{machine}-unknown-linux-musl"
    pkg = tmp_path / "npm-pkg"
    (pkg / "bin").mkdir(parents=True, mode=0o755)
    launcher = pkg / "bin/codex.js"
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    launcher.chmod(0o755)
    path_dir = tmp_path / "npm-path"
    path_dir.mkdir(mode=0o755)
    os.symlink(launcher, path_dir / "codex")
    vendor = pkg / "vendor"
    vendor.mkdir(mode=0o755)
    os.symlink(real_target, vendor / triple)
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(path_dir)})


def test_qualification_closes_first_memfd_and_resets_egress_on_partial_allocation(tmp_path, monkeypatch):
    import contextlib
    from types import SimpleNamespace
    from phase_loop_runtime import panel_invoker as pi
    from phase_loop_runtime import seat_jail, seat_jail_qualification as qualification

    allocated: list[int] = []
    real_memfd = seat_jail.memfd_with

    def _fail_second_memfd(name: str, data: bytes) -> int:
        if allocated:
            raise OSError("injected second memfd allocation failure")
        fd = real_memfd(name, data)
        allocated.append(fd)
        return fd

    monkeypatch.setattr(seat_jail, "memfd_with", _fail_second_memfd)
    monkeypatch.setattr(qualification.seat_uid, "subordinate_range", lambda _: SimpleNamespace(count=65536))
    monkeypatch.setattr(qualification.seat_uid, "lease_seat_id", lambda _: contextlib.nullcontext(7))
    monkeypatch.setattr(qualification.sandbox_egress, "isolated_network", lambda **k: contextlib.nullcontext(("fixture",)))
    monkeypatch.setattr(qualification.seat_uid, "holder_pid_from_prefix", lambda _: 42)
    before_prefix = pi._EGRESS_LAUNCH_PREFIX.get()
    hook_token = seat_jail._QUALIFICATION_PROBE_SUBJECT.set(lambda _leg: (Path("/unused"), None))
    try:
        with pytest.raises(OSError, match="injected second memfd allocation failure"):
            qualification._run_probe_in_jail("codex", tmp_path / "qual", {}, None, None)
    finally:
        seat_jail._QUALIFICATION_PROBE_SUBJECT.reset(hook_token)
    assert pi._EGRESS_LAUNCH_PREFIX.get() == before_prefix
    assert len(allocated) == 1
    with pytest.raises(OSError):
        os.fstat(allocated[0])


def test_codex_dependency_destination_still_rejects_caller_supplied_seat_root(tmp_path):
    from types import SimpleNamespace
    from phase_loop_runtime import panel_invoker as pi
    from phase_loop_runtime import sandbox_egress
    from phase_loop_runtime.seat_codex_runtime import CODEX_RUNTIME_DESTINATIONS

    dep = SimpleNamespace(
        provider="codex",
        subject_destination=CODEX_RUNTIME_DESTINATIONS[0],
        entries=tuple(SimpleNamespace(destination=dest) for dest in CODEX_RUNTIME_DESTINATIONS),
    )
    with pytest.raises(sandbox_egress.SeatIdentityUnverified):
        pi._require_safe_dependency_profile_destinations(
            dep,
            cwd="/run/phase-loop-seat",
            private_home=str(tmp_path / "home"),
        )
    with pytest.raises(sandbox_egress.SeatIdentityUnverified):
        pi._require_safe_dependency_profile_destinations(
            dep,
            cwd=str(tmp_path / "work"),
            private_home=str(tmp_path / "home"),
            readonly_paths=("/run/phase-loop-seat",),
        )


def test_path_discovery_allows_upstream_shim_but_refuses_native_slot_leaf_symlink(tmp_path):
    from phase_loop_runtime.seat_subject import ExecutableDependencyError, resolve_seat_subject

    real_target = _make_target(tmp_path, "good/vendor/x86_64-unknown-linux-musl")

    # An upstream launcher shim on PATH pointing to a valid vendored native binary succeeds.
    shim_bin = tmp_path / "shims/bin"
    shim_bin.mkdir(parents=True, mode=0o755)
    os.symlink(real_target / "bin/codex", shim_bin / "codex")
    subject = resolve_seat_subject("codex", {"PATH": str(shim_bin)})
    assert subject.subject_path == real_target / "bin/codex"
    resolved = runtime.subject_runtime(subject)
    assert isinstance(resolved, runtime.CodexRuntime)
    assert resolved.target == real_target
    admitted = runtime.admit_runtime(resolved, lookup_chain=subject.lookup_chain)
    try:
        assert isinstance(admitted, runtime.AdmittedStandaloneRuntime)
    finally:
        admitted.close()

    # A leaf symlink sitting at a native runtime's own bin/codex slot is refused, even when it
    # points to another valid vendored runtime.
    bad_target = _make_target(tmp_path, "bad/vendor/x86_64-unknown-linux-musl")
    (bad_target / "bin/codex").unlink()
    os.symlink(real_target / "bin/codex", bad_target / "bin/codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(bad_target / "bin")})

    # Reached through an upstream PATH shim, the native slot leaf symlink is still refused.
    chained_shim = tmp_path / "chained-shims/bin"
    chained_shim.mkdir(parents=True, mode=0o755)
    os.symlink(bad_target / "bin/codex", chained_shim / "codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(chained_shim)})

    # Same for a non-vendored runtime layout carrying sibling runtime files.
    sibling_target = _make_target(tmp_path, "custom-target")
    (sibling_target / "bin/codex").unlink()
    os.symlink(real_target / "bin/codex", sibling_target / "bin/codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(sibling_target / "bin")})


def test_path_discovery_allows_standalone_current_release_selector_and_rejects_misuse(tmp_path):
    """Vendor standalone layout ``standalone/bin/codex -> standalone/current/bin/codex``
    with ``current -> releases/<ver>-<triple>`` resolves and admits cleanly, while
    non-sibling targets, symlinked release/bin/leaf slots, or other symlink names still fail."""
    from phase_loop_runtime.seat_subject import ExecutableDependencyError, resolve_seat_subject

    # 1. Relative current -> releases/<ver>-<triple> (Display vendor layout).
    standalone_rel = tmp_path / "standalone-rel"
    rel_name = "0.173.0-x86_64-unknown-linux-musl"
    rel_target = _make_target(standalone_rel, f"releases/{rel_name}")
    os.symlink(f"releases/{rel_name}", standalone_rel / "current")
    (standalone_rel / "bin").mkdir(mode=0o755)
    os.symlink(standalone_rel / "current/bin/codex", standalone_rel / "bin/codex")

    for path_dir in (standalone_rel / "bin", standalone_rel / "current/bin"):
        subject = resolve_seat_subject("codex", {"PATH": str(path_dir)})
        assert subject.subject_path == rel_target / "bin/codex"
        resolved = runtime.subject_runtime(subject)
        assert isinstance(resolved, runtime.CodexRuntime)
        assert resolved.target == rel_target
        admitted = runtime.admit_runtime(resolved, lookup_chain=subject.lookup_chain)
        try:
            assert isinstance(admitted, runtime.AdmittedStandaloneRuntime)
        finally:
            admitted.close()

    # 2. Absolute current -> <standalone>/releases/<ver>-<triple> (dev0 vendor layout).
    standalone_abs = tmp_path / "standalone-abs"
    abs_target = _make_target(standalone_abs, f"releases/{rel_name}")
    os.symlink(abs_target, standalone_abs / "current")
    (standalone_abs / "bin").mkdir(mode=0o755)
    os.symlink(standalone_abs / "current/bin/codex", standalone_abs / "bin/codex")
    subject_abs = resolve_seat_subject("codex", {"PATH": str(standalone_abs / "bin")})
    assert subject_abs.subject_path == abs_target / "bin/codex"
    admitted_abs = runtime.admit_runtime(
        runtime.subject_runtime(subject_abs), lookup_chain=subject_abs.lookup_chain
    )
    try:
        assert admitted_abs.runtime.target == abs_target
    finally:
        admitted_abs.close()

    # 3. Negative: current pointing to a release in a DIFFERENT parent directory is refused.
    other_pkg = tmp_path / "other-pkg"
    other_pkg.mkdir(mode=0o755)
    os.symlink(rel_target, other_pkg / "current")
    (other_pkg / "bin").mkdir(mode=0o755)
    os.symlink(other_pkg / "current/bin/codex", other_pkg / "bin/codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(other_pkg / "bin")})

    # 4. Negative: non-`current` symlink pointing to sibling releases/<ver>-<triple> is refused.
    os.symlink(f"releases/{rel_name}", standalone_rel / "alias")
    alias_bin = tmp_path / "alias-bin"
    alias_bin.mkdir(mode=0o755)
    os.symlink(standalone_rel / "alias/bin/codex", alias_bin / "codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(alias_bin)})

    # 5. Negative: current pointing to a symlinked release directory is refused.
    sym_rel_pkg = tmp_path / "sym-release-pkg"
    (sym_rel_pkg / "releases").mkdir(parents=True, mode=0o755)
    os.symlink(rel_target, sym_rel_pkg / "releases" / rel_name)
    os.symlink(f"releases/{rel_name}", sym_rel_pkg / "current")
    (sym_rel_pkg / "bin").mkdir(mode=0o755)
    os.symlink(sym_rel_pkg / "current/bin/codex", sym_rel_pkg / "bin/codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(sym_rel_pkg / "bin")})

    # 6. Negative: current -> sibling release whose bin/ is a symlink is refused.
    sym_bin_pkg = tmp_path / "sym-bin-pkg"
    bad_rel = sym_bin_pkg / "releases" / rel_name
    bad_rel.mkdir(parents=True, mode=0o755)
    os.symlink(rel_target / "bin", bad_rel / "bin")
    os.symlink(f"releases/{rel_name}", sym_bin_pkg / "current")
    (sym_bin_pkg / "bin").mkdir(mode=0o755)
    os.symlink(sym_bin_pkg / "current/bin/codex", sym_bin_pkg / "bin/codex")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(sym_bin_pkg / "bin")})

    # 7. Negative: current inside releases/ itself is refused.
    nested = tmp_path / "nested-releases"
    _make_target(nested / "releases", f"releases/{rel_name}")
    os.symlink(f"releases/{rel_name}", nested / "releases/current")
    with pytest.raises(ExecutableDependencyError):
        resolve_seat_subject("codex", {"PATH": str(nested / "releases/current/bin")})
