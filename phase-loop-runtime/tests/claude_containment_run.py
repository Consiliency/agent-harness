"""Run the live containment cases of the jailed Claude seat (CLAUDENET SL-3) as one unit.

``python claude_containment_run.py DIRECTORY`` needs an existing, empty directory of the account,
mode 0700. It runs ``test_seat_claude_provider_free.py -k live_jail`` as one transient service of
the account's service manager and then says whether the run and its records pass.

Everything the run starts is in that service, whatever user id or session it takes. So the limits
hold for all of it, and nothing of it is left when the service ends: after a normal end, Ctrl-C,
the time limit or a killed pytest. Ctrl-C and the time limit interrupt pytest first, which then
cleans up as after an interrupt in a terminal. Temporary files are below ``DIRECTORY/scratch``,
which is removed afterwards, also what belongs to a seat's user id. The records stay. Only the
proxy's socket directory ``/tmp/pl-seat-front-*`` is elsewhere; the proxy removes it, unless pytest
was killed.

If this program is itself killed, the service ends at its time limit. ``--clean DIRECTORY`` then
ends it at once and removes the scratch files. It takes only a directory that a run has marked, and
removes nothing unless the service manager confirms that the service has ended.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys

LIMITS = {"MemoryMax": "8G", "MemorySwapMax": "0", "TasksMax": "1024", "CPUQuota": "400%"}
SECONDS = 900
#: How long an interrupted pytest may clean up before the rest is killed.
CLEAN_UP_SECONDS = 120
#: In the directory while a run has something there to remove.
MARK = ".claude-containment"
CASES = Path(__file__).resolve().with_name("test_seat_claude_provider_free.py")


def service(argv, *, unit: str, cwd: Path, env: dict[str, str], seconds: int) -> list[str]:
    """``mixed``: the signal goes to pytest alone, and what is left after it is killed."""
    properties = {**LIMITS, "KillMode": "mixed", "KillSignal": "SIGINT",
                  "TimeoutStopSec": CLEAN_UP_SECONDS, "RuntimeMaxSec": seconds}
    return ["/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--collect", "--quiet",
            f"--unit={unit}", f"--working-directory={cwd}",
            *(f"--property={name}={value}" for name, value in properties.items()),
            *(f"--setenv={name}={value}" for name, value in env.items()), "--", *map(str, argv)]


def unit_of(directory: Path) -> str:
    """One directory, one service: cleaning up after one run does not end another."""
    return f"claude-containment-{hashlib.sha256(os.fsencode(directory)).hexdigest()[:16]}.service"


def end(unit: str) -> None:
    """Returns when the service has ended. One that is not there any more is no error."""
    subprocess.run(["/usr/bin/systemctl", "--user", "stop", unit], check=False,
                   stderr=subprocess.DEVNULL)


def ended(unit: str) -> bool:
    """False as well if the service manager does not answer."""
    asked = subprocess.run(["/usr/bin/systemctl", "--user", "show", "--property=ActiveState",
                            "--value", unit], check=False, capture_output=True, text=True)
    return asked.returncode == 0 and asked.stdout.strip() in {"inactive", "failed"}


def contained(argv, *, unit: str, cwd: Path, env: dict[str, str], seconds: int = SECONDS) -> int:

    def interrupted(*_args):
        raise KeyboardInterrupt

    numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    before = {number: signal.signal(number, interrupted) for number in numbers}
    # In a session of its own, so that Ctrl-C reaches this program alone.
    run = subprocess.Popen(service(argv, unit=unit, cwd=cwd, env=env, seconds=seconds),
                           stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        return run.wait()
    except KeyboardInterrupt:
        print("stopping; this can take two minutes", file=sys.stderr, flush=True)
        return 130
    finally:
        for number in numbers:  # the clean-up is not interrupted
            signal.signal(number, signal.SIG_IGN)
        end(unit)
        run.wait()
        for number, handler in before.items():
            signal.signal(number, handler)


def remove(path: Path) -> bool:
    """Remove a directory with all in it, also what belongs to a seat's user id."""
    from phase_loop_runtime import seat_uid

    if path.exists():
        with seat_uid.mapped_namespace() as holder:
            seat_uid.run_in_h(holder, "remove", str(path), timeout_s=300)
    return not path.exists()


def clear(directory: Path) -> bool:
    """Remove what a run left in its directory, but not under a service that may still run."""
    unit = unit_of(directory)
    if not ended(unit):
        print(f"nothing removed: {unit} still runs, or the service manager did not answer",
              file=sys.stderr)
        return False
    if not remove(directory / "scratch"):
        print(f"not removed: {directory / 'scratch'}", file=sys.stderr)
        return False
    (directory / MARK).unlink()
    return True


def run(directory: Path, argv, *, env: dict[str, str], seconds: int = SECONDS) -> int:
    """``argv`` in its service, with every temporary file below ``directory/scratch``."""
    scratch = directory / "scratch"
    (directory / MARK).write_text(unit_of(directory))
    places = {"TMPDIR": "tmp", "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state"}
    for name in ("", *places.values()):
        (scratch / name).mkdir(mode=0o700)
    try:
        return contained(argv, unit=unit_of(directory), cwd=CASES.parents[2], seconds=seconds,
                         env={**env, **{name: str(scratch / at) for name, at in places.items()}})
    finally:
        clear(directory)


def main(arguments: list[str]) -> int:
    clean = arguments[:1] == ["--clean"]
    if len(arguments) != 1 + clean or not arguments[-1]:
        raise SystemExit("usage: claude_containment_run.py [--clean] DIRECTORY")
    directory = Path(arguments[-1]).resolve(strict=True)
    if clean:
        mark = directory / MARK
        if not mark.is_file() or mark.read_text() != unit_of(directory):
            raise SystemExit(f"no run to clean up: {directory} has no mark of a run")
        end(unit_of(directory))
        return 0 if clear(directory) else 1
    state = os.stat(directory)
    if state.st_uid != os.getuid() or stat.S_IMODE(state.st_mode) != 0o700 or any(directory.iterdir()):
        raise SystemExit("the directory must be empty, the account's own, and have mode 0700")
    receipt = directory / "receipt.xml"
    code = run(directory, [
        sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-rs", CASES, "-k", "live_jail",
        f"--basetemp={directory / 'scratch' / 'tmp' / 'pytest'}", f"--junitxml={receipt}",
    ], env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1",
            "PHASE_LOOP_REQUIRE_LIVE_JAIL": "1", "PHASE_LOOP_CLAUDE_EVIDENCE_DIR": str(directory)})
    if not receipt.is_file():
        print(f"the run ended with {code} and left no receipt: it does not count")
        return code or 1
    verdict = subprocess.run([sys.executable, str(CASES), str(directory), str(receipt)],
                             check=False).returncode
    return verdict or code or int((directory / MARK).exists())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
