#!/usr/bin/env python3
"""Run, locally and in a CI-like environment, the checks your change can affect (agent-harness#1029).

    python3 phase-loop-runtime/scripts/local_check.py [--base REF] [--full] [--with-chronology] [--host-env] [--dry-run]
    make check            # same, from the repository root
    make check-full       # the whole standalone suite, CI's flags

Default: lint (ruff, CI's pinned version and config) plus the tests your diff can reach:

- every changed `phase-loop-runtime/tests/test_*.py`;
- every test that imports a changed `phase_loop_runtime` module (by dotted name);
- the Claude order audit when its indirect proof inputs change;
- both launch inventories for runtime Python changes, plus consumers of their hooks and reference data;
- tests that name a changed `phase-loop-runtime/scripts/` file (scripts load by path);
- the CI guard tests when workflows, `ci/`, or the Gate A script changed;
- the whole suite when a shared fixture/config file changed (conftest, pyproject).

The diff is against `git merge-base HEAD <base>` (default `origin/main`) plus uncommitted and
untracked files. Tests run under `env -i` with a throwaway HOME and only the system PATH, which is how
CI-only failures (a test leaning on this host's login, config or PATH) reproduce locally.

The two launch inventories inspect the whole runtime, so they can dominate a small
change. Use --dry-run to see the selection and named pytest files for fast iteration.
Other package scans and indirect dependencies (test helpers, golden files, subprocess CLIs) can
still be missed. Hosted CI covers the full suite and Gate A checks the installed wheel.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

RUFF_PIN = "ruff==0.15.5"  # .github/workflows/test.yml `lint (pyflakes)` job
PKG = "phase-loop-runtime"
TEAM_HOST_MARKER = Path("/etc/consiliency/team-host")
DEFAULT_MAX_WORKERS = 2
SHARED_HOST_MAX_WORKERS = 0
SHARED_HOST_ENV = "LOCAL_CHECK_SHARED_HOST"
WORKERS_ENV = "LOCAL_CHECK_WORKERS"
OVERRIDE_ENV = "LOCAL_CHECK_ALLOW_SHARED_HOST_OVERRIDE"
CPU_LIMIT_ENV = "LOCAL_CHECK_CPU_LIMIT"
MEMORY_LIMIT_GIB_ENV = "LOCAL_CHECK_MEMORY_LIMIT_GIB"
_FALSY_ENV = frozenset({"", "0", "false", "no", "off"})
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
# The order audit reads these files through SDK proof bindings or source substitutions.
CLAUDE_ORDER_INPUTS = frozenset({
    "phase_loop_runtime.panel_invoker", "phase_loop_runtime.seat_jail",
    "phase_loop_runtime.seat_uid", "phase_loop_runtime.provider_tree_proof",
    "phase_loop_runtime.seat_resource_caps", "phase_loop_runtime.seat_resource_caps_enter",
})
SCRATCH_INVENTORY = "tests/test_agent_cli_scratch_inventory_1147.py"
REFERENCE_INVENTORY = "tests/test_seat_reference_inventory.py"
INVENTORY_INPUTS = {
    f"{PKG}/tests/_scratch_audit_hook.py": (SCRATCH_INVENTORY, "_scratch_audit_hook"),
    f"{PKG}/tests/launch_audit_hook.py": (REFERENCE_INVENTORY, "launch_audit_hook"),
    f"{PKG}/tests/data/seat_launch_references.json": (REFERENCE_INVENTORY, "seat_launch_references.json"),
}
CI_GUARD_GLOBS = ("tests/test_ci_*.py", "tests/test_*workflow*.py")
CI_TRIGGERS = (".github/workflows/", "ci/", f"{PKG}/scripts/gate_a_cleanroom.sh")
FULL_TRIGGERS = (f"{PKG}/tests/conftest.py", f"{PKG}/tests/_host_runtime_guard.py",
                 f"{PKG}/pyproject.toml", f"{PKG}/tests/phase_loop_test_utils.py")
# CI never runs these two in the source checkout: it copies tests/ (and the v10 roadmap) to a
# tree with no .git and runs them there, the installed-consumer posture in which their live
# GitHub probes skip by design. Running them in the checkout needed a `gh` login and failed in
# the clean env (agent-harness#1057), so they run CI's way here too (`copied_tree_cmd`).
SUITE_IGNORES = ("tests/test_legible_roadmap_contract.py", "tests/test_legible_evidence.py")
# The hosted lane's suite-environment install (test.yml), so local runs resolve what CI does.
CI_TEST_DEPS = ("./phase-loop-runtime[visual,claude-sdk,grok-catalog]", "pytest", "pytest-xdist==3.8.0", "build==1.6.1", "setuptools>=70.1")
# `uv venv` creates an interpreter without `pip`, whereas hosted CI's setup-python
# includes it and packaging tests invoke `sys.executable -m pip` (agent-harness#1768).
LOCAL_VENV_DEPS = ("pip",)
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
VENV_DIR = ".local-check-venv"
VENV_PYTHON = "3.12"  # the CI lane pull requests run (the floor since agent-harness#1546)


def venv_deps() -> tuple[str, ...]:
    """Dependencies installed into the cached local-check venv and tracked by its cache key."""
    return (*CI_TEST_DEPS, *LOCAL_VENV_DEPS)


def changed_files(repo: Path, base: str) -> list[str]:
    def git(*args: str) -> list[str]:
        done = subprocess.run(["git", *args], cwd=repo, capture_output=True)
        if done.returncode:
            sys.exit(f"local_check: git {' '.join(args)} failed: {os.fsdecode(done.stderr).strip()}\n"
                     f"  (fetch the base with `git fetch origin main`, or pass --base <ref>)")
        # Bytes + fsdecode: a filename that is not valid UTF-8 must not crash the check (#1031 r2).
        return [os.fsdecode(entry) for entry in done.stdout.split(b"\0") if entry]

    merge_base = git("merge-base", "HEAD", base)[0].strip()
    # --no-renames: a rename is reported as delete + add, so importers of the OLD
    # module path are still selected (#1031 r1). -z: paths with quotes/non-ASCII verbatim.
    files = set(git("diff", "--name-only", "--no-renames", "-z", merge_base))
    files |= set(git("ls-files", "-z", "--others", "--exclude-standard"))
    return sorted(files)


def module_name(path: str) -> str | None:
    """`phase-loop-runtime/src/phase_loop_runtime/a/b.py` -> `phase_loop_runtime.a.b`."""
    prefix = f"{PKG}/src/"
    if not (path.startswith(prefix) and path.endswith(".py")):
        return None
    dotted = path[len(prefix):-3].replace("/", ".")
    return dotted.removesuffix(".__init__")


def imported_modules(text: str) -> set[str] | None:
    """Every module a source imports, by dotted name, anywhere in the file (parsed, so
    parenthesised multi-line imports count). `from a import b` yields both `a` and `a.b`,
    since `b` may be a submodule."""
    try:
        tree = ast.parse(text.removeprefix("\ufeff"))
    except (SyntaxError, ValueError):
        return None
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def imports_module(text: str, dotted: str) -> bool:
    """Does this source import `dotted` or one of its submodules?

    A file this interpreter cannot parse (newer syntax than the host Python, NUL bytes)
    fails OPEN: select it if it names the module at all (#1031 r2)."""
    return _matches_import(imported_modules(text), text, dotted)


def _matches_import(names: set[str] | None, text: str, dotted: str) -> bool:
    if names is None:
        return dotted in text
    return any(name == dotted or name.startswith(dotted + ".") for name in names)


def select(pkg_root: Path, files: list[str]) -> tuple[list[str] | None, list[str]]:
    """(test paths relative to pkg_root, or None for the whole suite; the reasons)."""
    reasons: list[str] = []
    if any(f in FULL_TRIGGERS for f in files):
        return None, [f"shared test config changed ({', '.join(f for f in files if f in FULL_TRIGGERS)})"]
    tests: set[str] = set()
    for f in files:
        if f.startswith(f"{PKG}/tests/test_") and f.endswith(".py") and (pkg_root.parent / f).is_file():
            tests.add(f[len(PKG) + 1:])
    if tests:
        reasons.append(f"{len(tests)} changed test file(s)")
    modules = [m for m in (module_name(f) for f in files) if m]
    if modules:
        hits = set()
        for test in sorted((pkg_root / "tests").glob("test_*.py")):
            text = test.read_text(encoding="utf-8", errors="replace")
            names = imported_modules(text)
            if any(_matches_import(names, text, m) for m in modules):
                hits.add(f"tests/{test.name}")
        reasons.append(f"{len(hits)} test file(s) importing {len(modules)} changed module(s)")
        tests |= hits
        audit = "tests/test_seats_claude_order.py"
        if not CLAUDE_ORDER_INPUTS.isdisjoint(modules) and (pkg_root / audit).is_file() and audit not in tests:
            tests.add(audit)
            reasons.append("Claude order audit reads a changed proof input")
    # Both inventories scan the entire package, including modules they never import.
    # Use diff paths so a deleted source or helper still triggers its consumers.
    inventories = set()
    if any(f.startswith(f"{PKG}/src/phase_loop_runtime/") and f.endswith(".py") for f in files):
        inventories.update((SCRATCH_INVENTORY, REFERENCE_INVENTORY))
    inputs = [entry for path, entry in INVENTORY_INPUTS.items() if path in files]
    if inputs:
        inventories.update(audit for audit, _ in inputs)
        marker = re.compile(r"\b(?:" + "|".join(re.escape(name) for _, name in inputs) + r")\b")
        inventories.update(f"tests/{test.name}" for test in (pkg_root / "tests").glob("test_*.py")
                           if marker.search(test.read_text(encoding="utf-8", errors="replace")))
    extra = {path for path in inventories - tests if (pkg_root / path).is_file()}
    if extra:
        reasons.append(f"{len(extra)} additional launch inventory or input consumer test file(s)")
        tests |= extra
    scripts = [Path(f).name for f in files if f.startswith(f"{PKG}/scripts/") and f.endswith((".py", ".sh"))]
    if scripts:
        # Scripts are loaded by PATH (spec_from_file_location, subprocess), not imported.
        hits = {f"tests/{test.name}" for test in sorted((pkg_root / "tests").glob("test_*.py"))
                if any(name in test.read_text(encoding="utf-8", errors="replace") for name in scripts)}
        reasons.append(f"{len(hits)} test file(s) naming {len(scripts)} changed script(s)")
        tests |= hits
    if any(f.startswith(CI_TRIGGERS) for f in files):
        guards = {f"tests/{p.name}" for g in CI_GUARD_GLOBS for p in pkg_root.glob(g)}
        reasons.append(f"CI plumbing changed: {len(guards)} CI guard file(s)")
        tests |= guards
    return sorted(tests), reasons


def check_python(repo: Path) -> str:
    """$LOCAL_CHECK_PYTHON if set; otherwise a cached venv built with CI's install line (via uv).

    The clean environment drops HOME, so user-site packages a bare `python3` relies on
    vanish -- a dedicated venv is the only interpreter that behaves the same inside it.
    """
    override = os.environ.get("LOCAL_CHECK_PYTHON")
    if override:
        # Absolute, so the probe and the clean-env run use the SAME interpreter (#1031 r1).
        resolved = shutil.which(override)
        if resolved is None:
            sys.exit(f"local_check: LOCAL_CHECK_PYTHON={override} is not an executable")
        return str(Path(resolved).absolute())
    venv = repo / PKG / VENV_DIR
    python = venv / "bin" / "python"
    stamp = venv / ".deps"
    wanted = cache_key(repo)
    if python.is_file() and stamp.is_file() and stamp.read_text() == wanted:
        return str(python)
    uv = shutil.which("uv")
    if uv is None:
        sys.exit("local_check: set LOCAL_CHECK_PYTHON to an interpreter with the test deps, or install uv")
    print(f"local_check: provisioning {venv.relative_to(repo)} (CI's test deps; rebuilt when they change)")
    # From scratch: layering onto an old venv would keep packages CI no longer installs.
    shutil.rmtree(venv, ignore_errors=True)
    subprocess.run([uv, "venv", "-q", "--python", VENV_PYTHON, str(venv)], cwd=repo, check=True)
    subprocess.run([uv, "pip", "install", "-q", "--python", str(python), *venv_deps()], cwd=repo, check=True)
    stamp.write_text(wanted)
    return str(python)


def cache_key(repo: Path) -> str:
    """The cached venv is reused only for the same deps, project metadata and Python."""
    pyproject = hashlib.sha256((repo / PKG / "pyproject.toml").read_bytes()).hexdigest()
    return "\n".join((*venv_deps(), f"pyproject.toml sha256 {pyproject}", f"python {VENV_PYTHON}"))


def clean_env(python: str) -> dict[str, str]:
    home = tempfile.mkdtemp(prefix="local-check-home-")
    import atexit
    atexit.register(shutil.rmtree, home, True)
    env = {
        "HOME": home,
        # The system dirs a CI runner has -- incl. sbin (iptables, used by the sandbox
        # tests): a bare /usr/bin:/bin made them fail here but not in CI (agent-harness#1036).
        "PATH": f"{Path(python).parent}:{SYSTEM_PATH}",
        "LANG": "C.UTF-8",
        "PYTHONPATH": "src:tests",
        "TMPDIR": tempfile.gettempdir(),
    }
    for keep in ("TERM", "USER", "LOGNAME"):  # a CI runner has these too
        if keep in os.environ:
            env[keep] = os.environ[keep]
    return env


def xdist_args(has_xdist: bool, workers: int) -> list[str]:
    """Return bounded pytest worker arguments for a pytest invocation (agent-harness#1826).

    Serial runs omit ``-n`` (matching ``phase-loop-runtime/AGENTS.md``) and pass
    ``-o addopts=`` so repository or ini defaults cannot silently inject ``-n``.
    """
    if not has_xdist or workers == 0:
        return ["-o", "addopts="]
    return ["-o", "addopts=", "-n", str(workers), "--dist", "loadfile", "--max-worker-restart=0"]


def copied_tree_run(
    repo: Path,
    pkg_root: Path,
    python: str,
    files: list[str],
    *,
    has_xdist: bool = False,
    workers: int = 0,
) -> tuple[list[str], Path, dict[str, str]]:
    """(argv, cwd, extra env) that run ``files`` the way test.yml does: from a copy of
    tests/ plus specs/phase-plans-v10.md in a tree with no ``.git``. The working tree's
    src/ is put on the path so the run tests the current code, not the cached install."""
    base = Path(tempfile.mkdtemp(prefix="local-check-legible-"))
    import atexit
    atexit.register(shutil.rmtree, base, True)
    suite_root = base / PKG
    shutil.copytree(pkg_root / "tests", suite_root / "tests")
    (base / "specs").mkdir()
    roadmap = repo / "specs" / "phase-plans-v10.md"
    if roadmap.is_file():
        shutil.copy2(roadmap, base / "specs" / roadmap.name)
    argv = [
        python,
        "-m",
        "pytest",
        "-m",
        "not dotfiles_integration",
        "-q",
        "-p",
        "no:cacheprovider",
        *xdist_args(has_xdist, workers),
        *[str(suite_root / f) for f in files],
    ]
    return argv, suite_root, {"PYTHONPATH": f"{suite_root / 'tests'}{os.pathsep}{pkg_root / 'src'}"}


def is_shared_host(
    env: Mapping[str, str] | None = None,
    *,
    marker: Path | None = None,
) -> tuple[bool, str | None]:
    """Return ``(True, reason)`` on a shared team host (agent-harness#1826).

    The host marker ``/etc/consiliency/team-host`` always wins (cannot be
    disabled by an environment variable). ``LOCAL_CHECK_SHARED_HOST`` lets any
    non-marker host opt into shared-host protection too (fail-closed on any
    unrecognized non-empty value).
    """
    marker_path = TEAM_HOST_MARKER if marker is None else marker
    if marker_path.exists():
        return True, f"team-host marker present ({marker_path})"
    source = os.environ if env is None else env
    raw = source.get(SHARED_HOST_ENV)
    if raw is not None and raw.strip().lower() not in _FALSY_ENV:
        return True, f"{SHARED_HOST_ENV}={raw.strip()!r}"
    return False, None


def parse_owner_override(
    *,
    allow_override: bool,
    cpu_limit_raw: str | None,
    memory_limit_gib_raw: str | None,
    env: Mapping[str, str] | None = None,
) -> tuple[int, float] | None:
    """Validate an explicit owner-set shared-host override with stated CPU and memory limits."""
    source = os.environ if env is None else env
    env_flag = source.get(OVERRIDE_ENV)
    requested = allow_override or (
        env_flag is not None and env_flag.strip().lower() in _TRUTHY_ENV
    )
    if not requested:
        return None
    cpu_text = cpu_limit_raw if cpu_limit_raw is not None else source.get(CPU_LIMIT_ENV)
    mem_text = (
        memory_limit_gib_raw
        if memory_limit_gib_raw is not None
        else source.get(MEMORY_LIMIT_GIB_ENV)
    )
    if not cpu_text or not cpu_text.strip() or not mem_text or not mem_text.strip():
        raise ValueError(
            "shared-host override requires explicit CPU and memory limits: pass "
            f"--cpu-limit N ({CPU_LIMIT_ENV}) and --memory-limit-gib M ({MEMORY_LIMIT_GIB_ENV})"
        )
    try:
        cpu_limit = int(cpu_text.strip())
    except ValueError as exc:
        raise ValueError(f"invalid --cpu-limit / {CPU_LIMIT_ENV}: {cpu_text!r} (expected integer >= 1)") from exc
    if cpu_limit < 1:
        raise ValueError(f"invalid --cpu-limit / {CPU_LIMIT_ENV}: {cpu_limit} (expected >= 1)")
    try:
        memory_limit_gib = float(mem_text.strip())
    except ValueError as exc:
        raise ValueError(
            f"invalid --memory-limit-gib / {MEMORY_LIMIT_GIB_ENV}: {mem_text!r} (expected finite number > 0)"
        ) from exc
    if not math.isfinite(memory_limit_gib) or memory_limit_gib <= 0:
        raise ValueError(
            f"invalid --memory-limit-gib / {MEMORY_LIMIT_GIB_ENV}: {mem_text!r} (expected finite number > 0)"
        )
    return cpu_limit, memory_limit_gib


def resolve_workers(
    *,
    has_xdist: bool,
    raw_workers: str | None,
    shared_host: bool,
    override: tuple[int, float] | None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Resolve a bounded pytest-xdist worker count; never returns ``auto`` (agent-harness#1826)."""
    source = os.environ if env is None else env
    if raw_workers is not None:
        raw: str | None = raw_workers
    elif WORKERS_ENV in source:
        raw = source[WORKERS_ENV]
    else:
        raw = None
    if raw is None:
        if shared_host and override is None:
            workers = SHARED_HOST_MAX_WORKERS
        elif shared_host and override is not None:
            workers = min(DEFAULT_MAX_WORKERS, override[0])
        else:
            workers = DEFAULT_MAX_WORKERS
    else:
        token = raw.strip()
        try:
            workers = int(token)
        except ValueError as exc:
            raise ValueError(
                f"invalid --workers / {WORKERS_ENV}: {token!r} "
                "(must be a non-negative integer; unbounded 'auto' is forbidden)"
            ) from exc
        if workers < 0:
            raise ValueError(
                f"invalid --workers / {WORKERS_ENV}: {workers} (must be >= 0)"
            )
    if shared_host:
        cap = override[0] if override is not None else SHARED_HOST_MAX_WORKERS
        if workers > cap:
            if override is None:
                raise ValueError(
                    f"requested {workers} pytest worker(s) on a shared host without an owner "
                    "override; shared-host runs default to serial execution (0, without -n) "
                    "per phase-loop-runtime/AGENTS.md. Omit --workers (or pass --workers 0), "
                    "use hosted CI or Gate A, or pass --allow-shared-host-override with "
                    "--cpu-limit and --memory-limit-gib"
                )
            raise ValueError(
                f"requested {workers} pytest worker(s) exceeds the override --cpu-limit of {cap}"
            )
    if not has_xdist:
        return 0
    return workers


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--full", action="store_true", help="run the whole standalone suite")
    ap.add_argument(
        "--workers",
        default=None,
        help=f"pytest-xdist worker count (non-negative integer; default {DEFAULT_MAX_WORKERS}, never 'auto'; env {WORKERS_ENV})",
    )
    ap.add_argument(
        "--allow-shared-host-override",
        action="store_true",
        help=(
            "explicit owner override for --full or >2 workers on a shared host; "
            f"requires --cpu-limit and --memory-limit-gib (env {OVERRIDE_ENV})"
        ),
    )
    ap.add_argument(
        "--cpu-limit",
        default=None,
        help=f"stated CPU worker limit for --allow-shared-host-override (integer >= 1; env {CPU_LIMIT_ENV})",
    )
    ap.add_argument(
        "--memory-limit-gib",
        default=None,
        help=f"stated memory limit in GiB for --allow-shared-host-override (> 0; env {MEMORY_LIMIT_GIB_ENV})",
    )
    ap.add_argument("--with-chronology", action="store_true",
                    help="keep the ~50-minute CONFORM chronology node (CI runs it on py3.12/Gate A)")
    ap.add_argument("--host-env", action="store_true", help="keep this shell's environment")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, run nothing")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)

    shared_host, shared_reason = is_shared_host()
    try:
        override = parse_owner_override(
            allow_override=bool(args.allow_shared_host_override),
            cpu_limit_raw=args.cpu_limit,
            memory_limit_gib_raw=args.memory_limit_gib,
        )
    except ValueError as exc:
        print(f"local_check: REFUSED — {exc}", file=sys.stderr)
        return 2

    pkg_root = Path(__file__).resolve().parents[1]
    repo = pkg_root.parent
    if args.full:
        tests, reasons = None, ["--full"]
        print("local_check: whole standalone suite")
    else:
        files = changed_files(repo, args.base)
        tests, reasons = select(pkg_root, files)
        print(f"local_check: {len(files)} changed file(s) vs {args.base}")
    for reason in reasons:
        print(f"  - {reason}")

    if shared_host and tests is None and override is None:
        print(
            f"local_check: REFUSED — whole-suite runs (--full or shared-config triggers) are "
            f"disabled on shared hosts ({shared_reason}). Run targeted affected-file tests "
            "locally and leave full-suite verification to hosted CI or Gate A. An owner with "
            "confirmed host headroom may pass --allow-shared-host-override with explicit "
            "--cpu-limit N and --memory-limit-gib M.",
            file=sys.stderr,
        )
        return 2

    python = sys.executable if args.dry_run and not os.environ.get("LOCAL_CHECK_PYTHON") else check_python(repo)
    version = subprocess.run([python, "-c", "import sys; print(sys.version.split()[0])"],
                             capture_output=True, text=True).stdout.strip()
    print(f"  python: {python} ({version})")
    has_xdist = subprocess.run([python, "-c", "import xdist"], capture_output=True).returncode == 0
    try:
        workers = resolve_workers(
            has_xdist=has_xdist,
            raw_workers=args.workers,
            shared_host=shared_host,
            override=override,
        )
    except ValueError as exc:
        print(f"local_check: REFUSED — {exc}", file=sys.stderr)
        return 2

    pytest_cmd = [
        python,
        "-m",
        "pytest",
        "-m",
        "not dotfiles_integration",
        "-q",
        "-p",
        "no:cacheprovider",
        *xdist_args(has_xdist, workers),
    ]
    copied = list(SUITE_IGNORES) if tests is None else [t for t in (tests or []) if t in SUITE_IGNORES]
    main_tests = None if tests is None else [t for t in tests if t not in SUITE_IGNORES]
    if tests is None:
        pytest_cmd += [arg for ignore in SUITE_IGNORES for arg in ("--ignore", ignore)]
    elif main_tests:
        pytest_cmd += main_tests
    if tests != [] and not args.with_chronology:
        # CI runs the ~50-minute CONFORM chronology node on py3.12/Gate A only; so does this
        # only with --with-chronology, in either mode.
        scope = subprocess.run(["bash", str(repo / "ci" / "chronology-scope.sh"), "--node"],
                               cwd=repo, capture_output=True, text=True)
        node = scope.stdout.strip()
        # --deselect is a PREFIX match: an empty or file-level value would drop far more.
        if scope.returncode or "::" not in node:
            sys.exit(f"local_check: ci/chronology-scope.sh --node gave {node!r} "
                     f"(exit {scope.returncode}): {scope.stderr.strip()}")
        pytest_cmd.append(f"--deselect={node}")
        if tests and node.split("::", 1)[0] in tests:
            print(f"  NOTE : this diff reaches {node}, which is deselected here "
                  "(CI runs it on py3.12); pass --with-chronology to run it")

    uvx = shutil.which("uvx")
    lint_cmd = [uvx, RUFF_PIN.replace("==", "@"), "check", "."] if uvx else None
    worker_summary = (
        f"{workers} (xdist, --dist loadfile)"
        if has_xdist and workers > 0
        else "0 (serial, without -n)"
        if has_xdist
        else "0 (serial; pytest-xdist absent)"
    )
    if shared_host:
        if override is not None:
            print(
                f"  host   : shared ({shared_reason}); owner override active "
                f"(cpu_limit={override[0]}, memory_limit_gib={override[1]:g})"
            )
        else:
            print(
                f"  host   : shared ({shared_reason}); --full refused, serial only (without -n)"
            )
    print(f"  workers: {worker_summary}")
    print(f"  lint : {' '.join(lint_cmd) if lint_cmd else 'UNAVAILABLE (install uv for uvx; CI pins ' + RUFF_PIN + ')'}")
    print(f"  tests: {'none selected' if tests == [] else ' '.join(pytest_cmd[3:]) if main_tests != [] else '(main run: none)'}")
    if copied:
        print(f"  tests: {' '.join(copied)} from a copied tree, as CI runs them")
    print(f"  env  : {'host' if args.host_env else 'clean (env -i, throwaway HOME, system PATH)'}"
          f"{'' if has_xdist else '; pytest-xdist absent, running serially'}")
    if args.dry_run:
        return 0

    # A check that could not lint is not a PASS (#1031 r1).
    status = 0 if lint_cmd else 1
    if lint_cmd:
        status |= subprocess.run(lint_cmd, cwd=repo).returncode
    env = dict(os.environ, PYTHONPATH="src:tests") if args.host_env else clean_env(python)
    env.pop("PYTEST_ADDOPTS", None)
    if tests is None or main_tests:
        code = subprocess.run(pytest_cmd, cwd=pkg_root, env=env).returncode
        # 5 = nothing collected: fine when every SELECTED test was deselected by marker;
        # never for the whole suite.
        status |= 0 if code == 5 and tests is not None else code
    if copied:
        copied_argv, copied_cwd, copied_env = copied_tree_run(
            repo, pkg_root, python, copied, has_xdist=has_xdist, workers=workers
        )
        code = subprocess.run(copied_argv, cwd=copied_cwd, env={**env, **copied_env}).returncode
        # 5 (nothing collected) is tolerable only when this run is a strict SUBSET of CI's
        # copied step; CI runs both files together and fails on 5 (#1059 r1).
        status |= 0 if code == 5 and set(copied) < set(SUITE_IGNORES) else code
    print("local_check: " + ("PASS" if status == 0 else "FAIL") +
          " (CI still runs Gate A)")
    return 1 if status else 0


if __name__ == "__main__":
    sys.exit(main())
