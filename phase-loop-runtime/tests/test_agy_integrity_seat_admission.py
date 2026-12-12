"""Seat-only agy admission: ``agy_integrity.admit_for_seat`` (agent-harness#1333 PR1).

The two owned review-seat sites in ``seat_profile`` (the credential refresh and the owned
non-heartbeat seat) admit a release member offline first, then a ``locally_qualified``
image through ``agy_qualification.lookup``. On that local-qualification path a miss, the
opt-out, a failed or tampered record, an unsafe store, an unreadable image or a seal failure
is the typed ``agy_image_unqualified`` refusal. What the help measurement raises with its own
type passes through unchanged: a typed seat refusal (``EgressUnavailable`` and subclasses), a
quiescence failure (``GeminiQuiescenceError``, ``ProviderProcessGroupQuiescenceError``) and a
jail refusal (``SeatSandboxRefused``); on the brokered review route the gemini leg keeps the
refusal's code and notice (agent-harness#1366). ``agy_integrity.check`` without an env stays
release-only for its executor and canary callers; one cell per caller pins that.

Nothing here reaches the network or a model: help measurement is a counting fake (except
in the re-entrancy cells, which run the real measurement down to the launch), the store is
seeded directly, and machine-id and platform are injected.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

q = pytest.importorskip("phase_loop_runtime.agy_qualification")

from phase_loop_runtime import agy_integrity  # noqa: E402
from phase_loop_runtime import agy_provenance as prov  # noqa: E402
from phase_loop_runtime import gemini_heartbeat as gh  # noqa: E402
from phase_loop_runtime import panel_invoker as pi  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(os, "memfd_create"),
    reason="Linux sealed-memfd image-admission contract",
)

MACHINE = "a" * 32
HOST = prov.HostPlatform("linux", "x64", "glibc")
HELP = b"synthetic help\n"
_REAL_HELP = q._run_help


def _token(home, expiry):
    path = home / ".gemini/antigravity-cli/antigravity-oauth-token"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"auth_method": "oauth", "token": {
        "access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
        "token_type": "Bearer", "expiry": expiry.isoformat()}}))
    return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A synthetic, non-member agy and an empty per-user store; help is a counting fake."""
    q._HELP_MEMO.clear()
    monkeypatch.setattr(gh, "_CANDIDATE", None)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(q, "read_machine_id", lambda path="/etc/machine-id": MACHINE)
    monkeypatch.setattr(prov, "detect_platform", lambda **_: HOST)
    monkeypatch.setattr(gh, "QUALIFIED_IMAGES", {"f" * 64: "e" * 64})
    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / "ran"
    image = f"#!/bin/sh\ntouch '{marker}'\necho synthetic agy 9.9.9\n".encode()
    agy = bindir / "agy"
    agy.write_bytes(image)
    agy.chmod(0o755)
    home = tmp_path / "home"
    _token(home, datetime.now(timezone.utc) + timedelta(hours=1))
    helps = []

    def fake_help(verified, env, **kwargs):
        helps.append(verified.sha256)
        return HELP

    monkeypatch.setattr(q, "_run_help", fake_help)
    monkeypatch.setattr(prov, "find_provenance", lambda *a, **k: pytest.fail("unconfigured provenance"))
    return SimpleNamespace(tmp=tmp_path, agy=agy, image=image, digest=sha256(image).hexdigest(),
                           marker=marker, home=home, helps=helps,
                           env={"PATH": str(bindir), "HOME": str(home)})


def _seed(world):
    """A real ``locally_qualified`` record for the world's image (provenance + qualified)."""
    store = q.Store()
    store.create()
    runtime = q.agy_profile_digest()
    asset = SimpleNamespace(name=HOST.asset, version="9.9.9", digest="sha256:" + "0" * 64)
    store.put_provenance(SimpleNamespace(image_sha256=world.digest, platform=HOST.name, asset=asset), runtime)
    store.put_qualified(world.digest, sha256(HELP).hexdigest(), HOST, runtime, "9.9.9")
    return store


def _admits(world):
    image = agy_integrity.admit_for_seat(str(world.agy), world.env)
    try:
        assert image.sha256 == world.digest
        assert os.pread(image.fd, 1 << 20, 0) == world.image
    finally:
        image.close()


def _open_fds():
    return sorted(os.listdir("/proc/self/fd"))


# ------------------------------------------------------------------ admit_for_seat

def test_a_release_member_admits_offline_with_self_qualification_disabled(world, monkeypatch):
    """Release members are admitted before any config or store read."""
    monkeypatch.setitem(gh.QUALIFIED_IMAGES, world.digest, "e" * 64)
    monkeypatch.setattr(q, "self_qualification_enabled", lambda: False)
    monkeypatch.setattr(q, "lookup", lambda *a, **k: pytest.fail("a release member reached lookup"))
    monkeypatch.setattr(q, "Store", lambda *a, **k: pytest.fail("a release member read the store"))
    _admits(world)
    assert world.helps == []


def test_a_locally_qualified_image_admits_and_carries_the_admitted_bytes(world):
    _seed(world)
    image = agy_integrity.admit_for_seat(str(world.agy), world.env)
    try:
        world.agy.write_bytes(b"#!/bin/sh\necho swapped after admission\n")
        assert image.sha256 == world.digest
        assert os.pread(image.fd, 1 << 20, 0) == world.image
        descriptor = image.reopen()
        try:
            assert os.pread(descriptor, 1 << 20, 0) == world.image
        finally:
            os.close(descriptor)
    finally:
        image.close()
    assert world.helps == [world.digest]


def _flip(store):
    for path in store.host_dir.iterdir():
        if path.name.startswith(("qualified-", "provenance-")):
            raw = bytearray(path.read_bytes())
            raw[-5] ^= 1
            path.write_bytes(bytes(raw))


@pytest.mark.parametrize("state", ["absent", "failed", "tampered", "loose", "opted_out"])
def test_every_non_admission_is_the_typed_refusal(world, monkeypatch, state):
    """claude N3: lookup's untyped refusals (opt-out, a failed record) map to the typed one."""
    if state != "absent":
        store = _seed(world)
        if state == "failed":
            store.put_failed(world.digest, sha256(HELP).hexdigest(), HOST, q.agy_profile_digest(),
                             "completion", "synthetic")
        elif state == "tampered":
            _flip(store)
        elif state == "loose":
            store.host_dir.chmod(0o755)
        elif state == "opted_out":
            monkeypatch.setattr(q, "self_qualification_enabled", lambda: False)
    before = _open_fds()
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="^agy_image_unqualified$"):
        agy_integrity.admit_for_seat(str(world.agy), world.env)
    assert _open_fds() == before
    if state in {"failed", "opted_out"}:
        assert world.helps == []


def test_an_admission_miss_closes_the_carried_image(world, monkeypatch):
    real_lookup = q.lookup
    misses = []

    def spy(env, data, path, **kwargs):
        try:
            return real_lookup(env, data, path, **kwargs)
        except gh.AdmissionMiss as miss:
            misses.append(miss.image)
            raise

    monkeypatch.setattr(q, "lookup", spy)
    before = _open_fds()
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        agy_integrity.admit_for_seat(str(world.agy), world.env)
    assert len(misses) == 1 and misses[0].fd is None
    assert _open_fds() == before


def test_a_memfd_seal_failure_in_lookup_is_the_typed_refusal(world, monkeypatch):
    """Fault injection: sealing the image's memfd raises the seal error.

    The image is sealed by ``VerifiedImage.from_fd`` in ``check`` before lookup (AGYFRESH
    §1.2), which maps the seal error to the typed refusal. Mutation: letting
    ``AgyCanaryEvidenceError`` (the base of ``ProviderProcessGroupQuiescenceError``) escape
    ``check`` untyped.
    """
    from phase_loop_runtime.agy_canary_evidence import AgyCanaryEvidenceError

    _seed(world)

    def unsealable(_fd):
        raise AgyCanaryEvidenceError("synthetic memfd seal failure")

    monkeypatch.setattr(gh, "_seal_image_memfd", unsealable)
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="^agy_image_unqualified$") as caught:
        agy_integrity.admit_for_seat(str(world.agy), world.env)
    assert isinstance(caught.value.__cause__, AgyCanaryEvidenceError)


@pytest.mark.parametrize("code", ["seat_filtered_egress_unavailable", "seat_profile_unavailable"])
def test_a_refusal_with_its_own_typed_code_passes_through(world, monkeypatch, code):
    """A typed seat refusal raised inside lookup (e.g. by the help measurement) keeps its code."""
    from phase_loop_runtime import sandbox_egress

    exc_type = (sandbox_egress.EgressUnavailable if code == "seat_filtered_egress_unavailable"
                else sandbox_egress.SeatIdentityUnverified)

    def refuse(*_args, **_kwargs):
        raise exc_type(code)

    monkeypatch.setattr(q, "lookup", refuse)
    with pytest.raises(exc_type, match=code) as caught:
        agy_integrity.admit_for_seat(str(world.agy), world.env)
    assert pi._exception_failure(caught.value) == code


def _quiescence_or_sandbox_refusal(kind):
    from phase_loop_runtime import seat_jail

    if kind == "gemini_quiescence":
        return gh.GeminiQuiescenceError("synthetic: agy process tree still alive")
    if kind == "provider_group_quiescence":
        return pi.ProviderProcessGroupQuiescenceError("synthetic: provider group not proven absent")
    return seat_jail.SeatSandboxRefused(seat_jail.refused("namespace"), "synthetic jail refusal")


@pytest.mark.parametrize("kind", ["gemini_quiescence", "provider_group_quiescence", "seat_sandbox_refused"])
def test_a_quiescence_or_sandbox_refusal_in_lookup_keeps_its_type(world, monkeypatch, kind):
    """agent-harness#1350 president follow-up. The help measurement can end in a quiescence
    failure or a jail refusal; each must reach its own handler (the leg's quiescence path,
    the sandbox notice), never be relabelled ``agy_image_unqualified``. Nothing is admitted
    and no descriptor leaks.

    Mutation: dropping the class from the re-raise in ``agy_integrity._admitted_for_seat``.
    """
    _seed(world)
    raised = _quiescence_or_sandbox_refusal(kind)
    real_lookup = q.lookup

    def refuse(env, data, path, **kwargs):
        data.close()  # lookup owns the sealed image; its own cleanup before it propagates
        raise raised

    monkeypatch.setattr(q, "lookup", refuse)
    before = _open_fds()
    with pytest.raises(type(raised)) as caught:
        agy_integrity.admit_for_seat(str(world.agy), world.env)
    assert caught.value is raised and type(caught.value) is type(raised)
    assert not isinstance(caught.value, agy_integrity.AgyImageUnqualified)
    assert _open_fds() == before
    monkeypatch.setattr(q, "lookup", real_lookup)
    _admits(world)  # the seeded record still admits once the fault is gone


def test_the_quiescence_subclass_does_not_shield_a_seal_failure(world, monkeypatch):
    """``ProviderProcessGroupQuiescenceError`` subclasses ``AgyCanaryEvidenceError``; the base
    class (a real memfd seal failure) is still the typed refusal.

    Mutation: re-raising ``AgyCanaryEvidenceError`` instead of only the subclass.
    """
    from phase_loop_runtime.agy_canary_evidence import AgyCanaryEvidenceError

    assert issubclass(pi.ProviderProcessGroupQuiescenceError, AgyCanaryEvidenceError)

    def refuse(*_args, **_kwargs):
        raise AgyCanaryEvidenceError("synthetic memfd seal failure")

    monkeypatch.setattr(q, "lookup", refuse)
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="^agy_image_unqualified$") as caught:
        agy_integrity.admit_for_seat(str(world.agy), world.env)
    assert type(caught.value.__cause__) is AgyCanaryEvidenceError


def test_the_refusal_notice_names_the_real_remedies():
    """agent-harness#1350 board: the fix is first use or the opt-out, never a downgrade."""
    from phase_loop_runtime import seat_jail

    notice = seat_jail.render_notice("agy_image_unqualified", "gemini:a")
    assert "phase-loop agy-qualification run" in notice.fix
    assert "[agy] self_qualification" in notice.fix
    assert "install" not in notice.fix


def test_a_missing_executable_is_the_typed_refusal(world):
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        agy_integrity.admit_for_seat(str(world.tmp / "absent" / "agy"), world.env)


# ----------------------------------------------------------- the two seat call sites

def _spy_admit(monkeypatch):
    calls = []
    real = agy_integrity.admit_for_seat

    def spy(path, env, **kwargs):
        calls.append((str(path), dict(env)))
        return real(path, env, **kwargs)

    monkeypatch.setattr(agy_integrity, "admit_for_seat", spy)
    return calls


def _bound_provider(profile):
    args = profile.mount_args
    index = next(i for i, arg in enumerate(args)
                 if arg == "--ro-bind-data" and args[i + 2] == "/run/phase-loop-seat/provider")
    return int(args[index + 1])


def test_the_owned_non_heartbeat_seat_admits_a_locally_qualified_image(world, monkeypatch):
    """PI:4774. Mutation: leaving the site on ``check`` refuses the local image."""
    _seed(world)
    calls = _spy_admit(monkeypatch)
    cwd = world.tmp / "out"
    cwd.mkdir()
    with pi.seat_profile(harness="gemini", executable=str(world.agy), env=world.env, cwd=cwd) as (
            destination, profile):
        assert destination == "/run/phase-loop-seat/provider"
        assert os.pread(_bound_provider(profile), 1 << 20, 0) == world.image
    assert [path for path, _env in calls] == [str(world.agy)]
    assert calls[0][1]["HOME"] == str(world.home)


@pytest.mark.parametrize("admission_class", ["release_qualified", "locally_qualified"])
def test_seat_and_probe_record_the_admitted_image(world, monkeypatch, admission_class):
    if admission_class == "release_qualified":
        monkeypatch.setitem(gh.QUALIFIED_IMAGES, world.digest, "e" * 64)
    else:
        _seed(world)
    # AGYFRESH §2.6: every seat admission also records its source, additively.
    expected = {"provider_admission_class": admission_class,
                "provider_image_sha256": world.digest,
                "provider_admission_source": "subject"}
    evidence = {}
    image = agy_integrity.check(world.agy, world.env, evidence=evidence)
    try:
        assert evidence == expected
        assert image.sha256 == evidence["provider_image_sha256"]
    finally:
        image.close()
    cwd = world.tmp / "out"
    cwd.mkdir()
    with pi.seat_profile(harness="gemini", executable=str(world.agy), env=world.env,
                         cwd=cwd) as (_, profile):
        assert profile.evidence == expected
        assert sha256(os.pread(_bound_provider(profile), 1 << 20, 0)).hexdigest() == world.digest
    monkeypatch.setattr(pi, "_seat_provider_source", lambda *a: ("gemini", str(world.agy)))

    def launch(command, **kwargs):
        assert kwargs["profile"].evidence == expected
        raise _LaunchReached

    monkeypatch.setattr(pi, "launch_owned", launch)
    broker_evidence = {}
    egress = pi._EGRESS_LAUNCH_PREFIX.set(("synthetic-filtered-namespace",))
    try:
        with pytest.raises(_LaunchReached):
            pi._exec_leg("gemini", cwd, cwd, timeout_s=20, artifact="synthetic review",
                model=pi.harden_subscription_model("gemini", "gemini-3.8-flash", "medium"),
                effort="medium", env=world.env, broker_prompt="synthetic review",
                broker_evidence=broker_evidence)
    finally:
        pi._EGRESS_LAUNCH_PREFIX.reset(egress)
    assert {key: broker_evidence.get(key) for key in expected} == expected


def test_the_credential_refresh_admits_a_locally_qualified_image(world, monkeypatch):
    """PI:4679 (``gemini_profile is None``). Mutation: leaving the site on ``check``."""
    _seed(world)
    _token(world.home, datetime.now(timezone.utc) - timedelta(minutes=1))
    calls = _spy_admit(monkeypatch)
    refreshed = []

    def refresh(home, image):
        refreshed.append((home, image.sha256, os.pread(image.fd, 1 << 20, 0)))

    monkeypatch.setattr(pi, "_refresh_gemini_credential", refresh)
    cwd = world.tmp / "out"
    cwd.mkdir()
    with pi.seat_profile(harness="gemini", executable=str(world.agy), env=world.env, cwd=cwd):
        pass
    assert refreshed == [(world.home, world.digest, world.image)]
    assert [path for path, _env in calls] == [str(world.agy)]


def test_an_opted_out_image_refuses_the_seat_with_its_typed_code(world, monkeypatch):
    monkeypatch.setattr(q, "self_qualification_enabled", lambda: False)
    calls = _spy_admit(monkeypatch)
    cwd = world.tmp / "out"
    cwd.mkdir()
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified") as caught:
        with pi.seat_profile(harness="gemini", executable=str(world.agy), env=world.env, cwd=cwd):
            pytest.fail("an unqualified image was admitted")
    assert len(calls) == 1
    assert pi._exception_failure(caught.value) == "agy_image_unqualified"


# ----------------------------------------------------------- re-entrancy (no recursion)

class _LaunchReached(Exception):
    pass


@pytest.mark.parametrize("credential", ["fresh", "near_expiry"])
def test_lookup_help_measurement_never_reenters_seat_admission(world, monkeypatch, credential):
    """The real help measurement runs down to the launch with its own profile, so it takes
    the profile branches of ``seat_profile`` and never reaches either admission site.

    Mutation: building the help launch without ``gemini_profile`` calls ``admit_for_seat``
    (recursing into lookup).

    agent-harness#1407: ``--help`` makes no provider request, so the measurement no longer
    asks for a fresh login and runs no renewal, whatever the login's state. (It did, and an
    admission lookup inside agy's no-renewal window was refused.) That a heartbeat-profile
    launch which DOES need its login renews with the profile's own image, never a second
    lookup, is pinned in ``test_gemini_login_wait_1407.py`` (on the real heartbeat profile and image).
    """
    monkeypatch.setattr(q, "_run_help", _REAL_HELP)
    expiry = timedelta(hours=1) if credential == "fresh" else -timedelta(minutes=1)
    token = _token(world.home, datetime.now(timezone.utc) + expiry)
    admitted, checked, refreshed, launched = [], [], [], []
    monkeypatch.setattr(agy_integrity, "admit_for_seat", lambda *a, **k: admitted.append(a))
    monkeypatch.setattr(agy_integrity, "check", lambda *a, **k: checked.append(a))
    monkeypatch.setattr(pi, "_refresh_gemini_credential",
                        lambda home, image: refreshed.append(image.sha256))

    @contextmanager
    def owned_profile(env, *, settings_bytes, credential_path, admission):
        assert admission.admission_class == "qualification_candidate"
        settings = os.memfd_create("synthetic-settings", os.MFD_CLOEXEC)
        try:
            config = gh.PRIVATE_HOME + "/.gemini/antigravity-cli"
            mounts = []
            for directory in (gh.PRIVATE_HOME, gh.PRIVATE_HOME + "/.gemini", config):
                mounts += ["--perms", "0700", "--dir", directory]
            mounts += ["--symlink", str(Path(credential_path).absolute()), config + "/antigravity-oauth-token"]
            yield SimpleNamespace(
                executable=gh.PRIVATE_HOME + "/agy", env={"PATH": "/usr/bin:/bin", "HOME": gh.PRIVATE_HOME},
                mount_args=mounts, image_fd=admission.image.fd, settings_fd=settings,
                pass_fds=(admission.image.fd, settings),
                evidence={"provider_image_sha256": admission.image.sha256})
        finally:
            os.close(settings)

    def launch_owned(command, **kwargs):
        launched.append((command, kwargs["profile"].mount_args))
        raise _LaunchReached

    monkeypatch.setattr(gh, "owned_profile", owned_profile)
    monkeypatch.setattr(pi, "launch_owned", launch_owned)
    egress = pi._EGRESS_LAUNCH_PREFIX.set(("synthetic-filtered-namespace",))
    image = gh.VerifiedImage.from_bytes(world.image, str(world.agy))
    try:
        with pytest.raises(_LaunchReached):
            q._run_help(image, {"PATH": "/usr/bin:/bin", "HOME": str(world.home)})
    finally:
        pi._EGRESS_LAUNCH_PREFIX.reset(egress)
        image.close()
    assert admitted == [] and checked == []
    assert len(launched) == 1 and launched[0][0][1:] == ["--help"]
    assert "--ro-bind-data" in launched[0][1]
    assert refreshed == []
    assert token.exists()


def test_lookup_under_the_global_help_lock_never_recurses_into_check(world, monkeypatch):
    _seed(world)
    real_check = agy_integrity.check
    checked = []

    def guarded_check(*args, **kwargs):
        assert not q._HELP_LOCK.locked(), "check recursed under the global help lock"
        checked.append(args)
        return real_check(*args, **kwargs)

    monkeypatch.setattr(agy_integrity, "check", guarded_check)
    monkeypatch.setattr(q, "_run_help", _REAL_HELP)

    @contextmanager
    def owned_profile(env, *, settings_bytes, credential_path, admission):
        assert q._HELP_LOCK.locked()
        settings = os.memfd_create("synthetic-settings", os.MFD_CLOEXEC)
        try:
            config = gh.PRIVATE_HOME + "/.gemini/antigravity-cli"
            yield SimpleNamespace(executable=gh.PRIVATE_HOME + "/agy", env=env,
                image_fd=admission.image.fd, settings_fd=settings,
                pass_fds=(admission.image.fd, settings),
                mount_args=["--symlink", str(credential_path.absolute()), config + "/antigravity-oauth-token"],
                evidence={"provider_image_sha256": admission.image.sha256})
        finally:
            os.close(settings)

    launched = []

    def launch(command, **kwargs):
        assert q._HELP_LOCK.locked()
        assert command[1:] == ["--help"]
        launched.append(command)
        raise _LaunchReached

    monkeypatch.setattr(gh, "owned_profile", owned_profile)
    monkeypatch.setattr(pi, "launch_owned", launch)
    monkeypatch.setattr(pi, "_seat_provider_source", lambda *a: ("gemini", str(world.agy)))
    egress = pi._EGRESS_LAUNCH_PREFIX.set(("synthetic-filtered-namespace",))
    before = _open_fds()
    try:
        with pytest.raises(_LaunchReached):
            agy_integrity.check(world.agy, world.env)
    finally:
        pi._EGRESS_LAUNCH_PREFIX.reset(egress)
    assert len(checked) == 1
    assert len(launched) == 1
    assert _open_fds() == before
    assert not q._HELP_LOCK.locked()


# ------------------------------------------- check stays release-only, per caller

@pytest.fixture
def locally_qualified(world, monkeypatch):
    """The world's image is locally qualified (``admit_for_seat`` admits it); every
    executor/canary caller must still refuse it, without consulting lookup."""
    _seed(world)
    _admits(world)
    real_lookup = q.lookup
    lookups = []

    def spy(*args, **kwargs):
        lookups.append(args)
        return real_lookup(*args, **kwargs)

    monkeypatch.setattr(q, "lookup", spy)
    world.lookups = lookups
    return world


def test_check_refuses_a_locally_qualified_image(locally_qualified):
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified"):
        agy_integrity.check(locally_qualified.agy)
    assert locally_qualified.lookups == []


@pytest.mark.parametrize("supervised", [False, True])
def test_the_trusted_executor_admits_a_locally_qualified_image_without_wheel_membership(
    locally_qualified, supervised
):
    """Option A Stage 4A G2: ``launcher.py`` (``trusted_command``) passes explicit executor
    context + env and admits exact-subject ``locally_qualified`` records without wheel membership."""
    from phase_loop_runtime import launcher

    world = locally_qualified
    descriptor = os.open(world.tmp / "lease", os.O_CREAT | os.O_RDWR, 0o600)

    class Lease:
        generation = "seat-admission-test"

        def fileno(self):
            return descriptor

    try:
        exec_env = {**world.env, "PATH": f"{world.agy.parent}:/usr/bin:/bin"}
        result = launcher.launch(
            [str(world.agy)],
            cwd=world.tmp,
            env=exec_env,
            lease_authority=Lease() if supervised else None,
        )
    finally:
        os.close(descriptor)
    assert result.returncode == 0
    assert world.marker.exists()
    # Both launcher.trusted_command and launch_owned(EXECUTOR_TRUSTED).admitted_command
    # verify the exact subject via lookup (without hold/LKG fallback).
    assert len(world.lookups) == 2


def test_the_executor_owned_launch_admits_a_locally_qualified_image_without_wheel_membership(
    locally_qualified,
):
    """Option A Stage 4A G2: ``launch_owned`` with ``EXECUTOR_TRUSTED`` (``admitted_command``)
    passes explicit executor context + env and admits exact-subject ``locally_qualified`` records."""
    import subprocess

    world = locally_qualified
    exec_env = {**world.env, "PATH": f"{world.agy.parent}:/usr/bin:/bin"}
    proc = pi.launch_owned(
        [str(world.agy)],
        role=pi.SeatLaunchRole.EXECUTOR_TRUSTED,
        profile=pi.SeatProfile(env=exec_env),
        cwd=world.tmp,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout, _stderr = proc.communicate(timeout=30)
    assert proc.returncode == 0
    assert b"synthetic agy 9.9.9" in stdout
    assert world.marker.exists()
    assert len(world.lookups) == 1


def test_the_canary_runtime_admits_a_locally_qualified_image_without_hold(locally_qualified, monkeypatch):
    """Option A Stage 4A (G2): ``_trusted_provider_runtime`` uses ``admit_for_canary``
    (exact-subject ``locally_qualified`` admission with ``allow_lkg=False``)."""
    from phase_loop_runtime import agy_canary_evidence

    world = locally_qualified
    account = world.tmp / "account"
    (account / ".local/bin").mkdir(parents=True)
    agy_path = account / ".local/bin/agy"
    agy_path.write_bytes(world.image)
    agy_path.chmod(0o700)
    monkeypatch.setattr(agy_canary_evidence, "_account_home", lambda: account)
    runtime = agy_canary_evidence._trusted_provider_runtime("gemini")
    assert runtime.source == agy_path
    assert runtime.sha256 == world.digest
    assert len(world.lookups) == 1


# ------------------------------------------- brokered review seat: typed outcome end to end

@pytest.mark.parametrize("credential", ["fresh", "near_expiry"])
@pytest.mark.parametrize("kind", ["seat_sandbox_refused", "seat_filtered_egress_unavailable",
                                  "agy_image_unqualified", "gemini_quiescence",
                                  "provider_group_quiescence"])
def test_a_help_refusal_keeps_its_outcome_through_the_brokered_gemini_seat(
        world, monkeypatch, kind, credential):
    """On the bounded brokered review route (the CLI default), both admission sites end in
    their typed outcome: a refusal degrades the leg with its own code and notice and empty
    text; a quiescence failure stops the board. Nothing runs and no descriptor leaks.

    Mutation: ``_parent_infer``'s gemini ``except Exception`` mapping every refusal to
    "Gemini broker local provider failure" (the six refusal cells go RED; the four
    quiescence cells are guards).
    """
    from phase_loop_runtime import sandbox_egress

    if credential == "near_expiry":
        _token(world.home, datetime.now(timezone.utc) - timedelta(minutes=1))
    if kind == "seat_filtered_egress_unavailable":
        raised = sandbox_egress.EgressUnavailable(kind)
    elif kind != "agy_image_unqualified":
        raised = _quiescence_or_sandbox_refusal(kind)
    if kind == "agy_image_unqualified":
        monkeypatch.setattr(q, "self_qualification_enabled", lambda: False)
    else:
        _seed(world)

        def refuse_help(image, env, **kwargs):
            raise raised

        monkeypatch.setattr(q, "_run_help", refuse_help)

    class Broker:
        def __init__(self, *args, **kwargs):
            self.evidence = {}

        def run_credentialless_client(self, adapter, **kwargs):
            status, text = adapter.invoke()
            return {"status": status, "text": text}, self.evidence

        def close(self):
            pass

    monkeypatch.setattr(pi, "ParentUnixBroker", Broker)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi, "derive_review_leg_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda *a: world.tmp)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (None, [], None))
    monkeypatch.setattr(pi, "_leg_auth_ok", lambda *a, **k: (True, ""))
    monkeypatch.setattr(pi, "_seat_provider_source", lambda *a: ("gemini", str(world.agy)))
    before = _open_fds()

    def spawn():
        return pi._default_spawn(
            "gemini", "synthetic review bundle", repo_dir=world.tmp, env=world.env,
            review_authorization=SimpleNamespace(staged_tree_sha256=None),
        )

    if kind.endswith("_quiescence"):
        with pytest.raises(pi.ProviderProcessGroupQuiescenceError):
            spawn()
    else:
        code = raised.code if kind == "seat_sandbox_refused" else kind
        result = spawn()
        assert tuple(result) == ("DEGRADED", "", code)
        assert code in result.seat_notices
    assert _open_fds() == before
    assert not world.marker.exists()


@pytest.mark.parametrize("route", [
    "launcher", "adapter", "direct", "canary", "canary_probe", "capture", "capture_after_board", "env_none",
])
@pytest.mark.parametrize("outcome", ["passed", "failed"])
def test_exact_subject_qualifies_before_launch(world, monkeypatch, route, outcome):
    import threading

    from phase_loop_runtime import agy_canary_evidence as canary, launcher
    from phase_loop_runtime.convergence.adapters import base

    account = world.tmp / "account"
    account_bin = account / ".local/bin"
    account_bin.mkdir(parents=True)
    world.agy.rename(account_bin / "agy")
    image = account_bin / "agy"
    monkeypatch.setattr(canary, "_account_home", lambda: account)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-secret")
    steps = []

    def provenance(digest, **kwargs):
        assert digest == world.digest and not world.marker.exists()
        steps.append("provenance")
        asset = SimpleNamespace(name=HOST.asset, version="9.9.9", digest="sha256:" + "0" * 64)
        return SimpleNamespace(image_sha256=digest, platform=HOST.name, asset=asset)

    def help_probe(verified, env, **kwargs):
        assert verified.sha256 == world.digest and not world.marker.exists()
        assert env["HOME"] == str(account if route in {"canary", "canary_probe", "capture", "capture_after_board"} else world.home)
        assert "GEMINI_API_KEY" not in env
        steps.append("help")
        return HELP

    def qualify(verified, help_bytes, **kwargs):
        assert verified.sha256 == world.digest and help_bytes == HELP
        assert not world.marker.exists()
        steps.append("qualify")
        return {"status": outcome, "operation": q.OPERATIONS[0], "reason": "qualification_failed"}

    monkeypatch.setattr(prov, "find_provenance", provenance)
    monkeypatch.setattr(q, "_run_help", help_probe)
    monkeypatch.setattr(q, "qualify_image", qualify)
    monkeypatch.setattr(q, "_hold_or_refuse", lambda *a, **k: pytest.fail("seat hold reached"))
    monkeypatch.setattr(q, "_retain_admitted", lambda *a, **k: pytest.fail("seat retention reached"))

    def run():
        if route == "launcher":
            return launcher.launch([str(image)], cwd=world.tmp, env={"HOME": "/ignored"})
        if route == "adapter":
            return base.run_bounded_capture(
                base.CaptureRequest("test", (str(image),), world.tmp, 10, b"", 1024,
                                    {**world.env, "PATH": "/usr/bin:/bin"}),
                before_spawn=lambda: None, cancel=threading.Event(),
            )
        if route == "direct":
            return pi.run_provider([str(image)], cwd=world.tmp, executor=True, capture_output=True)
        if route == "canary":
            return canary._trusted_provider_runtime("gemini")
        if route == "canary_probe":
            def probe_run(argv, **kwargs):
                assert steps[:3] == ["provenance", "help", "qualify"]
                steps.append(argv[-1])
                return SimpleNamespace(stdout="9.9.9", stderr="", returncode=0)

            monkeypatch.setattr(canary.subprocess, "run", probe_run)
            monkeypatch.setattr(canary, "_validate_private_root",
                                lambda path: (path, os.open(path, os.O_RDONLY | os.O_DIRECTORY)))
            return canary.probe_capability(evidence_root=world.tmp)
        if route in {"capture", "capture_after_board"}:
            runtime = canary._trusted_agy_runtime()
            record = canary._agy_runtime_record(runtime, "9.9.9")
            monkeypatch.setattr(canary, "_require_prepare_authority",
                                lambda **kw: (None, None, {"agy_runtime": record}))
            if route == "capture_after_board":
                board = SimpleNamespace(seats=[SimpleNamespace(harness="gemini")])
                with monkeypatch.context() as seat:
                    seat.setattr(pi, "integrated_seat_subject",
                                 lambda *a, **k: SimpleNamespace(subject_path=image))
                    seat.setattr(q, "_retain_admitted", lambda *a, **k: None)
                    def seat_refusal(env, refused, *args, **kwargs):
                        raise refused.refusal

                    seat.setattr(q, "_hold_or_refuse", seat_refusal)
                    pi.board_preflight_requalify(board, {"HOME": str(account)})
            canary.warm_capture_runtime(object())
            canary._admit_canary_runtime(runtime, lookup_only=True)
            return runtime
        with agy_integrity.admitted_command([str(image)], env=None) as (_, descriptors):
            return os.pread(descriptors[0], len(world.image), 0)

    if outcome == "failed":
        if route == "adapter":
            assert run() == base.SpawnRefused("qualification_failed")
        else:
            with pytest.raises(agy_integrity.AgyImageUnqualified) as refusal:
                run()
            assert refusal.value.reason == "qualification_failed"
        assert not world.marker.exists()
        assert image.read_bytes() == world.image
    else:
        assert run() is not None
        assert world.marker.exists() == (route in {"launcher", "adapter", "direct"})
    expected_steps = ["provenance", "help", "qualify"]
    if route == "canary_probe" and outcome == "passed":
        expected_steps += ["--version", "--help"]
    assert steps == expected_steps


@pytest.mark.parametrize("blocked", ["lease", "cancel", "deadline"])
def test_executor_boundary_refuses_before_qualification(world, monkeypatch, blocked):
    import threading
    import time

    monkeypatch.setattr(prov, "find_provenance", lambda *a, **k: pytest.fail("provenance started"))
    cancel = threading.Event()
    if blocked == "cancel":
        cancel.set()
    deadline = time.monotonic() - 1 if blocked == "deadline" else None
    with pytest.raises(agy_integrity.AgyImageUnqualified) as refusal:
        with agy_integrity.admitted_command(
            [str(world.agy)], lookup_only=blocked == "lease", cancel_event=cancel, deadline=deadline,
        ):
            pytest.fail("executor admitted")
    assert refusal.value.reason == {
        "lease": "qualification_requires_preflight",
        "cancel": "qualification_cancelled",
        "deadline": "qualification_deadline_exceeded",
    }[blocked]
    assert not world.marker.exists()


def test_first_use_reserves_nested_window_starts_once(world, monkeypatch):
    from phase_loop_runtime import seat_window_supply as supply

    events = []

    class Ledger:
        def reserve(self, item, units):
            events.append(("reserve", item, units))

        def start(self, item, **kwargs):
            events.append(("start", item))

        def dispatch(self, item, **kwargs):
            events.append(("dispatch", item))

    def help_probe(*args, **kwargs):
        supply.provider_start(["agy"])
        return HELP

    def qualify(*args, **kwargs):
        for _ in range(3):
            supply.provider_start(["agy"])
        return {"status": "passed"}

    def provenance(digest, **kwargs):
        asset = SimpleNamespace(name=HOST.asset, version="9.9.9", digest="sha256:" + "0" * 64)
        return SimpleNamespace(image_sha256=digest, platform=HOST.name, asset=asset)

    monkeypatch.setattr(q, "_run_help", help_probe)
    monkeypatch.setattr(q, "qualify_image", qualify)
    monkeypatch.setattr(prov, "find_provenance", provenance)
    with supply.ledger_scope(Ledger()), supply.item_scope("executor"):
        with supply.provider_start(["agy"], boundary="run"):
            agy_integrity.trusted_command([str(world.agy)])
            with agy_integrity.admitted_command([str(world.agy)], lookup_only=True):
                supply.provider_start(["agy"])
    assert events == [
        ("dispatch", "executor"),
        ("reserve", "agy_cold_help", 1),
        ("start", "agy_cold_help"),
        ("reserve", "agy_first_use", 3),
        *[("start", "agy_first_use")] * 3,
    ]


def test_lookup_only_admits_qualified_image_with_cold_help(world, monkeypatch):
    from phase_loop_runtime import seat_window_supply as supply

    _seed(world)
    q._HELP_MEMO.clear()
    events = []
    ledger = SimpleNamespace(reserve=lambda item, units: events.append((item, units)))
    monkeypatch.setattr(q, "qualify_image", lambda *a, **kw: pytest.fail("qualification under lease"))
    with supply.ledger_scope(ledger):
        for _ in range(2):
            with agy_integrity.admitted_command([str(world.agy)], lookup_only=True) as (_, fds):
                assert os.pread(fds[0], len(world.image), 0) == world.image
    assert events == [("agy_cold_help", 1)]
    assert world.helps == [world.digest]


def test_canary_admission_refusal_is_a_public_harness_code():
    detail = pi._finalize_leg_detail(pi._HarnessCode("agy_image_unqualified"))
    assert detail == "agy_image_unqualified"


@pytest.fixture
def cold_image(world, monkeypatch):
    starts = []

    def provenance(digest, **_kwargs):
        asset = SimpleNamespace(name=HOST.asset, version="9.9.9", digest="sha256:" + "0" * 64)
        return SimpleNamespace(image_sha256=digest, platform=HOST.name, asset=asset)

    def qualify(image, help_bytes, **_kwargs):
        assert image.sha256 == world.digest and help_bytes == HELP
        starts.append(image.sha256)
        return {"status": "passed"}

    monkeypatch.setattr(prov, "find_provenance", provenance)
    monkeypatch.setattr(q, "qualify_image", qualify)
    monkeypatch.setattr(pi, "integrated_seat_subject", lambda *_: SimpleNamespace(
        subject_path=world.agy, binary_sha256=world.digest,
    ))
    return starts


def test_owned_profile_qualifies_once_and_reuses_the_refresh_image(world, monkeypatch, cold_image):
    _token(world.home, datetime.now(timezone.utc) - timedelta(minutes=1))
    refreshed = []

    def refresh(_home, image):
        refreshed.append(os.pread(image.fd, 1 << 20, 0))

    monkeypatch.setattr(pi, "_refresh_gemini_credential", refresh)
    for _ in range(2):
        with pi.seat_profile(harness="gemini", executable=world.agy, env=world.env, cwd=world.tmp) as (_, profile):
            assert os.pread(_bound_provider(profile), 1 << 20, 0) == world.image
    assert refreshed == [world.image, world.image]
    assert cold_image == [world.digest]


@pytest.mark.parametrize("route", ["direct", "president", "jail"])
def test_owned_routes_qualify_a_cold_subject_and_reuse_the_pass(world, monkeypatch, cold_image, route):
    from phase_loop_runtime.advisor_board.fixtures import DEFAULT_BOARD
    from phase_loop_runtime.president_adapter import PresidentInvoke

    seen = []
    cancel = threading.Event()

    def reached(image_sha256):
        seen.append(image_sha256)
        raise _LaunchReached

    if route == "direct":
        def run(index):
            monitor = pi._ReviewMonitor(world.tmp / f"monitor-{index}.json", "fixture", index, cancel)
            monkeypatch.setattr(pi, "revalidate_review_isolation_authorization",
                                lambda *a, **k: reached(monitor.agy_subject[1]))
            pi._default_spawn("gemini", "fixture review", env=world.env, review_monitor=monitor)
    elif route == "president":
        def launch(_argv, *, gemini_profile, **_kwargs):
            assert os.pread(gemini_profile.image_fd, 1 << 20, 0) == world.image
            reached(gemini_profile.evidence["provider_image_sha256"])

        monkeypatch.setattr(pi, "_run_leg_with_liveness", launch)
        president = PresidentInvoke(DEFAULT_BOARD, base_env=world.env)

        def run(index):
            monitor = pi._ReviewMonitor(world.tmp / f"monitor-{index}.json", "fixture", index, cancel)
            president._launch_gemini("gemini-3.8-flash", "fixture review", world.tmp, monitor=monitor)
    else:
        monkeypatch.setattr(pi, "_resolved_jail_subject", lambda *a: (
            SimpleNamespace(subject_path=world.agy), None,
        ))
        monkeypatch.setattr(pi, "_approved_stage_or_refuse", lambda *_: world.tmp)
        monkeypatch.setattr(pi, "_write_gemini_config", lambda *a: None)
        monkeypatch.setattr(pi, "_write_egress_ca", lambda *a: world.tmp / "ca")
        monkeypatch.setattr(pi, "_build_jail_with_owned_inputs",
                            lambda _leg, _dir, source, **_kw: reached(sha256(source.read_bytes()).hexdigest()))
        proxy = SimpleNamespace(private_proxy_token=b"fixture", ca_cert=b"",
                                proxy_url=pi._seat_egress_proxy.GEMINI_PROXY_URL)

        def run(index):
            with pi._agy_jail_budget(10):
                pi._prepare_jailed_gemini(world.tmp, world.tmp / f"seat-{index}", None,
                                         1, 1, ("", ""), proxy, env=world.env, credential="none")

    for index in range(2):
        with pytest.raises(_LaunchReached):
            run(index)
    assert seen == [world.digest, world.digest]
    assert cold_image == [world.digest]


def test_owned_first_use_shares_a_pass_and_bounds_store_waiters(world, cold_image, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    qualify = q.qualify_image
    entered = threading.Event()
    release = threading.Event()
    lock_wait = threading.Event()

    def paused_qualify(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return qualify(*args, **kwargs)

    monkeypatch.setattr(q, "qualify_image", paused_qualify)

    def admit(**kwargs):
        with closing(gh.admit_owned_subject(world.env, world.agy, **kwargs)) as admission:
            return admission.image.sha256

    with ThreadPoolExecutor(max_workers=2) as threads:
        first = threads.submit(admit)
        try:
            assert entered.wait(5)
            expiry = time.monotonic() + 0.1
            with pytest.raises(q.QualificationDeadline, match=q.SELF_QUALIFICATION_UNAVAILABLE):
                admit(deadline=expiry)
            cancel = threading.Event()
            cancel.set()
            with pytest.raises(ValueError, match=q.CANCELLED):
                admit(cancel_event=cancel)
            waiting = threads.submit(admit, heartbeat=lambda reason: lock_wait.set())
            assert lock_wait.wait(5)
        finally:
            release.set()
        assert first.result(timeout=5) == waiting.result(timeout=5) == world.digest
    assert cold_image == [world.digest]


def test_owned_first_use_cools_down_after_a_transient(world, cold_image, monkeypatch):
    def transient(image, *_args, **_kwargs):
        cold_image.append(image.sha256)
        return {"status": "transient"}

    monkeypatch.setattr(q, "qualify_image", transient)
    for _ in range(2):
        with pytest.raises(ValueError, match=q.SELF_QUALIFICATION_UNAVAILABLE):
            gh.admit_owned_subject(world.env, world.agy)
    assert cold_image == [world.digest]


def test_bound_profile_refuses_a_replacement_without_first_use(world, monkeypatch, cold_image):
    with closing(gh.admit_owned_subject(world.env, world.agy)) as admission:
        bound = (world.agy, admission.image.sha256)
    replacement = b"#!/bin/sh\necho replacement\n"
    world.agy.write_bytes(replacement)
    monkeypatch.setitem(gh.QUALIFIED_IMAGES, sha256(replacement).hexdigest(), "a" * 64)
    token = pi._BOARD_AGY_PREFLIGHT.set(bound)
    try:
        with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified") as exc:
            with pi.seat_profile(harness="gemini", executable=world.agy, env=world.env, cwd=world.tmp):
                pytest.fail("replacement reached profile")
    finally:
        pi._BOARD_AGY_PREFLIGHT.reset(token)
    assert exc.value.reason == "image_changed"
    assert cold_image == [world.digest]


@pytest.fixture
def jailed_image(world, monkeypatch, cold_image):
    (world.home / ".gemini/antigravity-cli/antigravity-oauth-token").chmod(0o600)
    proxy = SimpleNamespace(private_proxy_token=b"fixture", ca_cert=b"",
                            proxy_url=pi._seat_egress_proxy.GEMINI_PROXY_URL)
    monkeypatch.setattr(pi, "_resolved_jail_subject", lambda *a: (
        SimpleNamespace(subject_path=world.agy), None,
    ))
    monkeypatch.setattr(pi, "_approved_stage_or_refuse", lambda *_: world.tmp)
    monkeypatch.setattr(pi, "_write_gemini_config", lambda *a: None)
    monkeypatch.setattr(pi, "_write_egress_ca", lambda *a: world.tmp / "ca")
    monkeypatch.setattr(pi._seat_uid, "subordinate_range", lambda *_: (1, 2))
    monkeypatch.setattr(pi._seat_uid, "seat_id_count", lambda *_: 1)
    monkeypatch.setattr(pi._seat_uid, "lease_seat_id", lambda *_: pi.contextlib.nullcontext(1))
    monkeypatch.setattr(pi._seat_uid, "holder_pid_from_prefix", lambda *_: 1)
    monkeypatch.setattr(pi._seat_egress_proxy, "start_private_gemini_proxy",
                        lambda **_: pi.contextlib.nullcontext(proxy))
    monkeypatch.setattr(pi._sandbox_egress, "isolated_network",
                        lambda **_: pi.contextlib.nullcontext(("fixture-net",)))
    monkeypatch.setattr(pi._sandbox_policy, "staging_root", lambda: world.tmp)
    return proxy


def test_window_cold_image_charges_qualification_to_the_ledger(world, monkeypatch, cold_image, jailed_image):
    from phase_loop_runtime import seat_window, seat_window_supply as supply

    commit = "b" * 40
    monkeypatch.setattr(pi._review_stage, "host_git", lambda *a, **k: SimpleNamespace(stdout=commit))
    monkeypatch.setattr(pi, "prepare_review_isolation_authorization", lambda *a, **k: object())
    monkeypatch.setattr(pi, "activate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi, "close_review_isolation_authorization", lambda *a: None)
    monkeypatch.setattr(pi._review_stage, "staged_source_commit", lambda *_: commit)
    monkeypatch.setattr(seat_window, "_window_isolation_unavailable", lambda *_: None)

    def stage(_source, *, parent):
        tree = parent / "stage"
        tree.mkdir()
        return tree

    monkeypatch.setattr(pi._review_stage, "stage_review_tree", stage)
    monkeypatch.setattr(pi, "_build_jail_with_owned_inputs",
                        lambda *a, **k: (_ for _ in ()).throw(_LaunchReached()))
    calls = []
    ledger = SimpleNamespace(
        reserve=lambda item, units: calls.append(("reserve", item, units)),
        start=lambda item, **_: calls.append(("start", item)),
    )
    qualify = q.qualify_image

    def help_probe(*_args, **_kwargs):
        with supply.provider_start(["agy"]):
            return HELP

    def qualify_probe(*args, **kwargs):
        for _ in range(3):
            with supply.provider_start(["agy"]):
                pass
        return qualify(*args, **kwargs)

    monkeypatch.setattr(q, "_run_help", help_probe)
    monkeypatch.setattr(q, "qualify_image", qualify_probe)
    spec = pi.WindowLaunchSpec(kind="help", model="fixture", timeout_s=10,
                               qualification_input=SimpleNamespace(repo=world.tmp, commit=commit))
    with supply.ledger_scope(ledger):
        for _ in range(2):
            with pytest.raises(_LaunchReached):
                with pi._open_window_launch(spec):
                    pytest.fail("fixture reached launch")
    assert calls == [
        ("reserve", "agy_cold_help", 1), ("start", "agy_cold_help"),
        ("reserve", "agy_first_use", 3), *[("start", "agy_first_use")] * 3,
    ]
    assert cold_image == [world.digest]


@pytest.mark.parametrize("stage", ["build", "exec"])
def test_concrete_jail_refuses_a_replacement_with_the_exact_image_code(
    world, monkeypatch, jailed_image, stage,
):
    def swap():
        world.agy.write_bytes(b"fixture replacement")

    if stage == "build":
        _token(world.home, datetime.now(timezone.utc) - timedelta(minutes=1))
        monkeypatch.setattr(pi, "_await_gemini_login", lambda *a, **k: None)

        def refresh(home, image):
            assert image.sha256 == world.digest
            _token(home, datetime.now(timezone.utc) + timedelta(minutes=30))
            swap()

        monkeypatch.setattr(pi, "_refresh_gemini_credential", refresh)
        monkeypatch.setattr(pi, "_build_jail_with_owned_inputs",
                            lambda *a, **k: pytest.fail("replaced subject reached jail build"))

        def run():
            with pi._agy_jail_budget(10):
                pi._prepare_jailed_gemini(world.tmp, world.tmp / "seat", None, 1, 1, ("", ""),
                                         jailed_image, env=world.env)
    else:
        jail = pi._seat_jail.SeatJail(
            leg="gemini", process_owner=(), path_map={}, env={}, pass_fds=(), seccomp_fd=-1,
            profile_id="", profile_digest="", filter_digest="", provider_path=str(world.agy),
        )
        seat = SimpleNamespace(jail=jail, image_sha256=world.digest, token=b"", private_proxy_token=b"fixture")
        monkeypatch.setattr(pi, "_cleanup_jailed_seat", lambda *a, **k: None)
        monkeypatch.setattr(pi, "_run_leg_with_liveness",
                            lambda *a, **k: pytest.fail("replaced subject reached launch"))
        swap()

        def run():
            pi._exec_jailed_gemini_leg(seat, deadline_s=10, model="fixture", prompt="fixture",
                                      broker_evidence={})

    with pytest.raises(agy_integrity.AgyImageUnqualified, match="agy_image_unqualified") as exc:
        run()
    assert exc.value.reason == "image_changed"


def test_local_dispatch_admits_the_cold_jailed_image(world, monkeypatch, cold_image, jailed_image):
    from phase_loop_runtime import sandbox_policy

    class Broker:
        def __init__(self, *_args, **_kwargs):
            self.evidence = {}

        def run_credentialless_client(self, adapter, **_kwargs):
            status, text = adapter.invoke()
            return {"status": status, "text": text}, self.evidence

        def close(self):
            pass

    def stage(_repo, review_dir, **_kwargs):
        tree = review_dir / pi._review_stage.REVIEW_STAGE_TREE_DIRNAME
        (tree / ".git").mkdir(parents=True)
        (tree / ".git/phase-loop-source-commit").write_text("b" * 40)
        return SimpleNamespace(local_tree=tree, snapshot_sha256="a" * 64)

    backend = SimpleNamespace(commit=lambda *_: None, release=lambda *_: None)
    monkeypatch.setattr(pi._sandbox_policy, "effective_floor_bytes", lambda *_: 1)
    monkeypatch.setattr(pi._sandbox_retention, "reap_until_free", lambda *a, **k: None)
    monkeypatch.setattr(pi._sandbox_policy, "select_sandbox_root",
                        lambda **_: sandbox_policy.SandboxRootChoice(None, world.tmp, False))
    monkeypatch.setattr(pi._sandbox_placement, "resolve_backend", lambda *_: backend)
    monkeypatch.setattr(pi, "_placement_gate", lambda *_: None)
    monkeypatch.setattr(pi._sandbox_placement, "prepare_local_stage", stage)
    monkeypatch.setattr(pi._sandbox_placement, "LegPlacement", lambda *a, **k: SimpleNamespace(
        backend=backend, prepared=a[1], record_backend_receipt=lambda *_: None,
    ))
    monkeypatch.setattr(pi, "_record_sandbox_facts", lambda *a, **k: None)
    monkeypatch.setattr(pi, "revalidate_review_isolation_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi._advisor_board_backing, "_revalidate_staged_tree", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_canonical_review_repo_authority", lambda *_: world.tmp)
    monkeypatch.setattr(pi, "derive_review_leg_authorization", lambda *a, **k: None)
    monkeypatch.setattr(pi, "_seat_route_for_spawn", lambda *a, **k: (SimpleNamespace(jailed=True), [], None))
    monkeypatch.setattr(pi, "_await_gemini_login", lambda *a, **k: None)
    monkeypatch.setattr(pi, "ParentUnixBroker", Broker)
    monkeypatch.setattr(pi, "_render_broker_pointer_prompt", lambda *a, **k: "fixture prompt")
    monkeypatch.setattr(pi._seat_egress_proxy, "egress_evidence", lambda *_: {})
    monkeypatch.setattr(pi, "_build_jail_with_owned_inputs", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(pi, "_bind_route_qualification", lambda seat, _route: seat)
    seen = []

    def launch(seat, **_kwargs):
        seen.append(seat.image_sha256)
        return "OK", "Fixture review.\nAGREE"

    monkeypatch.setattr(pi, "_exec_jailed_gemini_leg", launch)
    for _ in range(2):
        result = pi._default_spawn(
            "gemini", "fixture review", mode="review", repo_dir=world.tmp, env=world.env,
            review_authorization=SimpleNamespace(staged_tree_sha256="c" * 64),
        )
        assert result[0] == "OK", result
    assert seen == [world.digest, world.digest]
    assert cold_image == [world.digest]



def test_board_dependency_detail_is_local_to_the_preflight_refusal():
    error = pi.ExecutableDependencyError("subject_mismatch", "fixture detail")
    refusal = pi._AgyBoardRefusal(error)
    result = pi.PanelLegResult("gemini", "UNAVAILABLE", detail=refusal.detail)
    assert result.detail == "subject_mismatch"
    assert pi.replace(result).detail == "subject_mismatch"
    assert pi.PanelLegResult("gemini", "UNAVAILABLE", detail="subject_mismatch").detail == pi._UNKNOWN_DETAIL



def test_missing_seat_environment_keeps_the_typed_refusal():
    with pytest.raises(agy_integrity.AgyImageUnqualified, match="^agy_image_unqualified$") as refusal:
        agy_integrity.admit_for_seat("/unused/agy", None)
    assert refusal.value.reason == "admission_error"


@pytest.mark.parametrize("route", ["launcher", "convergence"])
def test_native_review_qualifies_cold_image_with_default_budget(world, cold_image, monkeypatch, route):
    from phase_loop_runtime import launcher
    from phase_loop_runtime.convergence.adapters.base import run_bounded
    from test_convergence_adapters import _request

    @contextmanager
    def network(**_kwargs):
        yield ("fixture-network",)

    monkeypatch.setattr(pi._sandbox_egress, "isolated_network", network)
    monkeypatch.setattr(pi, "_filtered_holder_namespace", lambda: "fixture-network")
    monkeypatch.setattr(pi, "_seat_owner", lambda *_a, **_kw: ("fixture-owner",))
    monkeypatch.setattr(pi, "_compose_launch_prefix", lambda _cwd, owner, *_a: list(owner))
    checks = []
    real_run = pi.subprocess.run
    real_popen = pi.subprocess.Popen

    def identity_probe(argv, **kwargs):
        if argv[0] != "fixture-owner":
            return real_run(argv, **kwargs)
        assert argv[1:4] == ["/bin/sh", "-c", pi._SEAT_PROBE]
        assert Path(argv[-1]).is_file()
        checks.append(kwargs["timeout"])
        return SimpleNamespace(stdout="\n".join(pi._expected_seat_identity(argv[:1])))

    monkeypatch.setattr(pi.subprocess, "run", identity_probe)

    def at_spawn(argv, **kwargs):
        if argv[0] != "fixture-owner":
            return real_popen(argv, **kwargs)
        assert checks
        assert any(os.pread(fd, len(world.image), 0) == world.image for fd in kwargs["pass_fds"])
        raise _LaunchReached

    monkeypatch.setattr(pi.subprocess, "Popen", at_spawn)
    for _ in range(2):
        with pytest.raises(_LaunchReached):
            if route == "launcher":
                launcher.launch([str(world.agy)], action="review", cwd=world.tmp, env=world.env)
            else:
                monkeypatch.setenv("PATH", world.env["PATH"])
                monkeypatch.setenv("HOME", world.env["HOME"])
                result = run_bounded(
                    _request((str(world.agy),), world.tmp, allowed_action="review"),
                    provider="agy",
                )
                pytest.fail(f"review was refused before spawn: {result}")
    assert checks == [30, 30]
    assert cold_image == [world.digest]
    assert not world.marker.exists()
