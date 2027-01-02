"""The runner of the live containment cases, with a dummy in place of them. No jail starts here.

The dummy leaves behind what a leg has running when it is cut off: a child, a child in a session of
its own, a namespace holder and a process with a seat's user id, whose private directory the account
itself cannot remove. Each way to end a run must end all of them and remove the files."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

import claude_containment_run as runner
from phase_loop_runtime import seat_uid

DUMMY = '''
import json, os, pathlib, subprocess, time
from phase_loop_runtime import seat_uid
from phase_loop_runtime.seat_jail import setpriv_drop

def test_children():
    note, scratch = pathlib.Path(os.environ["NOTE"]), pathlib.Path(os.environ["TMPDIR"])
    home = scratch / "seat-home"
    with seat_uid.mapped_namespace() as holder:
        seat = subprocess.Popen([
            "/usr/bin/nsenter", "-t", str(holder), "-U", "-m", "--preserve-credentials", "/bin/sh",
            "-c", f"mkdir -m 700 {home} && touch {home}/file && chown -R 7:7 {home} && "
                  f"touch {scratch}/made && exec " + " ".join(setpriv_drop(7)) + " sleep 600"])
        pids = [os.getpid(), holder, seat.pid, subprocess.Popen(["sleep", "600"]).pid,
                subprocess.Popen(["sleep", "600"], start_new_session=True).pid]
        while not (scratch / "made").exists() or "Uid:\\t%d\\t" % os.getuid() in pathlib.Path(
                f"/proc/{seat.pid}/status").read_text():
            time.sleep(0.05)
        try:
            os.listdir(home)
            private = False
        except PermissionError:
            private = True
        note.with_suffix(".new").write_text(json.dumps({"pids": pids, "private": private}))
        note.with_suffix(".new").rename(note)
        try:
            time.sleep(float(os.environ["DUMMY_SECONDS"]))
        finally:
            time.sleep(2)
            note.with_suffix(".cleaned").touch()
'''


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


@pytest.fixture
def dummy(tmp_path):
    """``start(seconds, lasts)`` runs the dummy through the runner, in a process of its own."""
    if not seat_uid.seat_uid_available() or subprocess.run(
            ["/usr/bin/systemctl", "--user", "show-environment"], capture_output=True,
            check=False).returncode:
        pytest.skip("needs a service manager of the account and its subordinate user ids")
    directory, note = tmp_path / "run", tmp_path / "note.json"
    directory.mkdir(mode=0o700)
    (tmp_path / "test_dummy.py").write_text(DUMMY)
    started = []

    def start(seconds: int = 60, lasts: float = 600):
        env = {"PATH": "/usr/bin:/bin", "NOTE": str(note), "DUMMY_SECONDS": str(lasts),
               "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)}
        argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                f"--rootdir={tmp_path}", str(tmp_path / "test_dummy.py")]
        started.append(subprocess.Popen([sys.executable, "-c", (
            "import json, pathlib, sys, claude_containment_run as r\n"
            "directory, argv, env, seconds = json.loads(sys.argv[1])\n"
            "sys.exit(r.run(pathlib.Path(directory), argv, env=env, seconds=seconds))"),
            json.dumps([str(directory), argv, env, seconds])],
            env={**os.environ, "PYTHONPATH": env["PYTHONPATH"]}))
        until = time.monotonic() + 40
        while not note.exists():
            assert time.monotonic() < until and started[-1].poll() is None, "the dummy did not start"
            time.sleep(0.05)
        said = json.loads(note.read_text())
        assert said["private"] and all(map(_alive, said["pids"]))
        return started[-1], said["pids"], directory, note.with_suffix(".cleaned")

    yield start
    for program in started:
        if program.poll() is None:
            program.terminate()
            program.wait(timeout=180)


@pytest.mark.parametrize("how", ["normal", "ctrl-c", "terminal closed", "time", "pytest killed"])
def test_nothing_is_left_of_a_run(dummy, how):
    program, pids, directory, cleaned = dummy(
        seconds=8 if how == "time" else 60, lasts=0.5 if how == "normal" else 600)
    if how == "ctrl-c":
        program.send_signal(signal.SIGINT)
        time.sleep(0.5)
        program.send_signal(signal.SIGINT)  # an impatient second one changes nothing
    elif how == "terminal closed":
        program.send_signal(signal.SIGHUP)
    elif how == "pytest killed":
        os.kill(pids[0], signal.SIGKILL)
    code = program.wait(timeout=90)
    assert not any(map(_alive, pids))
    assert list(directory.iterdir()) == []
    assert cleaned.exists() is (how != "pytest killed")
    assert (code == 0) is (how == "normal")


def test_after_a_killed_runner_the_clean_command_ends_the_run(dummy):
    program, pids, directory, cleaned = dummy()
    program.kill()
    program.wait(timeout=10)
    assert all(map(_alive, pids)) and runner.main(["--clean", str(directory)]) == 0
    assert not any(map(_alive, pids)) and cleaned.exists() and list(directory.iterdir()) == []


def test_the_clean_command_does_not_claim_an_end_it_cannot_confirm(dummy, monkeypatch, capsys):
    """As after ``su``: no service manager answers. The run goes on, so its files stay."""
    program, pids, directory, _cleaned = dummy()
    program.kill()
    program.wait(timeout=10)
    with monkeypatch.context() as without:
        without.delenv("XDG_RUNTIME_DIR", raising=False)
        without.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        assert runner.main(["--clean", str(directory)]) == 1
    assert "nothing removed" in capsys.readouterr().err
    assert all(map(_alive, pids)) and (directory / "scratch" / "tmp" / "made").exists()
    assert runner.main(["--clean", str(directory)]) == 0
    assert not any(map(_alive, pids)) and list(directory.iterdir()) == []


@pytest.mark.parametrize("given", ["nothing", "empty", "unmarked", "mark of another"])
def test_the_clean_command_takes_only_the_directory_of_a_run(monkeypatch, tmp_path, given):
    """An unset variable in a new terminal must not reach ``scratch`` of the current directory."""
    monkeypatch.setattr(runner, "end", lambda _unit: pytest.fail("a service was stopped"))
    monkeypatch.setattr(runner, "remove", lambda _path: pytest.fail("something was removed"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scratch").mkdir()
    if given == "mark of another":
        (tmp_path / runner.MARK).write_text(runner.unit_of(tmp_path / "other"))
    arguments = {"nothing": [], "empty": [""]}.get(given, [str(tmp_path)])
    with pytest.raises(SystemExit, match="no run to clean up" if arguments[:1] == [str(tmp_path)]
                       else "usage"):
        runner.main(["--clean", *arguments])


@pytest.mark.parametrize("state, code, expected", [
    ("inactive", 0, True), ("failed", 0, True), ("active", 0, False), ("deactivating", 0, False),
    ("", 0, False), ("inactive", 1, False),
])
def test_only_the_service_manager_says_that_a_service_has_ended(monkeypatch, state, code, expected):
    monkeypatch.setattr(runner.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess(
        [], code, stdout=state + "\n"))
    assert runner.ended("u") is expected


def test_each_directory_has_its_own_service(tmp_path):
    assert runner.unit_of(tmp_path / "a") != runner.unit_of(tmp_path / "b")


def test_the_service_has_limits_and_a_way_to_end(tmp_path):
    command = runner.service(["program"], unit="u", cwd=tmp_path, env={"A": "b"}, seconds=5)
    assert command[0] == "/usr/bin/systemd-run" and command[-2:] == ["--", "program"]
    assert {"--user", "--wait", "--collect", "--setenv=A=b"} <= set(command)
    assert {"MemoryMax=8G", "MemorySwapMax=0", "TasksMax=1024", "CPUQuota=400%", "KillMode=mixed",
            "KillSignal=SIGINT", "RuntimeMaxSec=5"} <= {
                item.partition("=")[2] for item in command if item.startswith("--property=")}


@pytest.mark.parametrize("wrong", ["open", "not empty"])
def test_only_an_empty_private_directory_is_used(monkeypatch, tmp_path, wrong):
    monkeypatch.setattr(runner, "run", lambda *_a, **_k: pytest.fail("the run started"))
    directory = tmp_path / "run"
    directory.mkdir(mode=0o700)
    if wrong == "open":
        directory.chmod(0o755)
    else:
        (directory / "file").touch()
    with pytest.raises(SystemExit, match="mode 0700"):
        runner.main([str(directory)])


@pytest.mark.parametrize("code, receipt, verdict, expected", [
    (0, True, 0, 0), (0, True, 1, 1), (1, True, 0, 1), (0, False, 0, 1), (130, False, 0, 130),
])
def test_a_run_passes_only_with_its_receipt_and_its_records(monkeypatch, tmp_path, code, receipt,
                                                            verdict, expected):
    directory = tmp_path / "run"
    directory.mkdir(mode=0o700)
    seen = {}

    def run(_directory, argv, *, env):
        seen.update(argv=list(map(str, argv)), env=env)
        if receipt:
            (directory / "receipt.xml").touch()
        return code

    monkeypatch.setattr(runner, "run", run)
    monkeypatch.setattr(runner.subprocess, "run",
                        lambda *_a, **_k: subprocess.CompletedProcess([], verdict))
    assert runner.main([str(directory)]) == expected
    assert seen["argv"][-4:-2] == ["-k", "live_jail"] and str(runner.CASES) in seen["argv"]
    assert seen["env"]["PHASE_LOOP_CLAUDE_EVIDENCE_DIR"] == str(directory)
