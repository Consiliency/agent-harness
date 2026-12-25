"""Keep synthetic tests away from this host's seat owners and systemd user manager.

TEST-ONLY guard against accidents, not a security boundary. A synthetic agy test once
cleaned up real dead seats: with ``XDG_RUNTIME_DIR`` unset, production falls back to
``/run/user/<uid>``, so ``_reap_dead_seats`` swept the host's own owner records.

``conftest.py`` calls ``install`` once at import. A fixture would be too late for session
fixtures, and a test's ``monkeypatch.undo()`` would remove it. State lives here because
pytest can load ``conftest`` twice in one process, but this module only once.

``AH_REQUIRE_KERNEL_TESTS=1`` leaves the guard on. ``kernel_checks`` then lends the real
user manager to the two commands that the required real-kernel tests run.

Known limits: a child Python carries no patches or hook, only the private environment, so a
child given an environment without ``XDG_RUNTIME_DIR`` still resolves the host's. A child
that outlives the run is not covered. The hook sees ``subprocess.Popen`` only, and not a
manager call inside a shell string.
A refusal stops the operation but may not fail the test if caught or raised in a thread.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import types

import pytest

import launch_audit_hook

HOST_RUNTIME_ROOTS = ("/run/user", "/var/run/user")
MANAGER_CLIENTS = frozenset({"systemctl", "systemd-run"})
NO_BUS = "unix:path=/dev/null"


def live_lane(environ) -> bool:
    """Whether ``environ`` selects an existing gate that must use the real user manager."""
    return (environ.get("AGY_CONFORMANCE_STRICT") == "1"
            or environ.get("PHASE_LOOP_SEAT_CAPS_PROBE") == "1"
            or bool(environ.get("CI_SCRATCH_DEVICE") and not environ.get("CI_SCRATCH_STUB_ROOT")))


#: Read at import: the suite's fixtures remove every ``AGY_*`` name before each test.
LIVE_LANE = live_lane(os.environ)
#: The existing flag that requires the real-kernel tests, and the one file that has them.
KERNEL_CHECKS_REQUIRED = os.environ.get("AH_REQUIRE_KERNEL_TESTS") == "1"
KERNEL_CHECKS_FILE = Path(__file__).with_name("test_provider_tree_proof.py")
#: All those tests ask of the manager: its version, and scopes that they name and own.
_KERNEL_COMMAND = re.compile(
    r"/usr/bin/systemctl --user show --property=Version"
    r"|/usr/bin/systemd-run --user --scope --quiet --collect"
    r" --unit=ah-tp-[0-9a-f]{32}\.scope --slice=app\.slice( -p Delegate=yes)? --")
#: The runtime directory synthetic tests and their children get; ``None`` in a live lane.
private_runtime: Path | None = None
_inherited_runtimes: frozenset[str] = frozenset()
_owner_pid: int | None = None


def is_host_runtime(path) -> bool:
    """Whether ``path`` names a real runtime directory: ``/run/user/<uid>`` or the one this
    process inherited. A missing or relative path counts, since production then falls back
    to ``/run/user/<uid>``. Directories below a runtime directory are not one."""
    text = os.fsdecode(path or "")
    if not os.path.isabs(text):
        return True
    return any(
        spelling in _inherited_runtimes or spelling in HOST_RUNTIME_ROOTS
        or os.path.dirname(spelling) in HOST_RUNTIME_ROOTS
        for spelling in (os.path.normpath(text), os.path.realpath(text)))


def _reaches_host_manager(environ) -> bool:
    # An address that is not a plain ``unix:path=`` has no directory to check, so it counts.
    buses = [address.removeprefix("unix:path=").partition(",")[0]
             for address in (environ.get("DBUS_SESSION_BUS_ADDRESS") or "").split(";") if address]
    return any(map(is_host_runtime, (environ.get("XDG_RUNTIME_DIR"), *map(os.path.dirname, buses))))


class _LentManagerEnvironment(dict):
    """Made only by ``_lend_manager``, so the audit hook can tell what was lent."""


def _refuse_host_manager(event: str, args: tuple) -> None:
    """Audit hook: a user-manager command does not have to pass ``_owner_directory`` first."""
    if event != "subprocess.Popen":
        return
    executable, argv, _cwd, env = args
    if isinstance(env, _LentManagerEnvironment):
        return
    words = [os.fsdecode(word) for word in (executable, *(argv or ()))
             if isinstance(word, (str, bytes, os.PathLike))]
    if ("--user" in words and not MANAGER_CLIENTS.isdisjoint(map(os.path.basename, words))
            and _reaches_host_manager(os.environ if env is None else env)):
        pytest.fail(f"a synthetic test reached the host's systemd user manager: {words[:4]}")


def _lend_manager(argv: list[str], kwargs: dict) -> tuple[list[str], dict]:
    """Add the host's manager to one of the kernel tests' commands; leave any other alone."""
    end = argv.index("--") + 1 if "--" in argv else len(argv)
    if not _KERNEL_COMMAND.fullmatch(" ".join(argv[:end])):
        return argv, kwargs
    # The runtime of the ``user@<uid>.service`` these tests check. An inherited value would
    # be the controller's private directory in an xdist worker.
    runtime = f"/run/user/{os.getuid()}"
    env = _LentManagerEnvironment(os.environ, XDG_RUNTIME_DIR=runtime,
                                  DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
    if argv[end - 1] == "--":
        # ``systemd-run`` needs the manager, but the program it becomes does not. A wrapper
        # such as ``env`` might fork, and these tests need that program to keep its pid.
        argv = [*argv[:end - 1], f"--setenv=XDG_RUNTIME_DIR={private_runtime}",
                f"--setenv=DBUS_SESSION_BUS_ADDRESS={NO_BUS}", *argv[end - 1:]]
    return argv, {**kwargs, "env": env}


@contextlib.contextmanager
def kernel_checks(item):
    """While a required real-kernel test runs, lend its module's own spawns the manager.

    Only that module's ``subprocess`` name changes. The process environment, production code
    and the seat-owner guard do not, so nothing else the test calls reaches the host."""
    if not (KERNEL_CHECKS_REQUIRED and private_runtime is not None
            and "kernel_prereqs" in getattr(item, "fixturenames", ())
            and os.path.realpath(item.path) == os.path.realpath(KERNEL_CHECKS_FILE)):
        yield
        return
    real = item.module.subprocess

    def lending(spawn):
        def call(argv, **kwargs):
            argv, kwargs = _lend_manager(argv, kwargs)
            return spawn(argv, **kwargs)
        return call

    item.module.subprocess = types.SimpleNamespace(
        **{**vars(real), "run": lending(real.run), "Popen": lending(real.Popen)})
    try:
        yield
    finally:
        item.module.subprocess = real


def _expects_literal_runtime() -> bool:
    """``real_seat_caps`` tests assert production's own resolution, against fake hosts."""
    marker = getattr(launch_audit_hook._CURRENT_ITEM[0], "get_closest_marker", None)
    return marker is not None and marker("real_seat_caps") is not None


def _share_seat_uid_leases(private: Path) -> None:
    """Link ``private/phase-loop/seat-uid`` to the lease directory in use before the guard.

    Call it before ``XDG_RUNTIME_DIR`` changes. Share the directory this process would
    have used, so leases stay coordinated.
    The link also serves plain child processes without changing ``seat_uid``.
    Only that directory is linked: the host's bus and owner records stay out of reach.

    Without a usable target the link names something that is not a directory, so every lease
    fails."""
    from phase_loop_runtime import seat_jail, seat_uid

    try:
        leases = seat_uid.seat_runtime_dir()
        if leases.parents[1].is_dir():  # never recreate a missing runtime directory
            # As a first lease does. A child process could not create it through the link.
            leases.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Resolved, so a nested run does not depend on its parent's private directory.
        target = os.path.realpath(leases)
    except (OSError, seat_jail.SeatSandboxRefused):
        target = os.devnull
    link = private / "phase-loop" / "seat-uid"
    link.parent.mkdir(mode=0o700)
    link.symlink_to(target)


def install() -> None:
    """Give this process a private runtime directory and guard the paths to the host's."""
    global private_runtime, _inherited_runtimes, _owner_pid
    if LIVE_LANE or private_runtime is not None:
        return
    from phase_loop_runtime import seat_resource_caps as caps

    inherited = os.environ.get("XDG_RUNTIME_DIR", "")
    if os.path.isabs(inherited):
        _inherited_runtimes = frozenset({os.path.normpath(inherited), os.path.realpath(inherited)})
    # Resolved, because production refuses a runtime directory below a symlink.
    private = Path(os.path.realpath(tempfile.mkdtemp(prefix="pl-test-run-")))
    private_runtime, _owner_pid = private, os.getpid()
    atexit.register(cleanup)
    _share_seat_uid_leases(private)
    os.environ["XDG_RUNTIME_DIR"] = str(private)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = NO_BUS

    # ``_reap_dead_seats`` is imported by name elsewhere, but looks these two up here.
    real_runtime_dir, real_owner_directory = caps._runtime_dir, caps._owner_directory

    @functools.wraps(real_runtime_dir)
    def runtime_dir():
        found = real_runtime_dir()
        return private if is_host_runtime(found) and not _expects_literal_runtime() else found

    @functools.wraps(real_owner_directory)
    def owner_directory(*, create=False):
        runtime = caps._runtime_dir()
        if is_host_runtime(runtime):
            # Not an ``Exception``, so the reaper's advisory handlers cannot swallow it.
            pytest.fail(f"a synthetic test reached the host's seat owners in {runtime}")
        return real_owner_directory(create=create)

    caps._runtime_dir, caps._owner_directory = runtime_dir, owner_directory
    sys.addaudithook(_refuse_host_manager)


def cleanup() -> None:
    """Remove the private directory. A forked child must not remove its parent's."""
    if private_runtime is None or os.getpid() != _owner_pid:
        return
    if os.environ.get("XDG_RUNTIME_DIR") == str(private_runtime):
        # A later lease must fail, not recreate the removed path.
        os.environ["XDG_RUNTIME_DIR"] = os.devnull
    # ``rmtree`` unlinks the seat-uid link and never follows it, so held locks stay.
    shutil.rmtree(private_runtime, ignore_errors=True)
