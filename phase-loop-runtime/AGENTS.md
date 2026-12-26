# AGENTS.md (phase-loop-runtime)

Repo-wide guidance is in the root `AGENTS.md` and `CONTRIBUTING.md`.

## Test load on shared hosts

Team hosts (`/etc/consiliency/team-host` exists) and other shared machines run many
people's agents at once. A whole-suite parallel run on such a host can exhaust memory,
swap and I/O and stall every other user's work. This happened on 2026-11-04.

On a shared host, agents must not run:

- `scripts/local_check.py --full` or any other whole-suite run;
- pytest with `-n`;
- `make check`;
- several test runs in parallel from one task.

The local checker defaults to serial tests on detected shared hosts and at most
two workers elsewhere. It never selects `-n auto`. It refuses `--full` on shared
hosts without an explicit owner override specifying CPU and memory limits.

On a shared host, agents may run:

- named test files or `-k` selectors for the code they changed;
- serially, without `-n`, and with `-p no:cacheprovider`;
- with a time limit per command, such as `timeout 900 uv run pytest ...`;
- mutation checks one test file at a time;
- one test command at a time, after checking host load first (`uptime`, `free -g`,
  `cat /proc/pressure/io`). Stop and defer to CI if load, swap or I/O pressure is
  already high or rises during the run.

Run whole-suite verification on hosted CI. Push the branch and let the required checks
run, or dispatch Gate A (`gh workflow run test.yml --ref <branch> -f chronology=false`,
see `CONTRIBUTING.md`). CI decides where the suite runs; its
offload lane is currently disabled, so it runs on GitHub-hosted runners. Do not start a
heavy run on another shared host by hand. If heavy local compute is needed,
the owner arranges it with explicit CPU, memory, time and concurrency limits.

When you report results, say which checks ran locally, which were deferred to CI, and
whether any run was interrupted. An interrupted run is neither a pass nor a fail.

## LaneExec fixture paths

The shared launch fixture needs a private temporary directory on a block-backed
filesystem. Its ancestors must be owned by the test user or root and must disallow
group and other writes. The fixture limits its path to 60 bytes to leave room for
subdirectories and Unix socket names within Linux's 107-byte pathname limit.

When pytest's directory is unsuitable, the fixture creates a private directory under
`TMPDIR` or the user's home directory. If both are unsuitable, the tests skip. Set
`TMPDIR` to a short, writable directory with trusted ancestors to run these tests
on a shared host.
