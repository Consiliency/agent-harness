"""The placement lease journal and its reaper (agent-harness#896, amendment C6).

A lease is one file, fsynced with its directory before the first call with a remote
effect and held under `flock` by the owning process. The reaper decides by lease lock,
never by a pid, an age or whether a sandbox reference was recorded: a held lease is live,
a free one is the reaper's, and an entry is cleared only when a kill by that lease id was
acknowledged and nothing is listed for it.

The backend here is an in-process fake of a far side that tags what it holds by owner and
lease. The owner that dies is a real process, killed with SIGKILL.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest

from phase_loop_runtime import cli, placement_lease, sandbox_policy
from phase_loop_runtime import sandbox_placement as sp

ROOT = "resto://stage-host.invalid:2200/srv/stage"
TIMEOUT = "sandbox_placement_operation_timeout"


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # No root from the environment, and none from the user's own configuration.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("ROOT", "REMOTE_REQUIRED"):
        monkeypatch.delenv(f"PHASE_LOOP_SANDBOX_{name}", raising=False)


def _root(text: str = ROOT):
    return sandbox_policy.candidate_roots([("stage", text)])[0]


def _entry(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8").splitlines()[0])


def _files() -> list[str]:
    directory = placement_lease._lease_dir()
    return sorted(os.listdir(directory)) if directory.is_dir() else []


def _locked(path: Path) -> bool:
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def _bound(timeout_s: float = 5.0) -> sp.OperationBound:
    return sp.OperationBound(timeout_s, threading.Event())


class Remote:
    """What a far side holds: `(owner, lease) -> sandbox`. `kill` fences and removes; a
    listing is filtered by owner and arrives in pages. An EMPTY owner filter lists
    everything, as a real listing API does when the filter is dropped."""

    def __init__(self) -> None:
        self.sandboxes: dict[str, tuple[str, str]] = {}     # lease -> (owner, ref)
        self.calls: list[tuple] = []
        self.kill_fails: set[str] = set()
        self.kill_is_noop: set[str] = set()
        self.fenced: set[str] = set()
        self.page_size = 1

    def hold(self, owner: str, lease_id: str, ref: str) -> None:
        self.sandboxes[lease_id] = (owner, ref)

    def list_owned(self, owner_id, bound):
        self.calls.append(("list_owned", owner_id))
        rows = [(ref, lease_id) for lease_id, (owner, ref) in self.sandboxes.items()
                if not owner_id or owner == owner_id]

        def pages():
            for start in range(0, len(rows), self.page_size):
                yield from rows[start:start + self.page_size]

        return pages()

    def kill(self, lease_id, bound):
        self.calls.append(("kill", lease_id))
        if lease_id in self.kill_fails:
            raise sp.PlacementUnavailable(TIMEOUT)
        self.fenced.add(lease_id)
        if lease_id not in self.kill_is_noop:
            self.sandboxes.pop(lease_id, None)

    def killed(self) -> list[str]:
        return [call[1] for call in self.calls if call[0] == "kill"]


class Lookup:
    """`backends(scheme)`, counting how often the reaper asks."""

    def __init__(self, remote: Remote | None) -> None:
        self.remote = remote
        self.asked: list[str] = []

    def __call__(self, scheme: str):
        self.asked.append(scheme)
        return self.remote


# --------------------------------------------------------------------------------------
# The owner id.
# --------------------------------------------------------------------------------------

def test_the_owner_id_is_random_created_once_and_private(tmp_path, monkeypatch):
    first = placement_lease.owner_id()
    path = tmp_path / "state" / "phase-loop" / "placement-owner-id"
    assert len(first) == 32 and int(first, 16) >= 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text(encoding="ascii").strip() == first
    placement_lease._OWNER.clear()
    assert placement_lease.owner_id() == first              # read back, not regenerated
    # It names no user and no host.
    assert os.environ.get("USER", "\0") not in first and os.uname().nodename not in first
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "another-state"))
    assert placement_lease.owner_id() != first


def test_a_malformed_or_foreign_owner_id_is_refused(tmp_path):
    path = tmp_path / "state" / "phase-loop" / "placement-owner-id"
    path.parent.mkdir(parents=True)
    path.write_text("../../not-an-id\n", encoding="ascii")
    with pytest.raises(ValueError):
        placement_lease.owner_id()
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        placement_lease.owner_id()


# --------------------------------------------------------------------------------------
# One lease.
# --------------------------------------------------------------------------------------

def test_a_lease_is_one_private_file_synced_with_its_directory_before_it_is_returned(monkeypatch):
    """The entry is written under a pending name, synced, renamed into place, and its
    directory synced, in that order. Mutation: return before the directory is synced."""
    order: list[str] = []
    real_fsync, real_rename = placement_lease._fsync, os.rename

    def fsync(fd):
        order.append("fsync-dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "fsync-file")
        real_fsync(fd)

    def rename(src, dst, **kwargs):
        order.append("rename")
        return real_rename(src, dst, **kwargs)

    owner = placement_lease.owner_id()
    monkeypatch.setattr(placement_lease, "_fsync", fsync)
    monkeypatch.setattr(os, "rename", rename)
    before = time.time()
    lease = placement_lease.open_lease("stage", _root())
    assert order == ["fsync-file", "rename", "fsync-dir"]
    directory = placement_lease._lease_dir()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(lease.path.stat().st_mode) == 0o600
    assert _files() == [f"{lease.lease_id}.json"] and lease.path.parent == directory
    entry = _entry(lease.path)
    assert set(entry) == {
        "lease_id", "backend", "root", "sandbox_ref", "created_at", "confirmed_killed_at",
        "abandoned", "create_sent_at", "execute_sent_at",
    }
    assert (entry["lease_id"], entry["backend"], entry["root"]) == (lease.lease_id, "stage", ROOT)
    assert (entry["sandbox_ref"], entry["confirmed_killed_at"], entry["abandoned"]) == (None, None, False)
    assert before <= entry["created_at"] <= time.time()
    assert lease.owner_id == owner and lease.held and not lease.fenced
    assert _locked(lease.path)
    assert len({placement_lease.open_lease("stage", _root()).lease_id for _ in range(5)}) == 5


def test_the_journal_never_holds_the_configured_text(tmp_path):
    for written in ("resto://operator:s3cret@stage-host.invalid:2200/srv/stage?token=qvalue#fragpart",
                    _root("resto://operator:s3cret@stage-host.invalid:2200/srv/stage?token=qvalue")):
        lease = placement_lease.open_lease(None, written)
        text = lease.path.read_text(encoding="utf-8")
        assert _entry(lease.path)["root"] == ROOT and _entry(lease.path)["backend"] == ""
        for leak in ("s3cret", "operator", "token", "qvalue", "fragpart"):
            assert leak not in text


def test_the_reference_and_the_kill_are_recorded_and_the_lock_follows_the_lease():
    lease = placement_lease.open_lease("stage", _root())
    lease.record_sandbox_ref("sbx-1")
    lease.note_killed()
    entry = _entry(lease.path)
    assert entry["sandbox_ref"] == "sbx-1" and entry["confirmed_killed_at"] is not None
    # A shorter rewrite leaves one complete line, not a tail of the longer one.
    lease.record_sandbox_ref("s")
    assert lease.path.read_text(encoding="utf-8").count("\n") == 1
    assert _entry(lease.path)["sandbox_ref"] == "s"

    lease.abandon()
    assert lease.fenced and not lease.held and not _locked(lease.path)
    assert _entry(lease.path)["abandoned"] is True
    lease.record_sandbox_ref("after")                      # no longer this process's entry
    assert _entry(lease.path)["sandbox_ref"] == "s"

    cleared = placement_lease.open_lease("stage", _root())
    cleared.clear()
    assert not cleared.held and not cleared.path.exists()
    cleared.clear()                                        # again: nothing to do, no error


def test_a_lease_directory_that_is_a_link_or_someone_elses_is_refused(tmp_path, monkeypatch):
    directory = placement_lease._lease_dir()
    directory.parent.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    directory.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        placement_lease.open_lease("stage", _root())
    assert os.listdir(tmp_path / "elsewhere") == []
    directory.unlink()

    directory.mkdir(mode=0o755)
    with monkeypatch.context() as patch:
        patch.setattr(os, "geteuid", lambda: os.getuid() + 1)
        with pytest.raises(PermissionError):
            placement_lease.open_lease("stage", _root())
    assert _files() == []
    lease = placement_lease.open_lease("stage", _root())   # this user's and too open: tightened
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    lease.clear()


# --------------------------------------------------------------------------------------
# The heartbeat.
# --------------------------------------------------------------------------------------

def test_the_heartbeat_renews_while_the_lock_is_held_and_stops_with_the_leg():
    lease = placement_lease.open_lease("stage", _root())
    beats: list[float] = []
    stop = lease.heartbeat(lambda: beats.append(time.monotonic()), 0.02)
    time.sleep(0.2)
    stop()
    time.sleep(0.05)
    count = len(beats)
    assert count >= 3
    time.sleep(0.1)
    assert len(beats) == count                              # stopped with the leg

    released: list[int] = []
    other = placement_lease.open_lease("stage", _root())
    other.heartbeat(lambda: released.append(1), 0.02)
    other.abandon()                                         # the lock is given up
    time.sleep(0.15)
    assert len(released) <= 1                               # at most one in flight
    lease.clear()


def test_the_heartbeat_gives_up_on_a_time_out_and_goes_on_after_another_failure():
    lease = placement_lease.open_lease("stage", _root())
    attempts: list[str] = []

    def failing():
        attempts.append("x")
        raise RuntimeError("a refused renewal")

    stop = lease.heartbeat(failing, 0.02)
    time.sleep(0.15)
    stop()
    assert len(attempts) >= 3

    timed_out: list[str] = []

    def timing_out():
        timed_out.append("x")
        raise sp.PlacementUnavailable(TIMEOUT)

    stop = lease.heartbeat(timing_out, 0.02)
    time.sleep(0.15)
    stop()
    assert timed_out == ["x"]
    lease.clear()


# --------------------------------------------------------------------------------------
# The reaper.
# --------------------------------------------------------------------------------------

def test_reap_with_nothing_free_contacts_nothing(monkeypatch):
    """An empty lease directory, and one holding only live leases: zero backend calls, and
    the lookup is never asked, so no plugin is imported. Mutation: call `list_owned`
    unconditionally."""
    def forbidden(*_args, **_kwargs):
        raise AssertionError("no plugin is loaded while no lease is free")

    monkeypatch.setattr(sp, "_load_plugins", forbidden)
    monkeypatch.setattr(sp, "_entry_points", forbidden)
    lookup = Lookup(Remote())
    assert placement_lease.reap(lookup, _bound()) == {"cleared": (), "kept": ()}
    live = [placement_lease.open_lease("stage", _root()) for _ in range(3)]
    assert placement_lease.reap(lookup, _bound()) == {"cleared": (), "kept": ()}
    assert lookup.asked == [] and lookup.remote.calls == []
    assert _files() == sorted(f"{lease.lease_id}.json" for lease in live)
    assert all(lease.held and _locked(lease.path) for lease in live)
    # The command, with a remote root configured and only live leases: the same.
    monkeypatch.setenv("PHASE_LOOP_SANDBOX_ROOT", ROOT)
    assert cli.main(["placement", "reap"]) == 0


_DYING_OWNER = r"""
import sys, time
from phase_loop_runtime import placement_lease, sandbox_policy
root = sandbox_policy.candidate_roots([("stage", sys.argv[1])])[0]
lease = placement_lease.open_lease("stage", root)
# `commit` has returned on the far side; the reference is NOT recorded yet.
print(lease.owner_id, lease.lease_id, flush=True)
time.sleep(600)
"""


def test_an_owner_killed_before_its_reference_was_recorded_is_found_by_its_lease():
    """The owner dies with SIGKILL between `commit` returning and the reference being
    recorded, while a second leg of the same owner is committing. `reap` kills the first
    leg's sandbox, found by its lease id, and leaves the second. Mutations: decide by
    `sandbox_ref` presence; decide liveness by pid or by age."""
    src = str(Path(placement_lease.__file__).resolve().parents[1])
    child = subprocess.Popen(
        [sys.executable, "-c", _DYING_OWNER, ROOT], stdout=subprocess.PIPE, text=True,
        env={**os.environ, "PYTHONPATH": src},
    )
    try:
        owner, dead_lease = child.stdout.readline().split()
        dead_path = placement_lease._lease_dir() / f"{dead_lease}.json"
        assert _locked(dead_path) and _entry(dead_path)["sandbox_ref"] is None
        assert owner == placement_lease.owner_id()

        living = placement_lease.open_lease("stage", _root())   # the second leg, committing
        remote = Remote()
        remote.hold(owner, dead_lease, "sbx-dead-owner")
        remote.hold(owner, living.lease_id, "sbx-live-leg")

        # While the first owner is alive nothing is touched.
        assert placement_lease.reap(Lookup(remote), _bound()) == {"cleared": (), "kept": ()}
        assert remote.calls == []

        child.send_signal(signal.SIGKILL)
        child.wait(timeout=10)
        assert not _locked(dead_path)                           # the kernel released it
        lookup = Lookup(remote)
        done = placement_lease.reap(lookup, _bound())
    finally:
        child.kill()
        child.stdout.close()
    assert done == {"cleared": (dead_lease,), "kept": ()}
    assert remote.killed() == [dead_lease] and lookup.asked == ["resto"]
    assert set(remote.sandboxes) == {living.lease_id} and living.lease_id not in remote.fenced
    assert _files() == [f"{living.lease_id}.json"] and living.held
    # The pid of the dead owner being reused, or the entry being old, changes nothing: only
    # the lock was asked.
    assert "pid" not in _entry(living.path)
    living.clear()


@pytest.mark.parametrize("attempt", ["kill-fails", "kill-acknowledged-still-listed", "list-fails"])
def test_a_kept_entry_is_asked_again_and_cleared_only_when_confirmed(attempt):
    """After an unconfirmed release the entry is kept. At the next `reap` the backend is
    asked again by lease id; the entry is cleared only when the kill is acknowledged AND
    nothing is listed. Mutation: clear a kept entry after one attempt."""
    owner = placement_lease.owner_id()
    lease = placement_lease.open_lease("stage", _root())
    lease.record_sandbox_ref("sbx-left")
    lease.abandon()
    remote = Remote()
    remote.hold(owner, lease.lease_id, "sbx-left")
    real_list = remote.list_owned
    if attempt == "kill-fails":
        remote.kill_fails.add(lease.lease_id)
    elif attempt == "kill-acknowledged-still-listed":
        remote.kill_is_noop.add(lease.lease_id)
    else:
        def lost_after_the_kill(owner_id, bound):
            if remote.killed():
                raise ConnectionResetError("the listing was lost")
            return real_list(owner_id, bound)

        remote.list_owned = lost_after_the_kill
    for attempts in (1, 2):
        assert placement_lease.reap(Lookup(remote), _bound()) == {
            "cleared": (), "kept": (lease.lease_id,)}
        assert _files() == [f"{lease.lease_id}.json"]
        assert remote.killed() == [lease.lease_id] * attempts      # asked again, by lease id
    entry = _entry(lease.path)
    assert entry["abandoned"] is True and entry["sandbox_ref"] == "sbx-left"
    assert (entry["confirmed_killed_at"] is not None) is (attempt != "kill-fails")

    remote.kill_fails.clear()
    remote.kill_is_noop.clear()
    remote.list_owned = real_list
    assert placement_lease.reap(Lookup(remote), _bound()) == {
        "cleared": (lease.lease_id,), "kept": ()}
    assert _files() == [] and lease.lease_id not in remote.sandboxes


def test_an_abandoned_entry_is_never_cleared_on_an_empty_listing_alone():
    """The far side lists nothing for the lease (the admission may still be on its way)
    and does not acknowledge the kill: the entry stays. The kill is sent even though
    nothing is listed, because it is also the fence."""
    lease = placement_lease.open_lease("stage", _root())
    lease.abandon()
    remote = Remote()
    remote.kill_fails.add(lease.lease_id)
    assert placement_lease.reap(Lookup(remote), _bound())["kept"] == (lease.lease_id,)
    assert remote.killed() == [lease.lease_id] and _files() == [f"{lease.lease_id}.json"]
    remote.kill_fails.clear()
    assert placement_lease.reap(Lookup(remote), _bound())["cleared"] == (lease.lease_id,)
    assert lease.lease_id in remote.fenced


def test_another_owners_sandbox_survives_and_a_sandbox_on_the_second_page_is_reaped():
    """Mutations: drop the owner filter; read the first page only. A listed sandbox of this
    owner with no journal entry is never killed: the reaper kills only its own free
    entries, by lease id (agent-harness#1492 board round 1)."""
    owner = placement_lease.owner_id()
    first = placement_lease.open_lease("stage", _root())
    last = placement_lease.open_lease("stage", _root())
    for lease in (first, last):
        lease.abandon()
    remote = Remote()
    remote.page_size = 1
    remote.hold(owner, first.lease_id, "sbx-page-one")
    remote.hold("f" * 32, "e" * 32, "sbx-of-another-owner")
    remote.hold(owner, "a" * 32, "sbx-paused-no-entry")       # this owner's, journal lost
    remote.hold(owner, last.lease_id, "sbx-page-two")
    done = placement_lease.reap(Lookup(remote), _bound())
    assert sorted(done["cleared"]) == sorted([first.lease_id, last.lease_id])
    assert set(remote.sandboxes) == {"e" * 32, "a" * 32}
    assert "e" * 32 not in remote.killed() and "a" * 32 not in remote.killed()
    assert {call[1] for call in remote.calls if call[0] == "list_owned"} == {owner}


def test_a_lease_still_listed_on_a_later_page_after_its_kill_is_kept():
    """The confirmation reads the whole listing: a kill that was acknowledged but did not
    remove a sandbox listed on a later page leaves the entry kept. Mutation: read the first
    page only."""
    owner = placement_lease.owner_id()
    first = placement_lease.open_lease("stage", _root())
    last = placement_lease.open_lease("stage", _root())
    for lease in (first, last):
        lease.abandon()
    remote = Remote()
    remote.page_size = 1
    remote.hold(owner, "b" * 32, "sbx-entry-less-page-one")
    remote.hold(owner, first.lease_id, "sbx-first")
    remote.hold(owner, last.lease_id, "sbx-still-there")
    remote.kill_is_noop.add(last.lease_id)
    done = placement_lease.reap(Lookup(remote), _bound())
    assert done == {"cleared": (first.lease_id,), "kept": (last.lease_id,)}
    assert _files() == [f"{last.lease_id}.json"] and "b" * 32 not in remote.killed()


def test_a_listed_lease_that_is_live_is_never_killed_even_without_being_reaped_for():
    owner = placement_lease.owner_id()
    dead = placement_lease.open_lease("stage", _root())
    dead.abandon()
    live = placement_lease.open_lease("stage", _root())
    remote = Remote()
    remote.hold(owner, dead.lease_id, "sbx-dead")
    remote.hold(owner, live.lease_id, "sbx-live")
    placement_lease.reap(Lookup(remote), _bound())
    assert remote.killed() == [dead.lease_id] and live.lease_id in remote.sandboxes
    live.clear()


def test_an_entry_whose_backend_is_not_configured_or_unreadable_is_kept():
    lease = placement_lease.open_lease("stage", _root())
    lease.abandon()
    assert placement_lease.reap(Lookup(None), _bound()) == {"cleared": (), "kept": (lease.lease_id,)}
    assert _files() == [f"{lease.lease_id}.json"]

    def broken(scheme):
        raise sp.PlacementUnavailable("sandbox_placement_plugin_unavailable")

    assert placement_lease.reap(broken, _bound())["kept"] == (lease.lease_id,)
    lease.path.write_text("not json\n", encoding="utf-8")
    lookup = Lookup(Remote())
    assert placement_lease.reap(lookup, _bound())["kept"] == (lease.lease_id,)
    assert lookup.asked == [] and _files() == [f"{lease.lease_id}.json"]


def test_an_entry_that_cannot_be_opened_is_kept_and_never_acted_on(monkeypatch, capsys):
    """An entry that exists but cannot be opened is reported kept, no backend call is made
    for it, and the command exits 1. Monkeypatched, so it holds when run as root.
    Mutation: skip an unopenable entry silently."""
    import errno

    owner = placement_lease.owner_id()
    blocked = placement_lease.open_lease("stage", _root())
    blocked.abandon()
    remote = Remote()
    remote.hold(owner, blocked.lease_id, "sbx-blocked")
    real_open = os.open

    def deny(path, *args, **kwargs):
        if str(path).endswith(f"{blocked.lease_id}.json"):
            raise PermissionError(errno.EACCES, "permission denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny)
    lookup = Lookup(remote)
    assert placement_lease.reap(lookup, _bound()) == {"cleared": (), "kept": (blocked.lease_id,)}
    assert lookup.asked == [] and remote.calls == [] and "sbx-blocked" in str(remote.sandboxes)

    sp.register_backend("resto", _Protocol(remote))
    try:
        monkeypatch.setenv("PHASE_LOOP_SANDBOX_ROOT", ROOT)
        assert cli.main(["placement", "reap"]) == 1
        assert "0 cleared, 1 kept" in capsys.readouterr().out and remote.calls == []
    finally:
        sp._REGISTRY.pop("resto", None)
        sp._BACKEND_CODES.pop("resto", None)


def test_a_pending_entry_is_removed_only_when_nobody_holds_it():
    """An entry that never got its name was never followed by `admit`."""
    directory = placement_lease._lease_dir()
    placement_lease.open_lease("stage", _root()).clear()
    stale, held = directory / f".{'1' * 32}.pending", directory / f".{'2' * 32}.pending"
    stale.write_text("{}\n", encoding="utf-8")
    held.write_text("{}\n", encoding="utf-8")
    fd = os.open(held, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        lookup = Lookup(Remote())
        assert placement_lease.reap(lookup, _bound()) == {"cleared": (), "kept": ()}
        assert _files() == [held.name] and lookup.asked == []
    finally:
        os.close(fd)


def test_reap_is_bounded_when_the_backend_never_returns():
    lease = placement_lease.open_lease("stage", _root())
    lease.abandon()
    release = threading.Event()
    remote = Remote()

    def never(*_args):
        release.wait(30)
        return []

    remote.list_owned = never
    remote.kill = never
    started = time.monotonic()
    try:
        done = placement_lease.reap(Lookup(remote), _bound(0.3))
    finally:
        release.set()
    assert time.monotonic() - started < 5.0
    assert done == {"cleared": (), "kept": (lease.lease_id,)}


def test_the_command_reaps_only_for_configured_backends(tmp_path, monkeypatch, capsys):
    """`phase-loop placement reap` contacts the backend of a configured root, leaves an
    entry whose root is not configured, and refuses a malformed configuration."""
    owner = placement_lease.owner_id()
    remote = Remote()
    sp.register_backend("resto", _Protocol(remote))
    try:
        lease = placement_lease.open_lease("stage", _root())
        lease.abandon()
        remote.hold(owner, lease.lease_id, "sbx-left")

        assert cli.main(["placement", "reap"]) == 1            # no root configured: kept
        assert "0 cleared, 1 kept" in capsys.readouterr().out and remote.calls == []

        config = tmp_path / "config" / "agent-harness"
        config.mkdir(parents=True)
        (config / "advisor-boards.toml").write_text('[sandbox]\nroots = "not a table"\n')
        assert cli.main(["placement", "reap"]) == 2
        assert "sandbox_config_invalid" in capsys.readouterr().err and remote.calls == []

        monkeypatch.setenv("PHASE_LOOP_SANDBOX_ROOT", ROOT)
        assert cli.main(["placement", "reap"]) == 0
        assert "1 cleared, 0 kept" in capsys.readouterr().out
        assert remote.killed() == [lease.lease_id] and _files() == []
    finally:
        sp._REGISTRY.pop("resto", None)
        sp._BACKEND_CODES.pop("resto", None)


class _Protocol:
    """Just enough of the protocol to register `Remote` as a backend."""

    name = "resto"

    def __init__(self, remote: Remote) -> None:
        self.list_owned, self.kill = remote.list_owned, remote.kill

    def capabilities(self):
        return frozenset()

    def declaration(self):
        return sp.Declaration()

    def available(self, request):
        return True

    def endpoint(self, root):
        return None

    def admit(self, request, bound):
        raise AssertionError("reap never admits")

    def commit(self, prepared, request, bound=None):
        raise AssertionError("reap never commits")

    def release(self, prepared, bound=None):
        return None

    def execute(self, sandbox_ref, spec, bound):
        raise AssertionError("reap never executes")

    def wait(self, sandbox_ref, wait_s):
        raise AssertionError("reap never waits")

    def cancel(self, sandbox_ref, bound):
        return None

    def renew(self, sandbox_ref, until_s, bound):
        return None


@pytest.mark.parametrize("mutex_held", [False, True])
@pytest.mark.parametrize("operation", [
    "clear", "_unlock", "abandon", "note_killed", "record_sandbox_ref", "fence",
    "attach_transport", "mark_create", "mark_execute", "record_transport_ref",
])
def test_inherited_mutators_preserve_parent_entry_and_lock(mutex_held, operation):
    lease = placement_lease.open_lease("stage", _root())
    adapter = object()
    if operation != "attach_transport":
        lease.attach_transport(adapter)
        if operation != "mark_create":
            lease.mark_dispatch(adapter, "create")
    if operation == "mark_execute":
        lease.record_transport_ref(adapter, "sbx-parent")
    before = lease.path.read_bytes()
    if mutex_held:
        lease._lock.acquire()
    pid = os.fork()
    if pid == 0:
        signal.alarm(5)
        try:
            assert not lease.held
            if operation == "attach_transport":
                with pytest.raises(ValueError, match="^lease transport already attached or not owned$"):
                    lease.attach_transport(adapter)
            elif operation in ("mark_create", "mark_execute"):
                with pytest.raises(ValueError, match="^lease dispatch forbidden$"):
                    lease.mark_dispatch(adapter, operation.removeprefix("mark_"))
            elif operation == "record_transport_ref":
                with pytest.raises(ValueError, match="^lease transport not owned$"):
                    lease.record_transport_ref(adapter, "sbx-child")
            elif operation == "record_sandbox_ref":
                lease.record_sandbox_ref("sbx-child")
            else:
                getattr(lease, operation)()
            if operation in ("clear", "_unlock", "abandon"):
                assert lease._fd is None
            if operation in ("abandon", "fence"):
                assert lease.fenced
            os._exit(0)
        except BaseException:
            os._exit(1)
    if mutex_held:
        lease._lock.release()
    try:
        status = os.waitpid(pid, 0)[1]
        assert lease.held and lease.path.read_bytes() == before
        src = str(Path(placement_lease.__file__).resolve().parents[1])
        probe = """
import sys
from phase_loop_runtime import placement_lease
try:
    lease = placement_lease.recover_lease(sys.argv[1])
except BlockingIOError:
    print("blocked")
else:
    lease._unlock()
    print("recovered")
"""
        def recover_elsewhere():
            return subprocess.check_output(
                [sys.executable, "-c", probe, lease.lease_id], text=True, timeout=10,
                env={**os.environ, "PYTHONPATH": src},
            ).strip()

        assert recover_elsewhere() == "blocked"
        lease._unlock()
        assert recover_elsewhere() == "recovered"
        assert lease.path.read_bytes() == before
        assert status == 0, f"child status {status} (SIGALRM means inherited mutex deadlock)"
    finally:
        lease._unlock()


def test_abandoned_clear_preserves_retained_obligation():
    lease = placement_lease.open_lease("stage", _root())
    lease.abandon()
    before = lease.path.read_bytes()
    recovered = placement_lease.recover_lease(lease.lease_id)
    try:
        lease.clear()
        assert lease.path.read_bytes() == before
        assert recovered.held and _locked(recovered.path)
    finally:
        recovered._unlock()


@pytest.mark.parametrize("change", ["unlink", "replace", "symlink"])
def test_recovery_refuses_path_changed_between_open_and_lock(monkeypatch, change):
    lease = placement_lease.open_lease("stage", _root())
    lease.abandon()
    before = lease.path.read_bytes()
    moved = lease.path.with_suffix(".old")
    original_flock = fcntl.flock
    opened_fds = []

    def race(fd, flags):
        opened_fds.append(fd)
        # A separate process changes the directory entry after recovery opened it,
        # before the exclusive lock is acquired. Renaming retains the old inode.
        subprocess.run(
            [sys.executable, "-c", """
import pathlib, sys
path, moved = map(pathlib.Path, sys.argv[1:3])
change = sys.argv[3]
if change == "unlink":
    path.unlink()
else:
    path.rename(moved)
    if change == "replace":
        path.write_bytes(moved.read_bytes())
    else:
        path.symlink_to(moved)
""", str(lease.path), str(moved), change], check=True, timeout=10,
        )
        return original_flock(fd, flags)

    monkeypatch.setattr(fcntl, "flock", race)
    with pytest.raises(FileNotFoundError):
        recovered = placement_lease.recover_lease(lease.lease_id)
        recovered._unlock()
    assert len(opened_fds) == 1
    with pytest.raises(OSError):
        os.fstat(opened_fds[0])
    if change == "unlink":
        assert not lease.path.exists()
    else:
        assert moved.read_bytes() == before
        assert lease.path.read_bytes() == before
        assert lease.path.is_symlink() == (change == "symlink")


@pytest.mark.parametrize("reference", [None, "generation-one"])
def test_recovered_attach_is_never_fresh(reference):
    lease = placement_lease.open_lease("stage", _root())
    if reference is not None:
        lease.record_sandbox_ref(reference)
    # Model owner exit without an abandonment marker, including an empty entry.
    lease._unlock()
    recovered = placement_lease.recover_lease(lease.lease_id)
    try:
        assert recovered.attach_transport(object()) == (False, reference)
    finally:
        recovered._unlock()


def test_transport_reference_replacement_fences_without_write(monkeypatch):
    lease = placement_lease.open_lease("stage", _root())
    adapter = object()
    lease.attach_transport(adapter)
    lease.record_transport_ref(adapter, "generation-one")
    before = lease.path.read_bytes()
    writes = []
    monkeypatch.setattr(placement_lease, "_write_entry", lambda *args: writes.append(args))
    try:
        with pytest.raises(ValueError, match="generation changed"):
            lease.record_transport_ref(adapter, "generation-two")
        assert lease.fenced and not writes
        assert lease.path.read_bytes() == before
        assert lease._entry["sandbox_ref"] == "generation-one"
    finally:
        lease._unlock()


@pytest.mark.parametrize("created,referenced", [(False, False), (True, False), (False, True)])
def test_execute_marker_requires_create_and_reference_without_write(monkeypatch, created, referenced):
    lease = placement_lease.open_lease("stage", _root())
    adapter = object()
    lease.attach_transport(adapter)
    if created:
        lease.mark_dispatch(adapter, "create")
    if referenced:
        lease.record_transport_ref(adapter, "generation-one")
    before = lease.path.read_bytes()
    writes = []
    monkeypatch.setattr(placement_lease, "_write_entry", lambda *args: writes.append(args))
    try:
        with pytest.raises(ValueError, match="create not recorded"):
            lease.mark_dispatch(adapter, "execute")
        assert not writes and lease.path.read_bytes() == before
        assert lease._entry["execute_sent_at"] is None
    finally:
        lease._unlock()


def test_clear_serializes_abandon_and_recovery(monkeypatch):
    lease = placement_lease.open_lease("remote", _root())
    entered, release, abandoned = threading.Event(), threading.Event(), threading.Event()
    unlink = os.unlink

    def paused(path, *args, **kwargs):
        if path == lease.path:
            entered.set()
            assert release.wait(2)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", paused)
    clearing = threading.Thread(target=lease.clear)
    clearing.start()
    assert entered.wait(2)

    def abandon():
        lease.abandon()
        abandoned.set()

    abandoning = threading.Thread(target=abandon)
    abandoning.start()
    try:
        assert not abandoned.wait(.05)
        with pytest.raises(BlockingIOError):
            placement_lease.recover_lease(lease.lease_id)
    finally:
        release.set()
        clearing.join(2)
        abandoning.join(2)
    assert not clearing.is_alive() and not abandoning.is_alive()
    assert not lease.path.exists()


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("race", ["removed", "replaced", "symlink"])
def test_reaper_checks_inode_after_lock(monkeypatch, pending, race):
    lease = placement_lease.open_lease("remote", _root())
    lease.abandon()
    path = lease.path
    if pending:
        path = path.with_name(f".{lease.lease_id}.pending")
        lease.path.rename(path)
    content = path.read_bytes()
    flock = fcntl.flock
    changed = False

    def race_lock(fd, mode):
        nonlocal changed
        if not changed:
            changed = True
            path.unlink()
            if race == "replaced":
                path.write_bytes(content)
            elif race == "symlink":
                target = path.with_name("replacement")
                target.write_bytes(content)
                path.symlink_to(target)
        return flock(fd, mode)

    monkeypatch.setattr(fcntl, "flock", race_lock)

    def forbidden(scheme):
        pytest.fail("detached inode must not contact backend")

    result = placement_lease.reap(forbidden, sp.OperationBound(1, threading.Event()))
    assert result == {"cleared": (), "kept": (lease.lease_id,)}
    if race != "removed":
        assert path.read_bytes() == content


def test_reaper_context_refusal_continues_other_schemes():
    from uuid import UUID
    bad = placement_lease.open_lease('openshell', 'openshell://fake.invalid/work')
    bad._update(coordinator_lease_id=str(UUID(bad.lease_id)))
    good = placement_lease.open_lease('resto', ROOT)
    bad.abandon()
    good.abandon()

    class Refused(placement_lease.JournalReapingBackend):
        def validate_reaper_context(self):
            raise ValueError('wrong loop')

        def kill_journaled(self, *args):
            pytest.fail('refused scheme must never dispatch')

    class Clean:
        def kill(self, lease_id, bound):
            assert lease_id == good.lease_id

        def list_owned(self, owner, bound):
            return ()

    with pytest.warns(placement_lease.ReaperContextRefusal, match='reaper_context_refused'):
        result = placement_lease.reap(lambda scheme: Refused() if scheme == 'openshell' else Clean(),
                                      sp.OperationBound(1, threading.Event()))
    assert result == {'cleared': (good.lease_id,), 'kept': (bad.lease_id,)}
    assert bad.path.exists() and not good.path.exists()


def test_reap_cli_reports_typed_context_refusal(monkeypatch, capsys):
    lease = placement_lease.open_lease('resto', ROOT)
    lease.abandon()
    monkeypatch.setenv('PHASE_LOOP_SANDBOX_ROOT', ROOT)
    class Refused(placement_lease.JournalReapingBackend):
        def validate_reaper_context(self):
            raise ValueError('remote diagnostics must not escape')

        def kill_journaled(self, *args):
            pytest.fail('refused scheme dispatched')
    monkeypatch.setattr(sp, 'backend_for_scheme', lambda scheme: Refused())
    assert cli.main(['placement', 'reap']) == 1
    captured = capsys.readouterr()
    assert 'sandbox_placement_reaper_context_refused' in captured.err
    assert 'remote diagnostics' not in captured.err
    assert '0 cleared, 1 kept' in captured.out and lease.path.exists()


def test_short_write_refuses_before_publish_or_sync(tmp_path, monkeypatch):
    import errno
    path = tmp_path / 'short-journal'
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    calls = []
    monkeypatch.setattr(os, 'pwrite', lambda fd, data, offset: len(data) - 1)
    monkeypatch.setattr(os, 'ftruncate', lambda *args: calls.append('truncate'))
    monkeypatch.setattr(placement_lease, '_fsync', lambda *args: calls.append('sync'))
    try:
        with pytest.raises(OSError) as error:
            placement_lease._write_entry(fd, {'lease_id': 'short'})
        assert error.value.errno == errno.EIO and calls == []
    finally:
        os.close(fd)


@pytest.mark.parametrize('marker', ['create_sent_at', 'execute_sent_at', 'sandbox_ref',
                                  'confirmed_killed_at'])
def test_sl1_markers_precede_schema_validation(marker):
    lease = placement_lease.open_lease('openshell-model', 'openshell://fake.invalid/work')
    try:
        value = _entry(lease.path)
        value.pop('journal_format', None)
        value[marker] = 'remote-generation' if marker == 'sandbox_ref' else 1
        assert placement_lease.openshell_journal_kind(value, lease.lease_id) == 'fork'
        value.update(journal_format=None, unknown=True, reserve_sent_at=None)
        assert placement_lease.openshell_journal_kind(value, lease.lease_id) == 'fork'
    finally:
        lease.abandon()


# --------------------------------------------------------------------------------------
# v13 PLACECLI: per-client inventories.
# --------------------------------------------------------------------------------------

def test_each_placement_client_has_its_own_journal_and_owner_id(tmp_path):
    toolkit, harness = tmp_path / "inv" / "agent-toolkit", tmp_path / "inv" / "agent-harness"
    for directory in (toolkit, harness):
        directory.mkdir(parents=True, mode=0o700)
    remote = Remote()
    one = placement_lease.open_lease("ai", _root(), inventory=toolkit)
    two = placement_lease.open_lease("ai", _root(), inventory=harness)
    legacy = placement_lease.open_lease("stage", _root())
    owners = {placement_lease.owner_id(toolkit), placement_lease.owner_id(harness),
              placement_lease.owner_id()}
    assert len(owners) == 3
    assert one.path.parent == toolkit / "placement-leases"
    assert two.path.parent == harness / "placement-leases"
    for lease, inventory in ((one, toolkit), (two, harness), (legacy, None)):
        remote.hold(placement_lease.owner_id(inventory), lease.lease_id, f"sbx-{lease.lease_id[:4]}")
        lease.abandon()
    done = placement_lease.reap(Lookup(remote), _bound(), inventory=toolkit)
    assert done == {"cleared": (one.lease_id,), "kept": ()}
    assert remote.killed() == [one.lease_id]
    assert two.path.exists() and legacy.path.exists()
    assert placement_lease.recover_lease(two.lease_id, inventory=harness).lease_id == two.lease_id
    with pytest.raises(FileNotFoundError):
        placement_lease.recover_lease(two.lease_id, inventory=toolkit)


def test_a_detached_lease_stays_recorded_unabandoned_and_unlocked(tmp_path):
    inventory = tmp_path / "inv"
    inventory.mkdir(mode=0o700)
    lease = placement_lease.open_lease("ai", _root(), inventory=inventory)
    assert _locked(lease.path)
    lease.detach()
    assert not _locked(lease.path) and _entry(lease.path)["abandoned"] is False
    assert not lease.held


def test_reap_opens_lease_dir_with_private_checks_and_acts_through_dir_fd(
    tmp_path, monkeypatch
):
    """Consiliency/agent-harness#1505 (claude-N3): ``reap`` opens the lease directory
    with the same private-directory checks as ``open_lease`` (without creating an absent
    directory) and performs listing, open, stat, and unlink through ``dir_fd``."""
    directory = placement_lease._lease_dir()
    assert not directory.exists()
    assert placement_lease.reap(Lookup(Remote()), _bound()) == {"cleared": (), "kept": ()}
    assert not directory.exists()

    # Symlink lease directory is refused (never followed).
    directory.parent.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    decoy = elsewhere / f"{'a' * 32}.json"
    decoy.write_text("{}", encoding="utf-8")
    directory.symlink_to(elsewhere)
    with pytest.raises(OSError):
        placement_lease.reap(Lookup(Remote()), _bound())
    assert decoy.exists()
    directory.unlink()

    # Foreign-owned lease directory is refused; overly-open user dir is tightened to 0700.
    directory.mkdir(mode=0o755)
    with monkeypatch.context() as patch:
        patch.setattr(os, "geteuid", lambda: os.getuid() + 1)
        with pytest.raises(PermissionError):
            placement_lease.reap(Lookup(Remote()), _bound())
    assert placement_lease.reap(Lookup(Remote()), _bound()) == {"cleared": (), "kept": ()}
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    # Once ``reap`` opens ``dir_fd``, renaming/replacing the directory path during the
    # backend kill still unlinks strictly inside the originally opened directory.
    remote = Remote()
    lease = placement_lease.open_lease("stage", _root())
    remote.hold(lease.owner_id, lease.lease_id, "sbx-dirfd")
    lease.abandon()
    moved = tmp_path / "moved-leases"
    decoy_dir = tmp_path / "decoy-leases"
    decoy_dir.mkdir(mode=0o700)
    decoy_file = decoy_dir / f"{lease.lease_id}.json"
    decoy_file.write_text("decoy", encoding="utf-8")

    orig_kill = remote.kill

    def kill_and_swap(lease_id, bound):
        if directory.exists() and not directory.is_symlink():
            directory.rename(moved)
            directory.symlink_to(decoy_dir)
        return orig_kill(lease_id, bound)

    monkeypatch.setattr(remote, "kill", kill_and_swap)
    done = placement_lease.reap(Lookup(remote), _bound())
    assert done == {"cleared": (lease.lease_id,), "kept": ()}
    assert not (moved / f"{lease.lease_id}.json").exists()
    assert decoy_file.read_text(encoding="utf-8") == "decoy"


def test_reap_releases_entry_fd_and_lock_if_read_entry_raises(monkeypatch):
    """Consiliency/agent-harness#1505: an unexpected exception while decoding an
    entry before ownership transfers to ``free`` must close its descriptor and
    release its flock."""
    lease = placement_lease.open_lease("stage", _root())
    lease.abandon()
    assert not _locked(lease.path)

    def boom(_fd):
        raise RecursionError("simulated decode failure")

    monkeypatch.setattr(placement_lease, "_read_entry", boom)
    with pytest.raises(RecursionError, match="simulated decode failure"):
        placement_lease.reap(Lookup(Remote()), _bound())
    assert not _locked(lease.path)


def test_heartbeat_logs_repeated_renewal_failures_and_resets_on_success(caplog):
    """Consiliency/agent-harness#1505 (gemini-1): repeated renewal failures emit an
    operator-visible warning naming the lease id, consecutive count, and error class/code;
    a single transient failure followed by success does not warn."""
    import logging

    lease = placement_lease.open_lease("stage", _root())
    try:
        # Single transient failure followed by success: no warning.
        transient_calls = 0
        transient_done = threading.Event()

        def flaky():
            nonlocal transient_calls
            transient_calls += 1
            if transient_calls == 1:
                raise RuntimeError("transient blip")
            transient_done.set()

        with caplog.at_level(logging.WARNING, logger="phase_loop_runtime.placement_lease"):
            stop = lease.heartbeat(flaky, 0.01)
            assert transient_done.wait(timeout=2.0)
            stop()
        assert not [r for r in caplog.records if lease.lease_id in r.getMessage()]

        # Repeated failures (RuntimeError and non-timeout PlacementUnavailable): warn.
        caplog.clear()
        repeated = 0
        enough = threading.Event()

        def failing():
            nonlocal repeated
            repeated += 1
            if repeated >= 4:
                enough.set()
            if repeated == 2:
                raise sp.PlacementUnavailable("sandbox_placement_unreachable")
            if repeated == 3:
                raise sp.PlacementUnavailable("secret-backend-code-must-not-appear")
            raise RuntimeError("secret-token-must-not-appear")

        with caplog.at_level(logging.WARNING, logger="phase_loop_runtime.placement_lease"):
            stop = lease.heartbeat(failing, 0.01)
            assert enough.wait(timeout=2.0)
            stop()
            time.sleep(0.03)
        messages = [r.getMessage() for r in caplog.records if lease.lease_id in r.getMessage()]
        assert len(messages) >= 3
        assert any("2 consecutive" in m and "sandbox_placement_unreachable" in m for m in messages)
        assert any("3 consecutive" in m and "PlacementUnavailable" in m for m in messages)
        assert any("4 consecutive" in m and "RuntimeError" in m for m in messages)
        assert all("secret-backend-code-must-not-appear" not in m for m in messages)
        assert all("secret-token-must-not-appear" not in m for m in messages)
    finally:
        lease.clear()


def test_reap_keeps_lease_when_coordinator_lease_id_still_listed():
    """SL-9: ReaperAdapter.list_owned returns (coordinator_lease_id, local_lease_id) pairs;
    _reap_backend must keep a lease when EITHER coordinator_lease_id or local lease_id is listed."""
    coord_id = "11111111-2222-4333-8444-555555555555"
    lease = placement_lease.open_lease("openshell-model", "openshell://fixture/box")
    lease._update(
        coordinator_lease_id=coord_id,
        sandbox_ref=coord_id,
        reserve_sent_at=time.time(),
    )
    lease.abandon()

    class CoordOnlyListedBackend:
        def __init__(self) -> None:
            self.killed: list[str] = []
            self.listed_pairs: list[tuple[str, str]] = [(coord_id, "different-local-id")]

        def kill(self, lease_id: str, bound) -> None:
            self.killed.append(lease_id)

        def list_owned(self, owner_id: str, bound):
            return list(self.listed_pairs)

    backend = CoordOnlyListedBackend()
    first = placement_lease.reap(Lookup(backend), _bound())
    assert first == {"cleared": (), "kept": (lease.lease_id,)}
    assert backend.killed == [lease.lease_id]
    # Once neither coordinator_lease_id nor local lease_id is listed, reap clears it.
    backend.listed_pairs = []
    second = placement_lease.reap(Lookup(backend), _bound())
    assert second == {"cleared": (lease.lease_id,), "kept": ()}
