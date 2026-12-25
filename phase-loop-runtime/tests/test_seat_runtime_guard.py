"""The suite-wide guard that keeps tests off the host's seat owner records and user manager.

A synthetic admission test once ran with no usable ``XDG_RUNTIME_DIR``. The production
fallback, ``/run/user/<uid>``, let ``_reap_dead_seats`` find and collect a real stale seat.
The guard is process-wide, so these tests also check it after ``monkeypatch.undo()``.

Seat uid leases are the one exception. The private runtime links to the host's own lease
directory, so leases stay coordinated.

These tests are safe without the guard. Each one that could reach the host installs its own
traps first, in a ``pytest.MonkeyPatch`` separate from the ``monkeypatch`` fixture, so a
missing guard fails a test and nothing on the host is opened or started.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

if os.name != "posix":
    pytest.skip("the seat runtime guard is POSIX-only", allow_module_level=True)

import _host_runtime_guard as guard
from phase_loop_runtime import agy_qualification, panel_invoker, seat_uid
from phase_loop_runtime import seat_resource_caps as caps


# Read at import: the suite's autouse isolation removes AGY_* names before each test. These
# runs use the real user manager on purpose, so the guard stands aside for them.
_LIVE_RUN = (
    os.environ.get("AGY_CONFORMANCE_STRICT") == "1"
    or os.environ.get("PHASE_LOOP_SEAT_CAPS_PROBE") == "1"
    or bool(os.environ.get("CI_SCRATCH_DEVICE") and not os.environ.get("CI_SCRATCH_STUB_ROOT"))
)
pytestmark = pytest.mark.skipif(_LIVE_RUN, reason="this run uses the real user manager")
_linux_only = pytest.mark.skipif(sys.platform != "linux", reason="the seat sweep is Linux-only")

_HOST_RUNTIME = Path(f"/run/user/{os.getuid()}")
_UNIT = f"phase-loop-seat-03{'a' * 32}.slice"
_INERT = Path("/nonexistent/seat-runtime-guard")  # stands in for the directory of systemctl

_unusable_runtimes = pytest.mark.parametrize("value", [
    pytest.param(None, id="unset"),
    pytest.param("", id="empty"),
    pytest.param("relative/runtime", id="relative"),
    pytest.param(str(_HOST_RUNTIME), id="host"),
])
# Two modules bind the sweep by name at import, so each binding is checked.
_every_binding = pytest.mark.parametrize("module", [
    pytest.param(caps, id="caps"),
    pytest.param(agy_qualification, id="agy"),
    pytest.param(panel_invoker, id="panel"),
])


class _HostReached(BaseException):
    """A trap stopped a host access the guard let through.

    Not an ``Exception``: the sweep logs and swallows ordinary errors.
    """


def _is_host(path: Path) -> bool:
    return any(path.is_relative_to(root) for root in ("/run", "/var/run"))


def _set_runtime(trap: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        trap.delenv("XDG_RUNTIME_DIR", raising=False)
    else:
        trap.setenv("XDG_RUNTIME_DIR", value)


def _assert_private(runtime: Path) -> Path:
    # Path checks come first, so a host directory is not even examined.
    assert runtime.is_absolute() and not _is_host(runtime), f"host runtime directory: {runtime}"
    temporary = [Path(root) for root in (tempfile.gettempdir(), "/tmp", "/var/tmp")]
    assert any(runtime.is_relative_to(root) or runtime.is_relative_to(root.resolve())
               for root in temporary), f"not a temporary directory: {runtime}"
    info = runtime.lstat()
    assert stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
    assert not stat.S_IMODE(info.st_mode) & 0o077
    return runtime


@contextlib.contextmanager
def _no_process_starts():
    """Stop every ``subprocess`` launch at its last step, below any guard and audit hook.

    The manager commands also name files that do not exist, in case a trap does not hold.
    """
    def start(*_args, **_kwargs):
        raise _HostReached("a process was about to start")

    with pytest.MonkeyPatch.context() as trap:
        # The only two calls with which ``subprocess`` starts a process on POSIX.
        trap.setattr(subprocess, "_fork_exec", start)
        trap.setattr(os, "posix_spawn", start)
        trap.setattr(caps, "_SYSTEMCTL", _INERT / "systemctl")
        trap.setattr(caps, "_SYSTEMD_RUN", _INERT / "systemd-run")
        yield trap


@contextlib.contextmanager
def _sweep_traps(private: Path | None = None):
    """Record each directory a sweep pins; really open only those under ``private``."""
    real_open = caps._open_memory_parent
    opened: list[Path] = []

    def open_parent(path):
        opened.append(path)
        if private is not None and path.is_relative_to(private):
            return real_open(path)
        raise FileNotFoundError(errno.ENOENT, "trapped by the test", str(path))

    def systemctl(*_args, **_kwargs):
        raise _HostReached("a sweep called the user manager")

    with _no_process_starts() as trap:
        trap.setattr(caps, "_open_memory_parent", open_parent)
        trap.setattr(caps, "_systemctl", systemctl)
        yield trap, opened


@contextlib.contextmanager
def _kernel_traps():
    """Leave every caps function in place, guarded or not, and trap the calls beneath them.

    The production open pins ``/`` first, so stopping there stops the whole walk.
    """
    real_open = os.open

    def open_(path, *args, **kwargs):
        name = os.fsdecode(path)
        if name == "/" or _is_host(Path(name)):
            raise _HostReached(f"a host directory was about to open: {name}")
        return real_open(path, *args, **kwargs)

    with _no_process_starts() as trap:
        trap.setattr(os, "open", open_)
        yield trap


def test_the_default_runtime_is_private_and_inherited_by_a_child():
    private = _assert_private(caps._runtime_dir())
    stub = "import os, sys; sys.stdout.write(os.environ.get('XDG_RUNTIME_DIR', ''))"
    child = subprocess.run([sys.executable, "-I", "-S", "-c", stub],
                           capture_output=True, text=True, timeout=30, check=True)
    assert Path(child.stdout) == private
    # The guard shared the leases. Only the link itself is examined, never its target.
    assert (private / "phase-loop" / "seat-uid").is_symlink()


@_unusable_runtimes
def test_an_unusable_runtime_resolves_to_a_private_one(monkeypatch, value):
    def resolved():
        with pytest.MonkeyPatch.context() as trap:
            _set_runtime(trap, value)
            return caps._runtime_dir()

    _assert_private(resolved())
    monkeypatch.undo()
    _assert_private(resolved())


@_linux_only
@_every_binding
@_unusable_runtimes
def test_no_sweep_binding_opens_the_host_runtime(monkeypatch, module, value):
    def swept():
        with _sweep_traps() as (trap, opened):
            _set_runtime(trap, value)
            module._reap_dead_seats(dry_run=True)
        return opened

    (runtime,) = swept()
    _assert_private(runtime)
    monkeypatch.undo()
    # New traps: an undo may restore a function that the first ones had replaced.
    (runtime,) = swept()
    _assert_private(runtime)


@_linux_only
def test_an_explicit_private_runtime_is_still_swept(tmp_path):
    """Control: the guard redirects the host's runtime, it does not switch the sweep off."""
    root = tmp_path.resolve()
    runtime = root / "runtime"
    owners = runtime / "phase-loop-seat-owners"
    owners.mkdir(parents=True)
    runtime.chmod(0o700)
    owners.chmod(0o700)
    record = owners / _UNIT
    record.write_text(json.dumps({
        "unit": _UNIT, "launch_class": "test", "pid": os.getpid(), "start_time": 1,
        "boot_id": "synthetic-boot", "pid_namespace_inode": 1, "pid_namespace_device": 1,
    }))
    record.chmod(0o600)
    calls = []

    def systemctl(*args, **_kwargs):
        calls.append(args[:2])
        output = (str(runtime / "systemd/user.control") if args[1] == "--property=UnitPath"
                  else "LoadState=not-found\nActiveState=inactive\nJob=\n")
        return SimpleNamespace(returncode=0, stdout=output.encode())

    with _sweep_traps(private=root) as (trap, opened):
        _set_runtime(trap, str(runtime))
        trap.setattr(caps, "_CGROUP_ROOT", root / "cgroup")
        trap.setattr(caps, "_boot_id", lambda: "synthetic-boot")
        trap.setattr(caps, "_owner_state", lambda _owner, _boot_id: "dead")
        trap.setattr(caps, "_systemctl", systemctl)
        assert caps._reap_dead_seats(caps._LaunchClass.TEST) == {"stale": 1, "unknown": 0}
    assert not record.exists()
    assert opened[0] == runtime and all(path.is_relative_to(root) for path in opened)
    assert calls == [("show", "--property=UnitPath"),
                     ("show", "--property=LoadState,ActiveState,Job")]


@pytest.mark.real_seat_caps
@_unusable_runtimes
def test_real_caps_keep_the_literal_fallback_for_a_mocked_manager(value):
    """Control: caps tests that fake the manager assert the production path and environment."""
    seen = []

    def run(command, **kwargs):
        seen.append((command, kwargs["env"]))
        return SimpleNamespace(returncode=0)

    with _no_process_starts() as trap:
        _set_runtime(trap, value)
        trap.setattr(caps.subprocess, "run", run)
        assert caps._runtime_dir() == _HOST_RUNTIME
        caps._systemctl("start", _UNIT)
    ((command, env),) = seen
    assert command == [str(_INERT / "systemctl"), "--user", "start", _UNIT]
    assert env["XDG_RUNTIME_DIR"] == str(_HOST_RUNTIME)
    assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={_HOST_RUNTIME}/bus"


def _create_owner_directory():
    with caps._owner_directory(create=True):
        pass


@_linux_only
@pytest.mark.real_seat_caps
@pytest.mark.parametrize("reach", [
    pytest.param(lambda: caps._reap_dead_seats(dry_run=True), id="caps-sweep"),
    pytest.param(lambda: agy_qualification._reap_dead_seats(dry_run=True), id="agy-sweep"),
    pytest.param(lambda: panel_invoker._reap_dead_seats(dry_run=True), id="panel-sweep"),
    pytest.param(_create_owner_directory, id="owner-directory"),
])
def test_real_caps_fail_before_opening_host_owner_records(reach):
    with _kernel_traps() as trap:
        _set_runtime(trap, None)
        with pytest.raises(pytest.fail.Exception, match="host's seat owners"):
            reach()


def _launch_scope():
    """Drive the production launch to its ``systemd-run`` with every host check faked."""
    def acquire(*_args, child, **_kwargs):
        unit = caps._CURRENT_SEAT_SCOPE.get().unit
        scope = f"{unit.removesuffix('.slice')}-1.scope" if child else None
        return caps._Parent(unit, "synthetic"), scope

    with pytest.MonkeyPatch.context() as fake:
        fake.setattr(caps, "load_caps", lambda: caps.DEFAULT_CAPS)
        fake.setattr(caps, "_device_plan", lambda _caps: ((), ()))
        fake.setattr(caps, "readiness_code", lambda: None)
        fake.setattr(caps, "_acquire_parent", acquire)
        with caps._seat_scope("synthetic-guard-seat", caps._LaunchClass.TEST):
            caps.capped_popen(["/nonexistent/never-started"], seat_key="synthetic-guard-seat", env={})


@pytest.mark.real_seat_caps
@pytest.mark.parametrize("start", [
    pytest.param(lambda: caps._systemctl("show", "--property=UnitPath", "--value"), id="systemctl"),
    pytest.param(lambda: caps._systemctl_kill_fallback(_UNIT)(1.0), id="kill-fallback"),
    pytest.param(_launch_scope, id="systemd-run"),
])
def test_real_caps_fail_before_starting_the_user_manager(start):
    systemctl, systemd_run = caps._SYSTEMCTL, caps._SYSTEMD_RUN
    with _kernel_traps() as trap:
        _set_runtime(trap, None)
        # Rehearse with the files that do not exist. If a trap did not hold, the test would
        # stop here. The guard may refuse already, but caps tests do run fake managers.
        with pytest.raises((_HostReached, pytest.fail.Exception)):
            start()
        # The guard can only recognise the real commands. The same traps stay beneath it.
        trap.setattr(caps, "_SYSTEMCTL", systemctl)
        trap.setattr(caps, "_SYSTEMD_RUN", systemd_run)
        with pytest.raises(pytest.fail.Exception, match="systemd user manager"):
            start()


@pytest.fixture
def lease_host(tmp_path):
    """A synthetic host runtime. No lease directory outside ``tmp_path`` can be resolved."""
    root = tmp_path.resolve()
    runtime = root / "host-runtime"
    for name in ("", "phase-loop", "phase-loop/other-state", "phase-loop-seat-owners", "systemd"):
        (runtime / name).mkdir(mode=0o700)
    (runtime / "bus").touch()
    (root / "tmp").mkdir(mode=0o700)
    leases = runtime / "phase-loop" / "seat-uid"
    resolve = seat_uid.seat_runtime_dir

    def seat_runtime_dir():
        found = resolve()
        if not found.is_relative_to(root):
            raise _HostReached(f"a lease directory outside the test: {found}")
        return found

    with pytest.MonkeyPatch.context() as trap:
        trap.setattr(tempfile, "tempdir", str(root / "tmp"))
        trap.setattr(seat_uid, "seat_runtime_dir", seat_runtime_dir)
        _set_runtime(trap, str(runtime))

        def share(name, expected=leases):
            private = root / name
            private.mkdir(mode=0o700)
            guard._share_seat_uid_leases(private)
            # Read the link before anything follows it.
            assert Path(os.readlink(private / "phase-loop" / "seat-uid")) == expected
            return private

        yield SimpleNamespace(
            trap=trap, leases=leases, share=share,
            use=lambda private: _set_runtime(trap, str(private)),
        )


@pytest.mark.parametrize("environ, live", [
    ({}, False),
    ({"AGY_CONFORMANCE_STRICT": "1"}, True),
    ({"PHASE_LOOP_SEAT_CAPS_PROBE": "1"}, True),
    ({"CI_SCRATCH_DEVICE": "synthetic"}, True),
    ({"CI_SCRATCH_DEVICE": "synthetic", "CI_SCRATCH_STUB_ROOT": "fake"}, False),
    ({"AGY_CONFORMANCE_STRICT": "0", "PHASE_LOOP_SEAT_CAPS_PROBE": "0"}, False),
    ({"AH_REQUIRE_KERNEL_TESTS": "1"}, False),
])
def test_only_dedicated_live_lanes_disable_the_guard(environ, live):
    assert guard.live_lane(environ) is live


def test_refused_temporary_fallback_cannot_allocate_private_ids(lease_host):
    _set_runtime(lease_host.trap, None)
    base = Path(tempfile.gettempdir()) / f"phase-loop-{os.getuid()}"
    base.mkdir()
    base.chmod(0o755)
    private = lease_host.share("private", expected=Path(os.devnull))
    lease_host.use(private)
    with pytest.raises(OSError):
        with seat_uid.lease_seat_id(1):
            pytest.fail("an unavailable shared lease yielded a private seat id")


def test_only_the_lease_directory_is_shared(lease_host):
    private = lease_host.share("private")
    assert os.listdir(private) == ["phase-loop"]  # no bus, owner records or manager state
    assert os.listdir(private / "phase-loop") == ["seat-uid"]
    # Created when missing: a lease cannot be taken through a dangling link.
    assert stat.S_IMODE(lease_host.leases.stat().st_mode) == 0o700


def test_private_runtimes_share_the_host_leases(lease_host):
    first, second = lease_host.share("first"), lease_host.share("second")
    with seat_uid.lease_seat_id(2) as held:  # stands in for a live seat on the host's runtime
        lease_host.use(first)
        with seat_uid.lease_seat_id(2) as following:
            assert (held, following) == (1, 2)
            lease_host.use(second)
            with pytest.raises(seat_uid.SeatIdsExhausted):
                with seat_uid.lease_seat_id(2):
                    pass


def test_a_nested_worker_keeps_the_leases_after_its_parent_cleans_up(lease_host):
    parent = lease_host.share("parent")
    lease_host.use(parent)
    worker = lease_host.share("worker")
    with seat_uid.lease_seat_id(2) as held:
        shutil.rmtree(parent)
        lease_host.use(worker)
        assert os.path.samefile(worker / "phase-loop/seat-uid/1.lock", lease_host.leases / "1.lock")
        with seat_uid.lease_seat_id(2) as following:
            assert (held, following) == (1, 2)


def test_an_unset_runtime_shares_the_temporary_fallback(lease_host):
    _set_runtime(lease_host.trap, None)
    private = lease_host.share("private", expected=seat_uid.seat_runtime_dir())
    with seat_uid.lease_seat_id(2) as held:
        lease_host.use(private)
        with seat_uid.lease_seat_id(2) as following:
            assert (held, following) == (1, 2)


def test_a_child_process_contends_for_the_shared_lease(lease_host):
    private = lease_host.share("private")
    stub = (
        "import fcntl, os\n"
        "path = os.path.join(os.environ['XDG_RUNTIME_DIR'], 'phase-loop/seat-uid/1.lock')\n"
        "lock = os.open(path, os.O_RDWR | os.O_NOFOLLOW)\n"
        "try:\n"
        "    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "    print('free')\n"
        "except BlockingIOError:\n"
        "    print('held')\n"
    )

    def child():
        return subprocess.run(
            [sys.executable, "-I", "-S", "-c", stub], capture_output=True, text=True, timeout=30,
            check=True, env={**os.environ, "XDG_RUNTIME_DIR": str(private)},
        ).stdout.strip()

    with seat_uid.lease_seat_id(1):
        assert child() == "held"
    assert child() == "free"
